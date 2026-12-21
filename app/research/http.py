"""Safe HTTP fetching for external research.

Only HTTPS URLs on allowed domains are fetched (setting RESEARCH_ALLOWED_DOMAINS, default
official Australian government and statistics sites). Every redirect is checked again, IP
addresses and local names are refused, and responses are size- and time-limited. This keeps
the research agent from being pointed at internal services (SSRF) or at sources that are not
credible.

Tests replace `transport` with a function that returns canned responses.
"""

from __future__ import annotations

import ipaddress
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from app.config import get_settings

MAX_BYTES = 3 * 1024 * 1024
TIMEOUT = 25
USER_AGENT = "DocumentIntelligenceResearch/1.0 (feasibility research; contact: workspace owner)"


class FetchRefused(Exception):
    """The URL is not allowed (scheme, host, domain) or the response is too large."""


class FetchFailed(Exception):
    """The site could not be reached or returned an error."""


@dataclass
class Response:
    url: str
    status: int
    content_type: str
    body: bytes
    location: str = ""  # redirect target

    def text(self) -> str:
        charset = re.search(r"charset=([\w-]+)", self.content_type or "")
        return self.body.decode(charset.group(1) if charset else "utf-8", errors="replace")


def allowed_domains() -> list[str]:
    return [d.strip().lower().lstrip(".") for d in get_settings().research_allowed_domains.split(",") if d.strip()]


def check_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise FetchRefused("Only https:// addresses are fetched.")
    host = (parsed.hostname or "").lower()
    if not host or host == "localhost" or host.endswith((".local", ".internal")):
        raise FetchRefused("Local addresses are not fetched.")
    try:
        ipaddress.ip_address(host)
        raise FetchRefused("IP addresses are not fetched; use the site's domain name.")
    except ValueError:
        pass
    if not any(host == d or host.endswith("." + d) for d in allowed_domains()):
        raise FetchRefused(f"{host} is not on the list of allowed research sources.")
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # handle redirects ourselves so each hop is checked
        return None


def _urllib_transport(url: str, headers: dict[str, str]) -> Response:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT) as resp:
            body = resp.read(MAX_BYTES + 1)
            return Response(resp.geturl(), resp.status, resp.headers.get("Content-Type", ""), body)
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return Response(url, exc.code, "", b"", exc.headers.get("Location", ""))
        raise FetchFailed(f"{urlparse(url).hostname} answered HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchFailed(f"Could not reach {urlparse(url).hostname}: {getattr(exc, 'reason', exc)}") from None


transport: Callable[[str, dict[str, str]], Response] = _urllib_transport


def fetch(url: str, headers: dict[str, str] | None = None, max_redirects: int = 5) -> Response:
    current = check_url(url)
    for _ in range(max_redirects + 1):
        resp = transport(current, headers or {})
        if resp.status in (301, 302, 303, 307, 308):
            current = check_url(urljoin(current, resp.location))
            continue
        if len(resp.body) > MAX_BYTES:
            raise FetchRefused("The response is larger than the research size limit.")
        return resp
    raise FetchFailed("Too many redirects.")


class _Text(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form"}
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "article", "table", "td", "th"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    """(title, readable text) of an HTML page, without scripts, menus and footers."""
    parser = _Text()
    parser.feed(html)
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    text = "\n".join(line for line in lines if len(line) > 1)
    return " ".join(parser.title.split()), text
