"""PDF text extraction as a separate process, so a malformed file cannot hang the worker.

pypdf has had crafted inputs that loop forever inside its parser. ``sources.extract`` therefore runs
this module with the raw bytes on stdin and a wall-clock limit; the result arrives as one JSON object
on stdout (``metadata`` with ``extraction_coverage`` and ``blocks`` of ``[text, page]``).
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import threading
import time

MAX_PAGES = 300
MAX_TEXT = 1_000_000
# A whole book: one the editor provided (provided_works), a primary work or an open-access book found on the web
# (sources.book_candidate); ``--book`` on the command line.
BOOK_PAGES = 2000
BOOK_TEXT = 6_000_000
# The memory this process may use. pypdf keeps every stream it decodes, so a crafted PDF of 54 KB took 3 GB, and more
# pages take more (CVE-2026-156183, open in pypdf 7.4.2, 2026-12-24). The largest real PDFs measured stayed below 300 MB.
MAX_MEMORY = 2 * 1024**3
MEMORY_PAUSE = 0.05
# A printed page number stands within the first or last EDGE_LINES lines of its page, alone or in the running head, at
# the same place on at least NUMBERED_PAGES of the NEAR_PAGES pages before and after, rising with them.
EDGE_LINES = 3
NEAR_PAGES = 6
NUMBERED_PAGES = 3
NUMBER_ALONE = re.compile(r"\W{0,3}(?:(?:page|seite|p\.|s\.)\s*)?(\d{1,4})(?:\s*(?:/|\||of|von)\s*\d{1,4})?\W{0,3}", re.I)
NUMBER_FIRST = re.compile(r"(\d{1,4})(?=\s|[^\W\d_])")
NUMBER_LAST = re.compile(r"(?<=\s)(?:(?:page|seite)\s+)?(\d{1,4})$", re.I)


class UnreadablePdf(ValueError):
    """A limit of this reader, named by a fixed token so the parent can say which one applied."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def edge_numbers(lines: list[str]) -> list[tuple]:
    """The numbers at a page's edges as (place, alone, line, span, value). The place is counted from the page's top (0, 1,
    2) or its foot (-1, -2, -3), so a line of a short page may have two."""
    filled = [index for index, line in enumerate(lines) if line.strip()]
    places = [*enumerate(filled[:EDGE_LINES]), *((-1 - at, index) for at, index in enumerate(filled[:-EDGE_LINES - 1:-1]))]
    found = []
    for place, index in places:
        line = lines[index].strip()
        if match := NUMBER_ALONE.fullmatch(line):
            found.append((place, True, index, match.span(), int(match[1])))
            continue
        for match in (NUMBER_FIRST.match(line), NUMBER_LAST.search(line)):
            if match:
                found.append((place, False, index, match.span(), int(match[1])))
    return found


def without_page_numbers(texts: list[str]) -> list[str]:
    """The pages' texts without their printed page numbers. Joined to the page's first sentence such a number reads as a
    figure of the source: "two-thirds of these" | "423" | "studies confirm" became a finding of 423 studies (2026-11-04).
    Any other number at a page's edge stays, such as a figure or a table's year: it does not rise by one from page to page
    at the same place. Per page only the offset (printed number less PDF page) most neighbours share counts. Measured on
    415 stored PDFs: about 13,500 numbers on 17,992 pages, among them a handful of footnotes' and no figure (D-290)."""
    pages = [text.splitlines() for text in texts]
    numbers = [edge_numbers(lines) for lines in pages]
    holders = {}
    for page, found in enumerate(numbers):
        for place, _, _, _, value in found:
            holders.setdefault((value - page, place), set()).add(page)
    needed = max(2, min(NUMBERED_PAGES, sum(1 for lines in pages if any(map(str.strip, lines))) - 1))

    def shared(offset, place, page):
        near = range(page - NEAR_PAGES, page + NEAR_PAGES + 1)
        return sum(1 for other in holders.get((offset, place), ()) if other != page and other in near)
    result = list(texts)
    for page, found in enumerate(numbers):
        # A number alone on its line may stand elsewhere than on the pages around (a chapter's first page has it at the
        # foot); one inside a line must stand where theirs does.
        votes = []
        for place, alone, index, span, value in found:
            offset = value - page
            count = (max(shared(offset, at, page) for at in range(-EDGE_LINES, EDGE_LINES)) if alone
                     else shared(offset, place, page))
            if count >= needed:
                votes.append((count, alone, offset, index, span))
        if not votes:
            continue
        _, alone, offset, index, span = max(votes, key=lambda vote: vote[:2])
        rows = {row[3]: row[4] for row in votes if row[1] and row[2] == offset} if alone else {index: span}
        for index, (start, end) in rows.items():
            line = pages[page][index].strip()
            pages[page][index] = (line[:start] + line[end:]).strip()
        result[page] = "\n".join(pages[page])
    return result


