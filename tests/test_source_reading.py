"""How a source's bytes become text, a title and a date: charsets, a page's parts and blocks, what a PDF says about
itself, and what the import asks when an address does not answer (review 2026-12-23)."""
import gzip
import io
import json
import socket
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from podcast_automate import sources
from podcast_automate.errors import AppError
from podcast_automate.pdf_text import without_page_numbers
from podcast_automate.research_models import SourceCandidate, SourceDocument, SourceIndex, SourceSection
from podcast_automate.research_reader import SourceReader, counted_sections
from podcast_automate.sources import cited_documents, decoded, extract, import_source
from podcast_automate.storage import file_hash, write_json
from tests.test_research import SourceServer, epub, public

LONG = "Dies ist ein ordentlicher Absatz über Löhne, Ärzte und Bürger mit genug Text für einen eigenen Abschnitt. "
RUN = "run_20261223_120000_000000_abcdef12"


def candidate(url="https://example.org/paper", **fields):
    return SourceCandidate(**{"url": url, "title": "The title the search gave", "authors": [], "published_date": "",
                              "rationale": "Test", "primary_source": False, **fields})


def text_of(raw, content_type="text/html"):
    return [section.text for section in extract(raw, content_type, "https://example.org/a")[3]]


def page(body, head="<title>T</title>"):
    return f"<html><head>{head}</head><body>{body}</body></html>".encode()


def refused(status):
    return AppError(f"Quellenabruf fehlgeschlagen (HTTP {status}).", code="source_download_failed",
                    details={"http_status": status})


class CharsetTests(unittest.TestCase):
    def test_a_page_is_read_in_the_charset_it_names_itself(self):
        # 18 stored pages named iso-8859-1 in a <meta> tag only and lost 16,496 umlauts.
        for head in ('<meta charset="iso-8859-1">', "<meta charset=ISO-8859-15>",
                     '<meta http-equiv="Content-Type" content="text/html; charset=windows-1252">'):
            raw = page(f"<p>{LONG * 3}</p>", head + "<title>Löhne</title>").decode().encode("cp1252")
            with self.subTest(head):
                _, _, metadata, sections = extract(raw, "text/html", "https://example.org/a")
                self.assertEqual((metadata["title"], sections[0].text), ("Löhne", (LONG * 3).strip()))
        # Windows-1252 is the last guess, so a page in another charset shows that its own word is read.
        central = '<html><head><meta charset="iso-8859-2"></head><body>Žižek a Łódź</body></html>'
        self.assertEqual(decoded(central.encode("iso8859-2"), "text/html"), central)

    def test_the_bytes_decide_before_a_wrong_name_and_windows_1252_stands_for_latin_1(self):
        utf8, quotes = LONG.encode(), "„Löhne“ – sagte er…"
        self.assertEqual(decoded(utf8, "text/html; charset=iso-8859-1"), LONG, "UTF-8 under a wrong name")
        self.assertEqual(decoded(quotes.encode("cp1252"), "text/html; charset=iso-8859-1"), quotes)
        self.assertEqual(decoded(quotes.encode("cp1252"), "text/html; charset=utf-8"), quotes, "wrongly named UTF-8")
        self.assertEqual(decoded(LONG.encode("cp1252")), LONG, "named nowhere")
        self.assertEqual(decoded(utf8 + b"\xe4 end"), LONG + "\ufffd end", "one broken byte leaves UTF-8 as it is")
        self.assertEqual(decoded(LONG.encode("utf-16")), LONG)
        self.assertEqual(decoded("Žižek".encode("iso8859-2"), "text/html; charset=ISO-8859-2"), "Žižek")
        # A Python codec no page uses is no charset: punycode took minutes for a page of a few megabytes.
        self.assertEqual(decoded(b"abc-xyz", "text/html; charset=punycode"), "abc-xyz")

    def test_an_epub_chapter_is_read_in_the_charset_its_xml_declaration_names(self):
        chapter = f'<?xml version="1.0" encoding="iso-8859-1"?><html><body><p>{LONG * 3}</p></body></html>'
        self.assertEqual(text_of(epub(chapter.encode("latin-1")), "application/epub+zip"), [(LONG * 3).strip()])

    def test_bytes_that_are_no_text_are_refused(self):
        for case, raw in {"compressed": zlib.compress(LONG.encode() * 50),
                          "UTF-16 without its mark": LONG.encode("utf-16-le") * 5}.items():
            with self.subTest(case), self.assertRaises(AppError) as stopped:
                extract(raw, "text/html", "https://example.org/a")
            self.assertEqual((stopped.exception.code, str(stopped.exception)),
                             ("source_unreadable", "Binärdaten statt Quellentext."))


