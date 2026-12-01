"""T13: url_security refuses what it should, at the first URL and at every redirect."""
from __future__ import annotations

import ipaddress
import socket

import pytest
import requests

from cookdex import url_security
from cookdex.url_security import is_private, request_with_url_validation, validate_service_url

# Host names the tests resolve, so no lookup leaves the machine.
_ADDRESSES = {
    "public.example": "93.184.216.34",
    "lan.example": "192.168.1.20",
    "tailnet.example": "100.101.102.103",
    "metadata.example": "169.254.169.254",
    "azure.example": "168.63.129.16",
}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def getaddrinfo(host, *_args, **_kwargs):
        try:
            ip = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            if host not in _ADDRESSES:
                raise socket.gaierror(f"unknown host {host}") from None
            ip = ipaddress.ip_address(_ADDRESSES[host])
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (str(ip), 0))]

    monkeypatch.setattr(url_security.socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://public.example/file",
        "file:///etc/passwd",
        "gopher://public.example/",
        "http:///no-host",
        "",
    ],
)
def test_non_http_or_hostless_urls_are_refused(url: str) -> None:
    with pytest.raises(ValueError):
        validate_service_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.example/",
        "http://azure.example/",
        "http://100.100.100.200/",
        "http://[::ffff:169.254.169.254]/",
        "http://[::ffff:168.63.129.16]/",
    ],
)
@pytest.mark.parametrize("allow_private", [False, True])
def test_metadata_and_link_local_addresses_are_always_refused(url: str, allow_private: bool) -> None:
    with pytest.raises(ValueError):
        validate_service_url(url, allow_private=allow_private)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://[fd00::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://10.0.0.5/",
        "http://lan.example/",
        "http://100.64.0.1/",
        "http://tailnet.example/",
        "http://100.127.255.254/",
    ],
)
def test_private_addresses_are_refused_unless_allowed(url: str) -> None:
    with pytest.raises(ValueError):
        validate_service_url(url)
    assert validate_service_url(url, allow_private=True)


def test_cgnat_range_counts_as_private() -> None:
    """#225: Tailscale and carrier-grade NAT addresses (100.64.0.0/10) aren't the public internet."""
    assert is_private(ipaddress.ip_address("100.64.0.0"))
    assert is_private(ipaddress.ip_address("100.127.255.255"))
    assert not is_private(ipaddress.ip_address("100.128.0.0"))
    assert not is_private(ipaddress.ip_address("93.184.216.34"))


def test_unresolvable_host_is_refused() -> None:
    with pytest.raises(ValueError, match="resolve"):
        validate_service_url("http://nowhere.invalid/")


def test_public_address_passes() -> None:
    assert validate_service_url("https://public.example/path?q=1") == "https://public.example/path?q=1"


class _Response:
    def __init__(self, status: int, location: str = "") -> None:
        self.status_code = status
        self.headers = {"location": location} if location else {}


class _Session:
    def __init__(self, answers: dict[str, _Response]) -> None:
        self.answers = answers
        self.requested: list[tuple[str, str]] = []

    def request(self, method: str, url: str, **kwargs):
        assert kwargs["allow_redirects"] is False
        self.requested.append((method, url))
        return self.answers.get(url, _Response(200))


@pytest.mark.parametrize(
    "target",
    ["http://169.254.169.254/latest/meta-data/", "http://lan.example/admin", "http://127.0.0.1:8080/", "http://100.64.1.1/"],
)
def test_redirect_to_private_or_metadata_host_is_refused(target: str) -> None:
    session = _Session({"https://public.example/": _Response(302, target)})
    with pytest.raises(ValueError):
        request_with_url_validation(session, "GET", "https://public.example/")
    assert session.requested == [("GET", "https://public.example/")]


def test_redirects_are_followed_while_they_stay_allowed() -> None:
    session = _Session(
        {
            "https://public.example/": _Response(301, "/moved"),
            "https://public.example/moved": _Response(303, "https://public.example/final"),
        }
    )
    response = request_with_url_validation(session, "POST", "https://public.example/")
    assert response.status_code == 200
    assert session.requested[-1] == ("GET", "https://public.example/final")


def test_too_many_redirects_stop() -> None:
    session = _Session({"https://public.example/": _Response(302, "https://public.example/")})
    with pytest.raises(requests.TooManyRedirects):
        request_with_url_validation(session, "GET", "https://public.example/", max_redirects=3)
    assert len(session.requested) == 4
