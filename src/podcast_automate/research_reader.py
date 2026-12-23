"""Read-only, source-index-backed tools. No arbitrary paths, shell or model tools."""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from .errors import AppError
from .research_models import is_idea
from .research_retrieval import terms


def is_reference_list(text):
    """A bibliography or a list of links: it names where answers are, it does not hold one."""
    return len(re.findall(r"https?://", text)) >= 3 or bool(
        re.match(r"\s*(references|bibliography|literaturverzeichnis)\b", text, re.I))


def compact(text):
    return "".join(terms(text))


def source_catalog(index):
    return [{"id": s.id, "title": s.title, "url": s.final_url, "sections": len(s.sections),
             "extraction_coverage": s.extraction_coverage.model_dump() if s.extraction_coverage else None,
             "role": "user_material" if is_idea(s) else "retrieved_source",
             **source_facts(s)} for s in index.sources]


def source_facts(source):
    """A source's type, authors and date as the models see them; nothing for a source recorded before types."""
    facts = {}
    if source.source_type != "unknown":
        facts["type"] = source.source_type
    if source.published_date:
        facts["published"] = source.published_date + ("" if source.date_basis == "document" else " (search result)")
    return facts


def counted_sections(source):
    """The words of each section of a source, counted, and its text without separators; the costly part of a reader."""
    return [(Counter(words), "".join(words)) for words in (terms(section.text) for section in source.sections)]