class PageTests(unittest.TestCase):
    def test_only_the_first_title_names_a_page(self):
        body = f"<svg><title>Search</title></svg><p>{LONG * 3}</p><svg><title>Close</title></svg>"
        self.assertEqual(extract(page(body, "<title>Wage and price</title>"), "text/html", "x")[2]["title"], "Wage and price")
        self.assertEqual(extract(page(body, ""), "text/html", "x")[2]["title"], "", "an icon's title is none")

    def test_a_jats_article_is_named_by_its_article_title(self):
        xml = ("<?xml version='1.0'?><article><front><journal-meta><journal-id>plosone</journal-id></journal-meta>"
               "<article-meta><title-group><article-title>Power and <italic>choice</italic></article-title></title-group>"
               f"</article-meta></front><body><sec><title>The <italic>first</italic> study</title><p>{LONG * 3}</p></sec></body>"
               "<back><ref><article-title>Another work</article-title></ref></back></article>").encode()
        # Known by its content too: a stored raw file is read again without the server's content type.
        for content_type in ("application/xml", "text/html"):
            with self.subTest(content_type):
                kind, _, metadata, sections = extract(xml, content_type, "x")
                self.assertEqual((kind, metadata["title"]), ("html", "Power and choice"))
                self.assertIn("The first study\n" + LONG.strip(), sections[0].text)
                self.assertNotIn("plosone", sections[0].text)

    def test_a_page_inside_a_form_is_read_and_a_small_form_is_not(self):
        paragraphs = "".join(f"<p>{n}. {LONG}</p>" for n in range(40))
        self.assertEqual(len(text_of(page(f'<form id="aspnetForm">{paragraphs}</form>'))), 40)
        self.assertNotIn("Newsletter", " ".join(text_of(page(
            paragraphs + "<form>Newsletter: your address here, please</form>"))))

    def test_teasers_do_not_stand_for_the_page_and_an_article_does(self):
        teasers = "".join(f"<article><h3>Teaser {n}</h3><p>Another text of this site, {n}.</p></article>" for n in range(9))
        body = "".join(f"<p>{n}. {LONG}</p>" for n in range(40))
        self.assertIn("39. Dies ist", " ".join(text_of(page(f"<div>{body}</div>{teasers}"))))
        comments = "<p>Kommentar eines Lesers, der lange schreibt und nichts belegt.</p>" * 400
        article = text_of(page(f"<article><header><h1>Der Titel</h1><p>Der Vorspann.</p></header>{body}</article>"
                               f"<div>{comments}</div>"))
        self.assertTrue(article[0].startswith("Der Titel\nDer Vorspann.\n0. Dies ist"), "the article's own header is its lead")
        self.assertNotIn("Kommentar", " ".join(article))

    def test_the_end_of_a_cut_paragraph_and_short_lines_are_kept(self):
        # A remainder below 30 characters was dropped: 209 paragraph ends in 87 stored pages.
        paragraph = ("wort " * 318).strip() + " und das stimmt nicht."
        self.assertTrue(1600 < len(paragraph) < 1630)
        self.assertEqual(text_of(page(f"<p>{paragraph}</p>")), [paragraph])
        long = " ".join(f"wort{n}" for n in range(700)) + "."
        self.assertEqual(" ".join(text_of(page(f"<p>{long}</p>"))), long)
        self.assertTrue(all(len(part) < 1630 for part in text_of(page(f"<p>{long}</p>"))))
        read = text_of(page(f"<h2>Zeittafel</h2><p>{LONG * 2}</p><ul><li>1923: Inflation</li><li>1948: Reform</li></ul>"
                            '<div><a href="/">Start</a></div>'))
        self.assertEqual(read, [f"Zeittafel\n{(LONG * 2).strip()}\n1923: Inflation\n1948: Reform"], "and a menu's link is no text")

    def test_cells_terms_and_raised_numbers_do_not_run_together(self):
        body = (f"<p>{LONG * 2}</p><table><tr><th>Jahr<th>Umsatz<tr><td>1998<td>12<tr><td>1999</td><td>45</td></table>"
                "<dl><dt>Zins</dt><dd>Preis des Geldes</dd></dl><h5>Quelle</h5>"
                "<p>Im Jahr 1998<sup>12</sup> waren es 10<sup><i>6</i></sup> Mark, am 1<sup>st</sup> Mai CO<sub>2</sub>.<br>"
                f"Neue Zeile. {LONG}</p>")
        read = "\n".join(text_of(page(body)))
        for expected in ("Jahr | Umsatz\n1998 | 12\n1999 | 45\nZins\nPreis des Geldes\nQuelle",
                         "1998^12 waren es 10^6 Mark, am 1st Mai CO2. Neue Zeile."):
            self.assertIn(expected, read)

    def test_a_page_without_text_is_told_apart_from_an_unreadable_file(self):
        with self.assertRaises(AppError) as empty:
            extract(page("<div id='root'></div><noscript>x</noscript>"), "text/html", "x")
        self.assertEqual((empty.exception.code, empty.exception.details), ("source_unreadable", {"empty_page": True}))


