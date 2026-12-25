"""Temporary DCF report of one ad-hoc listing, built from session confirmations (#342).

The facts worker keeps the raw annual statements of a listing, but it can confirm neither
what the issuer is nor the inputs no provider supplies. ``session_detail`` combines both
with what one browser session confirmed into the ``ValuationDetail`` the preview editor
already understands. Pure: no clock, network, files or storage; the caller passes the
confirmations again with every calculation. Rules: ``docs/ADHOC_ANALYSIS.md``.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal

from portfolio_dashboard import valuation_detail as vd
from portfolio_dashboard.analysis_scenarios import (
    AnalysisScenarios,
    analysis_scenarios,
)
from portfolio_dashboard.backend.adhoc import DCF_BLOCKS
from portfolio_dashboard.fundamentals import (
    CapitalStructure,
    FundamentalSource,
    IssuerKind,
    QualityIssue,
    QualityStatus,
    VerifiedFundamentalIdentity,
)
from portfolio_dashboard.fundamentals_cache import (
    CacheRecord,
    StoredFetch,
    decode_record,
    encode_record,
)
from portfolio_dashboard.fundamentals_loader import (
    FundamentalsEntry,
    FundamentalsStatus,
)
from portfolio_dashboard.fundamentals_normalization import (
    INFO_KEYS,
    PROVIDER,
    NormalizedFundamentals,
    OwnerConfirmations,
    ProviderExpectation,
    ProviderStatements,
    build_report_set,
    normalize_statements,
)
from portfolio_dashboard.fundamentals_provider import convert_frame, convert_shares
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.intrinsic_models import ScenarioAssumptions
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    Provenance,
    ProviderMapping,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.price_comparison import ComparisonPolicy
from portfolio_dashboard.private_store import PrivateStorageError
from portfolio_dashboard.scenarios import ManualPurpose, ScenarioDocument
from portfolio_dashboard.valuation_overview import MAX_FX_AGE, MAX_PRICE_AGE
from portfolio_dashboard.valuation_snapshot import ValuationDetail

SESSION_CONFIRMED = "session_confirmed_inputs"
SESSION_ISSUE = QualityIssue(QualityStatus.MANUALLY_SUPPLEMENTED, SESSION_CONFIRMED)
SESSION_REASON = "Für diese Sitzung bestätigt"
# Signs in the metadata that rule out the model; the other codes only say what is unconfirmed.
HARD_BLOCKS = frozenset({"issuer_bank", "issuer_insurer", "issuer_reit", "listing_adr"})
NO_STATEMENTS_TEXT = (
    "Die Jahresabschlüsse oder die datierte Aktienzahl fehlen oder sind unvollständig, "
    "deshalb gibt es keine Bewertung."
)
NO_REPORT_TEXT = "Aus den Jahresabschlüssen entsteht keine verwertbare Datenbasis."
UNCONFIRMED_TEXT = "Bitte bestätigen."

# Choice -> (label, options); each option names the reason that rules out the model, or None.
CHOICES: dict[str, tuple[str, dict[str, tuple[str, str | None]]]] = {
    "issuer_kind": ("Art des Emittenten", {
        "nonfinancial": ("Kein Finanzunternehmen", None),
        "bank": ("Bank", DCF_BLOCKS["issuer_bank"]),
        "insurer": ("Versicherer", DCF_BLOCKS["issuer_insurer"]),
        "reit": ("Immobiliengesellschaft (REIT)", DCF_BLOCKS["issuer_reit"]),
    }),
    "equity_form": ("Aktienform", {
        "share": ("Stammaktie, kein ADR", None),
        "adr": ("ADR oder anderes Hinterlegungspapier", DCF_BLOCKS["listing_adr"]),
    }),
    "class_count": ("Stammaktienklassen, auch nicht börsennotierte", {
        "one": ("Genau eine", None),
        "several": ("Mehrere", f"{vd.ISSUE_TEXT['multiple_classes']}."),
    }),
}
CHECKS = {
    "ebit_definition": "Das EBIT des Anbieters ist das operative Ergebnis vor Zinsen und Steuern.",
    "share_split_basis": "Aktienzahl und Kurs haben dieselbe Splitbasis.",
    "lease_treatment": "EBIT und Finanzschulden behandeln Leasing gleich, nichts zählt doppelt.",
    "reviewed": "Ich habe Kürzel, Börsenplatz, Währungen, Geschäftsjahr und alle Angaben geprüft.",
}


class SessionUnavailable(ValueError):
    """This listing gets no valuation whatever is confirmed; the argument is the German reason."""


class SessionInputError(ValueError):
    """Confirmations are missing or unusable; ``errors`` maps each field to its German reason."""

    def __init__(self, errors: Mapping[str, str]) -> None:
        """Keep the errors by field."""
        super().__init__("Es fehlen Bestätigungen, deshalb wird nichts gerechnet.")
        self.errors = dict(errors)


@dataclass(frozen=True)
class SessionInputs:
    """What one browser session confirmed about one listing; every default is unconfirmed.

    ``values`` holds the typed text of the inputs without a provider value by ``item_key``.
    """

    issuer_kind: str = ""
    equity_form: str = ""
    class_count: str = ""
    ebit_definition: bool = False
    share_split_basis: bool = False
    lease_treatment: bool = False
    reviewed: bool = False
    values: dict[str, str] = field(default_factory=dict)


def encode_statements(analysis: Mapping, shares: object) -> str | None:
    """Keep the raw annual statements of a snapshot for a later report.

    :param analysis: Snapshot of ``exploration.data.fetch``.
    :param shares: Dated share counts of the provider.
    :return: Stored form of a complete retrieval, or ``None`` if any part is missing or invalid.
    """
    tables, failures = {}, []
    for target, name in (("annual_income", "income"), ("annual_balance", "balance"), ("annual_cashflow", "cash")):
        tables[target], codes = convert_frame(analysis.get(name))
        failures += codes
    dated, codes = convert_shares(shares)
    if failures or codes:
        return None
    retrieved_at = datetime.fromisoformat(analysis["retrieved_at"])
    info = {key: analysis["info"].get(key) for key in INFO_KEYS}
    try:
        statements = ProviderStatements(retrieved_at, info=info, dated_shares=dated, **tables)
        return encode_record(CacheRecord(StoredFetch(statements, analysis["version"], retrieved_at)))
    except (TypeError, ValueError):
        return None


def _normalized(result: Mapping, verified_at: datetime) -> NormalizedFundamentals:
    """Read the stored statements under the identity the session is asked to confirm.

    Reporting currency and fiscal year end come from the statements; the form shows both, and
    ``reviewed`` confirms them.
    """
    code = result["valuation"]["code"]
    if code in HARD_BLOCKS:
        raise SessionUnavailable(DCF_BLOCKS[code])
    if result.get("statements") is None:
        raise SessionUnavailable(NO_STATEMENTS_TEXT)
    try:
        statements = decode_record(result["statements"]).success.statements
        ticker = result["bundle"]["ticker"]
        exchange = next(
            fact["value"] for fact in result["bundle"]["sections"]["identity"] if fact["id"] == "identity.exchange"
        )
        newest = statements.annual_income.period_ends()[0]
        listing = VerifiedListing(
            Instrument(
                InstrumentType.STOCK,
                instrument_id=f"adhoc:{ticker}",
                trading_venue=exchange,
                quote_unit=QuoteUnit(statements.info["currency"], Decimal(1)),
                provider_mapping=ProviderMapping(PROVIDER, ticker),
            ),
            equity_form=EquityForm.SHARE,
        )
        identity = VerifiedFundamentalIdentity(
            listing, f"adhoc:{ticker}", f"adhoc:{ticker}", FundamentalSource(PROVIDER, ticker), "consolidated",
            IssuerKind.NONFINANCIAL, SESSION_CONFIRMED, verified_at,
        )
        expectation = ProviderExpectation(statements.info["financialCurrency"], newest.month, newest.day)
    except (AttributeError, PrivateStorageError, StopIteration, TypeError, ValueError):
        raise SessionUnavailable(NO_STATEMENTS_TEXT) from None
    normalized = normalize_statements(identity, statements, expectation)
    if normalized.numbers_withheld or normalized.bridge_date is None or normalized.shares_period is None:
        raise SessionUnavailable(" ".join((NO_REPORT_TEXT, *vd.blocking_texts(normalized.issues))))
    return normalized


def _document(normalized: NormalizedFundamentals, version: str, now: datetime) -> ScenarioDocument:
    """Start a scenario document in which only the values without a provider source are open."""
    report = build_report_set(
        normalized,
        CapitalStructure(
            normalized.identity.issuer_id, normalized.identity.source, normalized.shares_period.as_of,
            1, True, SESSION_CONFIRMED, now,
        ),
        f"{normalized.report.report_set_id}/{version}",
        OwnerConfirmations(True, True, True),
    )
    # Not blocking, but every result calculated from this report carries it.
    report = replace(report, qualifications=(*report.qualifications, SESSION_ISSUE))
    return vd.new_document(report, now)


def _open_items(document: ScenarioDocument) -> list[vd.ManualItem]:
    """Return the inputs of the model the provider does not supply."""
    return [item for item in vd.manual_items(document) if item.purpose is ManualPurpose.SUPPLEMENT]


def confirmation_form(result: Mapping, now: datetime) -> dict[str, object]:
    """Describe what a session has to confirm before anything is calculated.

    :param result: Stored result of a ``facts`` request.
    :param now: Current time.
    :return: JSON-ready form; nothing in it is preselected or filled in.
    :raises SessionUnavailable: If the listing gets no valuation whatever is confirmed.
    """
    normalized = _normalized(result, now)
    document = _document(normalized, "form", now)
    currency = normalized.currency
    listing = normalized.identity.listing.instrument
    suggestions = {(s.field, s.period): s for s in normalized.suggestions}

    def suggestion(item: vd.ManualItem) -> str | None:
        """Show the provider's figure as a hint; it is never taken over by itself."""
        found = suggestions.get((item.original.field, item.original.period))
        if found is None:
            return None
        rate = vd.unit_kind(found.field) is vd.UnitKind.RATE
        shown = vd.format_percent(found.value) if rate else (
            f"{vd.format_money(found.value)} {vd.unit_hint(found.field, currency)}"
        )
        return f"Angabe des Anbieters, ungeprüft: {shown}"

    return {
        "facts": [
            f"Kürzel {listing.provider_mapping.symbol}, Börsenplatz {listing.trading_venue}",
            f"Handelswährung {listing.quote_unit.currency}, Berichtswährung {currency}",
            f"Letztes Geschäftsjahr bis {vd.format_date(normalized.bridge_date)}, "
            f"Aktienzahl vom {vd.format_date(normalized.shares_period.as_of)}",
        ],
        "choices": [
            {"key": key, "label": label, "options": [
                {"value": value, "label": text} for value, (text, _) in options.items()
            ]}
            for key, (label, options) in CHOICES.items()
        ],
        "values": [
            {
                "key": item.key,
                "label": f"{item.label} ({vd.unit_hint(item.original.field, currency)})",
                "help": vd.FIELD_HELP[item.original.field],
                "suggestion": suggestion(item),
            }
            for item in _open_items(document)
        ],
        "checks": [{"key": key, "label": label} for key, label in CHECKS.items()],
    }


