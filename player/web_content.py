"""Shared web policy. Validation never fetches an external resource."""
import os
import urllib.request
from urllib.parse import urlsplit


def origin(url):
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 for c in url) or "\\" in url:
        raise ValueError("Invalid web URL")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise ValueError("Web URL requires HTTP(S), without credentials or fragment")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host):
        raise ValueError("Invalid web host")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return f"{parsed.scheme}://{host}:{port}"


def allowed_origins():
    values = os.environ.get("DS_WEB_ALLOWED_ORIGINS", "").split(",")
    return {origin(value.strip()) for value in values if value.strip()}


def validate_url(url):
    if origin(url) not in allowed_origins():
        raise ValueError("Web destination is not explicitly authorized")
    return url


def frame_policy():
    return "frame-src " + (" ".join(sorted(allowed_origins())) or "'none'") + "; object-src 'none'; base-uri 'none'"


def probe(url, timeout=10):
    """Player-only reachability check. Never uses device credentials or a proxy."""
    validate_url(url)
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            validate_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect())
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": "DigitalSignageWebProbe/1"}), timeout=timeout) as response:
            # No response body is downloaded; business-data validation is separate.
            if response.headers.get("X-Frame-Options", "").lower() in {"deny", "sameorigin"}:
                return {"status": "blocked"}
            policy = response.headers.get("Content-Security-Policy", "").lower()
            for directive in policy.split(";"):
                words = directive.split()
                if words and words[0] == "frame-ancestors" and "*" not in words[1:]:
                    return {"status": "blocked"}
            return {"status": "accessible", "url": response.url}
    except Exception:
        return {"status": "unavailable"}