class RetrievalTests(unittest.TestCase):
    PAGE = page(f"<p>{LONG * 3}</p>")
    SEARCH = "https://api.openalex.org/works?search=The%20title%20the%20search%20gave&per_page=3"
    REPOSITORY = "https://repository.example/a.pdf"
    COPY = {"results": [{"title": "The title the search gave", "locations": [
        {"is_oa": True, "pdf_url": "https://[broken"}, {"is_oa": True, "pdf_url": REPOSITORY}]}]}
    COPIES = {SEARCH: (json.dumps(COPY).encode(), "", ""), REPOSITORY: (PAGE, "text/html", REPOSITORY)}

    def setUp(self):
        waiting = patch("podcast_automate.sources.time.sleep")
        self.waits = waiting.start()
        self.addCleanup(waiting.stop)

    def imported(self, url, answers):
        """Import ``url`` while ``download`` answers from ``answers`` (a list answers in turn); the document or the
        error, and the addresses asked."""
        asked = []

        def fetch(address, headers=None):
            asked.append(address)
            answer = answers.get(address, refused(404))
            answer = answer.pop(0) if isinstance(answer, list) else answer
            if isinstance(answer, Exception):
                raise answer
            return answer
        with tempfile.TemporaryDirectory() as temporary, patch("podcast_automate.sources.download", side_effect=fetch), \
                patch.dict("os.environ", {"PLA_UNPAYWALL_EMAIL": "", "PLA_CORE_API_KEY": ""}):
            try:
                return import_source(candidate(url), Path(temporary), RUN)[0], asked
            except AppError as exc:
                return exc, asked

    def test_a_busy_server_is_asked_once_more_and_then_the_free_copies(self):
        url = "https://example.org/busy"
        document, asked = self.imported(url, {url: [refused(503), (self.PAGE, "text/html", url)]})
        self.assertEqual((document.final_url, asked), (url, [url, url]))
        self.waits.assert_called_once_with(sources.BUSY_WAIT_SECONDS)
        copied, _ = self.imported(url, {url: refused(429), **self.COPIES})
        self.assertEqual(copied.final_url, self.REPOSITORY, "and a malformed copy address is passed over")
        # A server that wants fewer requests decided for itself; one that keeps failing does not answer (D-197).
        for status, archive in ((429, False), (500, True)):
            error, asked = self.imported(url, {url: refused(status)})
            self.assertEqual((error.details, any("archive.org" in address for address in asked)),
                             ({"http_status": status}, archive))

    def test_a_name_that_is_gone_asks_the_free_copies_and_the_archive(self):
        url = "https://gone.example/page"
        with patch("podcast_automate.sources.socket.getaddrinfo", side_effect=socket.gaierror("no such host")), \
                self.assertRaises(AppError) as failed:
            sources.download(url)
        self.assertEqual(failed.exception.details, {"network_error": "gaierror"})
        _, asked = self.imported(url, {url: failed.exception})
        self.assertLessEqual({"api.openalex.org", "archive.org"}, {address.split("/")[2] for address in asked})
        with patch("podcast_automate.sources.socket.getaddrinfo", side_effect=UnicodeError("label empty")), \
                self.assertRaises(AppError) as impossible:
            sources.resolve("a..b")
        self.assertEqual(impossible.exception.details, {"network_error": "UnicodeError"})

    def test_a_page_without_text_asks_the_copies_and_else_counts_as_refused(self):
        url = "https://example.org/app"
        empty = (page("<div id='root'></div>"), "text/html", url)
        error, asked = self.imported(url, {url: empty})
        self.assertEqual((error.code, error.details), ("source_access_blocked", {"empty_page": True}), "the editor's list shows it")
        self.assertIn(self.SEARCH, asked)
        copied, _ = self.imported(url, {url: empty, **self.COPIES})
        self.assertEqual((copied.url, copied.final_url), (url, self.REPOSITORY))
        with tempfile.TemporaryDirectory() as temporary, self.assertRaises(AppError) as local:
            saved = Path(temporary) / "saved.html"
            saved.write_bytes(empty[0])
            import_source(candidate(str(saved)), Path(temporary), RUN, local=saved)
        self.assertEqual(local.exception.code, "source_unreadable", "a file of the editor's refused nobody")

    def test_the_doi_in_an_address_ends_before_the_view_and_an_unknown_one_falls_back_to_the_title(self):
        for url, doi in {
                "https://www.degruyter.com/document/doi/10.1515/zfw-2012-0002/html": "10.1515/zfw-2012-0002",
                "https://www.emerald.com/insight/content/doi/10.1108/IJSE-01-2015-0001/full/html": "10.1108/IJSE-01-2015-0001",
                "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0000308&type=printable":
                    "10.1371/journal.pone.0000308",
                "https://www.biorxiv.org/content/10.1101/2020.01.02.893123v2.full.pdf": "10.1101/2020.01.02.893123",
                "https://onlinelibrary.wiley.com/doi/10.1111/j.1468-0297.2009.02292.x/epdf": "10.1111/j.1468-0297.2009.02292.x",
                "https://doi.org/10.1002/(SICI)1099-0984(199901)29:1": "10.1002/(SICI)1099-0984(199901)29:1"}.items():
            with self.subTest(url):
                self.assertEqual(sources.work_doi(candidate(url)), doi)
        url = "https://publisher.example/doi/10.1234/wrong-suffix/x1"
        copied, _ = self.imported(url, {url: refused(403), **self.COPIES})
        self.assertEqual(copied.final_url, self.REPOSITORY)