def session_detail(result: Mapping, inputs: SessionInputs, now: datetime) -> ValuationDetail:
    """Build the temporary report of one session; nothing is stored.

    :param result: Stored result of a ``facts`` request.
    :param inputs: Confirmations of the session.
    :param now: Valuation and confirmation time.
    :return: Detail without scenarios. Its data version follows from the listing and the
        confirmations, so a draft opened on others no longer fits.
    :raises SessionUnavailable: If the listing gets no valuation whatever is confirmed.
    :raises SessionInputError: If a confirmation is missing or unusable; nothing is calculated.
    """
    normalized = _normalized(result, now)
    errors = {}
    for key, (_, options) in CHOICES.items():
        _, reason = options.get(getattr(inputs, key), ("", UNCONFIRMED_TEXT))
        if reason is not None:
            errors[key] = reason
    errors |= {key: UNCONFIRMED_TEXT for key in CHECKS if not getattr(inputs, key)}
    open_keys = [item.key for item in _open_items(_document(normalized, "form", now))]
    typed = {key: inputs.values.get(key, "").strip() for key in open_keys}
    # With the ticker: two listings retrieved in the same second share the report set id.
    ticker = result["bundle"]["ticker"]
    digest = hashlib.sha256(json.dumps([ticker, typed], sort_keys=True).encode()).hexdigest()[:16]
    document = _document(normalized, f"session-{digest}", now)
    for item in _open_items(document):
        form = vd.ManualForm(typed[item.key], SESSION_REASON, SESSION_CONFIRMED, True)
        manual, failed = vd.build_manual(document, item, form, now=now)
        if manual is None:
            errors[item.key] = failed.get("value") or failed.get(vd.FORM_ERROR_KEY, vd.GENERIC_ERROR)
        else:
            document = vd.add_manual(document, manual, now)
    if errors:
        raise SessionInputError(errors)
    effective = document.effective_report_set()
    issues = effective.issues_at(now)
    return ValuationDetail(
        FundamentalsEntry(
            FundamentalsStatus.CURRENT, normalized.identity, normalized, document.originals,
            normalized.retrieved_at, normalized.retrieved_at,
        ),
        SESSION_CONFIRMED,
        document.revision,
        vd.history_table(effective),
        vd.bridge_table(effective),
        vd.source_lines(document, effective),
        vd.blocking_texts(issues) + vd.advisory_texts(issues),
        (),
        document,
    )


