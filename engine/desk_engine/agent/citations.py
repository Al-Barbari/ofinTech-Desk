"""Each citation held to its own passage (#108).

The figure check (``figures.py``) verifies a figure when it appears in *any* tool result, so "The covenant is 3.5x
[2]" passes when 3.5x is in passage 4 and passage 2 is about something else. A citation claims more than that: the
figure is in the passage it names. This check reads every sentence that cites ``[n]`` and looks for its figures,
amounts and dates in passage ``n`` with the figure check's own matching, so the tolerances are the same. It reports:

* ``not_in_passage``  -- a figure or date cited to passages that do not hold it, with the passage that does when one
                         does (``found_in``);
* ``no_such_passage`` -- a citation to a number no passage was returned under.

No model is called, and an answer without citations is not looked at. Whether a sentence without figures is
supported by its passage is a judgement for a model, and out of scope here.
"""

from __future__ import annotations

import re
from typing import Any

from .figures import matches, parse

# [2], [2, 3] or [2،3] (the Arabic comma); the figure check masks the plain form, and bare numbers under 100 are never
# figures in an answer, so the numbers inside a citation are not read as figures either way
_CITATION = re.compile(r"\[(\d+(?:\s*[,،]\s*\d+)*)\]")
# A sentence ends at . ! ? or ؟ before a space or the end, or at a line break. Citations written just after the full
# stop ("... 3.5x. [2]") still belong to the sentence before them. "3.5" is not an end: no space follows the point.
_SENTENCE_END = re.compile(r"[.!?؟]+(?=\s|$)(?:\s*\[\d+(?:\s*[,،]\s*\d+)*\])*|\n+")
# The passages of a search_documents result: "[n] name, page p" on a line of its own, then the passage's text
_PASSAGE = re.compile(r"(?m)^\[(\d+)\] ")

_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), start=1)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATES = re.compile(
    r"\b(?P<iso>(?P<iy>\d{4})-(?P<im>\d{2})(?:-(?P<id>\d{2}))?)\b"
    r"|\b(?P<num>(?P<a>\d{1,2})/(?P<b>\d{1,2})/(?P<ny>\d{4}))\b"
    r"|\b(?P<dmy>(?P<dd>\d{1,2})\s+" + _MONTH.replace("(", "(?P<dm>", 1) + r",?\s+(?P<dy>\d{4}))\b"
    r"|\b(?P<mdy>" + _MONTH.replace("(", "(?P<mm>", 1) + r"\s+(?P<md>\d{1,2}),?\s+(?P<my>\d{4}))\b",
    re.I)


def _day(y: int, m: int, d: int | None) -> str | None:
    if not 1 <= m <= 12 or (d is not None and not 1 <= d <= 31):
        return None
    return f"{y:04d}-{m:02d}" + (f"-{d:02d}" if d is not None else "")


def dates(text: str) -> list[tuple[str, frozenset[str]]]:
    """The dates in a text, each with the calendar days it can mean. "03/04/2026" is the 3rd of April or the 4th of
    March depending on the country, so it matches either; "2026-10" is a month and matches only that month."""
    out: list[tuple[str, frozenset[str]]] = []
    for m in _DATES.finditer(text or ""):
        if m.group("iso"):
            keys = {_day(int(m.group("iy")), int(m.group("im")), int(m.group("id")) if m.group("id") else None)}
        elif m.group("num"):
            a, b, y = int(m.group("a")), int(m.group("b")), int(m.group("ny"))
            keys = {_day(y, b, a), _day(y, a, b)}
        elif m.group("dmy"):
            keys = {_day(int(m.group("dy")), _MONTHS[m.group("dm")[:3].lower()], int(m.group("dd")))}
        else:
            keys = {_day(int(m.group("my")), _MONTHS[m.group("mm")[:3].lower()], int(m.group("md")))}
        keys.discard(None)
        if keys:
            out.append((m.group(0), frozenset(k for k in keys if k)))
    return out


def passages(search_results: list[str]) -> dict[int, list[str]]:
    """Passage number -> the text of each passage returned under it, from the results of ``search_documents``. The
    numbering restarts with every search, so two searches can each return a passage [1]: a citation holds when any
    of them has the figure."""
    out: dict[int, list[str]] = {}
    for text in search_results:
        parts = _PASSAGE.split(text or "")
        for n, body in zip(parts[1::2], parts[2::2]):
            out.setdefault(int(n), []).append(body)
    return out


def _sentences(text: str) -> list[str]:
    out, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        out.append(text[start:m.end()])
        start = m.end()
    out.append(text[start:])
    return [s for s in out if s.strip()]


def _cited(sentence: str) -> list[int]:
    return list(dict.fromkeys(int(n) for c in _CITATION.findall(sentence) for n in re.split(r"[,،]", c)))


def check(answer: str, cited_passages: dict[int, list[str]], *, exempt: set[str] | frozenset[str] = frozenset()
          ) -> list[dict[str, Any]]:
    """The citations of an answer that its passages do not bear out, in the order they appear (at most 20).

    ``exempt`` holds figures (as written) that do not have to be in the passage: the user's own figures and figures
    the figure check recomputed from others ("180 a night [1], so 900 for five nights")."""
    figures_in = {n: [f for t in texts for f in parse(t, evidence=True)] for n, texts in cited_passages.items()}
    dates_in = {n: set().union(*(k for t in texts for _, k in dates(t))) for n, texts in cited_passages.items()}
    issues: list[dict[str, Any]] = []
    missing: set[int] = set()
    for sentence in _sentences(answer or ""):
        cites = _cited(sentence)
        if not cites:
            continue
        for n in cites:
            if n not in cited_passages and n not in missing:
                missing.add(n)
                issues.append({"problem": "no_such_passage", "citation": n})
        held = [n for n in cites if n in cited_passages]
        if not held:
            continue
        for f in parse(sentence):
            if f.raw in exempt or any(matches(f, e) for n in held for e in figures_in[n]):
                continue
            elsewhere = next((n for n in sorted(figures_in) if n not in held
                              and any(matches(f, e) for e in figures_in[n])), None)
            issues.append({"problem": "not_in_passage", "figure": f.raw, "cited": held, "found_in": elsewhere})
        for raw, keys in dates(sentence):
            if any(keys & dates_in[n] for n in held):
                continue
            elsewhere = next((n for n in sorted(dates_in) if n not in held and keys & dates_in[n]), None)
            issues.append({"problem": "not_in_passage", "figure": raw, "cited": held, "found_in": elsewhere})
    return issues[:20]
