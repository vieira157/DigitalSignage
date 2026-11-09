"""Server installation transport policy; no network access or implicit activation."""
import ipaddress
import os
from urllib.parse import urlsplit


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


def server_policy(environ=None):
    env = os.environ if environ is None else environ
    environment = env.get("DS_ENVIRONMENT", "production").strip().lower()
    flag = env.get("DS_LAB_ALLOW_HTTP", "0").strip()
    if environment not in {"lab", "production"} or flag not in {"0", "1"}:
        raise ValueError("DS_ENVIRONMENT must be lab/production and DS_LAB_ALLOW_HTTP must be 0/1")
    enabled = flag == "1"
    if enabled and environment != "lab":
        raise ValueError("HTTP laboratory mode is forbidden in production")
    base = env.get("DS_PLAYER_SERVER_BASE", "").strip()
    if enabled and not base:
        raise ValueError("HTTP laboratory mode requires DS_PLAYER_SERVER_BASE accessible by devices")
    if base:
        base = device_base(base)
        if base.startswith("http:") and not enabled:
            raise ValueError("HTTP device address requires explicit laboratory mode")
    return environment, enabled, base
