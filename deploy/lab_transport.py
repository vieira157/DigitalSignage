"""Server transport policy; no network access or implicit activation.

Release trust (``DS_ENVIRONMENT``: lab/production) and transport
(``DS_TRANSPORT``: http/https) are independent decisions. HTTP never relaxes
CSRF, authorization, sessions or release signatures; it only stops requiring
TLS from the client side and marks cookies as non-Secure.
"""
import ipaddress
import os
from typing import NamedTuple
from urllib.parse import urlsplit

TRANSPORTS = ("http", "https")


class TransportPolicy(NamedTuple):
    environment: str        # "lab" | "production" (release keys/channels only)
    transport: str          # "http" | "https"
    lab_http: bool          # legacy laboratory HTTP flag (DS_LAB_ALLOW_HTTP=1)
    public_base_url: str    # origin reachable by browsers and devices ("" if unset)
    explicit: bool          # DS_TRANSPORT was configured explicitly


def device_base(value):
    from player.web_content import origin
    origin(value)  # HTTP(S), sane hostname, no credentials/fragments/control characters.
    parsed = urlsplit(value)
    if parsed.path not in {"", "/"} or parsed.query:
        raise ValueError("Use only the device-accessible server origin")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("Loopback belongs to the browser tunnel, not the device server")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address and (address.is_loopback or address.is_unspecified or address.is_multicast):
        raise ValueError("Loopback/wildcard is not a device-accessible server")
    return value.rstrip("/")


def _environment_and_lab_flag(env):
    environment = env.get("DS_ENVIRONMENT", "production").strip().lower()
    flag = env.get("DS_LAB_ALLOW_HTTP", "0").strip()
    if environment not in {"lab", "production"} or flag not in {"0", "1"}:
        raise ValueError("DS_ENVIRONMENT must be lab/production and DS_LAB_ALLOW_HTTP must be 0/1")
    enabled = flag == "1"
    if enabled and environment != "lab":
        raise ValueError("HTTP laboratory mode is forbidden in production")
    return environment, enabled


def server_policy(environ=None):
    """Legacy laboratory policy, kept unchanged for existing callers and tests."""
    env = os.environ if environ is None else environ
    environment, enabled = _environment_and_lab_flag(env)
    base = env.get("DS_PLAYER_SERVER_BASE", "").strip()
    if enabled and not base:
        raise ValueError("HTTP laboratory mode requires DS_PLAYER_SERVER_BASE accessible by devices")
    if base:
        base = device_base(base)
        if base.startswith("http:") and not enabled:
            raise ValueError("HTTP device address requires explicit laboratory mode")
    return environment, enabled, base


def transport_policy(environ=None):
    """Single source of truth for transport decisions (application and installer).

    Without ``DS_TRANSPORT`` the previous behaviour is preserved exactly: HTTPS is
    required unless the explicit laboratory flag is set. With ``DS_TRANSPORT`` the
    public origin is mandatory and every related setting must agree with it.
    """
    env = os.environ if environ is None else environ
    raw = env.get("DS_TRANSPORT", "").strip().lower()
    if not raw:
        environment, enabled, base = server_policy(env)
        if env.get("DS_PUBLIC_BASE_URL", "").strip():
            raise ValueError("DS_PUBLIC_BASE_URL requires DS_TRANSPORT=http or https")
        return TransportPolicy(environment, "http" if enabled else "https", enabled, base, False)
    if raw not in TRANSPORTS:
        raise ValueError("DS_TRANSPORT must be http or https")
    environment, enabled = _environment_and_lab_flag(env)
    if enabled and raw != "http":
        raise ValueError("DS_LAB_ALLOW_HTTP=1 contradicts DS_TRANSPORT=https")
    candidates = [env.get(name, "").strip() for name in ("DS_PUBLIC_BASE_URL", "DS_PLAYER_SERVER_BASE")]
    bases = {device_base(value) for value in candidates if value}
    if len(bases) > 1:
        raise ValueError("DS_PUBLIC_BASE_URL and DS_PLAYER_SERVER_BASE must be identical when both are set")
    if not bases:
        raise ValueError("DS_TRANSPORT requires DS_PUBLIC_BASE_URL (origin reachable by browsers and devices)")
    base = bases.pop()
    if urlsplit(base).scheme != raw:
        raise ValueError("DS_PUBLIC_BASE_URL scheme must match DS_TRANSPORT")
    cookie = env.get("DS_COOKIE_SECURE")
    if cookie is not None and cookie.strip() != ("1" if raw == "https" else "0"):
        raise ValueError("DS_COOKIE_SECURE contradicts DS_TRANSPORT (http requires 0, https requires 1)")
    return TransportPolicy(environment, raw, enabled, base, True)
