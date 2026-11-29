from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse, urlunparse

import requests

_BLOCKED_METADATA_HOSTS = {"metadata.google.internal"}
_BLOCKED_METADATA_IPS = {
    ipaddress.ip_address("168.63.129.16"),  # Azure metadata
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud metadata
}
# Carrier-grade NAT, also Tailscale's range. Python doesn't count it as private.
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")


def is_private(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """An address on a local or internal network, never the public internet."""
    return ip.is_private or ip.is_loopback or ip.is_reserved or ip in _SHARED_ADDRESS_SPACE


def check_url_shape(url: str):
    """Parse *url* and check it is http(s) with a hostname, without a DNS lookup.

    Settings use this on save, so an address that only resolves inside the
    container, or a server that is off right now, can still be saved. The
    full check (validate_service_url) runs in the connection tests and
    before each request to an AI service or a Discover site. Jobs' Mealie
    requests don't repeat it: only an owner can set MEALIE_URL, and with
    private addresses allowed it would add only the metadata and
    link-local blocks, at the cost of a DNS lookup per client.
    """
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("URL must use http or https.")
    try:
        host = (parsed.hostname or "").lower()
        _ = parsed.port  # raises ValueError for a port that isn't a number
    except ValueError as exc:
        raise ValueError("URL has a port that isn't a number.") from exc
    if not host:
        raise ValueError("URL must include a hostname.")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Requests to cloud metadata endpoints are not allowed.")
    return parsed


def validate_service_url(url: str, *, allow_private: bool = False) -> str:
    """Validate a server-side request URL and return a normalized equivalent."""
    parsed = check_url_shape(url)
    host = (parsed.hostname or "").lower()

    try:
        addr_info = socket.getaddrinfo(host, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname: {host}") from exc

    for _family, _socktype, _proto, _canonname, sockaddr in addr_info:
        ip = ipaddress.ip_address(sockaddr[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped  # ::ffff:a.b.c.d is a.b.c.d
        if ip in _BLOCKED_METADATA_IPS:
            raise ValueError("Requests to cloud metadata endpoints are not allowed.")
        if ip.is_link_local:
            raise ValueError("Requests to link-local addresses are not allowed.")
        if not allow_private and is_private(ip):
            raise ValueError("Requests to private/internal addresses are not allowed.")

    return urlunparse(parsed)


def request_with_url_validation(
    session: requests.Session,
    method: str,
    url: str,
    *,
    allow_private: bool = False,
    max_redirects: int = 5,
    **kwargs,
) -> requests.Response:
    """Issue an HTTP request, validating the initial URL and each redirect hop."""
    current_url = validate_service_url(url, allow_private=allow_private)
    kwargs.pop("allow_redirects", None)

    for _redirect_count in range(max_redirects + 1):
        response = session.request(method, current_url, allow_redirects=False, **kwargs)
        if response.status_code not in {301, 302, 303, 307, 308}:
            return response

        location = response.headers.get("location", "").strip()
        if not location:
            return response

        current_url = validate_service_url(urljoin(current_url, location), allow_private=allow_private)
        if response.status_code == 303 and method.upper() != "HEAD":
            method = "GET"

    raise requests.TooManyRedirects(f"Exceeded {max_redirects} redirects for {url}")