class DownloadTests(unittest.TestCase):
    @staticmethod
    def answer(body, *headers):
        return b"\r\n".join([b"HTTP/1.1 200 OK", b"Content-Type: text/html", b"Content-Length: %d" % len(body),
                             *headers]) + b"\r\n\r\n" + body

    def test_an_address_with_an_umlaut_or_a_space_is_asked(self):
        # urllib refused it before asking, so every address a search gave as it reads was lost.
        for url, line in {"http://de.wikipedia.org/wiki/Währungsreform": "GET /wiki/W%C3%A4hrungsreform ",
                          "http://example.org/a file.pdf?q=ü&x=1": "GET /a%20file.pdf?q=%C3%BC&x=1 ",
                          "http://example.org/a%20b(c)?q=%C3%BC": "GET /a%20b(c)?q=%C3%BC "}.items():
            with self.subTest(url), public("8.8.8.8"), SourceServer(self.answer(b"hello")) as server:
                self.assertEqual(sources.download(url)[0], b"hello")
                self.assertTrue(server.requests[0].startswith(line), server.requests[0][:80])
            # The source's identity stays the address as the search gave it, so stored ids hold.
            self.assertEqual(sources.canonical_url(url), url)

    def test_a_compressed_body_is_unpacked_within_the_size_limit(self):
        body = LONG.encode() * 20
        bare = zlib.compressobj(wbits=-15)
        for case, packed, headers in (("gzip", gzip.compress(body), [b"Content-Encoding: gzip"]),
                                      ("deflate", zlib.compress(body), [b"Content-Encoding: deflate"]),
                                      ("bare deflate", bare.compress(body) + bare.flush(), [b"Content-Encoding: deflate"]),
                                      ("gzip without a word", gzip.compress(body), [])):
            with self.subTest(case), public("8.8.8.8"), SourceServer(self.answer(packed, *headers)):
                self.assertEqual(sources.download("http://example.org/a")[0], body)
        for case, packed, encoding, code in (
                ("an unknown encoding", b"xyz", b"br", "source_download_failed"),
                ("a damaged body", b"\x1f\x8b\x08 no gzip at all", b"gzip", "source_download_failed"),
                ("a body cut short", gzip.compress(body)[:40], b"gzip", "source_download_failed"),
                ("a bomb", gzip.compress(b"\0" * (sources.MAX_BYTES + 1)), b"gzip", "source_too_large")):
            with self.subTest(case), public("8.8.8.8"), \
                    SourceServer(self.answer(packed, b"Content-Encoding: " + encoding)), self.assertRaises(AppError) as failed:
                sources.download("http://example.org/a")
            self.assertEqual(failed.exception.code, code)

    def test_a_server_that_never_finishes_its_headers_is_given_up(self):
        def drip(sock, release):
            sock.sendall(b"HTTP/1.1 200 OK\r\n")
            while not release.wait(.02):
                sock.sendall(b"X")
        with public("8.8.8.8"), SourceServer(drip), patch("podcast_automate.sources.OPEN_SECONDS", .3), \
                self.assertRaises(AppError) as stopped:
            sources.download("http://example.org/a")
        self.assertEqual((stopped.exception.code, stopped.exception.details),
                         ("source_download_failed", {"network_error": "TimeoutError"}))

    def test_a_malformed_copy_address_leaves_the_next_copy(self):
        def answer(url):
            if url == "https://example.org/paper":
                raise refused(403)
            sources.canonical_url(url)
            return page(f"<p>{LONG * 3}</p>"), "text/html", url
        copies = (("Service", lambda candidate, doi: ["http://[x", "https://copy.example/a"]),)
        with tempfile.TemporaryDirectory() as root, patch("podcast_automate.sources.download", side_effect=answer), \
                patch("podcast_automate.sources.COPY_SERVICES", copies):
            document = import_source(candidate(), Path(root), RUN)[0]
        self.assertEqual(document.sections[0].text, (LONG * 3).strip())

    def test_only_an_address_on_the_public_internet_is_connected(self):
        for address in ("8.8.8.8", "2606:4700::1111", "64:ff9b::808:808"):
            self.assertTrue(sources.public_address(address), address)
        for address in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "224.0.0.1", "::1", "::127.0.0.1",
                        "::192.168.0.1", "::ffff:192.168.0.1", "64:ff9b::c0a8:1", "64:ff9b::7f00:1", "fec0::1", "fe80::1",
                        "ff02::1", "fc00::1"):
            self.assertFalse(sources.public_address(address), address)


