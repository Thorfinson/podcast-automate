"""Retrieve public source documents and preserve deterministic, citable sections."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from html.parser import HTMLParser
from datetime import datetime, timezone
from pathlib import Path

from .errors import AppError
from .models import now
from .research_models import SourceCandidate, SourceDocument, SourceSection
from .storage import file_hash, file_lock, read_text, write_json
from .provided_works import MAX_WORK_BYTES, is_epub

MAX_BYTES = 20 * 1024 * 1024
MAX_TEXT = 1_000_000
MAX_BOOK_TEXT = 6_000_000
# The parser that reads new imports. A bump never changes text something is bound to: a run with a question ledger and a
# completed run keep their stored sections (D-213), and a starting library's document of an older parser is read again
# from its stored raw file only when a new search picks it (adopt_from_library).
EXTRACTION_VERSION = "sources.v4-page-numbers"
# Parsing untrusted PDFs happens in a child process with a wall-clock limit (see pdf_text).
PDF_TIMEOUT_SECONDS = 120
# A whole book the editor provided (provided_works) is read with pdf_text's book limits and more time.
BOOK_TIMEOUT_SECONDS = 900
# Name resolution has no timeout of its own; a hung resolver must not hang the worker.
DNS_TIMEOUT_SECONDS = 10
# A download's wait for each receive, and its whole body: the body limit is checked after every receive, so a server
# that sends one byte at a time cannot hold the worker (2026-11-14: a 64 KiB read waited for all of it).
RECEIVE_TIMEOUT_SECONDS = 30
DOWNLOAD_SECONDS = 90
# Everything before the body (connecting, the certificate, redirects, the headers): a server that sent one header byte
# at a time held the worker for as long as it liked, since each byte restarted the wait for a receive (2026-12-23).
OPEN_SECONDS = 90
# A server that is overloaded or has a passing fault (HTTP 429, 500, 502, 503, 504) is asked once more after this wait.
BUSY = {429, 500, 502, 503, 504}
BUSY_WAIT_SECONDS = 5


def canonical_url(url: str) -> str:
    if not isinstance(url, str):
        raise AppError("Nur öffentliche HTTP(S)-Quellen ohne Zugangsdaten werden abgerufen.", code="invalid_source_url")
    try:
        parts = urllib.parse.urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        # „http://[x“ or a port that is no number: a free service named such a copy, and the ValueError left the import.
        raise AppError("Ungültige Quellenadresse.", code="invalid_source_url") from exc
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise AppError("Nur öffentliche HTTP(S)-Quellen ohne Zugangsdaten werden abgerufen.", code="invalid_source_url")
    if port not in {None, 80, 443}:
        raise AppError("Unzulässiger Port einer Quellenadresse.", code="invalid_source_url")
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def requestable(url: str) -> str:
    """``url`` as a request line can carry it: a space or a character outside ASCII percent-encoded, everything else
    unchanged. A search often names „…/wiki/Zins und Zinseszins“ or an umlaut as it reads; urllib refused such an
    address before it was asked. The canonical address, and so the source's id, stays as the search gave it."""
    parts = urllib.parse.urlsplit(url)
    path, query = (re.sub(r"[^\x21-\x7e]+", lambda found: urllib.parse.quote(found.group(0)), value)
                   for value in (parts.path, parts.query))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, query, ""))


def resolve(host: str):
    """Address records for ``host`` within ``DNS_TIMEOUT_SECONDS``; a lookup that never returns
    keeps only its own daemon thread, never the caller."""
    outcome = []

    def lookup():
        try:
            outcome.append(socket.getaddrinfo(host, None, type=socket.SOCK_STREAM))
        except (OSError, UnicodeError) as exc:  # UnicodeError: no possible host name („a..b“)
            outcome.append(exc)

    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(DNS_TIMEOUT_SECONDS)
    if not outcome:
        raise AppError("Quellenserver nicht erreichbar (DNS-Zeitlimit).", code="source_download_failed",
                       details={"network_error": "DNSTimeout"})
    if isinstance(outcome[0], Exception):
        # A host whose name is gone is a page that is gone: the free copies and the archive are asked (fetched).
        raise AppError("Quellenserver nicht erreichbar (DNS).", code="source_download_failed",
                       details={"network_error": type(outcome[0]).__name__}) from outcome[0]
    return outcome[0]


# IPv6 forms that carry an IPv4 address: the NAT64 prefix and the old IPv4-compatible form.
CARRIES_IPV4 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96"))


def public_address(value: str) -> bool:
    """True for an address on the public internet. ``is_global`` alone also passes multicast, the retired site-local
    range and an IPv6 address that carries a private IPv4 one, such as ::192.168.0.1."""
    address = ipaddress.ip_address(value)
    if address.version == 6:
        carried = address.ipv4_mapped
        if any(address in network for network in CARRIES_IPV4):
            carried = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if carried is not None:
            return public_address(str(carried))
        if address.is_site_local:
            return False
    return address.is_global and not address.is_multicast


def vetted(url: str) -> tuple[str, str, list[str]]:
    """The canonical address, its host and the public addresses the host resolved to; a host with any address in a
    private network is refused."""
    url = canonical_url(url)
    host = urllib.parse.urlsplit(url).hostname
    addresses = resolve(host)
    if not addresses or any(not public_address(row[4][0]) for row in addresses):
        raise AppError("Die Quellenadresse verweist nicht auf einen öffentlichen Server.", code="invalid_source_url")
    return url, host, list(dict.fromkeys(row[4][0] for row in addresses))


def public_url(url: str) -> str:
    return vetted(url)[0]


def pinned_connection(base, pins):
    """``base`` (an HTTP or HTTPS connection class) that connects to the addresses ``pins`` holds for its host, the
    ones ``vetted`` checked, instead of asking the name server again: a second answer could name a private address
    (DNS rebinding). The name stays the request's Host and, for HTTPS, the certificate's. A host without pins (a proxy
    from the environment) is connected as before."""
    def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kwargs):
        host, port = address
        addresses = pins.get((host or "").lower())
        if addresses is None:
            return socket.create_connection(address, timeout, source_address)
        failure = None
        for ip in addresses:
            try:
                return socket.create_connection((ip, port), timeout, source_address)
            except OSError as exc:
                failure = exc
        raise failure

    class Pinned(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._create_connection = connect
    return Pinned


class PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, pins):
        super().__init__()
        self.connection = pinned_connection(http.client.HTTPConnection, pins)

    def http_open(self, request):
        return self.do_open(self.connection, request)


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pins, context=None):
        super().__init__(context=context)
        self.connection = pinned_connection(http.client.HTTPSConnection, pins)

    def https_open(self, request):
        return self.do_open(self.connection, request, context=self._context)


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    """Every redirect must name a public server too; ``check`` also pins the addresses it checked (download)."""

    def __init__(self, check=None):
        super().__init__()
        self.check = check

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        (self.check or public_url)(newurl)
        # urllib copies every header onto the redirected request, a service key included (CORE's Authorization):
        # a request that carries one follows a redirect only on its own host and never from https to http (2026-10-02).
        if request.get_header("Authorization") or request.get_header("Proxy-authorization"):
            old, new = urllib.parse.urlsplit(request.full_url), urllib.parse.urlsplit(newurl)
            if (new.hostname or "").lower() != (old.hostname or "").lower() or (old.scheme == "https" and new.scheme != "https"):
                raise AppError("Weiterleitung eines Abrufs mit Zugangsschlüssel zu einem anderen Server abgelehnt.",
                               code="source_download_failed", details={"redirect_refused": True})
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def system_tls():
    """The operating system's certificate check for source servers, as a browser checks them (D-197): Python's own
    check lacks the intermediate certificates a server leaves out, and refused bundestag.de and bundesrat.de, which
    Windows and every browser open (2026-11-10). Without the truststore package, Python's own check stays."""
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return None


SOURCE_TLS = system_tls()


def opened_within(opener, request):
    """``opener.open``, given up after OPEN_SECONDS. Like a name lookup (resolve) it runs in its own daemon thread: no
    socket timeout covers a server that keeps sending something. An answer that comes later is closed."""
    outcome, given_up = [], threading.Event()

    def run():
        try:
            response = opener.open(request, timeout=RECEIVE_TIMEOUT_SECONDS)
        except BaseException as exc:  # noqa: BLE001 - handed to the caller below
            outcome.append(exc)
            return
        outcome.append(response)
        if given_up.is_set():
            response.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(OPEN_SECONDS)
    if not outcome:
        given_up.set()
        raise TimeoutError("the server did not finish its headers")
    if isinstance(outcome[0], BaseException):
        raise outcome[0]
    return outcome[0]