def proposed_scenarios(
    detail: ValuationDetail, output: object, bundle: Mapping, now: datetime,
) -> AnalysisScenarios:
    """Calculate the drivers of a model answer against the temporary report.

    As in the preview, the arithmetic treats the unsaved assumptions as confirmed.

    :param detail: Report of ``session_detail``.
    :param output: Model answer; it is validated again.
    :param bundle: The public facts the model received.
    :param now: Valuation time.
    :return: Assumptions, values and price comparison of the three scenarios.
    :raises AnalysisScenarioError: If the answer is rejected or does not fit the report.
    """
    report = detail.document.effective_report_set()
    close = next((f["value"] for f in bundle["sections"]["price"] if f["id"] == "price.last_close"), None)
    price = None if close is None else Valuation(
        Decimal(str(close)),
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.PROVIDER, datetime.fromisoformat(bundle["as_of"]), provider=PROVIDER),
        report.identity.listing.instrument.quote_unit,
    )
    return analysis_scenarios(
        output, bundle, report, price=price, policy=ComparisonPolicy(now, MAX_FX_AGE, MAX_PRICE_AGE),
        confirmed_at=now, confirmation_reference="preview-only",
    )


def proposal_form(assumptions: ScenarioAssumptions) -> vd.ScenarioForm:
    """Write calculated assumptions into the fields of the editor, not yet confirmed.

    :param assumptions: One scenario of ``proposed_scenarios``.
    :return: Input the editor accepts: at most twelve decimal places and texts within its limit.
    :raises DecimalException: If an amount is too large for the fields.
    """
    def percent(value: Decimal) -> str:
        """Write a rate as percent within the accepted decimal places."""
        return vd.to_input((value * 100).quantize(Decimal(1).scaleb(-vd.MAX_FRACTION_DIGITS)))

    values = {}
    for year in assumptions.years:
        values |= {
            f"y{year.year}.ebit": vd.money_input_rounded(year.ebit),
            f"y{year.year}.tax": percent(year.operating_tax_rate),
            f"y{year.year}.da": vd.money_input_rounded(year.depreciation_amortization),
            f"y{year.year}.capex": vd.money_input_rounded(year.capex),
            f"y{year.year}.dnwc": vd.money_input_rounded(year.change_operating_nwc),
        }
    terminal, phase = assumptions.terminal, assumptions.investment_phase_reason
    values |= {
        "wacc": percent(assumptions.wacc),
        "growth": percent(assumptions.terminal_growth),
        "roic": percent(assumptions.sustainable_roic),
        "t.da": vd.money_input_rounded(terminal.depreciation_amortization),
        "t.capex": vd.money_input_rounded(terminal.capex),
        "t.dnwc": vd.money_input_rounded(terminal.change_operating_nwc),
        "t.rationale": terminal.rationale,
        "rationale": assumptions.rationale[:vd.MAX_TEXT],
        "phase_reason": (phase or "")[:vd.MAX_TEXT],
    }
    return vd.ScenarioForm(
        {field_id: values.get(field_id, "") for field_id in vd.FIELD_IDS},
        assumptions.years[0].period.end, False, phase is not None,
    )