class ReaderTests(unittest.TestCase):
    def test_a_grown_index_counts_only_its_new_sources_and_finds_the_same(self):
        def source(name, text):
            return SourceDocument(id=f"src_{name}", type="html", title=name, authors=[], published_date="", url="", final_url="",
                                  imported_at="2026-12-23", reliability_note="", uncertainties=[], raw_path="", raw_hash="",
                                  text_hash=sources.text_hash([SourceSection(id="s1", text=text)]),
                                  sections=[SourceSection(id="s1", text=text)])
        first, second = source("first", LONG), source("second", "Preise stiegen, Löhne nicht.")
        before = SourceReader(SourceIndex(sources=[first], failures=[]))
        # The same source with another text (an upload with a corrected file) is counted anew.
        for grown, new in (([first, second], ["src_second"]), ([source("first", "Preise."), second], ["src_first", "src_second"])):
            index = SourceIndex(sources=grown, failures=[])
            with patch("podcast_automate.research_reader.counted_sections", side_effect=counted_sections) as counted:
                reader = SourceReader(index, before)
            self.assertEqual([call.args[0].id for call in counted.call_args_list], new)
            for query in ("Löhne", "Preise"):
                self.assertEqual(reader.search(query), SourceReader(index).search(query))


def numbered_pdf(pages):
    """A PDF whose page N shows the lines of ``pages[N]`` one below the other."""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for lines in pages:
        sheet = writer.add_blank_page(width=612, height=792)
        sheet[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(("BT /F1 12 Tf 14 TL 30 700 Td " + " ".join(f"({line}) Tj T*" for line in lines) + " ET").encode())
        sheet[NameObject("/Contents")] = stream
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class PageNumberTests(unittest.TestCase):
    """A printed page number is no part of the text (D-290)."""
    BODY = "Robust systems share most of these principles, and the authors describe each of them at length here."

    def test_a_page_number_does_not_become_a_figure_of_the_next_sentence(self):
        # The lecture behind the finding of "423 studies": the page before ends "two-thirds of these".
        starts = ["The nested rules follow.", "Moving up a level in generality.", "studies confirm that robust systems last.",
                  "allocation. The prediction was different.", "design than the zero level predicted."]
        raw = numbered_pdf([[str(421 + at), start, self.BODY] for at, start in enumerate(starts)])
        sections = extract(raw, "application/pdf", "lecture.pdf")[3]
        self.assertEqual([(section.page, section.text) for section in sections],
                         [(at, f"{start} {self.BODY}") for at, start in enumerate(starts, 1)])

    def test_running_heads_and_feet_lose_only_the_number(self):
        def shown(edges, top=True):
            pages = without_page_numbers(["\n".join([edge, self.BODY] if top else [self.BODY, edge]) for edge in edges])
            return [page.split("\n")[0 if top else -1] for page in pages]
        for edges, left in (
                (["58 Jane Doe", "On Wages 59", "60 Jane Doe", "On Wages 61", "62 Jane Doe"],
                 ["Jane Doe", "On Wages", "Jane Doe", "On Wages", "Jane Doe"]),
                (["1343Wealth", "1344 Wealth", "1345Wealth", "1346 Wealth"], ["Wealth"] * 4),
                (["Page 7 of 90", "Page 8 of 90", "Page 9 of 90", "Page 10 of 90"], [""] * 4),
                (["- 3 -", "- 4 -", "- 5 -", "- 6 -"], [""] * 4)):
            for top in (True, False):
                with self.subTest(edges[0], top=top):
                    self.assertEqual(shown(edges, top), left)

    def test_a_chapters_first_page_may_have_its_number_at_the_foot(self):
        pages = [f"{number}\n{self.BODY}" for number in range(30, 38)]
        pages[4] = f"A new chapter\n{self.BODY}\n34"
        self.assertEqual(without_page_numbers(pages)[4], f"A new chapter\n{self.BODY}\n")

    def test_every_other_number_at_a_pages_edge_stays(self):
        figures = ["423 studies confirm it.", "Of the towns, 17", "1984 was a dry year.", "12 of them left.", "Table 3"]
        beside = [f"{line}\n{self.BODY}\n{at}" for at, line in enumerate(figures, 1)]
        self.assertEqual(without_page_numbers(beside), [f"{line}\n{self.BODY}\n" for line in figures])
        for kind, pages in (
                ("figures without page numbers", [f"{line}\n{self.BODY}" for line in figures]),
                ("a table's years on every page", [f"2021\n2022\n2023\n{self.BODY}"] * 6),
                ("two pages are no series", [f"7\n{self.BODY}", f"8\n{self.BODY}"]),
                ("no text at all", ["", "", ""])):
            with self.subTest(kind):
                self.assertEqual(without_page_numbers(pages), pages)


class DescriptionTests(unittest.TestCase):
    """What names a source in a kit, in the show notes and in a prompt."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def pdf(self, url, metadata, **fields):
        read = {"metadata": metadata, "blocks": [[LONG * 3, 1]]}
        with patch("podcast_automate.sources.extract_pdf_isolated", return_value=read):
            return import_source(candidate(url, **fields), self.root, RUN,
                                 downloaded=(b"%PDF-1.4 " + url.encode(), "application/pdf", url))[0]

    def test_a_pdf_is_named_as_the_search_named_it_and_its_own_fields_fill_the_gaps(self):
        # 76 of 399 stored web PDFs were named by a file name or „untitled“, 122 of 413 dated by the day of a scan.
        junk = {"title": "Microsoft Word - wp4711_final.doc", "authors": ["jsmith"], "published_date": "2009-02-03"}
        named = self.pdf("https://example.org/a.pdf", junk, authors=["Jane Doe"], published_date="1987")
        self.assertEqual((named.title, named.authors, named.published_date, named.date_basis),
                         ("The title the search gave", ["Jane Doe"], "1987", "search_result"))
        # A seed address has no title of its own; the file's counts when it is one.
        seed = self.pdf("https://example.org/b.pdf", {**junk, "title": "Microsoft Word - Wages and Prices"},
                        title="https://example.org/b.pdf")
        self.assertEqual((seed.title, seed.authors, seed.published_date, seed.date_basis),
                         ("Wages and Prices", ["jsmith"], "2009-02-03", "document"))
        nameless = self.pdf("https://example.org/c.pdf", junk, title="https://example.org/c.pdf")
        self.assertEqual(nameless.title, "https://example.org/c.pdf")

    def test_what_is_no_title(self):
        for title in ("untitled", "Untitled.", "wp4711_final.doc", "Microsoft Word - a.docx", "bsb00000442_00156", "4711",
                      "https://example.org/x", "doi:10.1038/s41586", "PII: S0014", "s41586-020-2649-2", "", None, 5):
            self.assertEqual(sources.stated_title(title), "", title)
        for title in ("Debt", "1984: A Novel", "Wages (2nd ed.)", "Geld"):
            self.assertEqual(sources.stated_title(title), title)

    def stored(self, name, raw, **fields):
        """A document as an older parser left it."""
        path = self.root / "sources/raw" / RUN / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        document = SourceDocument(**{
            "id": path.stem, "extraction_version": "sources.v2-fonts", "type": "pdf" if name.endswith(".pdf") else "html",
            "title": "untitled", "authors": [], "published_date": "", "imported_at": "x", "url": f"https://example.org/{name}",
            "final_url": f"https://example.org/{name}", "reliability_note": "x", "uncertainties": [],
            "raw_path": path.relative_to(self.root).as_posix(), "raw_hash": file_hash(path), "text_hash": "t",
            "sections": [{"id": "sec_old", "text": "Der alte Text."}], **fields})
        write_json(self.root / "sources/processed" / RUN / f"{path.stem}.json", document.model_dump(mode="json"))
        return document

    def test_an_older_document_is_shown_with_the_searchs_name_and_a_pages_own_title(self):
        scan = self.stored("src_scan.pdf", b"%PDF-1.4 a", authors=["Owner"], published_date="2011-04-05", date_basis="document")
        dated = self.stored("src_dated.pdf", b"%PDF-1.4 b", title="A real title", published_date="2011-04-05",
                            date_basis="document")
        german = page(f"<p>{LONG * 3}</p>", "<title>Löhne im Kaiserreich</title><meta charset='iso-8859-1'>")
        web = self.stored("src_web.html", german.decode().encode("cp1252"), title="L\ufffdhne im KaiserreichSearchClose",
                          published_date="1999", date_basis="document")
        work = self.stored("src_work.pdf", b"%PDF-1.4 c", title="Weber: Ethik (1905)", citation="Weber: Ethik (1905)",
                           url="", final_url="")
        found = candidate("https://example.org/src_scan.pdf", title="Wages and Prices", authors=["Jane Doe"],
                          published_date="1987")
        # The searches' candidates: the whole research's, and a supplement's, whose file wraps them in a checkpoint.
        write_json(self.root / "runs" / RUN / "discovery.json",
                   {"candidates": [{**found.model_dump(), "title": found.url, "published_date": ""}, "x"]})
        write_json(self.root / "runs" / RUN / "teaching/ep_001/supplement/discovery.json",
                   {"value": {"candidates": [found.model_dump()]}})
        before = {path: file_hash(path) for path in self.root.rglob("*") if path.is_file()}
        shown = cited_documents(self.root, [scan, dated, web, work])
        self.assertEqual([(d.title, d.authors, d.published_date, d.date_basis) for d in shown], [
            ("Wages and Prices", ["Jane Doe"], "1987", "search_result"),
            ("A real title", [], "", "unknown"),
            ("Löhne im Kaiserreich", [], "1999", "document"),
            ("Weber: Ethik (1905)", [], "", "unknown")])
        self.assertEqual([d.sections for d in shown], [d.sections for d in (scan, dated, web, work)])
        self.assertIs(shown[3], work)
        self.assertEqual(cited_documents(self.root, shown), shown, "naming twice changes nothing more")
        self.assertEqual({path: file_hash(path) for path in self.root.rglob("*") if path.is_file()}, before,
                         "and nothing is written")

    def test_a_librarys_document_of_an_older_parser_stays_and_is_read_anew_when_picked(self):
        """Until 2026-12-23 load_library dropped it: each new parser would have emptied every starting library, and the
        sections a finished script cites from its library would have had no document."""
        raw = page(f"<p>{LONG * 3}</p>", "<title>Löhne</title>")
        old = self.stored("src_web.html", raw, title="LöhneSearchClose", reliability_note="Open-access copy of the same work.")
        library = sources.load_library(self.root, RUN)
        self.assertEqual(library["https://example.org/src_web.html"].sections[0].id, "sec_old")
        self.assertEqual([row["title"] for row in sources.library_view(library, root=self.root)], ["Löhne"])
        picked = candidate(old.url, title="LöhneSearchClose", source_type="study")
        with patch("podcast_automate.sources.download", side_effect=AssertionError("no download")):
            adopted, processed = import_source(picked, self.root, "run_new", library=library)
        self.assertEqual((adopted.extraction_version, adopted.title, adopted.sections[0].text, adopted.source_type,
                          adopted.reliability_note),
                         (sources.EXTRACTION_VERSION, "Löhne", (LONG * 3).strip(), "study",
                          "Open-access copy of the same work."))
        self.assertEqual((adopted.id, adopted.raw_hash, adopted.text_hash),
                         ("src_web", old.raw_hash, sources.text_hash(adopted.sections)))
        self.assertEqual(SourceDocument.model_validate_json(processed.read_text(encoding="utf-8")), adopted)
        # One today's parser refuses is fetched like any other address; one whose raw file changed never joins.
        self.stored("src_check.html", page("<p>Just a moment...</p>"))
        library = sources.load_library(self.root, RUN)
        url = "https://example.org/src_check.html"
        with patch("podcast_automate.sources.download", return_value=(raw, "text/html", url)) as download:
            fetched, _ = import_source(candidate(url), self.root, "run_new", library=library)
        self.assertEqual((download.call_count, fetched.sections[0].text), (1, (LONG * 3).strip()))
        (self.root / old.raw_path).write_bytes(raw + b" ")
        self.assertNotIn(old.url, sources.load_library(self.root, RUN))