def unpacked(raw: bytes, encoding: str) -> bytes:
    """The body as sent, or unpacked when a server compressed it although the request asked for plain bytes: such a
    body was kept as the page and „read“ as thousands of garbled characters (2026-12-23). At most MAX_BYTES."""
    encoding = encoding.strip().lower()
    if not raw or encoding in {"", "identity"} and not raw.startswith(b"\x1f\x8b\x08"):
        return raw
    if encoding not in {"", "identity", "gzip", "x-gzip", "deflate"}:
        raise ValueError(f"unknown content encoding {encoding[:20]}")
    try:
        # 47: a gzip or a zlib stream; some servers send „deflate“ without the zlib header (-15).
        reader = zlib.decompressobj(47)
        data = reader.decompress(raw, MAX_BYTES + 1)
    except zlib.error:
        if encoding != "deflate":
            raise ValueError("damaged compressed body") from None
        reader = zlib.decompressobj(-15)
        try:
            data = reader.decompress(raw, MAX_BYTES + 1)
        except zlib.error:
            raise ValueError("damaged compressed body") from None
    if len(data) > MAX_BYTES:
        raise AppError("Quelle überschreitet 20 MiB.", code="source_too_large")
    if not reader.eof:
        raise ValueError("compressed body cut short")
    return data


def download(url: str, headers: dict | None = None) -> tuple[bytes, str, str]:
    """``headers`` only for a free service that identifies the caller by a key (CORE).

    Every failure of the server or the connection is ``source_download_failed`` with its HTTP status or its
    ``network_error`` class, so the import records it as one failed source and asks the fallbacks: until 2026-11-14 a
    garbled answer (an http.client exception) stopped the whole run, and a body cut short was kept as the document."""
    pins = {}

    def check(target):
        address, host, addresses = vetted(target)
        pins[host.lower()] = addresses
        return address
    url = requestable(check(url))
    # No browser cookies or credentials are used for source retrieval.
    request = urllib.request.Request(url, headers={
        "User-Agent": "PodcastAutomate/0.1 (personal research; public documents)",
        "Accept": "text/html,application/pdf,text/plain;q=0.9,*/*;q=0.1",
        "Accept-Encoding": "identity",
        **(headers or {}),
    })
    try:
        opener = urllib.request.build_opener(PublicRedirect(check), PinnedHTTPHandler(pins),
                                             PinnedHTTPSHandler(pins, context=SOURCE_TLS))
        with opened_within(opener, request) as response:
            declared = response.headers.get("Content-Length")
            declared = int(declared) if declared is not None else None
            if declared is not None and declared > MAX_BYTES:
                raise AppError("Quelle überschreitet 20 MiB.", code="source_too_large")
            chunks, size, started = [], 0, time.monotonic()
            # read1: at most one receive per call, so the time limit is checked after each of them.
            while chunk := response.read1(65536):
                size += len(chunk)
                if size > MAX_BYTES or time.monotonic() - started > DOWNLOAD_SECONDS:
                    raise AppError("Quelle überschreitet Abrufgrenzen.", code="source_too_large")
                chunks.append(chunk)
            if declared is not None and not getattr(response, "chunked", False) and size < declared:
                raise http.client.IncompleteRead(b"", declared - size)
            return (unpacked(b"".join(chunks), response.headers.get("Content-Encoding") or ""),
                    response.headers.get("Content-Type", ""), response.geturl())
    except urllib.error.HTTPError as exc:
        raise AppError(f"Quellenabruf fehlgeschlagen (HTTP {exc.code}).", code="source_download_failed",
                       details={"http_status": exc.code}) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        raise AppError(f"Quellenabruf fehlgeschlagen ({type(exc).__name__}).", code="source_download_failed",
                       details={"network_error": type(exc).__name__}) from exc


# How the web names a charset and how Python decodes it, as browsers do: a page that says iso-8859-1 or ascii is
# Windows-1252, gb2312 its superset, and so on. Only these: Python also knows codecs no page uses, and one of them
# (punycode) took minutes for a page of a few megabytes.
WEB_CHARSETS = {
    **{name: "cp1252" for name in ("iso-8859-1", "iso8859-1", "latin1", "latin-1", "l1", "ascii", "us-ascii", "cp1252",
                                   "windows-1252", "x-cp1252")},
    **{f"iso-8859-{n}": f"iso8859-{n}" for n in (2, 3, 4, 5, 6, 7, 8, 10, 13, 14, 15, 16)},
    **{f"windows-{n}": f"cp{n}" for n in (1250, 1251, 1253, 1254, 1255, 1256, 1257, 1258)},
    "iso-8859-9": "cp1254", "iso-8859-11": "cp874", "tis-620": "cp874", "windows-874": "cp874",
    "koi8-r": "koi8_r", "koi8-u": "koi8_u", "macintosh": "mac_roman", "x-mac-roman": "mac_roman",
    "gb2312": "gb18030", "gbk": "gb18030", "gb18030": "gb18030", "big5": "big5hkscs", "big5-hkscs": "big5hkscs",
    "shift_jis": "cp932", "shift-jis": "cp932", "x-sjis": "cp932", "windows-31j": "cp932", "euc-jp": "euc_jp",
    "iso-2022-jp": "iso2022_jp", "euc-kr": "cp949", "ks_c_5601-1987": "cp949", "windows-949": "cp949",
    "utf-8": "utf-8", "utf8": "utf-8", "utf-16": "utf-16", "utf-16le": "utf-16-le", "utf-16be": "utf-16-be"}
BYTE_ORDER_MARKS = ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16"))
# Where a page or an XML file names its own charset: within its first bytes.
OWN_CHARSET = re.compile(rb"<\?xml[^>]{0,200}?encoding\s*=\s*[\"']([\w.:-]{1,40})"
                         rb"|<meta[^>]{0,400}?charset\s*=\s*[\"']?\s*([\w.:-]{1,40})", re.I)
OWN_CHARSET_BYTES = 8192