class SourceReader:
    """``previous``, the reader of an earlier state of the index, lends the counts of every source whose text is the
    same: a search that adds two documents then costs those two, not the whole corpus (20 s for the largest)."""

    def __init__(self, index, previous=None):
        self.index = index
        self.sources = {s.id: s for s in index.sources}
        earlier = previous.counted if previous is not None else {}
        self.counted = {}
        for source in index.sources:
            text = (source.text_hash, source.extraction_version, len(source.sections))
            known = earlier.get(source.id)
            self.counted[source.id] = known if known and known[0] == text else (text, counted_sections(source))
        self.entries = [(source, n, section, self.counted[source.id][1][n][0])
                        for source in index.sources for n, section in enumerate(source.sections)]
        self.lookup = {f"{source.id}#{section.id}": (source, n, section) for source, n, section, _ in self.entries}
        self.term_counts = {f"{source.id}#{section.id}": counts for source, _, section, counts in self.entries}
        self.compacted = {ref: self.counted[source.id][1][n][1] for ref, (source, n, _) in self.lookup.items()}
        self.title_words = {s.id: set(terms(s.title)) for s in index.sources}
        self.frequency = Counter(word for *_, counts in self.entries for word in counts)
        self.average = sum(sum(c.values()) for *_, c in self.entries) / max(1, len(self.entries)) or 1

    def search(self, query, *, key_terms=(), source_id="", offset=0, include_notes=False, limit=12):
        if source_id and source_id not in self.sources:
            raise AppError("Unbekannte Quelle beim Nachlesen.", code="invalid_reader_request", status="blocked")
        # Web operators and URLs are not useful content terms within a document.
        query = re.sub(r"(?:https?://|site:)\S+", " ", query)
        words = set(terms(query))
        prefixes = {w[:6] for w in words if len(w) >= 7 and w not in self.frequency}
        words.update(w for w in self.frequency if len(w) >= 6 and w[:6] in prefixes)
        phrases = [value for term in key_terms if (value := compact(term))]
        ranked = []
        for source, position, section, counts in self.entries:
            if source_id and source.id != source_id:
                continue
            if not include_notes and is_idea(source):
                continue
            matched = words & counts.keys()
            phrase_hits = sum(term in self.compacted[f"{source.id}#{section.id}"] for term in phrases)
            if not matched and not phrase_hits:
                continue
            length = sum(counts.values())
            score = sum(math.log(1 + (len(self.entries) - self.frequency[w] + .5) / (self.frequency[w] + .5)) *
                        counts[w] * 2.2 / (counts[w] + 1.2 * (.25 + .75 * length / self.average)) for w in matched)
            # Whole-document names are selectors, not evidence that a paragraph answers the question.
            title_words = self.title_words[source.id]
            content_hits = len(matched - title_words)
            ranked.append((not is_reference_list(section.text), phrase_hits, content_hits, score, source, position, section))
        ranked.sort(key=lambda row: (-row[0], -row[1], -row[2], -row[3], row[4].id, row[5]))
        # Show alternatives across sources before additional passages from one source.
        # Pagination retains ALL candidates, so a reader can examine rank 27 and beyond.
        primary, overflow, counts = [], [], Counter()
        for row in ranked:
            sid = row[4].id
            (primary if counts[sid] < 3 else overflow).append(row)
            counts[sid] += 1
        ranked = primary + overflow
        selected = ranked[offset:offset + limit]
        return {"query": query, "source_id": source_id, "offset": offset, "total": len(ranked),
                "next_offset": offset + len(selected) if offset + len(selected) < len(ranked) else None,
                "candidates": [{"reference": f"{s.id}#{sec.id}", "title": s.title, "page": sec.page,
                                "role": "user_material" if is_idea(s) else "retrieved_source",
                                "key_term_matches": phrase_hits, "reference_list": not substantive,
                                "preview": sec.text[:1000]} for substantive, phrase_hits, _, _, s, _, sec in selected]}

    def exact_matches(self, reference, tokens):
        """How many of ``tokens`` occur as whole tokens in the section.

        ``search`` credits a key term when it appears inside a longer word ("rule" in
        "overruled"), which is right for ranking and wrong for a threshold. The corpus probe
        uses this count instead.
        """
        counts = self.term_counts.get(reference)
        return sum(1 for token in set(tokens) if counts and token in counts)

    def read(self, windows, *, max_chars=36_000):
        """The requested sections and their neighbours within ``max_chars`` (None: no limit); the rest is deferred."""
        chosen, deferred, used = {}, [], 0
        # Read the requested passage before its neighbors. A large earlier window
        # must not silently displace the actual target of a later request.
        ordered = []
        for window in windows:
            if window.reference not in self.lookup:
                raise AppError("Angeforderter Textabschnitt existiert nicht.", code="invalid_reader_request", status="blocked")
            source, position, section = self.lookup[window.reference]
            ordered.append((source, section))
        for window in windows:
            source, position, _ = self.lookup[window.reference]
            ordered.extend((source, source.sections[n]) for n in range(max(0, position-window.before),
                           min(len(source.sections), position+window.after+1)) if n != position)
        for source, section in ordered:
            ref = f"{source.id}#{section.id}"
            if ref in chosen:
                continue
            if max_chars is not None and used + len(section.text) > max_chars:
                deferred.append(ref)
                continue
            chosen[ref] = (source, section)
            used += len(section.text)
        by_source = defaultdict(list)
        for ref, (source, section) in chosen.items():
            by_source[source.id].append({"reference": ref, "text": section.text, "page": section.page})
        # ``citation`` only for a work the editor provided: it has no address, and without it the evidence check took
        # the published work for the editor's notes (research_evidence.user_notes, 2026-10-02).
        context = [{"source_id": sid, "title": self.sources[sid].title, "url": self.sources[sid].final_url,
                    **({"citation": self.sources[sid].citation} if self.sources[sid].citation else {}),
                    **source_facts(self.sources[sid]), "text_hash": self.sources[sid].text_hash,
                    "extraction_coverage": self.sources[sid].extraction_coverage.model_dump() if self.sources[sid].extraction_coverage else None,
                    "reliability_note": self.sources[sid].reliability_note, "uncertainties": self.sources[sid].uncertainties,
                    "total_sections": len(self.sources[sid].sections), "sections": sections}
                   for sid, sections in by_source.items()]
        return {"context": context, "deferred": list(dict.fromkeys(deferred)), "characters": used}
