"""Image-to-question association.

The segmenter records *where* each extracted image appeared in the reading
order (inside a question or question part, between two alternatives, or
before a question started). This module then decides which question or part
the image belongs to, using several independent signals:

  1. Figure captions ("Figure 13a.", "Fig. 15(a)") detected under/over the
     image, matched against explicit figure references in the question text
     ("shown in figure 13a").                                      -> high
  2. A question part that refers to exactly one figure and contains exactly
     one uncaptioned image on the same page.                        -> high
  3. Layout alone: the image lies inside a question's text on the same page
     (between its start and the next question/part boundary).       -> medium
  4. Anything else (an image after an "(OR)" separator, before a question
     started, or at the top of a page the question merely continues onto) is
     not guessed: it goes to the exam's unassigned queue with a suggested
     target that the teacher can accept or change.                  -> low

Associations are never decided by list position alone, and no image is ever
attached to more than one question.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from ..richtext import to_plain
from ..schema import Asset, AssetAssociation, Question, QuestionPart

# "Figure 13a", "figure 12 (b)", "Fig. 15(a)", "Figs. 3", "figure 16", "Figure 2.3", "Fig 4(ii)"
_NUM = r"(\d{1,3}(?:\.\d{1,2})?)"
_SUB = r"(?:\s*\(\s*([a-h]|[ivx]{1,4})\s*\)|([a-h])(?![\w]))?"
FIG_REF = re.compile(r"\bfig(?:ure)?s?\.?\s*(?:no\.?\s*)?" + _NUM + _SUB, re.I)
# a caption line: the figure label, optionally followed by a short title
CAPTION = re.compile(r"^\s*fig(?:ure)?\.?\s*(?:no\.?\s*)?" + _NUM + _SUB + r"\s*(?:[.:\-–—]\s*(.{0,90}))?\.?\s*$", re.I)
# "the figure shown above", "the diagram below" (an image printed just before / after the question)
FIG_NEARBY = re.compile(r"\b(?:figure|diagram|graph|picture|image|circuit|drawing)\s+(?:given\s+|shown\s+)?(?:above|below|alongside)\b"
                        r"|\b(?:above|following|adjacent|given)\s+(?:figure|diagram|graph|picture|image|circuit|drawing)\b", re.I)


def figure_key(m: re.Match) -> str:
    sub = (m.group(2) or m.group(3) or "").lower()
    return f"{m.group(1)}{sub}"


def caption_key(text: str) -> str:
    m = CAPTION.match(text or "")
    return figure_key(m) if m else ""


def references(text: str) -> list[str]:
    seen: list[str] = []
    for m in FIG_REF.finditer(text or ""):
        k = figure_key(m)
        if k not in seen:
            seen.append(k)
    return seen


@dataclass
class Placement:
    """Where the segmenter met an image in the reading order."""

    asset: Asset
    kind: str  # inside | between_parts | before_question | orphan
    question: Optional[Question] = None
    part: Optional[QuestionPart] = None
    same_page_text: bool = True  # the target already had text on the image's page when the image appeared


@dataclass(eq=False)
class _Target:
    q: Question
    part: Optional[QuestionPart]
    refs: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return target_label(self.q, self.part)

    @property
    def assets(self) -> list[Asset]:
        return self.part.assets if self.part is not None else self.q.assets


def target_label(q: Question, part: Optional[QuestionPart] = None) -> str:
    lab = f"Q{q.number}" if q.number else "question"
    return f"{lab}({part.label})" if part is not None and part.label else lab


def _page(a: Asset) -> str:
    return f"page {a.page}" if a.page else "the document"


def associate(questions: list[Question], placements: list[Placement], leftovers: list[Asset], document: str = ""):
    """Attach every placed image to its question/part, or to the unassigned queue.

    Returns (unassigned assets, {question id: [(code, severity, message)]}, report notes)."""
    targets: list[_Target] = []
    by_obj: dict[int, _Target] = {}
    for q in questions:
        t = _Target(q, None, references(to_plain(q.text)))
        targets.append(t)
        by_obj[id(q)] = t
        for p in q.parts:
            tp = _Target(q, p, references(to_plain(p.text)))
            targets.append(tp)
            by_obj[id(p)] = tp
    ref_index: dict[str, list[_Target]] = {}
    for t in targets:
        for k in t.refs:
            ref_index.setdefault(k, []).append(t)

    def tgt(p: Placement) -> Optional[_Target]:
        if p.part is not None:
            return by_obj.get(id(p.part))
        if p.question is not None:
            return by_obj.get(id(p.question))
        return None

    # captioned images already placed in each target (for the "only image for the only reference" rule)
    keys_of = {id(p.asset): (p.asset.figure or caption_key(p.asset.caption)) for p in placements}
    inside_plain: dict[int, list[Placement]] = {}
    for p in placements:
        t = tgt(p)
        if t is not None and p.kind == "inside" and p.same_page_text and not keys_of[id(p.asset)]:
            inside_plain.setdefault(id(t), []).append(p)

    unassigned: list[Asset] = []
    issues: dict[str, list[tuple[str, str, str]]] = {}
    counts = {"high": 0, "medium": 0, "low": 0}

    def attach(a: Asset, t: _Target, conf: str, method: str, evidence: str) -> None:
        a.association = AssetAssociation(question_id=t.q.id, part_id=t.part.id if t.part else None, target=t.label,
                                         confidence=conf, method=method, evidence=evidence)  # type: ignore[arg-type]
        t.assets.append(a)
        counts[conf] += 1

    def park(a: Asset, sug: Optional[_Target], method: str, evidence: str) -> None:
        a.association = AssetAssociation(confidence="low", method=method, evidence=evidence,
                                         suggested_question_id=sug.q.id if sug else None,
                                         suggested_part_id=sug.part.id if sug and sug.part else None,
                                         suggested_target=sug.label if sug else "")
        unassigned.append(a)
        counts["low"] += 1
        if sug is not None:
            issues.setdefault(sug.q.id, []).append((
                "image_unassigned", "warning",
                f"An image on {_page(a)} next to {sug.label} could not be matched with confidence ({evidence}). "
                "It is waiting under 'Images to assign' — attach it here or to another question."))

    for p in placements:
        a = p.asset
        if not a.source_document:
            a.source_document = document
        t = tgt(p)
        key = keys_of[id(a)]
        if key and not a.figure:
            a.figure = key
        cap = a.caption or (f"figure {key}" if key else "")
        refs = ref_index.get(key, []) if key else []

        # 1. explicit caption <-> reference
        if key and len(refs) == 1:
            r = refs[0]
            ev = f"caption “{cap}” matches the reference to figure {key} in {r.label}"
            if t is not None and t is not r:
                ev += f" (it appeared in the layout next to {t.label})"
            attach(a, r, "high", "caption_reference", ev)
            continue
        if key and len(refs) > 1:
            if t is not None and any(x is t for x in refs) and p.kind == "inside":
                attach(a, t, "medium", "caption_layout", f"caption “{cap}” is referred to by {', '.join(x.label for x in refs)}; "
                                                         f"the image lies inside {t.label} on {_page(a)}")
            else:
                park(a, t or refs[0], "ambiguous_reference", f"figure {key} is referred to by {', '.join(x.label for x in refs)}")
            continue

        # 2./3. layout inside a question or part
        if p.kind == "inside" and t is not None:
            if not p.same_page_text:
                park(a, t, "cross_page", f"it is at the top of {_page(a)}, before any text of {t.label} on that page")
                continue
            if key:
                attach(a, t, "medium", "caption_layout", f"captioned “{cap}”, which no question text refers to; "
                                                         f"it lies inside {t.label} on {_page(a)}")
                continue
            covered = {keys_of[id(x.asset)] for x in placements if tgt(x) is t and keys_of[id(x.asset)]}
            open_refs = [k for k in t.refs if k not in covered]
            if len(open_refs) == 1 and len(inside_plain.get(id(t), [])) == 1:
                attach(a, t, "high", "reference_layout", f"{t.label} refers to figure {open_refs[0]} and this is the only image "
                                                          f"inside {t.label} on {_page(a)}")
            else:
                attach(a, t, "medium", "layout", f"the image lies inside the text of {t.label} on {_page(a)}")
            continue

        # 4. not inside any question: never attached automatically, except an image printed right before a
        #    question that explicitly talks about "the figure above"
        if p.kind == "before_question" and t is not None:
            if p.same_page_text and FIG_NEARBY.search(to_plain(t.q.text) + " " + " ".join(to_plain(x.text) for x in t.q.parts)):
                attach(a, t, "medium", "layout_before", f"printed directly before {t.label}, whose text refers to the figure shown")
            else:
                park(a, t, "before_question", f"it appears after the previous question ended and before {t.label} started")
            continue
        if p.kind == "between_parts" and t is not None:
            park(a, t, "between_alternatives", f"it appears after the “OR” that ends {t.label} and before the next alternative")
            continue
        park(a, t, "orphan", "it appears before any question")

    for a in leftovers:  # images after which no question ever started
        if not a.source_document:
            a.source_document = document
        park(a, None, "orphan", "it is not inside any question")

    # (a question that refers to a figure but has no image is flagged by validation, live)
    notes = []
    total = sum(counts.values())
    if total:
        notes.append(f"{total} image(s) found: {counts['high']} matched by figure caption/reference, "
                     f"{counts['medium']} placed by page layout, {counts['low']} left for the teacher to assign.")
    return unassigned, issues, notes
