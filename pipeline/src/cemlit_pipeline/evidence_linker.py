"""Evidence linking for compressive-strength results."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path

from .extractor import ResultCandidate, load_pages
from .patterns import AGE_RE, CONDITION_PATTERNS, STRENGTH_CONTEXT_RE, clean_text


@dataclass
class EvidenceLink:
    evidence_id: str
    paper_id: str
    result_id: str
    evidence_type: str
    source_type: str
    source_id: str
    page_number: int
    evidence_text: str
    confidence: float


def _score_span(result: ResultCandidate, span: str) -> tuple[str, float]:
    score = 0.0
    evidence_type = "context"
    if result.age and result.age in span:
        score += 0.25
        evidence_type = "age"
    if AGE_RE.search(span):
        score += 0.25
        evidence_type = "age"
    if STRENGTH_CONTEXT_RE.search(span):
        score += 0.2
    if CONDITION_PATTERNS["curing"].search(span):
        score += 0.2
        evidence_type = "curing"
    if CONDITION_PATTERNS["testing"].search(span):
        score += 0.2
        evidence_type = "testing"
    if str(result.value) in span:
        score += 0.15
    return evidence_type, min(score, 0.95)


def _candidate_spans(text: str) -> list[str]:
    spans = []
    for part in re.split(r"(?<=[.;])\s+|\n+", text):
        part = clean_text(part)
        if len(part) >= 20:
            spans.append(part)
    return spans


class EvidenceLinker:
    def __init__(self, text_dir: Path):
        self.text_dir = text_dir

    def link_paper(self, paper_id: str, results: list[ResultCandidate]) -> list[EvidenceLink]:
        pages = load_pages(self.text_dir / paper_id / "paper_text.json")
        links: list[EvidenceLink] = []
        page_spans: list[tuple[int, str]] = []
        for page in pages:
            for span in _candidate_spans(str(page.get("text", ""))):
                if AGE_RE.search(span) or "cur" in span.lower() or "test" in span.lower() or STRENGTH_CONTEXT_RE.search(span):
                    page_spans.append((int(page.get("page", 0)), span))

        for result in results:
            candidates = []
            for page_number, span in page_spans:
                evidence_type, score = _score_span(result, span)
                if score > 0:
                    distance_penalty = 0.0
                    if result.page_number and page_number:
                        distance_penalty = min(abs(result.page_number - page_number) * 0.03, 0.25)
                    candidates.append((score - distance_penalty, evidence_type, page_number, span))
            candidates.sort(reverse=True, key=lambda item: item[0])
            for rank, (score, evidence_type, page_number, span) in enumerate(candidates[:3], start=1):
                if score < 0.15:
                    continue
                links.append(
                    EvidenceLink(
                        evidence_id=f"{result.result_id}_E{rank}",
                        paper_id=paper_id,
                        result_id=result.result_id,
                        evidence_type=evidence_type,
                        source_type="text",
                        source_id=f"{paper_id}_P{page_number:03d}",
                        page_number=page_number,
                        evidence_text=span[:700],
                        confidence=round(float(score), 3),
                    )
                )
        return links


def evidence_to_dicts(records: list[EvidenceLink]) -> list[dict[str, object]]:
    return [asdict(record) for record in records]
