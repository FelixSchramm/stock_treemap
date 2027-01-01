"""Private tab layout for bookings: strict loading and target rows (#659).

Real workbooks use their own tab titles and headers. A JSON file on the server
(``JOURNAL_LAYOUT_FILE``) describes the purchase tab, the sale tab and the
``Depot`` tab, so one booking can maintain the journal, the side tab and
``Investiert (EUR)`` together. The repository holds only the synthetic example
``deploy/journal-layout.example.json``; error messages name keys of the file
but never its titles or headers. See ``docs/JOURNAL_WRITER.md``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

from portfolio_dashboard.analysis_report_store import (
    _FORBIDDEN_CONTROL_RE,
    ReportStoreError,
    _check_forbidden_location,
    _check_private_regular,
    _normalize_forbidden_roots,
)
from portfolio_dashboard.booking_plan import (
    SIDE_TAB_FIELDS,
    BookingPlan,
    PlanIssue,
    SideTabTarget,
    _error,
    _round_eur,
    _warning,
)
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.correction_plan import (
    _FIFO_SIDE_TAB_FIELDS,
    _cell_text,
    _match_depot_rows,
    _side_tab_ambiguity_or_missing,
    grid_cell_to_journal_value,
)
from portfolio_dashboard.depot_row_plan import adapt_formula_for_row
from portfolio_dashboard.journal_writer import (
    DEPOT_TAB_POLICY,
    INSTRUMENTS_TAB_POLICY,
    MANUAL_PRICES_TAB_POLICY,
    TRANSACTIONS_TAB_POLICY,
    CellKind,
    JournalCellValue,
    JournalTabRole,
    RowChange,
    RowWriteMode,
    TabPolicy,
    _validate_tab_headers,
    layout_row_blocker,
)
from portfolio_dashboard.ledger import (
    INFLOWS,
    Transaction,
    TransactionKind,
    build_ledger,
)
from portfolio_dashboard.sheet_parser import (
    SHEET_HEADERS,
    _is_summary,
    _normal_header,
)
from portfolio_dashboard.sheet_tables import parse_day
from portfolio_dashboard.sheets_adapter import _reject_constant
from portfolio_dashboard.watchlist_writer import _cell_at, _GridCell

LAYOUT_VERSION = 1
_MAX_LAYOUT_BYTES = 64 * 1024
_MAX_TITLE_LEN = 100
_MAX_COLUMNS = 26  # The writer addresses the columns A to Z.
_INVESTED_HEADER = "Investiert (EUR)"
_SIDE_KEYS = frozenset({"title", "headers", "fields", "formula_columns", "never_written"})
_FIXED_TITLES = frozenset(
    role.value.casefold()
    for role in (
        JournalTabRole.TRANSACTIONS,
        JournalTabRole.INSTRUMENTS,
        JournalTabRole.MANUAL_PRICES,
        JournalTabRole.WATCHLIST,
    )
)


class JournalLayoutError(ConfigurationError):
    """Unusable layout file; the German message never quotes the file's content."""

    def __init__(self, reason: str) -> None:
        """:param reason: German reason naming at most a key of the layout file."""
        super().__init__(
            f"Buchungen sind nicht verfügbar: Layoutdatei (JOURNAL_LAYOUT_FILE) {reason}."
        )


def _object(value: object, keys: Iterable[str], where: str) -> dict[str, object]:
    """Return ``value`` as an object holding exactly ``keys``."""
    if not isinstance(value, dict) or set(value) != set(keys):
        raise JournalLayoutError(f"hat fehlende oder unbekannte Schlüssel in '{where}'")
    return value