def decoded(raw: bytes, content_type: str = "") -> str:
    """The text of a page, a chapter or a text file. Its byte order mark decides, then UTF-8 when the bytes are UTF-8
    (text in another charset almost never is by chance), then the charset the server names, then the one the page
    names, then Windows-1252. Until 2026-12-23 only the server's word counted, and a page that named iso-8859-1 itself
    lost every umlaut (18 stored pages, 16,496 letters)."""
    for mark, codec in BYTE_ORDER_MARKS:
        if raw.startswith(mark):
            return raw.decode(codec, errors="replace")
    header = re.search(r"charset\s*=\s*[\"']?([\w.:-]+)", content_type or "", flags=re.I)
    own = OWN_CHARSET.search(raw[:OWN_CHARSET_BYTES])
    named = [WEB_CHARSETS.get(name.strip().lower()) for name in (
        header.group(1) if header else "", (own.group(1) or own.group(2)).decode("ascii", "replace") if own else "")]
    if named[0] and named[0].startswith("utf-16"):
        return raw.decode(named[0], errors="replace")
    # A page whose charset declaration can be read as ASCII is no UTF-16, whatever it says (the HTML standard's rule).
    others = [codec for codec in named if codec and codec != "utf-8" and not codec.startswith("utf-16")]
    if "iso2022_jp" in others:
        return raw.decode("iso2022_jp", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if others:
            return raw.decode(others[0], errors="replace")
    text = raw.decode("utf-8", errors="replace")
    # Named nowhere, or named UTF-8 wrongly: a few broken bytes leave a UTF-8 page UTF-8, mostly broken ones do not.
    broken = text.count("\ufffd")
    return text if broken <= len(text) - len(text.encode("ascii", "ignore")) - broken else raw.decode("cp1252", errors="replace")


def beginning(raw: bytes, size: int) -> bytes:
    """The first ``size`` bytes of a file for a look at it, without a character of several bytes cut at the end."""
    return raw if len(raw) <= size else re.sub(rb"[\xc0-\xff][\x80-\xbf]*\Z", b"", raw[:size])


def binary(text: str) -> bool:
    """True for bytes that are no text: control characters, or characters no charset could read, beyond a stray few."""
    sample = text[:100_000]
    return len(re.findall(r"[\x00-\x08\x0e-\x1a\x1c-\x1f\ufffd]", sample)) > len(sample) // 50


class ArticleParser(HTMLParser):
    """The text blocks of a page, without its scripts and menus, each marked with where it stands: in the page's main
    or article part, inside a form, and whether all of it is link text.

    The open tags are a stack, and an end tag closes its latest opening and every tag opened after it. Which tags are
    open is counted per name, so each text costs the same however many tags stand open: HTML may leave out ``</p>``
    and ``</li>``, and a page of 60,000 such paragraphs took minutes while every text scanned the whole stack
    (2026-11-14)."""
    OMIT = {"script", "style", "nav", "header", "footer", "aside", "noscript", "svg", "template", "select",
            "title"}
    # Every tag that starts a new line of its own on a page. Without a cell, a term or a heading of the fifth order
    # here, their texts ran into one word („Umsatz1998“).
    BLOCK = {"p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "ul", "ol", "dl",
             "dt", "dd", "table", "caption", "blockquote", "figure", "figcaption", "pre", "address", "details", "summary",
             "fieldset", "legend", "form", "hr", "body", "nav", "header", "footer", "aside"}
    # An unclosed tag of these stays open to the end of the page (HTML's void elements).
    VOID = {"meta", "link", "br", "hr", "img", "input", "source", "wbr", "col", "area", "base", "embed", "param", "track"}
    TITLE = "title"

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.open = {}
        self.omitted = 0
        # Finished blocks as (text, number of the <main> or <article> it stands in or 0, in a form, only link text), and
        # the block being read.
        self.blocks = []
        self.mains = 0
        self.current = []
        self.linked = True
        self.cells = False
        self.raised = False
        # Characters other than white space, for a reader that must stop at a limit (chapter_blocks).
        self.visible = 0
        self.title = []
        self.titled = False
        self.metadata = {}

    def opened(self, tag):
        return self.open.get(tag, 0) > 0

    def in_main(self):
        return self.opened("main") or self.opened("article")

    def omits(self, tag):
        """A page's banner is left out; a header inside the main part holds the article's own title and lead."""
        return tag in self.OMIT and not (tag == "header" and self.in_main())

    def end_block(self):
        text = "".join(self.current)
        if text.strip():
            self.blocks.append((text, self.mains if self.in_main() else 0, self.opened("form"), self.linked))
        self.current, self.linked = [], True

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta":
            # An attribute without a value (<meta name content="…">) is None.
            key = (attributes.get("name", attributes.get("property", "")) or "").lower()
            if key and attributes.get("content"):
                self.metadata.setdefault(key, []).append(attributes["content"])
        if tag == "html" and attributes.get("lang"):
            self.metadata["language"] = [attributes["lang"]]
        if tag in self.BLOCK:
            self.end_block()
            if self.opened("head"):
                # HTML may leave out </head>; the first element of the page's body ends it.
                self.handle_endtag("head")
        if tag == "tr":
            self.cells = False
        elif tag in {"td", "th"}:
            # A row reads „1998 | 12 | 45“, not „19981245“.
            self.add_text(" | " if self.cells else " ")
            self.cells = True
        elif tag == "br":
            self.add_text("\n")
        elif tag == "sup":
            self.raised = True
        elif tag == self.TITLE and not self.title and not self.opened("svg"):
            self.titled = True
        if tag not in self.VOID:
            omits = self.omits(tag)
            if tag in {"main", "article"} and not self.in_main():
                self.mains += 1
            self.stack.append((tag, omits))
            self.open[tag] = self.open.get(tag, 0) + 1
            self.omitted += omits

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self.end_block()
        if tag == "sup":
            self.raised = False
        elif tag == self.TITLE and self.titled:
            # Only the first title is the page's: the icons' <title> („Search“, „Close“) were added to the title of 94
            # of 834 stored pages.
            self.titled = False
            self.title = self.title or [""]
        if self.opened(tag):
            while True:
                closed, omits = self.stack.pop()
                self.open[closed] -= 1
                self.omitted -= omits
                if closed == tag:
                    break

    def add_text(self, value):
        if not self.omitted:
            self.current.append(value)
            self.visible += len("".join(value.split()))

    def handle_data(self, data):
        if self.titled:
            self.title.append(data)
        if self.opened("head"):
            return
        if not self.opened("pre"):
            # A line break in the markup is no line break on the page; <br> is.
            data = re.sub(r"\s+", " ", data)
        if data.strip():
            if self.raised and re.match(r"\s*[-+−–]?\d", data):
                # „10<sup>6</sup>“ is not 106, and a footnote's number is no part of the year before it.
                self.add_text("^")
                data = data.lstrip()
            self.raised = False
            self.linked = self.linked and self.opened("a")
        self.add_text(data)

    def page_title(self):
        return clean("".join(self.title))[:500]

    def text_blocks(self, rows):
        """The text of ``rows`` of ``blocks``. A short block that is only a link is a menu entry, not text."""
        found = []
        for text, _, _, linked in rows:
            for part in re.split(r"\n\s*\n", text):
                part = part.strip(" |\t\r\n")
                if part and not (linked and len(clean(part)) < SHORT_BLOCK):
                    found.append(part)
        return found

    def body(self):
        """The rows of the page that hold its document: without its forms, unless the page stands inside one (an ASP.NET
        site wraps every page in a form), and only its main part, when that is an article long enough to stand alone or
        a good share of the page. A page whose only <article> elements are its teasers is read whole."""
        self.end_block()

        def size(rows):
            return sum(len(row[0].strip()) for row in rows)
        rows = [row for row in self.blocks if not row[2]]
        if size(self.blocks) >= SHORT_PAGE_CHARS and size(rows) < size(self.blocks) / 2:
            rows = self.blocks
        main = [row for row in rows if row[1]]
        sizes = {}
        for row in main:
            sizes[row[1]] = sizes.get(row[1], 0) + len(row[0].strip())
        if max(sizes.values(), default=0) >= SHORT_PAGE_CHARS or size(main) >= max(200, size(rows) * MAIN_SHARE):
            return main
        return rows


class JatsParser(ArticleParser):
    """Europe PMC's full text (JATS XML): its title is <article-title>; <title> heads each section and may hold markup,
    which an HTML title never does."""
    OMIT = ArticleParser.OMIT - {"title"} | {"journal-meta", "article-id"}
    BLOCK = ArticleParser.BLOCK | {"title", "article-title", "sec", "abstract", "list-item", "label", "table-wrap", "fig",
                                   "disp-quote", "ref", "contrib", "aff", "pub-date", "volume", "issue", "kwd", "permissions"}
    PARTS = {"surname", "given-names", "year", "month", "day", "fpage", "lpage", "source"}
    TITLE = "article-title"
    RCDATA_CONTENT_ELEMENTS = ()
    CDATA_CONTENT_ELEMENTS = ()

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag in self.PARTS:
            self.add_text(" ")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# A short main part stands for the page when it holds at least this share of the page's text (measured on the 834 pages
# stored until 2026-12-23: below it stand teasers and pages whose text lies beside their <article>).
MAIN_SHARE = 0.3
SECTION_CHARS = 1600
# A block shorter than this is no passage of its own: a heading, a list item, the last words of a cut paragraph. It
# joins the block after it, or the one before; until 2026-12-23 it was dropped, with 209 paragraph ends in 87 pages.
SHORT_BLOCK = 30


def section_texts(blocks):
    """The passages of ``blocks`` as (text, page): a long block cut at spaces into at most SECTION_CHARS and a short
    remainder's characters, short blocks joined line by line to their neighbour on the same page."""
    result, waiting, at = [], [], None

    def leave():
        # Short blocks with nothing after them on their page: to the passage before, or together one of their own.
        nonlocal waiting
        text, waiting = "\n".join(waiting), []
        if text and result and result[-1][1] == at and len(result[-1][0]) + len(text) < SECTION_CHARS:
            result[-1] = (f"{result[-1][0]}\n{text}", at)
        elif len(text) >= SHORT_BLOCK:
            result.append((text, at))
    for text, page in blocks:
        text = clean(text)
        if page != at:
            leave()
            at = page
        if len(text) < SHORT_BLOCK:
            if text:
                waiting.append(text)
            if sum(len(row) + 1 for row in waiting) > SECTION_CHARS // 2:
                leave()
            continue
        while text:
            if len(text) < SECTION_CHARS + SHORT_BLOCK:
                end = len(text)
            else:
                end = text.rfind(" ", 0, SECTION_CHARS)
                end = end if end > 0 else SECTION_CHARS
            part, text = text[:end], text[end:].lstrip()
            if waiting:
                part, waiting = "\n".join([*waiting, part]), []
            result.append((part, page))
    leave()
    return result


def sections_from_blocks(blocks: list[tuple[str, int | None]]) -> list[SourceSection]:
    result, seen = [], set()
    for part, page in section_texts(blocks):
        identifier = "sec_" + hashlib.sha256(f"{page}:{part}".encode()).hexdigest()[:16]
        if identifier not in seen:
            seen.add(identifier)
            result.append(SourceSection(id=identifier, text=part, page=page))
    if sum(len(s.text) for s in result) < 200:
        raise AppError("Quelle enthält zu wenig lesbaren Text; OCR oder Anmeldung möglicherweise nötig.", code="source_unreadable")
    return result


def extract_pdf_isolated(raw: bytes, *, book: bool = False) -> dict:
    """Run the PDF parser in its own process; a hung or crashing parse is one unreadable source."""
    command = [sys.executable, "-m", "podcast_automate.pdf_text", *(["--book"] if book else [])]
    timeout = BOOK_TIMEOUT_SECONDS if book else PDF_TIMEOUT_SECONDS
    try:
        completed = subprocess.run(command, input=raw, capture_output=True, timeout=timeout,
                                   env=os.environ.copy(),
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except subprocess.TimeoutExpired as exc:
        raise AppError(f"PDF konnte nicht innerhalb von {timeout} Sekunden als Text eingelesen werden.",
                       code="source_unreadable") from exc
    except OSError as exc:
        raise AppError("Der PDF-Leseprozess konnte nicht gestartet werden.", code="source_unreadable") from exc
    if completed.returncode != 0:
        raise pdf_failure(completed.stdout, **({"book": True} if book else {}))
    try:
        result = json.loads(completed.stdout.decode("utf-8"))
        if not isinstance(result, dict) or "blocks" not in result:
            raise ValueError("unexpected parser result")
    except ValueError as exc:
        raise AppError("PDF konnte nicht zuverlässig als Text eingelesen werden.", code="source_unreadable") from exc
    return result


PDF_LIMITS = {
    "encrypted": ("PDF ist verschlüsselt und kann nicht als Text eingelesen werden.", "source_unreadable"),
    "too_many_pages": ("PDF hat mehr als 300 Seiten und wird nicht eingelesen.", "source_too_large"),
    "text_too_large": ("PDF-Text überschreitet die Importgrenze von 1 MiB.", "source_too_large"),
    "too_much_memory": ("PDF braucht beim Einlesen mehr als 2 GB Arbeitsspeicher und wird nicht eingelesen.",
                        "source_too_large"),
}
# The same limits of pdf_text's book mode (a provided work, a primary work, an open-access book).
BOOK_PDF_LIMITS = {**PDF_LIMITS,
                   "too_many_pages": ("PDF hat mehr als 2000 Seiten und wird nicht eingelesen.", "source_too_large"),
                   "text_too_large": ("PDF-Text überschreitet die Importgrenze von 6 Millionen Zeichen.", "source_too_large")}


def pdf_failure(stdout: bytes, *, book: bool = False) -> AppError:
    """The child's verdict as one actionable error: a reader limit by name, otherwise the parser's error class."""
    try:
        verdict = json.loads(stdout.decode("utf-8"))
    except ValueError:
        verdict = {}
    if not isinstance(verdict, dict):
        verdict = {}
    if (message := (BOOK_PDF_LIMITS if book else PDF_LIMITS).get(verdict.get("reason"))):
        return AppError(message[0], code=message[1], details={"pdf_reason": verdict["reason"]})
    error = verdict.get("error")
    if isinstance(error, str) and re.fullmatch(r"\w{1,64}", error):
        return AppError(f"PDF konnte nicht zuverlässig als Text eingelesen werden ({error}).",
                        code="source_unreadable", details={"parser_error": error})
    return AppError("PDF konnte nicht zuverlässig als Text eingelesen werden.", code="source_unreadable")


# Bot checks and sign-in walls answer with a page of their own instead of the document. The first
# markers name a check outright; the others and a check's title also occur as a banner above a real
# article, so they count only on a page too short to be one (Springer's "Client Challenge" has 300 characters).
CHALLENGE_MARKERS = ("just a moment...", "verify you are human", "enable javascript and cookies")
SHORT_PAGE_MARKERS = ("enable javascript to proceed", "javascript is disabled in your browser", "checking your browser")
CHALLENGE_TITLES = ("client challenge", "just a moment", "attention required", "access denied", "security check")
SHORT_PAGE_CHARS = 3000


def interstitial(title, text):
    """True for a bot check or sign-in wall that stands in for the requested document."""
    text = clean(text or "").lower()
    return (any(marker in text[:700] for marker in CHALLENGE_MARKERS)
            or len(text) < SHORT_PAGE_CHARS and (any(marker in text for marker in SHORT_PAGE_MARKERS)
                                                 or clean(title or "").lower().rstrip(". ") in CHALLENGE_TITLES))


# An e-book the editor bought or borrowed without copy protection (D-198, 2026-11-10: the books a research needs are
# mostly sold as EPUB, and an upload took only PDF, a saved page or text). Its chapters are read in reading order.
EPUB_PART_BYTES = 20 * 1024 * 1024
# An e-book is small on the wire and large unpacked: a 39 KiB file whose one chapter expanded to 19 MiB of markup took a
# minute and 400 MiB before the text limit refused it (2026-11-14). The chapters' markup may be at most this many bytes
# per character of the text limit, checked before any chapter is read, and a chapter is read in steps of about
# EPUB_FEED_CHARS, stopping once its text passes the limit.
EPUB_MARKUP_PER_CHARACTER = 10
EPUB_FEED_CHARS = 256 * 1024
FONT_SUFFIXES = (".ttf", ".otf", ".woff", ".woff2")


def chapter_blocks(markup: str, counted: int, limit: int, too_large: AppError) -> list[str]:
    """A chapter's text blocks, read in steps cut before a tag; ``too_large`` once ``counted`` and this chapter's text
    pass ``limit``. The characters other than white space are a lower bound of the blocks' length (the blocks lose only
    white space between them), so a chapter is refused early only when it would be refused once read."""
    parser, start = ArticleParser(), 0
    while start < len(markup):
        cut = markup.find("<", start + EPUB_FEED_CHARS)
        cut = len(markup) if cut < 0 else cut
        parser.feed(markup[start:cut])
        start = cut
        if counted + parser.visible > limit:
            raise too_large
    parser.end_block()
    return parser.text_blocks(parser.blocks)


def epub_text(raw: bytes, *, max_text: int = MAX_TEXT) -> tuple[dict, list[tuple[str, None]]]:
    """The metadata and the text blocks of an EPUB, chapter by chapter in its reading order (the package's spine).
    A copy-protected book is refused: its chapters are encrypted, while obfuscated fonts are common and harmless.
    More text than ``max_text`` is refused as soon as it is read, and markup far beyond it before reading."""
    import io
    import posixpath
    import zipfile
    from xml.etree import ElementTree

    unreadable = AppError("Das E-Book lässt sich nicht lesen. Bitte als PDF oder als EPUB ohne Kopierschutz hochladen.",
                          code="source_unreadable")
    too_large = AppError("Extrahierter Text überschreitet die Importgrenze.", code="source_too_large")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        names = set(archive.namelist())

        def part(name):
            info = archive.getinfo(name)
            if info.file_size > EPUB_PART_BYTES:
                raise unreadable
            return archive.read(info)

        if "META-INF/encryption.xml" in names:
            locked = [reference.get("URI", "") for reference in ElementTree.fromstring(part("META-INF/encryption.xml")).iter()
                      if reference.tag.endswith("CipherReference")]
            if any(not uri.lower().endswith(FONT_SUFFIXES) for uri in locked):
                raise AppError("Das E-Book ist kopiergeschützt (DRM) und lässt sich nicht lesen. Bitte eine Ausgabe ohne "
                               "Kopierschutz oder ein PDF hochladen.", code="source_unreadable", details={"drm": True})
        container = ElementTree.fromstring(part("META-INF/container.xml"))
        rootfile = next(element.get("full-path") for element in container.iter() if element.tag.endswith("rootfile"))
        package = ElementTree.fromstring(part(rootfile))
        base = posixpath.dirname(rootfile)
        items = {item.get("id"): item for item in package.iter() if item.tag.endswith("}item")}
        order = [ref.get("idref") for ref in package.iter() if ref.tag.endswith("}itemref") and ref.get("linear") != "no"]
        values = {}
        for element in package.iter():
            for field in ("title", "creator", "date", "language"):
                if element.tag.endswith("}" + field) and (element.text or "").strip():
                    values.setdefault(field, []).append(element.text.strip())
        chapters = []
        for idref in order:
            item = items.get(idref)
            if item is None or "html" not in (item.get("media-type") or ""):
                continue
            name = posixpath.normpath(posixpath.join(base, urllib.parse.unquote(item.get("href") or "")))
            if name in names:
                chapters.append(name)
        if sum(archive.getinfo(name).file_size for name in chapters) > EPUB_MARKUP_PER_CHARACTER * max_text:
            raise AppError("Das E-Book überschreitet die Importgrenze.", code="source_too_large")
        blocks, counted = [], 0
        for name in chapters:
            found = chapter_blocks(decoded(part(name)), counted, max_text, too_large)
            counted += sum(len(block) for block in found)
            if counted > max_text:
                raise too_large
            blocks += [(block, None) for block in found]
    except AppError:
        raise
    # A damaged archive: a broken deflate stream (zlib.error), the zip's own encryption (RuntimeError) or a compression
    # method Python cannot read (NotImplementedError, a RuntimeError) is one unreadable book, not a stopped run.
    except (zipfile.BadZipFile, KeyError, StopIteration, ElementTree.ParseError, ValueError, TypeError, RuntimeError,
            EOFError, OSError, zlib.error) as exc:
        raise unreadable from exc
    metadata = {"title": (values.get("title") or [""])[0], "authors": values.get("creator", []),
                "published_date": (values.get("date") or [""])[0][:10], "language": (values.get("language") or ["unknown"])[0]}
    return metadata, blocks


def page_metadata(parser) -> dict:
    values = parser.metadata
    return {"title": (values.get("citation_title") or [parser.page_title()])[0],
            "authors": values.get("citation_author", values.get("author", [])),
            "published_date": (values.get("citation_publication_date") or values.get("article:published_time") or [""])[0],
            "language": values.get("language", ["unknown"])[0]}


def extract(raw: bytes, content_type: str, name: str, *, book: bool = False) -> tuple[str, str, dict, list[SourceSection]]:
    """The kind, stored suffix, metadata and sections of a document. Its content is untrusted: any failure of a reader
    is ``source_unreadable`` with the reader's error class, so the import records one unreadable source (2026-11-14:
    a <meta> attribute without a value raised AttributeError and stopped the whole run, on every resume again)."""
    try:
        return parse_document(raw, content_type, name, book=book)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001 - see the docstring
        raise AppError(f"Quelle konnte nicht als Text eingelesen werden ({type(exc).__name__}).",
                       code="source_unreadable", details={"parser_error": type(exc).__name__}) from exc


def parse_document(raw: bytes, content_type: str, name: str, *, book: bool = False):
    metadata = {}
    if is_epub(raw):
        metadata, blocks = epub_text(raw, max_text=MAX_BOOK_TEXT if book else MAX_TEXT)
        if sum(len(block) for block, _ in blocks) > (MAX_BOOK_TEXT if book else MAX_TEXT):
            raise AppError("Extrahierter Text überschreitet die Importgrenze.", code="source_too_large")
        # Read as the text of its chapters; the stored file stays the EPUB.
        return "text", ".epub", metadata, sections_from_blocks(blocks)
    if raw.startswith(b"%PDF-"):
        result = extract_pdf_isolated(raw, book=book)
        metadata = result.get("metadata") or {}
        try:
            sections = sections_from_blocks([(text, page) for text, page in result["blocks"]])
        except AppError as exc:
            coverage = metadata.get("extraction_coverage") or {}
            if exc.code != "source_unreadable" or "pages_total" not in coverage:
                raise
            # Pages without a text layer are the signature of a scan; say so instead of guessing at logins.
            raise AppError(f"PDF enthält zu wenig lesbaren Text: {coverage.get('pages_with_text', 0)} von "
                           f"{coverage['pages_total']} Seiten haben eine Textebene; vermutlich gescannt, OCR nötig.",
                           code="source_unreadable", details={"pages_total": coverage["pages_total"],
                           "pages_with_text": coverage.get("pages_with_text", 0)}) from exc
        return "pdf", ".pdf", metadata, sections
    text = decoded(raw, content_type)
    if binary(text):
        raise AppError("Binärdaten statt Quellentext.", code="source_unreadable")
    # Europe PMC's full text is JATS XML: paragraphs in <p>, read like a page (europe_pmc_copies). Known by its content:
    # a stored raw file is read again without its server's content type.
    head = text[:5000].lower()
    page = "<html" in head[:2000] or "<!doctype html" in head[:2000]
    jats = "<article" in head and not page and ("xml" in content_type or head.lstrip().startswith("<?xml")
                                                or "<!doctype article" in head)
    if jats or page or "html" in content_type:
        parser = JatsParser() if jats else ArticleParser()
        parser.feed(text)
        texts = parser.text_blocks(parser.body())
        metadata = page_metadata(parser)
        if interstitial(parser.page_title(), " ".join(texts)):
            raise AppError("Quelle liefert eine Zugriffssperre statt Artikeltext.", code="source_access_blocked",
                           details={"interstitial": True})
        kind, suffix = "html", ".html"
        blocks = [(block, None) for block in texts]
        if sum(len(clean(block)) for block in texts) < 200:
            raise AppError("Die Seite liefert ohne Browser keinen lesbaren Text (Anmeldung oder JavaScript).",
                           code="source_unreadable", details={"empty_page": True})
    elif "text/" in content_type or Path(name).suffix.lower() in {".txt", ".md"}:
        kind, suffix = "text", ".txt"
        blocks = [(block, None) for block in re.split(r"\n\s*\n", text)]
    else:
        raise AppError("Quellenformat wird nicht unterstützt.", code="source_unreadable")
    if sum(len(block) for block, _ in blocks) > (MAX_BOOK_TEXT if book else MAX_TEXT):
        raise AppError("Extrahierter Text überschreitet die Importgrenze.", code="source_too_large")
    return kind, suffix, metadata, sections_from_blocks(blocks)


# A publisher that refuses an unattended download, or a host that cannot be reached, often has the same
# work in a free repository. OpenAlex (no key needed) lists those copies; the lookup is an ordinary download.
OPENALEX = "https://api.openalex.org/works"
ACCESS_BLOCKS = {401, 402, 403, 451}
# Repository pages that carry the full text themselves; other landing pages usually show an abstract only.
FULL_TEXT_PAGES = ("ncbi.nlm.nih.gov/pmc/", "pmc.ncbi.nlm.nih.gov/", "europepmc.org/")
DOI = re.compile(r"10\.\d{4,9}/[^\s?#]+", re.I)


def busy(exc):
    """A server that is overloaded or has a passing fault: it may answer a moment later (fetched)."""
    return getattr(exc, "code", "") == "source_download_failed" and (
        (getattr(exc, "details", None) or {}).get("http_status") in BUSY)


def empty_page(exc):
    """A web page that shows a download next to nothing: it needs a browser or a sign-in."""
    return bool((getattr(exc, "details", None) or {}).get("empty_page"))


def access_blocked(exc):
    details = getattr(exc, "details", None) or {}
    return getattr(exc, "code", "") == "source_access_blocked" or getattr(exc, "code", "") == "source_download_failed" and (
        details.get("http_status") in ACCESS_BLOCKS or bool(details.get("network_error")))


def blocked_sources(index):
    """The addresses this run could not read because the publisher refused them: an HTTP refusal or a
    bot check in place of the document. Only these can justify accepting a criterion as an access gap."""
    rows = {}
    for failure in index.failures:
        # The reason is this module's own message, "Quellenabruf fehlgeschlagen (HTTP 403)."
        status = re.search(r"\(HTTP (\d{3})\)", failure.get("reason", ""))
        if failure.get("code") == "source_access_blocked" or (
                failure.get("code") == "source_download_failed" and status and int(status.group(1)) in ACCESS_BLOCKS):
            rows.setdefault(failure["source"], {"url": failure["source"], "evidence": failure["reason"]})
    for source in index.sources:
        # Imported before such pages were recognised: the check stands in the index as if it were the document.
        if (source.type == "html" and sum(len(s.text) for s in source.sections) < SHORT_PAGE_CHARS
                and interstitial(source.title, " ".join(s.text for s in source.sections))):
            address = source.url or source.final_url
            rows.setdefault(address, {"url": address, "evidence": f"Bot-Abwehrseite statt Inhalt („{source.title}“)"})
    return list(rows.values())


def comparable_title(text):
    return re.sub(r"\W+", " ", (text if isinstance(text, str) else "").casefold()).strip()


# What publishers put behind the DOI in an address: the format or the view of the page, never part of the DOI. Until
# 2026-12-23 De Gruyter's „/html“, Emerald's „/full/html“ and PLOS' „&type=printable“ stayed, and no service knew it.
DOI_VIEW = re.compile(r"(?:\.pdf|\.full|\.full-text|/(?:full|abstract|abs|epdf|pdf|pdfft|html|xml|epub|summary|"
                      r"fulltext|full-text|references|meta|pdf/first-page))+$", re.I)


def work_doi(candidate):
    """The DOI in a candidate's address, without a trailing format suffix, or None."""
    found = DOI.search(urllib.parse.unquote(candidate.url))
    if not found:
        return None
    doi = DOI_VIEW.sub("", re.split(r"&\w+=", found.group(0))[0].rstrip("/."))
    # bioRxiv and medRxiv name a preprint's version in the address only.
    return re.sub(r"v\d+$", "", doi) if doi.startswith(("10.1101/", "10.64898/")) else doi


def searchable_title(candidate):
    return comparable_title(candidate.title) and not candidate.title.startswith(("http://", "https://"))


def lookup(url, headers=None):
    """A free service's JSON answer, or None when the service fails or answers with something else."""
    try:
        data = json.loads((download(url, headers) if headers else download(url))[0])
    except (AppError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def open_access_copies(candidate, limit=3):
    """Free copies of the same work that OpenAlex knows: PDF files first, then full-text repository pages.

    The work is found by the DOI in its address, otherwise (also when OpenAlex does not know that DOI) by an exactly
    matching title. A failed or unreadable lookup means no copies."""
    doi = work_doi(candidate)
    works = [lookup(f"{OPENALEX}/doi:{urllib.parse.quote(doi, safe='/')}")] if doi else []
    if not any(works) and searchable_title(candidate):
        found = (lookup(f"{OPENALEX}?search={urllib.parse.quote(candidate.title)}&per_page=3") or {}).get("results")
        works = [work for work in (found if isinstance(found, list) else []) if isinstance(work, dict)
                 and comparable_title(work.get("title")) == comparable_title(candidate.title)][:1]
    files, pages = [], []
    for work in works:
        if not isinstance(work, dict):
            continue
        locations = work.get("locations") if isinstance(work.get("locations"), list) else []
        for location in [work.get("best_oa_location") or {}, *locations]:
            if not isinstance(location, dict) or not location.get("is_oa"):
                continue
            if isinstance(location.get("pdf_url"), str) and location["pdf_url"]:
                files.append(location["pdf_url"])
            elif isinstance(location.get("landing_page_url"), str) and any(
                    host in location["landing_page_url"] for host in FULL_TEXT_PAGES):
                pages.append(location["landing_page_url"])
    return [url for url in dict.fromkeys(files + pages) if url != candidate.url][:limit]


# After OpenAlex, further free services are asked one after another until a copy reads (2026-10-01: for 26 of the
# 34 addresses Asimov's run could not read, OpenAlex alone had no copy). Unpaywall wants a contact address and CORE
# a free key; each is asked only when the user has set it (both in the Studio's settings, or PLA_UNPAYWALL_EMAIL and
# PLA_CORE_API_KEY).
UNPAYWALL = "https://api.unpaywall.org/v2/"
SEMANTIC_SCHOLAR = "https://api.semanticscholar.org/graph/v1/paper/"
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
CORE = "https://api.core.ac.uk/v3/search/works"
PMCID = re.compile(r"PMC\d{4,10}", re.I)


_unpaywall_email = ""


def use_unpaywall_email(address) -> None:
    """The contact address a Studio worker read from the workspace settings (studio_settings.unpaywall_email); empty
    falls back to PLA_UNPAYWALL_EMAIL. Until 2026-11-03 only the variable existed, and no Studio run asked Unpaywall."""
    global _unpaywall_email
    _unpaywall_email = address or ""


def unpaywall_copies(candidate, doi):
    email = (_unpaywall_email or os.environ.get("PLA_UNPAYWALL_EMAIL", "")).strip()
    if not doi or not email:
        return []
    data = lookup(f"{UNPAYWALL}{urllib.parse.quote(doi, safe='/')}?email={urllib.parse.quote(email)}") or {}
    locations = [data.get("best_oa_location") or {}, *(data.get("oa_locations") or [])]
    return [location["url_for_pdf"] for location in locations if isinstance(location, dict) and location.get("url_for_pdf")]


def semantic_scholar_copies(candidate, doi):
    if doi:
        work = lookup(f"{SEMANTIC_SCHOLAR}DOI:{urllib.parse.quote(doi, safe='/')}?fields=openAccessPdf") or {}
    elif searchable_title(candidate):
        found = lookup(f"{SEMANTIC_SCHOLAR}search/match?query={urllib.parse.quote(candidate.title)}&fields=title,openAccessPdf") or {}
        work = next((row for row in found.get("data") or [] if isinstance(row, dict)
                     and comparable_title(row.get("title")) == comparable_title(candidate.title)), {})
    else:
        return []
    pdf = work.get("openAccessPdf") if isinstance(work.get("openAccessPdf"), dict) else {}
    return [pdf["url"]] if pdf.get("url") else []


def europe_pmc_copies(candidate, doi):
    """The JATS full text of an open-access article: read without the captcha PubMed Central now shows."""
    pmcid = PMCID.search(candidate.url)
    if pmcid:
        return [f"{EUROPE_PMC}{pmcid.group(0).upper()}/fullTextXML"]
    if doi:
        query, exact = f'DOI:"{doi}"', False
    elif searchable_title(candidate):
        query, exact = f'TITLE:"{candidate.title}"', True
    else:
        return []
    found = lookup(f"{EUROPE_PMC}search?query={urllib.parse.quote(query)}&resultType=lite&format=json") or {}
    for row in ((found.get("resultList") or {}).get("result") or []):
        if (isinstance(row, dict) and row.get("pmcid") and row.get("isOpenAccess") == "Y"
                and (not exact or comparable_title(row.get("title")) == comparable_title(candidate.title))):
            return [f"{EUROPE_PMC}{row['pmcid']}/fullTextXML"]
    return []


# CORE's free key allows about 1000 API calls a day (the user's account, 2026-10-01). Every research worker counts
# its CORE searches in one shared file under a lock, so projects running side by side stay within the day together;
# with the day's calls used up CORE is skipped until the next UTC day, and the other services still answer.
CORE_DAILY_LIMIT = 1000


def core_usage_path() -> Path:
    return Path(os.environ.get("PLA_CORE_USAGE_STORE") or Path.home() / ".podcast-automate" / "core_usage.json")


def core_usage() -> dict:
    """Today's CORE API calls (UTC day) and the daily limit (PLA_CORE_DAILY_LIMIT, default 1000)."""
    path, today = core_usage_path(), datetime.now(timezone.utc).date().isoformat()
    try:
        data = json.loads(read_text(path)) if path.exists() else {}
    except (OSError, ValueError):
        data = {}
    try:
        limit = int(os.environ.get("PLA_CORE_DAILY_LIMIT") or CORE_DAILY_LIMIT)
    except ValueError:
        limit = CORE_DAILY_LIMIT
    return {"date": today, "calls": data.get("calls", 0) if data.get("date") == today else 0, "limit": limit}


def reserve_core_call() -> bool:
    """Count one CORE API call against today's allowance; False when the day's calls are used up."""
    path = core_usage_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), timeout=30):
        usage = core_usage()
        if usage["calls"] >= usage["limit"]:
            return False
        write_json(path, {**usage, "calls": usage["calls"] + 1})
        return True


_core_key = ""


def use_core_key(key) -> None:
    """The CORE key a Studio worker was handed from the Studio's settings (D-167); empty falls back to
    PLA_CORE_API_KEY."""
    global _core_key
    _core_key = key or ""


def core_copies(candidate, doi):
    key = (_core_key or os.environ.get("PLA_CORE_API_KEY", "")).strip()
    if not key or not (doi or searchable_title(candidate)) or not reserve_core_call():
        return []
    query = f'doi:"{doi}"' if doi else f'title:"{candidate.title}"'
    found = lookup(f"{CORE}?q={urllib.parse.quote(query)}&limit=3", headers={"Authorization": f"Bearer {key}"}) or {}
    return [row["downloadUrl"] for row in found.get("results") or [] if isinstance(row, dict) and row.get("downloadUrl")
            and (doi or comparable_title(row.get("title")) == comparable_title(candidate.title))]


COPY_SERVICES = (("OpenAlex", lambda candidate, doi: open_access_copies(candidate)), ("Unpaywall", unpaywall_copies),
                 ("Semantic Scholar", semantic_scholar_copies), ("Europe PMC", europe_pmc_copies), ("CORE", core_copies))


def open_access_copy(candidate, blocked, *, book=False):
    """The first readable free copy of a work whose own address refused the download or held only a scan, with the
    service that named it; else that failure. Each service is asked only when the ones before had no readable copy."""
    doi, tried = work_doi(candidate), {candidate.url}
    for service, copies in COPY_SERVICES:
        try:
            found = [url for url in copies(candidate, doi) if isinstance(url, str)]
        except (AppError, OSError, ValueError, TypeError, AttributeError, KeyError):
            # A service that fails or answers in an unexpected shape names no copy; the next one is asked.
            found = []
        for url in found[:3]:
            if url in tried:
                continue
            tried.add(url)
            try:
                raw, content_type, final_url = download(url)
                return (raw, content_type, final_url), extract(raw, content_type, url, **({"book": True} if book else {})), service
            except (AppError, ValueError):
                continue
    raise blocked


# A page gone from its own address (HTTP 404 or 410, or a server that does not answer) is often kept by the Internet
# Archive; its latest capture is read instead, named as such with the capture date (D-197). A refusal (401, 402, 403,
# 451) never asks the archive, nor does a server that wants fewer requests (429): the site's own decision stands, and
# the editor can fetch the page in a browser. A server that keeps failing (5xx) does not answer.
WAYBACK = "https://archive.org/wayback/available"
GONE = {404, 410}
CAPTURE = re.compile(r"\d{14}")


def gone(exc):
    details = getattr(exc, "details", None) or {}
    return getattr(exc, "code", "") == "source_download_failed" and (
        details.get("http_status") in GONE or (details.get("http_status") or 0) >= 500 or bool(details.get("network_error")))


def archived_copy(candidate, failure, *, book=False):
    """The Internet Archive's latest readable capture of an address that is gone, with the archive and the capture
    date as its service; else ``failure``."""
    found = lookup(f"{WAYBACK}?url={urllib.parse.quote(candidate.url, safe='')}") or {}
    closest = (found.get("archived_snapshots") or {}).get("closest") if isinstance(found.get("archived_snapshots"), dict) else None
    stamp = str((closest or {}).get("timestamp") or "")
    if not isinstance(closest, dict) or not closest.get("available") or str(closest.get("status")) != "200" \
            or not CAPTURE.fullmatch(stamp):
        raise failure
    # „id_“ asks for the page as captured, without the archive's own frame around it.
    url = f"https://web.archive.org/web/{stamp}id_/{candidate.url}"
    try:
        raw, content_type, final_url = download(url)
        extracted = extract(raw, content_type, url, **({"book": True} if book else {}))
    except AppError:
        raise failure from None
    return (raw, content_type, final_url), extracted, f"Internet Archive (captured {stamp[:4]}-{stamp[4:6]}-{stamp[6:8]})"


# Open-access book archives (prompts/open_archives.txt sends explain tasks to OAPEN and DOAB) and book paths.
BOOK_HOSTS = ("oapen.org", "doabooks.org", "gutenberg.org", "archive.org", "openedition.org", "openbookpublishers.com")
BOOK_PATH = re.compile(r"/(?:books?|monographs?)/", re.I)


def book_candidate(candidate) -> bool:
    """A candidate read with the book limits (pdf_text ``--book``): a task's primary work, which is often a whole
    book, or an address in a book archive. A 300-page article limit refused the very OAPEN and DOAB books the search
    was sent to, while the same file uploaded as a provided work passed (2026-10-02)."""
    if candidate.source_type == "primary_work":
        return True
    try:
        parts = urllib.parse.urlsplit(candidate.url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return any(host == name or host.endswith("." + name) for name in BOOK_HOSTS) or bool(BOOK_PATH.search(parts.path))


def scanned(exc):
    """A PDF without a text layer: another copy of the same work may have one."""
    return getattr(exc, "code", "") == "source_unreadable" and "pages_total" in (getattr(exc, "details", None) or {})


def import_failure(address, exc):
    """One failure row of the source index: the address, the reason shown to the user and a stable code
    (``source_unreadable``, ``source_download_failed``, ...) that a later step can select on."""
    return {"source": address, "reason": str(exc), "code": getattr(exc, "code", "import_failed")}


def is_address(title: str) -> bool:
    return clean(title).lower().startswith(("http://", "https://"))


# What programs leave in a document's title field instead of a title.
NO_TITLE = {"untitled", "untitled document", "untitled-1", "unbenannt", "unbenanntes dokument", "ohne titel", "no title",
            "title", "titel", "document", "dokument", "powerpoint presentation", "powerpoint-präsentation", "slide 1",
            "folie 1", "layout 1", "page 1", "seite 1", "none", "null", "index", "home"}
FILE_NAME = re.compile(r"\.(?:docx?|pdf|pptx?|xlsx?|rtf|odt|indd|qx[pd]|fm|tex|dvi|e?ps|wpd|html?|p65)$", re.I)


def stated_title(value) -> str:
    """The title a document states about itself, or an empty string for what is none: a file name, „untitled“, a
    number, an identifier or an address. „Microsoft Word - “ before a real title is taken off."""
    title = re.sub(r"^microsoft (?:office )?(?:word|powerpoint|excel)\s*-\s*", "", clean(value if isinstance(value, str) else ""),
                   flags=re.I)
    if (title.lower().rstrip(". ") in NO_TITLE or is_address(title) or FILE_NAME.search(title)
            or re.match(r"(?:doi|pii|issn|isbn)\b", title, re.I) or len(re.findall(r"[^\W\d_]", title)) < 3
            or " " not in title and re.search(r"[\d_]", title)):
        return ""
    return title


def description(kind: str, metadata: dict, candidate, *, found: bool = True) -> dict:
    """A document's title, authors and date with its basis. A page states its own title and date for its readers, so
    they come first. A PDF's fields are the program's that wrote the file: the title is often a file name, the author
    a user name and the creation date the day of a scan, so what the search said about the work comes first (2026-12-23:
    76 of 399 stored web PDFs had such a title, 122 of 413 PDF rows of the published source lists a year two or more
    off). ``found`` is False for a local file, whose candidate only repeats the file's name."""
    stated = {"title": stated_title(metadata.get("title")), "authors": metadata.get("authors") or [],
              "date": metadata.get("published_date") or ""}
    named = {"title": stated_title(candidate.title), "authors": candidate.authors, "date": candidate.published_date}
    first, second = (named, stated) if kind == "pdf" and found else (stated, named)
    date = first["date"] or second["date"]
    return {"title": first["title"] or second["title"] or candidate.title, "authors": first["authors"] or second["authors"],
            "published_date": date,
            "date_basis": "unknown" if not date else "document" if (first if first["date"] else second) is stated else "search_result"}


def fullness(candidate) -> tuple:
    return bool(stated_title(candidate.title)), bool(candidate.published_date), bool(candidate.authors)


def search_records(root: Path, run_id: str) -> dict:
    """What a run's searches said about each address they named, by canonical address: the research's candidates and
    those of a script run's supplementary research. The fullest record of an address counts."""
    folder = root / "runs" / run_id
    records = {}
    for path in (folder / "discovery.json", folder / "complete_research/discovery.json",
                 *sorted(folder.glob("teaching/*/supplement*/discovery.json"))):
        try:
            data = json.loads(read_text(path))
            data = data.get("value", data)
            rows = data.get("candidates") or []
        except (OSError, ValueError, AttributeError):
            continue
        for row in rows:
            try:
                candidate = SourceCandidate.model_validate(row)
                address = canonical_url(candidate.url)
            except (AppError, ValueError):
                continue
            if address not in records or fullness(candidate) > fullness(records[address]):
                records[address] = candidate
    return records


# The start of a stored page, where its title and its other details stand.
PAGE_HEAD_BYTES = 400_000


def head_metadata(path: Path) -> dict:
    """The title, authors and date a stored page states, read again from its raw file."""
    with path.open("rb") as handle:
        text = decoded(beginning(handle.read(PAGE_HEAD_BYTES + 1), PAGE_HEAD_BYTES))
    parser = JatsParser() if "<article" in text[:5000].lower() and "<html" not in text[:5000].lower() else ArticleParser()
    body = re.search(r"<body\b", text, re.I)
    parser.feed(text[:body.start()] if body else text)
    return page_metadata(parser)


def cited_documents(root: Path, documents) -> list[SourceDocument]:
    """``documents`` with the title, authors and date a reader should see in a source list, a companion kit or a new
    writing prompt; ids, sections and hashes stay. For documents stored before 2026-12-23: a page's own title is read
    again (every icon's title was added to it, and its umlauts could be lost), and a PDF is named as the search that
    found it named it, where that search is still on disk. A PDF's creation date is never given as its year.

    Nothing is written, so whatever is bound to a stored document stays valid. A provided work keeps the editor's
    citation, and a local file what it had."""
    records, result = {}, []
    for document in documents:
        run_id = Path(document.raw_path).parent.name
        if document.citation or not is_address(document.url) or not re.fullmatch(r"[\w-]{1,120}", run_id):
            result.append(document)
            continue
        if run_id not in records:
            records[run_id] = search_records(root, run_id)
        candidate = next((records[run_id][address] for url in (document.url, document.final_url)
                          if is_address(url) and (address := canonical_url(url)) in records[run_id]), None)
        shown = {"title": document.title, "authors": document.authors, "published_date": document.published_date,
                 "date_basis": document.date_basis}
        if document.type == "pdf":
            shown = {"title": (candidate and stated_title(candidate.title)) or stated_title(document.title) or document.title,
                     "authors": (candidate and candidate.authors) or document.authors,
                     "published_date": (candidate and candidate.published_date)
                     or ("" if document.date_basis == "document" else document.published_date)}
            shown["date_basis"] = "search_result" if candidate and candidate.published_date else (
                document.date_basis if shown["published_date"] else "unknown")
        elif document.type == "html" and document.extraction_version != EXTRACTION_VERSION:
            try:
                own = head_metadata(root / document.raw_path)
            except (OSError, ValueError, AssertionError):
                own = {}
            title = stated_title(own.get("title")) or (candidate and stated_title(candidate.title)) or document.title
            shown.update(title=title, authors=own.get("authors") or document.authors)
        changed = {key: value for key, value in shown.items() if value != getattr(document, key)}
        result.append(document.model_copy(update=changed) if changed else document)
    return result


def load_library(root: Path, run_id: str | None) -> dict:
    """The documents an earlier research run stored, by canonical address: a new run's starting library
    (2026-09-30, the user's choice for the rebuilt series). A document whose raw file changed is left out and fetched
    again if chosen; user material never joins.

    A document of an older parser stays in: finished scripts cite its sections (story_agent.library_documents), and a
    run that picks it reads its stored raw file again (adopt_from_library). Until 2026-12-23 it was left out, so each
    new parser would have emptied every library."""
    library = {}
    if not run_id:
        return library
    folder = root / "sources/processed" / run_id
    for path in sorted(folder.glob("src_*.json")):
        try:
            document = SourceDocument.model_validate_json(path.read_text(encoding="utf-8"))
            raw = root / document.raw_path
            if not document.url or not raw.is_file() or file_hash(raw) != document.raw_hash:
                continue
        except (OSError, ValueError):
            continue
        for url in (document.url, document.final_url):
            if url:
                library[canonical_url(url)] = document
    return library


def library_view(library, limit=200, *, root: Path | None = None):
    """What the discovery sees of the library: one line per document, with ``root`` named as cited_documents names it."""
    documents = list({document.id: document for document in library.values()}.values())[:limit]
    return [{"title": document.title, "url": document.final_url or document.url,
             **({"type": document.source_type} if document.source_type != "unknown" else {}),
             **({"published": document.published_date} if document.published_date else {})}
            for document in (cited_documents(root, documents) if root else documents)]


STORED_CONTENT_TYPE = {"pdf": "application/pdf", "html": "text/html", "text": "text/plain"}


def adopt_from_library(document, candidate, root: Path, run_id: str):
    """Copy a library document into this run instead of downloading it again; a type the new search gave wins. One an
    older parser read is read again from its stored raw file, so a new run works with today's text; AppError when
    today's parser refuses that file, and the caller downloads the address."""
    old_raw = root / document.raw_path
    update = {}
    if document.extraction_version != EXTRACTION_VERSION:
        # It passed the limits of its own import, which may have been a book's.
        kind, _, metadata, sections = extract(old_raw.read_bytes(), STORED_CONTENT_TYPE[document.type], old_raw.name, book=True)
        # The search that picks it may only repeat the title the library showed; the one that found it knew it.
        known = cited_documents(root, [document])[0]
        named = candidate.model_copy(update={
            "title": known.title if known.title != document.title or not stated_title(candidate.title) else candidate.title,
            "authors": candidate.authors or known.authors, "published_date": candidate.published_date or known.published_date})
        update = {"extraction_version": EXTRACTION_VERSION, "type": kind, "sections": sections,
                  "text_hash": text_hash(sections), "extraction_coverage": metadata.get("extraction_coverage"),
                  "language": metadata.get("language", "unknown"),
                  **description(kind, metadata, named)}
    raw_path = root / "sources/raw" / run_id / f"{document.id}{old_raw.suffix}"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    if not raw_path.exists():
        raw_path.write_bytes(old_raw.read_bytes())
    adopted = document.model_copy(update={**update,
        "raw_path": raw_path.relative_to(root).as_posix(), "imported_at": now(),
        "source_type": candidate.source_type if candidate.source_type != "unknown" else document.source_type})
    processed = root / "sources/processed" / run_id / f"{document.id}.json"
    write_json(processed, adopted.model_dump(mode="json"))
    return adopted, processed


def text_hash(sections) -> str:
    return hashlib.sha256("\n".join(section.text for section in sections).encode()).hexdigest()


def read_local(local: Path, citation: str) -> bytes:
    """A local source's bytes; a file that is missing or cannot be read is one unreadable source, recorded with its
    reason, not a stopped run."""
    try:
        if local.stat().st_size > (MAX_WORK_BYTES if citation else MAX_BYTES):
            raise AppError("Lokale Quelle überschreitet die Größengrenze.", code="source_too_large")
        return local.read_bytes()
    except OSError as exc:
        raise AppError(f"Lokale Quelle nicht lesbar ({type(exc).__name__}).", code="source_unreadable",
                       details={"local_error": type(exc).__name__}) from exc


def fetched(candidate, address, book):
    """The download of ``address`` as ``((raw, content_type, final_url), extracted, service)``, ``extracted`` None and
    ``service`` empty for the address itself. A refused or unreachable address brings a free copy of the same work,
    which keeps the address it was found under as its identity; a page that is gone (or unreachable) brings the
    Internet Archive's capture of this very address (D-197). Without either, the address's own failure is raised.
    A busy server (HTTP 429, 5xx) is asked once more after a pause, then the same copies are."""
    try:
        return download(address), None, ""
    except AppError as exc:
        failure = exc
    if busy(failure):
        time.sleep(BUSY_WAIT_SECONDS)
        try:
            return download(address), None, ""
        except AppError as exc:
            failure = exc
    if access_blocked(failure) or busy(failure):
        try:
            return open_access_copy(candidate, failure, book=book)
        except AppError:
            if not gone(failure):
                raise failure from None
    if gone(failure):
        return archived_copy(candidate, failure, book=book)
    raise failure


def document_id(address):
    """A document's id: of its canonical address, or of a local file's path."""
    return "src_" + hashlib.sha256(address.encode()).hexdigest()[:16]


def read_as(sources, local: Path) -> SourceDocument | None:
    """The document of ``sources`` that a research run read ``local`` as; None when it was not read, or changed since.

    The id comes from the file's absolute path, so a project copied or moved elsewhere names the same file anew; the
    content the research read still counts as that source (D-178; 2026-10-19, the copy „Orlagau (ElevenLabs)“)."""
    if not local.is_file():
        return None
    content, identifier = file_hash(local), document_id(str(local))
    document = next((s for s in sources if s.id == identifier), None) or next(
        (s for s in sources if s.raw_hash == content), None)
    return document if document is not None and document.raw_hash == content else None


def import_source(candidate: SourceCandidate, root: Path, run_id: str, *, local: Path | None = None,
                  downloaded: tuple[bytes, str, str] | None = None, library: dict | None = None,
                  citation: str = "") -> tuple[SourceDocument, Path]:
    """``citation``: a local copy of a published work the editor provided (provided_works); it is read with the
    book limits and counts as that work, not as the editor's notes. A primary work or a book from an open archive
    found on the web is read with the book limits too (book_candidate)."""
    if library and local is None and downloaded is None:
        stored = library.get(canonical_url(candidate.url))
        if stored is not None:
            try:
                return adopt_from_library(stored, candidate, root, run_id)
            except AppError:
                pass  # Today's parser refuses the file an older one read: fetched like any other address.
    address = str(local.resolve()) if local else canonical_url(candidate.url)
    identifier = document_id(address)
    book = bool(citation) or (not local and book_candidate(candidate))
    # ``service`` names where a copy came from: empty for the address itself.
    extracted, service = None, ""
    if downloaded is not None:
        raw, content_type, final_url = downloaded
    elif local:
        raw, content_type, final_url = read_local(local, citation), "", ""
    else:
        (raw, content_type, final_url), extracted, service = fetched(candidate, address, book)
    if extracted is None:
        try:
            extracted = extract(raw, content_type, address, **({"book": True} if book else {}))
        except AppError as exc:
            # A bot check that answered with a page of its own refused the download just the same, a page without
            # text wants a browser, and a scan without a text layer may exist elsewhere with one.
            if local or not (access_blocked(exc) or scanned(exc) or empty_page(exc)):
                raise
            # An empty page counts as refused access, so the editor finds it among the addresses to fetch in a browser.
            failure = AppError(str(exc), code="source_access_blocked", details=exc.details) if empty_page(exc) else exc
            (raw, content_type, final_url), extracted, service = open_access_copy(candidate, failure, book=book)
    kind, suffix, metadata, sections = extracted
    copy_note = ("" if not service else f"Archived copy of this address from the {service}: {final_url}. "
                 if service.startswith("Internet Archive") else f"Open-access copy of the same work found via {service}: {final_url}. ")
    raw_path = root / "sources/raw" / run_id / f"{identifier}{suffix}"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    pending = raw_path.with_suffix(suffix + ".pending")
    pending.write_bytes(raw)
    pending.replace(raw_path)
    # A provided work is named by the editor's citation: a scan's own title and creation date are the scanner's.
    named = ({"title": citation, "authors": [], "published_date": candidate.published_date,
              "date_basis": "citation" if candidate.published_date else "unknown"} if citation
             else description(kind, metadata, candidate, found=not local))
    document = SourceDocument(
        id=identifier, extraction_version=EXTRACTION_VERSION, type=kind, **named,
        source_type=candidate.source_type, citation=citation,
        imported_at=now(), url=candidate.url if not local else "", final_url=final_url,
        language=metadata.get("language", "unknown"),
        reliability_note=(f"Copy of a published work provided by the editor (library or purchase): {citation}. "
                          if citation else "User-supplied local material; provenance and factual claims have not been "
                          "independently verified. " if local else copy_note + "Search selection (not independently certified): ")
                         + candidate.rationale,
        uncertainties=["Publication metadata may come from search results; verify bibliographic details.",
                       "Automatic text extraction can omit images, tables and mathematical notation."],
        raw_path=raw_path.relative_to(root).as_posix(), raw_hash=file_hash(raw_path),
        text_hash=text_hash(sections), sections=sections,
        extraction_coverage=metadata.get("extraction_coverage"),
    )
    processed = root / "sources/processed" / run_id / f"{identifier}.json"
    write_json(processed, document.model_dump(mode="json"))
    return document, processed