def extract_pdf(raw: bytes, *, book: bool = False) -> dict:
    from pypdf import PdfReader

    max_pages, max_text = (BOOK_PAGES, BOOK_TEXT) if book else (MAX_PAGES, MAX_TEXT)

    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted and not opens_without_password(reader):
        raise UnreadablePdf("encrypted")
    if len(reader.pages) > max_pages:
        raise UnreadablePdf("too_many_pages")
    texts, size = [], 0
    for page in reader.pages:
        # A lone surrogate from a broken font map must not poison the JSON or the files written from it.
        texts.append((page.extract_text() or "").encode("utf-8", "replace").decode("utf-8"))
        size += len(texts[-1])
        if size > max_text:
            raise UnreadablePdf("text_too_large")
    blocks = []
    coverage = {"pages_total": len(reader.pages), "pages_with_text": 0, "empty_pages": [],
                "suspected_image_pages": [], "suspected_table_pages": [], "suspected_equation_pages": [],
                "notes": ["Heuristic coverage only; table structure and equations have not been visually verified."]}
    for number, text in enumerate(without_page_numbers(texts), 1):
        if text.strip():
            coverage["pages_with_text"] += 1
        else:
            coverage["empty_pages"].append(number)
            coverage["suspected_image_pages"].append(number)
        if re.search(r"\b(table|tabelle)\s*\d|(?:\S+[ \t]{3,}){3}", text, re.I):
            coverage["suspected_table_pages"].append(number)
        if re.search(r"[=∑∫√]|\b(equation|gleichung)\s*\d", text, re.I):
            coverage["suspected_equation_pages"].append(number)
        blocks.append([text, number])
    metadata = {}
    if reader.metadata:
        metadata = {"title": str(reader.metadata.title or ""),
                    "authors": [str(reader.metadata.author)] if reader.metadata.author else []}
        # The document's own creation date (D:YYYYMMDD…), so a recency rule can see how old a PDF is.
        created = str(reader.metadata.get("/CreationDate") or "")
        if re.match(r"D:\d{8}", created):
            metadata["published_date"] = f"{created[2:6]}-{created[6:8]}-{created[8:10]}"
    metadata["extraction_coverage"] = coverage
    return {"metadata": metadata, "blocks": blocks}


def opens_without_password(reader) -> bool:
    """Public PDFs often carry only an owner password (print and copy restrictions); those open with the
    empty user password. A missing cipher backend or a real user password leaves the file unreadable."""
    try:
        return bool(reader.decrypt(""))
    except Exception:
        return False


def emit(payload: dict) -> None:
    # ASCII-only JSON on the raw byte stream. The pipe's text encoding is the console's (cp1252 on
    # Windows), which cannot represent the ligatures and symbols that page text routinely contains.
    sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=True).encode("ascii"))


def limit_memory() -> None:
    """End this process with a named limit once it uses more than MAX_MEMORY. The process watches itself: seen from
    the worker, the Python of a virtual environment on Windows is only a launcher, whose memory says nothing."""
    import psutil

    process = psutil.Process()

    def watch():
        while True:
            memory = process.memory_info()
            # Windows: the private memory asked for (vms there); elsewhere vms counts address space, so the resident one.
            if (memory.vms if os.name == "nt" else memory.rss) > MAX_MEMORY:
                emit({"error": UnreadablePdf.__name__, "reason": "too_much_memory"})
                sys.stdout.buffer.flush()
                os._exit(2)
            time.sleep(MEMORY_PAUSE)

    threading.Thread(target=watch, daemon=True).start()


def main() -> int:
    limit_memory()
    raw = sys.stdin.buffer.read()
    try:
        result = extract_pdf(raw, book="--book" in sys.argv[1:])
    except UnreadablePdf as exc:
        emit({"error": type(exc).__name__, "reason": exc.reason})
        return 2
    except Exception as exc:  # Any parser failure is one unreadable source, reported by class only.
        emit({"error": type(exc).__name__})
        return 2
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