def _is_label(value: object, max_len: int) -> bool:
    """Return True for one-line text usable as tab title or column header."""
    return (
        type(value) is str
        and bool(value.strip())
        and len(value) <= max_len
        and _FORBIDDEN_CONTROL_RE.search(value) is None
    )


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a JSON object and refuse duplicate keys."""
    result = dict(pairs)
    if len(result) != len(pairs):
        raise JournalLayoutError("enthält doppelte Schlüssel")
    return result


def _read_private_json(path: str, forbidden_roots: Iterable[str | Path]) -> object:
    """Read the layout file after checking location, owner, mode and size."""
    file = Path(path)
    # ".." would let a path pass the location check and still end in a forbidden folder.
    if not file.is_absolute() or ".." in file.parts:
        raise JournalLayoutError("braucht einen absoluten Pfad ohne '..'")
    try:
        if any(part.is_symlink() for part in (file, *file.parents)):
            raise JournalLayoutError("darf nicht über symbolische Links erreichbar sein")
        _check_forbidden_location(file.parent, _normalize_forbidden_roots(forbidden_roots))
        _check_private_regular(file)
        raw = file.read_bytes()
    except ReportStoreError as exc:
        raise JournalLayoutError(
            "braucht die Rechte 0600 und den Dienstnutzer als Eigentümer"
            if exc.code == "permissions"
            else "muss außerhalb von Repository, Snapshot und öffentlichen Ordnern liegen"
        ) from None
    except OSError:
        raise JournalLayoutError("ist nicht lesbar") from None
    if len(raw) > _MAX_LAYOUT_BYTES:
        raise JournalLayoutError("ist zu groß")
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_pairs,
            parse_constant=_reject_constant,
        )
    except JournalLayoutError:
        raise
    except (ValueError, RecursionError):
        raise JournalLayoutError("ist kein gültiges JSON") from None


def _side_policy(role: JournalTabRole, key: str, raw: object) -> TabPolicy:
    """Validate the description of one side tab and turn it into a write policy."""
    data = _object(raw, _SIDE_KEYS, key)
    if not _is_label(data["title"], _MAX_TITLE_LEN):
        raise JournalLayoutError(f"hat einen ungültigen Titel in '{key}.title'")
    headers = data["headers"]
    if (
        not isinstance(headers, list)
        or not 1 <= len(headers) <= _MAX_COLUMNS
        or any(header != "" and not _is_label(header, 200) for header in headers)
    ):
        raise JournalLayoutError(f"hat ungültige Überschriften in '{key}.headers'")
    named = [_normal_header(header) for header in headers if header]
    if len(set(named)) != len(named):
        raise JournalLayoutError(f"nennt eine Überschrift mehrfach in '{key}.headers'")

    allowed = SIDE_TAB_FIELDS
    if role is JournalTabRole.PURCHASES:
        allowed -= _FIFO_SIDE_TAB_FIELDS
    fields = data["fields"]
    if not isinstance(fields, dict) or not set(fields) <= allowed:
        raise JournalLayoutError(f"hat unbekannte Felder in '{key}.fields'")
    columns: list[str] = []
    for name, group in (
        ("fields", list(fields.values())),
        ("formula_columns", data["formula_columns"]),
        ("never_written", data["never_written"]),
    ):
        if not isinstance(group, list) or any(
            type(header) is not str or _normal_header(header) not in named for header in group
        ):
            raise JournalLayoutError(f"nennt unbekannte Spalten in '{key}.{name}'")
        columns.extend(_normal_header(header) for header in group)
    # Every column needs one decision, otherwise a new row would silently miss a value.
    if sorted(columns) != sorted(named):
        raise JournalLayoutError(
            f"muss in '{key}' jede Spalte genau einmal als Feld, Formelspalte "
            "oder nie beschrieben nennen"
        )
    if "txn_id" not in fields and not (
        {"datum", "stueck"} <= set(fields) and {"isin", "google_symbol", "name"} & set(fields)
    ):
        raise JournalLayoutError(
            f"braucht in '{key}.fields' txn_id oder datum, stueck und eine Kennung "
            "(isin, google_symbol oder name)"
        )
    return TabPolicy(
        role=role,
        expected_headers=tuple(header for header in headers if header),
        writable_columns=frozenset(fields.values()),
        max_rows=10_000,
        column_count=_MAX_COLUMNS,
        allow_row_append=True,
        title=data["title"],
        header_row=tuple(headers),
        field_headers=MappingProxyType(dict(fields)),
        formula_columns=frozenset(data["formula_columns"]),
        date_columns=frozenset({fields["datum"]} if "datum" in fields else ()),
    )


def _depot_policy(raw: object) -> TabPolicy:
    """Validate the ``Depot`` title and the header of its ISIN column."""
    data = _object(raw, ("title", "isin_column"), "depot")
    if not _is_label(data["title"], _MAX_TITLE_LEN):
        raise JournalLayoutError("hat einen ungültigen Titel in 'depot.title'")
    isin_column = data["isin_column"]
    if not _is_label(isin_column, 200) or _normal_header(isin_column) in {
        _normal_header(header) for header in SHEET_HEADERS
    }:
        raise JournalLayoutError("hat eine ungültige Spalte in 'depot.isin_column'")
    return replace(
        DEPOT_TAB_POLICY,
        expected_headers=(*SHEET_HEADERS, isin_column),
        column_count=_MAX_COLUMNS,
        title=data["title"],
        field_headers=MappingProxyType({"isin": isin_column}),
    )


def load_journal_layout(
    path: str, *, forbidden_roots: Iterable[str | Path] = ()
) -> Mapping[JournalTabRole, TabPolicy]:
    """Read the private layout file and return the writer's tab policies.

    :param path: Absolute path of the JSON file (mode ``0600``, no symlinks).
    :param forbidden_roots: Further directories the file must stay outside of.
    :return: Policies for the journal, the side tabs, ``Depot`` and the master data tabs.
    :raises JournalLayoutError: With a German reason that quotes no title or header.
    """
    data = _object(
        _read_private_json(path, forbidden_roots),
        ("version", "purchases", "sales", "depot"),
        "Hauptebene",
    )
    if type(data["version"]) is not int or data["version"] != LAYOUT_VERSION:
        raise JournalLayoutError("hat eine unbekannte Version")
    policies = {
        JournalTabRole.PURCHASES: _side_policy(
            JournalTabRole.PURCHASES, "purchases", data["purchases"]
        ),
        JournalTabRole.SALES: _side_policy(JournalTabRole.SALES, "sales", data["sales"]),
        JournalTabRole.DEPOT: _depot_policy(data["depot"]),
    }
    titles = {policy.sheet_title.strip().casefold() for policy in policies.values()}
    if len(titles) != len(policies) or titles & _FIXED_TITLES:
        raise JournalLayoutError("verwendet einen Blatttitel doppelt")
    dates = frozenset({"datum"})
    return MappingProxyType({
        JournalTabRole.TRANSACTIONS: replace(TRANSACTIONS_TAB_POLICY, date_columns=dates),
        JournalTabRole.INSTRUMENTS: INSTRUMENTS_TAB_POLICY,
        JournalTabRole.MANUAL_PRICES: replace(MANUAL_PRICES_TAB_POLICY, date_columns=dates),
        **policies,
    })


def side_tab_for(kind: TransactionKind) -> JournalTabRole:
    """Return the side tab that lists trades of ``kind``."""
    return JournalTabRole.PURCHASES if kind in INFLOWS else JournalTabRole.SALES


def backdated_warnings(
    existing_transactions: Sequence[Transaction], plan: BookingPlan, isin: str
) -> list[PlanIssue]:
    """Warn when a backdated trade changes figures this booking does not write.

    That is the FIFO result of sales already listed, and the cost of another
    position that took over shares of ``isin`` through a linked transfer.
    """
    if plan.validated_ledger is None:
        return []
    before, after = build_ledger(existing_transactions), plan.validated_ledger
    warnings: list[PlanIssue] = []
    costs = {sale.txn_id: _round_eur(sale.cost_eur) for sale in before.sales}
    changed = sorted(
        sale.txn_id
        for sale in after.sales
        if sale.txn_id in costs and costs[sale.txn_id] != _round_eur(sale.cost_eur)
    )
    if changed:
        warnings.append(
            _warning(
                "later_sales_changed",
                f"Rückwirkende Buchung ändert den FIFO-Einstand späterer Verkäufe "
                f"({', '.join(changed)}). Ihre Zeilen in 'Verkäufe' werden nicht angepasst; "
                "bitte dort von Hand prüfen.",
            )
        )
    others = sorted(
        other
        for other in (before.holdings.keys() & after.holdings.keys()) - {isin}
        if _round_eur(before.holdings[other].remaining_cost_eur)
        != _round_eur(after.holdings[other].remaining_cost_eur)
    )
    if others:
        warnings.append(
            _warning(
                "other_position_cost_changed",
                f"Rückwirkende Buchung ändert über eine Umbuchung den Einstand von "
                f"{', '.join(others)}. 'Investiert (EUR)' wird dort nicht angepasst; "
                "bitte von Hand prüfen.",
            )
        )
    return warnings


@dataclass(frozen=True, slots=True)
class _Slot:
    """Free row of a side tab with the formula each formula column must show there."""

    row: int
    formulas: Mapping[str, str]
    missing: frozenset[str]  # Formula columns still empty in the sheet.


@dataclass(slots=True)
class _Invested:
    """``Investiert (EUR)`` of one position while the rows of a preview add up."""

    row: int
    before: JournalCellValue
    current: Decimal | None


@dataclass(frozen=True, slots=True)
class LayoutTargets:
    """Where one trade goes besides ``Transaktionen``, as ``plan_booking`` arguments."""

    side_tab_target: SideTabTarget
    depot_row: int | None = None
    current_invested_eur: Decimal | None = None


@dataclass(slots=True)
class LayoutPlanner:
    """Find the side tab row and ``Depot`` cell for each trade of one preview.

    Works on the grids read for the preview and keeps track of the rows and
    amounts earlier trades of the same preview already take.

    :param policies: Tab policies of :func:`load_journal_layout`.
    :param grids: Value and formula grids of the side tabs involved and ``Depot``.
    :param reserved_rows: Highest row per tab held by a change with state ``unklar``.
    """

    policies: Mapping[JournalTabRole, TabPolicy]
    grids: Mapping[JournalTabRole, Sequence[Sequence[_GridCell]]]
    reserved_rows: Mapping[JournalTabRole, int]
    _taken: dict[JournalTabRole, _Slot] = field(default_factory=dict)
    _invested: dict[str, _Invested] = field(default_factory=dict)

    def _columns(self, role: JournalTabRole) -> tuple[dict[str, int] | None, PlanIssue | None]:
        """Return the verified header positions of ``role`` or a German error."""
        col_map, error = _validate_tab_headers(self.grids[role], self.policies[role])
        if error is not None or col_map is None:
            return None, _error(
                "changed_headers",
                f"Überschriften in '{role.value}' stimmen nicht mit der Layoutdatei überein.",
            )
        return col_map, None

    def _last_entry_row(self, role: JournalTabRole, col_map: Mapping[str, int]) -> int:
        """Return the last row with a typed-in day, or ``txn_id`` in a tab without days.

        A total row may show a calculated day such as ``=MAX(A2:A14)``. Labels elsewhere
        in the row do not count, because a security can be named ``Total``.
        """
        fields = self.policies[role].field_headers
        by_day = "datum" in fields
        col = col_map[_normal_header(fields["datum" if by_day else "txn_id"])]
        last = 1
        for number in range(2, len(self.grids[role]) + 1):
            cell = _cell_at(self.grids[role], number - 1, col)
            if cell.formula is not None:
                continue
            text = _cell_text(cell)
            if (
                parse_day(cell.effective) is not None
                if by_day
                else text is not None and not _is_summary({"name": text, "instrument_type": None})
            ):
                last = number
        return last

    def _open_slot(
        self, role: JournalTabRole, previous: _Slot | None = None
    ) -> tuple[_Slot | None, PlanIssue | None]:
        """Return the row after the last entry, or after ``previous`` within one preview."""
        policy, grid, label = self.policies[role], self.grids[role], role.value
        col_map, issue = self._columns(role)
        if col_map is None:
            return None, issue
        row = 1 + (
            previous.row
            if previous is not None
            else max(self._last_entry_row(role, col_map), self.reserved_rows.get(role, 1))
        )
        if row > policy.max_rows:
            return None, _error("row_out_of_bounds", f"'{label}' hat keine freie Zeile mehr.")
        in_use = _error(
            "side_tab_row_in_use",
            f"Zeile {row} in '{label}' unter der letzten Buchung ist belegt, etwa durch eine "
            "Summenzeile oder eine fremde Formel. Bitte dort leere Zeilen einfügen.",
        )
        if layout_row_blocker(grid, row, policy) is not None or any(
            not _cell_at(grid, row - 1, col_map[_normal_header(header)]).is_completely_empty
            for header in policy.field_headers.values()
        ):
            return None, in_use
        formulas: dict[str, str] = {}
        missing: set[str] = set()
        for header in sorted(policy.formula_columns):
            col = col_map[_normal_header(header)]
            source = (
                previous.formulas[header]
                if previous is not None
                else _cell_at(grid, row - 2, col).formula
            )
            if source is None:
                return None, _error(
                    "formula_source_missing",
                    f"Zeile {row - 1} in '{label}' hat in einer Formelspalte der Layoutdatei "
                    "keine Formel zum Kopieren. Bitte dort ergänzen.",
                )
            try:
                formulas[header] = adapt_formula_for_row(source, from_row=row - 1, to_row=row)
            except ValueError:
                return None, _error(
                    "formula_adapt_failed",
                    f"Eine Formel aus Zeile {row - 1} in '{label}' konnte nicht sicher "
                    "angepasst werden.",
                )
            live = _cell_at(grid, row - 1, col)
            if live.is_completely_empty:
                missing.add(header)
            elif live.formula != formulas[header]:
                return None, in_use
        return _Slot(row, MappingProxyType(formulas), frozenset(missing)), None

    def _find_invested(self, isin: str) -> tuple[_Invested | None, PlanIssue | None]:
        """Return the ``Investiert`` cell of the single ``Depot`` row carrying ``isin``."""
        role = JournalTabRole.DEPOT
        policy, grid = self.policies[role], self.grids[role]
        col_map, issue = self._columns(role)
        if col_map is None:
            return None, issue
        col_map["isin"] = col_map[_normal_header(policy.field_headers["isin"])]
        rows, issue = _match_depot_rows(
            grid=grid, policy=policy, col_map=col_map, isin=isin, instrument=None
        )
        issue = issue or _side_tab_ambiguity_or_missing(role.value, isin, rows)
        if issue is not None:
            return None, issue
        cell = _cell_at(grid, rows[0] - 1, col_map[_normal_header(_INVESTED_HEADER)])
        value = grid_cell_to_journal_value(cell)
        if value is None or value.kind not in (CellKind.EMPTY, CellKind.NUMBER):
            return None, _error(
                "formula_in_target" if cell.formula is not None else "unsupported_cell_value",
                f"'{_INVESTED_HEADER}' in 'Depot' (Zeile {rows[0]}) enthält eine Formel oder "
                "keinen Zahlenwert; nichts wird gebucht.",
            )
        return _Invested(rows[0], value, value.number), None

    def targets(
        self,
        *,
        isin: str,
        kind: TransactionKind,
        name: str | None,
        google_symbol: str | None,
        in_new_position: bool,
    ) -> tuple[LayoutTargets | None, list[PlanIssue]]:
        """Resolve where the next trade of this preview goes, without reserving it.

        :param in_new_position: The preview inserts the ``Depot`` row of this ISIN itself.
        """
        role = side_tab_for(kind)
        issues: list[PlanIssue] = []
        slot, issue = self._open_slot(role, self._taken.get(role))
        if issue is not None:
            issues.append(issue)
        invested: _Invested | None = None
        if in_new_position:
            # References double an apostrophe in the title: 'Felix'' Depot'!A1.
            title = self.policies[JournalTabRole.DEPOT].sheet_title.casefold().replace("'", "''")
            if slot is not None and any(title in text.casefold() for text in slot.formulas.values()):
                # Inserting the Depot row shifts such references while the copy is written.
                issues.append(
                    _error(
                        "formula_refers_to_depot",
                        f"Eine Formelspalte in '{role.value}' verweist auf das Depot-Blatt. "
                        "Bitte die neue Position von Hand anlegen.",
                    )
                )
        else:
            invested = self._invested.get(isin)
            if invested is None:
                invested, issue = self._find_invested(isin)
                if issue is not None:
                    issues.append(issue)
        if issues or slot is None:
            return None, issues
        if invested is not None:
            self._invested[isin] = invested
        return (
            LayoutTargets(
                side_tab_target=SideTabTarget(
                    row=slot.row,
                    columns=self.policies[role].field_headers,
                    name=name,
                    google_symbol=google_symbol,
                    formulas={header: slot.formulas[header] for header in slot.missing},
                ),
                depot_row=None if invested is None else invested.row,
                current_invested_eur=None if invested is None else invested.current,
            ),
            [],
        )

    def accept(self, plan: BookingPlan, isin: str, kind: TransactionKind) -> None:
        """Reserve the targets of a planned trade for the following rows of the preview."""
        role = side_tab_for(kind)
        for change in plan.row_changes:
            if change.tab is JournalTabRole.DEPOT:
                self._invested[isin].current = change.after[_INVESTED_HEADER].number
        slot, _ = self._open_slot(role, self._taken.get(role))
        assert slot is not None
        self._taken[role] = slot

    def depot_changes(self) -> tuple[RowChange, ...]:
        """Return one combined ``Investiert`` change per position of this preview."""
        changes: list[RowChange] = []
        for invested in self._invested.values():
            if invested.current is None or invested.current == invested.before.number:
                continue
            changes.append(
                RowChange(
                    tab=JournalTabRole.DEPOT,
                    row=invested.row,
                    mode=RowWriteMode.UPDATE_EXISTING,
                    before=MappingProxyType({_INVESTED_HEADER: invested.before}),
                    after=MappingProxyType(
                        {_INVESTED_HEADER: JournalCellValue.from_number(invested.current)}
                    ),
                )
            )
        return tuple(changes)
