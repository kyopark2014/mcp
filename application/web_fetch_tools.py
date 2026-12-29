"""In-process web fetch tools (replaces the stdio ``web_fetch`` MCP server).

The old server (mcp-server-fetch-typescript) was a Node child process that
needed Playwright/Chromium. The runtime image has no Chromium, so every
rendered-HTML call failed with "Executable doesn't exist". These tools fetch
the page over HTTP and convert it with requests + BeautifulSoup only, so they
start instantly and add no image dependencies.

Limitation: no JavaScript execution. Pages rendered client-side (SPAs) return
their static HTML shell only.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag, UnicodeDammit
from langchain_core.tools import tool

logger = logging.getLogger("web_fetch_tools")

_TIMEOUT = 20
_MAX_BYTES = 5 * 1024 * 1024
_MAX_REDIRECTS = 5
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko,en;q=0.8",
}
_DROP_TAGS = ("script", "style", "noscript", "template", "svg", "iframe")
_PERIPHERAL_TAGS = ("header", "footer", "nav", "aside", "form")


# ---------------------------------------------------------------- fetching ---
def _assert_public_url(url: str) -> None:
    """Reject non-http(s) and private/link-local/metadata targets (SSRF guard)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only http(s) URLs are supported.")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except socket.gaierror as e:
        raise ValueError(f"Cannot resolve host: {parsed.hostname}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ValueError("URL resolves to a non-public address; blocked.")


def _fetch(url: str) -> tuple[str, str]:
    """GET ``url`` following redirects manually so every hop is SSRF-checked.

    Returns ``(text, content_type)``.
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        _assert_public_url(current)
        with requests.get(
            current,
            headers=_HEADERS,
            timeout=_TIMEOUT,
            stream=True,
            allow_redirects=False,
        ) as resp:
            if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
                location = resp.headers.get("Location")
                if not location:
                    raise ValueError("Redirect without Location header.")
                current = urljoin(current, location)
                continue
            resp.raise_for_status()
            chunks: list[bytes] = []
            size = 0
            for chunk in resp.iter_content(chunk_size=65536):
                size += len(chunk)
                if size > _MAX_BYTES:
                    break
                chunks.append(chunk)
            body = b"".join(chunks)
            ctype = resp.headers.get("Content-Type", "")
            encoding = resp.encoding
            if not encoding or encoding.lower() == "iso-8859-1":
                # No usable charset header. ``resp.apparent_encoding`` cannot be
                # used here: it re-reads the already streamed body and raises.
                encoding = (
                    UnicodeDammit(body, user_encodings=["utf-8"], is_html=True).original_encoding
                    or "utf-8"
                )
            return body.decode(encoding, errors="replace"), ctype
    raise ValueError("Too many redirects.")


def _soup(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(list(_DROP_TAGS)):
        tag.decompose()
    return soup


# ------------------------------------------------------------ markdown conv ---
def _cell_text(cell: Tag) -> str:
    return re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).replace("|", "\\|")


def _table_md(table: Tag) -> str:
    rows = table.find_all("tr")
    if not rows:
        return ""
    grid = [[_cell_text(c) for c in r.find_all(["th", "td"])] for r in rows]
    grid = [r for r in grid if r]
    if not grid:
        return ""
    width = max(len(r) for r in grid)
    grid = [r + [""] * (width - len(r)) for r in grid]
    out = ["| " + " | ".join(grid[0]) + " |", "|" + "|".join(["---"] * width) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in grid[1:]]
    return "\n" + "\n".join(out) + "\n"


def _inline(node, base_url: str) -> str:
    if isinstance(node, NavigableString):
        return re.sub(r"\s+", " ", str(node))
    if not isinstance(node, Tag):
        return ""
    name = node.name
    inner = "".join(_inline(c, base_url) for c in node.children)
    if name in ("strong", "b"):
        return f"**{inner.strip()}**" if inner.strip() else ""
    if name in ("em", "i"):
        return f"*{inner.strip()}*" if inner.strip() else ""
    if name == "code":
        return f"`{inner.strip()}`" if inner.strip() else ""
    if name == "br":
        return "\n"
    if name == "a":
        href = (node.get("href") or "").strip()
        text = inner.strip()
        if href and text and not href.startswith(("javascript:", "#")):
            return f"[{text}]({urljoin(base_url, href)})"
        return text
    if name == "img":
        src = (node.get("src") or "").strip()
        alt = (node.get("alt") or "").strip()
        return f"![{alt}]({urljoin(base_url, src)})" if src else ""
    return inner


def _block(node, base_url: str, depth: int = 0) -> str:
    if isinstance(node, NavigableString):
        text = re.sub(r"\s+", " ", str(node)).strip()
        return text + "\n\n" if text else ""
    if not isinstance(node, Tag):
        return ""
    name = node.name
    if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
        text = _inline(node, base_url).strip()
        return f"{'#' * int(name[1])} {text}\n\n" if text else ""
    if name == "p":
        text = _inline(node, base_url).strip()
        return text + "\n\n" if text else ""
    if name in ("ul", "ol"):
        lines = []
        for i, li in enumerate(node.find_all("li", recursive=False), 1):
            marker = f"{i}." if name == "ol" else "-"
            sub = "".join(
                _block(c, base_url, depth + 1) for c in li.children if isinstance(c, Tag) and c.name in ("ul", "ol")
            )
            own = "".join(
                _inline(c, base_url)
                for c in li.children
                if not (isinstance(c, Tag) and c.name in ("ul", "ol"))
            ).strip()
            lines.append("  " * depth + f"{marker} {own}")
            if sub.strip():
                lines.append(sub.rstrip("\n"))
        return "\n".join(lines) + "\n\n" if lines else ""
    if name == "pre":
        return f"```\n{node.get_text()}\n```\n\n"
    if name == "blockquote":
        inner = "".join(_block(c, base_url, depth) for c in node.children).strip()
        return "\n".join("> " + ln for ln in inner.splitlines()) + "\n\n" if inner else ""
    if name == "table":
        return _table_md(node)
    if name == "dl":
        out = []
        for item in node.find_all(["dt", "dd"], recursive=False):
            text = item.get_text(" ", strip=True)
            if not text:
                continue
            out.append(f"**{text}:**" if item.name == "dt" else f" {text}")
        return "\n\n" + "".join(
            s + ("\n" if not s.startswith("**") else "") for s in out
        ) + "\n\n"
    if name == "hr":
        return "---\n\n"
    if name == "title":
        return ""
    parts = "".join(_block(c, base_url, depth) for c in node.children)
    return parts


def _to_markdown(html: str, base_url: str, *, main_only: bool) -> str:
    soup = _soup(html)
    title = soup.title.get_text(strip=True) if soup.title else ""
    if main_only:
        for tag in soup(list(_PERIPHERAL_TAGS)):
            tag.decompose()
        root = soup.find("main") or soup.find("article") or soup.body or soup
    else:
        root = soup.body or soup
    md = _block(root, base_url)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return f"# {title}\n\n{md}".strip() if title and not md.startswith("# ") else md


# --------------------------------------------------------------------- tools ---
def _run(name: str, url: str, fn) -> str:
    logger.info("###### %s url=%s ######", name, url)
    if not url or not str(url).strip():
        return "Error: url is required."
    try:
        return fn(str(url).strip())
    except Exception as e:  # noqa: BLE001 — surface as tool text, never crash the agent
        logger.warning("%s failed for %s: %s", name, url, e)
        return f"Error: {name} failed for {url}: {e}"


@tool
def get_raw_text(url: str) -> str:
    """Retrieve raw text directly from a URL without any conversion.

    Best for JSON, XML, CSV, TSV or plain-text resources where fast, direct
    access to the source is needed.

    Args:
        url: http(s) URL of the resource.
    """
    return _run("get_raw_text", url, lambda u: _fetch(u)[0])


@tool
def get_rendered_html(url: str) -> str:
    """Fetch the page HTML (static, scripts removed).

    NOTE: JavaScript is NOT executed in this runtime, so content that is only
    generated client-side (SPAs) will be missing.

    Args:
        url: http(s) URL of the web page.
    """
    return _run("get_rendered_html", url, lambda u: str(_soup(_fetch(u)[0])))


@tool
def get_markdown(url: str) -> str:
    """Convert a web page to Markdown, preserving headings, lists, links and tables.

    Recommended default for reading web content. JavaScript is not executed.

    Args:
        url: http(s) URL of the web page.
    """
    return _run(
        "get_markdown", url, lambda u: _to_markdown(_fetch(u)[0], u, main_only=False)
    )


@tool
def get_markdown_summary(url: str) -> str:
    """Convert only the main content of a web page to Markdown.

    Drops header, footer, nav, aside and form blocks. Good for articles, blog
    posts and documentation pages. JavaScript is not executed.

    Args:
        url: http(s) URL of the web page.
    """
    return _run(
        "get_markdown_summary",
        url,
        lambda u: _to_markdown(_fetch(u)[0], u, main_only=True),
    )


WEB_FETCH_TOOLS = [get_raw_text, get_rendered_html, get_markdown, get_markdown_summary]
