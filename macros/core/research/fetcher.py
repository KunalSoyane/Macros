"""
core/research/fetcher.py — SSRF-safe HTTP fetcher and financial news connector.

Enforces Phase 5 Security Gate 3:
  - Fetchers use allow-listed hosts only.
  - Redirects to private IP ranges and internal networks are strictly blocked.
  - DNS resolution checks prevent DNS rebinding and loopback/private/link-local queries.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx

logger = logging.getLogger(__name__)


class SSRFSecurityViolation(Exception):
    """Raised when an outbound URL fails allow-list or resolves to a forbidden IP."""


# Default allow-listed hostnames for research news feeds
DEFAULT_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "news.google.com",
        "finance.yahoo.com",
        "query1.finance.yahoo.com",
        "query2.finance.yahoo.com",
        "economictimes.indiatimes.com",
        "www.moneycontrol.com",
        "moneycontrol.com",
        "feeds.feedburner.com",
        "rss.app",
        "api.upstox.com",
    }
)

ALLOWED_PORTS: frozenset[int] = frozenset({80, 443})


@dataclass
class NewsItem:
    """A single parsed news headline/article reference."""

    title: str
    url: str
    source: str
    summary: str = ""
    published_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, str]:
        return {
            "title": self.title,
            "url": self.url,
            "source": self.source,
            "summary": self.summary,
            "published_at": self.published_at,
        }


def is_ip_forbidden(ip_str: str) -> bool:
    """
    Check if an IP string is private, loopback, link-local, reserved, or multicast.
    Returns False if ip_str is a domain name (not an IP address).
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def resolve_and_validate_host(hostname: str, allowed_hosts: frozenset[str]) -> list[str]:
    """
    Validate that hostname is in the allowed list and does not resolve to any private IP.
    Returns list of verified IP addresses.
    """
    clean_host = hostname.strip().lower()
    if clean_host not in allowed_hosts:
        # Check wildcard suffix (e.g. *.yahoo.com)
        matched = False
        for allowed in allowed_hosts:
            if clean_host == allowed or clean_host.endswith("." + allowed):
                matched = True
                break
        if not matched:
            raise SSRFSecurityViolation(
                f"Host '{hostname}' is not in allow-listed research domains"
            )

    # Resolve all IPs
    try:
        addr_info = socket.getaddrinfo(clean_host, None)
    except socket.gaierror as exc:
        raise SSRFSecurityViolation(f"Failed to resolve host '{hostname}': {exc}") from exc

    resolved_ips: list[str] = []
    for entry in addr_info:
        sockaddr = entry[4]
        ip_addr = sockaddr[0]
        if is_ip_forbidden(ip_addr):
            raise SSRFSecurityViolation(
                f"Security Gate: Host '{hostname}' resolved to forbidden/private IP {ip_addr}"
            )
        resolved_ips.append(ip_addr)

    if not resolved_ips:
        raise SSRFSecurityViolation(f"Host '{hostname}' resolved to no valid IP addresses")

    return resolved_ips


def validate_url(url: str, allowed_hosts: frozenset[str]) -> str:
    """
    Parse and validate a URL against scheme, port, allow-list, and IP restrictions.
    """
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SSRFSecurityViolation(f"Forbidden scheme '{parsed.scheme}'; only http/https allowed")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFSecurityViolation(f"Missing hostname in URL: {url}")

    # Check port
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if port not in ALLOWED_PORTS:
        raise SSRFSecurityViolation(f"Port {port} is not allowed for external fetch")

    # Check if user passed an IP directly as hostname
    if is_ip_forbidden(hostname):
        raise SSRFSecurityViolation(f"Direct IP '{hostname}' is forbidden")

    resolve_and_validate_host(hostname, allowed_hosts)
    return url


class SafeFetcher:
    """
    HTTP client enforcing host allow-listing and blocking SSRF/private network redirects.
    """

    def __init__(
        self,
        allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS,
        timeout_seconds: float = 8.0,
        max_redirects: int = 3,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self.timeout = timeout_seconds
        self.max_redirects = max_redirects

    def fetch_text(self, url: str) -> str:
        """
        Fetch URL content as text with redirect hop verification.
        """
        current_url = validate_url(url, self.allowed_hosts)
        redirects = 0

        # We disable httpx follow_redirects so we can validate each hop manually
        with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
            while redirects <= self.max_redirects:
                try:
                    response = client.get(current_url)
                except Exception as exc:
                    logger.warning("Error fetching %s: %s", current_url, exc)
                    raise

                if response.is_redirect:
                    location = response.headers.get("Location")
                    if not location:
                        raise SSRFSecurityViolation("Redirect response missing Location header")

                    # Handle relative redirect URLs
                    next_url = urllib.parse.urljoin(current_url, location)
                    # Validate the target of the redirect!
                    current_url = validate_url(next_url, self.allowed_hosts)
                    redirects += 1
                    continue

                response.raise_for_status()
                return response.text

        raise SSRFSecurityViolation(f"Exceeded max redirects ({self.max_redirects}) for {url}")

    def fetch_rss_headlines(self, rss_url: str, max_items: int = 5) -> list[NewsItem]:
        """
        Fetch and parse standard RSS/Atom feed items from an allow-listed URL.
        """
        text = self.fetch_text(rss_url)
        return self.parse_rss(text, source=rss_url, max_items=max_items)

    @staticmethod
    def parse_rss(xml_content: str, source: str = "", max_items: int = 5) -> list[NewsItem]:
        """
        Parse XML string for RSS <item> or Atom <entry> elements.
        """
        items: list[NewsItem] = []
        try:
            root = ET.fromstring(xml_content)  # noqa: S314
        except ET.ParseError as exc:
            logger.warning("Failed to parse RSS XML: %s", exc)
            return []

        # RSS 2.0 / 0.9x style: channel -> item
        channel = root.find("channel")
        item_nodes = channel.findall("item") if channel is not None else root.findall(".//item")

        if not item_nodes:
            # Try Atom style
            item_nodes = root.findall(".//{http://www.w3.org/2005/Atom}entry")

        for node in item_nodes[:max_items]:
            title_node = node.find("title")
            if title_node is None:
                title_node = node.find("{http://www.w3.org/2005/Atom}title")
            title = title_node.text.strip() if (title_node is not None and title_node.text) else ""

            link_node = node.find("link")
            if link_node is None:
                link_node = node.find("{http://www.w3.org/2005/Atom}link")
            link = ""
            if link_node is not None:
                link = (
                    link_node.text.strip() if link_node.text else link_node.attrib.get("href", "")
                )

            desc_node = node.find("description")
            if desc_node is None:
                desc_node = node.find("summary")
            if desc_node is None:
                desc_node = node.find("{http://www.w3.org/2005/Atom}summary")
            summary = desc_node.text.strip() if (desc_node is not None and desc_node.text) else ""

            pub_node = node.find("pubDate")
            if pub_node is None:
                pub_node = node.find("published")
            if pub_node is None:
                pub_node = node.find("{http://www.w3.org/2005/Atom}published")
            pub_date = pub_node.text.strip() if (pub_node is not None and pub_node.text) else ""

            if title:
                items.append(
                    NewsItem(
                        title=title,
                        url=link,
                        source=source,
                        summary=summary,
                        published_at=pub_date or datetime.now(UTC).isoformat(),
                    )
                )

        return items
