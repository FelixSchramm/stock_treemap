"""Parse explicit server settings and select the fields published to the browser."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

_MODE_KEY = "APP_AUTH_MODE"
_PRODUCT_KEY = re.compile(r"[a-z][a-z0-9-]{0,62}")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")


class IdentityConfigError(ValueError):
    """Configuration cannot select an authentication mode safely."""


class ProductMode(StrEnum):
    """Explicit operating modes selected by the host."""

    DEMO = "demo"
    PRIVATE = "private"
    HOSTED = "hosted"


@dataclass(frozen=True, slots=True)
class BrowserProductSettings:
    """Allowlisted public product metadata suitable for serialization."""

    product_key: str
    provider_project: str
    display_name: str
    logo: str
    theme: str
    provider_api_key: str = ""
    intro: str = ""
    sign_in_label: str = ""
    empty_area_text: str = ""


@dataclass(frozen=True, slots=True)
class HostedProductSettings:
    """Server-side settings for a single hosted product."""

    browser: BrowserProductSettings
    origin: str
    tls_proxy: bool = False

    @property
    def session_cookie_name(self) -> str:
        """Return the product's host-only session cookie name."""
        return f"__Host-{self.browser.product_key}-session"


@dataclass(frozen=True, slots=True)
class IdentityConfig:
    """Selected mode and the product settings required in hosted mode."""

    mode: ProductMode
    product: HostedProductSettings | None = None


def _required(values: Mapping[str, str], name: str) -> str:
    """Read a nonempty setting without exposing invalid values in errors."""
    setting = values.get(name, "")
    if not isinstance(setting, str) or not setting.strip() or not setting.isprintable():
        raise IdentityConfigError(f"Konfiguration fehlt oder ist ungültig ({name}).")
    return setting.strip()


def _https_origin(value: str) -> str:
    """Validate a DNS-based origin in the form browsers use in the Origin header."""
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        labels = host.split(".")
        # Browsers interpret numeric final labels as IPv4, including legacy spellings.
        if (
            len(host) > 253
            or _NUMERIC_LABEL.fullmatch(labels[-1])
            or not all(_DNS_LABEL.fullmatch(label) for label in labels)
        ):
            raise ValueError
        port = parsed.port
        if port == 0:
            raise ValueError
        authority = host if port in (None, 443) else f"{host}:{port}"
        origin = f"https://{authority}"
        if value != origin:
            raise ValueError
    except ValueError:
        raise IdentityConfigError("HTTPS-Origin ungültig (APP_AUTH_ORIGIN).") from None
    return origin


def parse_identity_config(values: Mapping[str, str]) -> IdentityConfig | None:
    """Parse server settings, preserving the existing entry point when auth is off.

    :param values: Explicit server settings. The APP_AUTH_ prefix is reserved.
    :return: None for the unconfigured feature, otherwise the selected mode and settings.
    :raises IdentityConfigError: The mode is unknown or settings are inconsistent.
    """
    try:
        mode = ProductMode(values[_MODE_KEY]) if _MODE_KEY in values else None
    except ValueError:
        raise IdentityConfigError(f"Betriebsart ungültig ({_MODE_KEY}).") from None

    if mode is ProductMode.DEMO:
        return IdentityConfig(mode)
    if mode is not ProductMode.HOSTED:
        if any(key.startswith("APP_AUTH_") and key != _MODE_KEY for key in values):
            raise IdentityConfigError(f"Produkteinstellungen erfordern hosted ({_MODE_KEY}).")
        return IdentityConfig(mode) if mode is not None else None

    product_key = _required(values, "APP_AUTH_PRODUCT_KEY")
    if not _PRODUCT_KEY.fullmatch(product_key):
        raise IdentityConfigError("Produktschlüssel ungültig (APP_AUTH_PRODUCT_KEY).")
    origin = _https_origin(_required(values, "APP_AUTH_ORIGIN"))
    raw_tls_proxy = values.get("APP_AUTH_TLS_PROXY", "")
    if (
        not isinstance(raw_tls_proxy, str)
        or (raw_tls_proxy and not raw_tls_proxy.isprintable())
        or raw_tls_proxy.strip() not in {"", "0", "1"}
    ):
        raise IdentityConfigError("Konfiguration ungültig (APP_AUTH_TLS_PROXY).")
    tls_proxy = raw_tls_proxy.strip() == "1"
    browser = BrowserProductSettings(
        product_key=product_key,
        provider_project=_required(values, "APP_AUTH_PROVIDER_PROJECT"),
        display_name=_required(values, "APP_AUTH_DISPLAY_NAME"),
        logo=_required(values, "APP_AUTH_LOGO"),
        theme=_required(values, "APP_AUTH_THEME"),
        provider_api_key=values.get("APP_AUTH_FIREBASE_API_KEY", "").strip(),
        intro=values.get("APP_AUTH_INTRO", "").strip(),
        sign_in_label=values.get("APP_AUTH_SIGN_IN_LABEL", "").strip(),
        empty_area_text=values.get("APP_AUTH_EMPTY_AREA_TEXT", "").strip(),
    )
    return IdentityConfig(
        mode, HostedProductSettings(browser=browser, origin=origin, tls_proxy=tls_proxy),
    )
