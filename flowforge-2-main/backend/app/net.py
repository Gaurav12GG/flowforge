"""Outbound HTTP with SSRF protection (blocks private/loopback/link-local targets by default)."""
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from . import config


class BlockedError(Exception):
    pass


def check_host(host, port=None):
    if not host:
        raise BlockedError("Missing host")
    if config.ALLOW_PRIVATE_NETWORK:
        return
    try:
        infos = socket.getaddrinfo(host, port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise BlockedError(f"Cannot resolve host '{host}': {e}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise BlockedError(
                f"Blocked: '{host}' points to a private/internal address. "
                "Set ALLOW_PRIVATE_NETWORK=1 on the server if you really need this.")


def check_url(url):
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https"):
        raise BlockedError("Only http:// and https:// URLs are allowed")
    check_host(p.hostname, p.port or (443 if p.scheme == "https" else 80))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def request(method, url, headers=None, body=None, timeout=30, follow=True, max_bytes=3_000_000):
    """Returns (status, headers_dict_lowercase, body_bytes). Re-validates every redirect hop."""
    opener = urllib.request.build_opener(_NoRedirect)
    headers = dict(headers or {})
    headers.setdefault("User-Agent", "FlowForge/1.0")
    for _ in range(6):
        check_url(url)
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            resp = e
        status = getattr(resp, "status", None) or resp.code
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        if follow and status in (301, 302, 303, 307, 308) and hdrs.get("location"):
            url = urllib.parse.urljoin(url, hdrs["location"])
            if status == 303 or (status in (301, 302) and method == "POST"):
                method, body = "GET", None
            resp.close()
            continue
        data = resp.read(max_bytes + 1)
        resp.close()
        if len(data) > max_bytes:
            raise BlockedError(f"Response larger than {max_bytes // 1_000_000} MB")
        return status, hdrs, data
    raise BlockedError("Too many redirects")
