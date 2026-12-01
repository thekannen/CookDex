"""Rate limiter with robots.txt crawl-delay compliance."""

from __future__ import annotations

import random
import time
from typing import Dict
from urllib import robotparser
from urllib.parse import urlparse

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..url_security import request_with_url_validation
from .url_utils import host_key

_MIN_DELAY: float = 1.0  # hard floor — cannot be bypassed by config

_VERSION = "unknown"
try:
    from importlib.metadata import version as _pkg_version

    _VERSION = _pkg_version("cookdex")
except Exception:
    pass

USER_AGENT = f"CookDex/{_VERSION} (+https://github.com/thekannen/CookDex)"


def _robot_entry_applies(user_agent: str, entry_user_agents: list[str]) -> bool:
    user_agent_token = user_agent.split("/")[0].lower()
    for agent in entry_user_agents:
        if agent == "*":
            return True
        if agent.lower() in user_agent_token:
            return True
    return False


def _parse_float_crawl_delay(raw_value: str) -> float | None:
    try:
        delay = float(raw_value.strip())
    except ValueError:
        return None
    if delay < 0:
        return None
    return delay


def _float_crawl_delay_for_user_agent(lines: list[str], user_agent: str) -> float | None:
    entries: list[tuple[list[str], float | None]] = []
    default_entry: tuple[list[str], float | None] | None = None
    agents: list[str] = []
    delay: float | None = None
    saw_directive = False

    def flush() -> None:
        nonlocal agents, delay, saw_directive, default_entry
        if not agents or not saw_directive:
            agents = []
            delay = None
            saw_directive = False
            return
        entry = (agents, delay)
        if "*" in agents:
            if default_entry is None:
                default_entry = entry
        else:
            entries.append(entry)
        agents = []
        delay = None
        saw_directive = False

    for raw_line in lines:
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            flush()
            continue
        key, sep, raw_value = line.partition(":")
        if not sep:
            continue
        key = key.strip().lower()
        value = raw_value.strip()
        if key == "user-agent":
            if saw_directive:
                flush()
            agents.append(value)
            continue
        if not agents:
            continue
        if key == "crawl-delay":
            parsed_delay = _parse_float_crawl_delay(value)
            if parsed_delay is not None:
                delay = parsed_delay
            saw_directive = True
        elif key in {"allow", "disallow", "request-rate"}:
            saw_directive = True

    flush()

    for entry_agents, entry_delay in entries:
        if _robot_entry_applies(user_agent, entry_agents):
            return entry_delay
    if default_entry is not None:
        return default_entry[1]
    return None


# robots.txt is small; anything far bigger isn't one worth reading.
MAX_ROBOTS_BYTES = 512 * 1024


def read_capped(response: requests.Response, limit: int) -> bytes:
    """A streamed response's body, decoded, or ValueError past *limit* bytes.

    Counts the decoded bytes, so a gzip-encoded body can't expand past it.
    A body that stalls or breaks off partway raises the ConnectionError a
    request would, so callers treat it as worth trying again, not as a
    verdict on the page.
    """
    try:
        body = response.raw.read(limit + 1, decode_content=True)
    except urllib3.exceptions.HTTPError as exc:  # ReadTimeoutError, ProtocolError, ...
        raise requests.exceptions.ConnectionError(f"the page stopped arriving: {exc}") from exc
    finally:
        response.close()
    if len(body) > limit:
        raise ValueError(f"response is larger than {limit} bytes")
    return body


def decode_body(body: bytes, encoding: str | None) -> str:
    """*body* as text in the charset the server named, or UTF-8 when it named one Python doesn't know."""
    try:
        return body.decode(encoding or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def read_robots_txt(session: requests.Session, url: str) -> str | None:
    """A site's robots.txt, or None when it has none worth reading."""
    response = request_with_url_validation(session, "GET", url, timeout=5, stream=True)
    if response.status_code != 200:
        response.close()
        return None
    return decode_body(read_capped(response, MAX_ROBOTS_BYTES), response.encoding)


def get_crawl_session(*, retry: bool = True) -> requests.Session:
    """Create an HTTP session with retry logic for GET/HEAD requests.

    ``retry=False`` is for checks someone is waiting on, like adding a source:
    a site's Retry-After could otherwise hold the request for hours.
    """
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    # Some sites refuse requests that don't say what they accept (HTTP 406).
    session.headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    retries = Retry(
        total=3 if retry else 0,
        backoff_factor=1,
        status_forcelist=[500, 502, 503, 504, 429],
        allowed_methods=["HEAD", "GET"],
        respect_retry_after_header=retry,
    )
    session.mount("http://", HTTPAdapter(max_retries=retries))
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


class RateLimiter:
    def __init__(self, default_delay: float = 2.0, respect_robots: bool = True) -> None:
        self.default_delay = max(default_delay, _MIN_DELAY)
        self.respect_robots = respect_robots
        self.last_request: Dict[str, float] = {}
        self.crawl_delays: Dict[str, float] = {}
        self._session = get_crawl_session()

    def _get_crawl_delay(self, domain: str) -> float:
        """The delay for *domain*'s host, from the robots.txt first asked for."""
        key = host_key(f"//{domain}")
        if key in self.crawl_delays:
            return self.crawl_delays[key]

        delay = self.default_delay
        if self.respect_robots:
            try:
                robots_text = read_robots_txt(self._session, f"https://{domain}/robots.txt")
                if robots_text is not None:
                    robots_lines = robots_text.splitlines()
                    parser = robotparser.RobotFileParser(f"https://{domain}/robots.txt")
                    parser.parse(robots_lines)
                    robots_delay = _float_crawl_delay_for_user_agent(robots_lines, USER_AGENT)
                    if robots_delay is None:
                        robots_delay = parser.crawl_delay(USER_AGENT)
                    if robots_delay is not None:
                        delay = max(delay, float(robots_delay), _MIN_DELAY)
            except Exception:
                pass

        self.crawl_delays[key] = delay
        return delay

    def wait_if_needed(self, url: str) -> None:
        # www.example.com and example.com are one site and share its delay.
        key = host_key(url)
        delay = self._get_crawl_delay(urlparse(url).netloc)

        if key in self.last_request:
            elapsed = time.time() - self.last_request[key]
            if elapsed < delay:
                jitter = random.uniform(0.5, 1.5)
                sleep_time = (delay - elapsed) * jitter
                time.sleep(sleep_time)

        self.last_request[key] = time.time()
