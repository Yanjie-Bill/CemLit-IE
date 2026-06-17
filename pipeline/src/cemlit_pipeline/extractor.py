"""Rule-based candidate identification for cement literature records."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path

from .patterns import (
    AGE_RE,
    AMOUNT_RE,
    COMPONENT_RE,
    CONDITION_PATTERNS,
    MIX_ID_RE,
    STRENGTH_CONTEXT_RE,
    STRENGTH_VALUE_RE,
    clean_text,
    normalize_component_name,
)


@dataclass
class MixtureCandidate:
    mixture_id: str
    paper_id: str
    mixture_name: str
    source_type: str
    source_id: str
    page_number: int = 0
    evidence_text: str = ""


@dataclass
class ComponentCandidate:
    component_id: str
    paper_id: str
    mixture_id: str
    original_name: str
    standard_name: str
    category: str
    amount: str = ""
    unit: str = ""
    basis: str = ""
    source_type: str = ""
    source_id: str = ""
    page_number: int = 0
    evidence_text: str = ""


@dataclass
class ResultCandidate:
    result_id: str
    paper_id: str
    mixture_id: str
    result_type: str
    value: str
    unit: str
    age: str = ""
    source_type: str = ""
    source_id: str = ""
    page_number: int = 0
    evidence_text: str = ""
    confidence: float = 0.5


@dataclass
class ConditionCandidate:
    condition_id: str
    paper_id: str
    mixture_id: str
    condition_type: str
    value: str
    unit: str = ""
    source_type: str = ""
    source_id: str = ""
    page_number: int = 0
    evidence_text: str = ""


def _sentences(text: str) -> list[str]:
    return [clean_text(part) for part in re.split(r"(?<=[.;:])\s+|\n+", text) if clean_text(part)]


def load_pages(text_json_path: Path) -> list[dict[str, object]]:
    if not text_json_path.exists():
        return []
    data = json.loads(text_json_path.read_text(encoding="utf-8"))
    return data.get("pages", [])


def read_table_text(csv_path: Path) -> str:
    cells = []
    try:
        with csv_path.open(newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                cells.extend(cell for cell in row if cell)
    except Exception:
        return ""
    return clean_text(" | ".join(cells))


class CandidateExtractor:
    def __init__(self, text_dir: Path, tables_dir: Path):
        self.text_dir = text_dir
        self.tables_dir = tables_dir

    def extract_paper(self, paper_id: str) -> dict[str, list[object]]:
        pages = load_pages(self.text_dir / paper_id / "paper_text.json")
        mixtures: dict[str, MixtureCandidate] = {}
        components: list[ComponentCandidate] = []
        results: list[ResultCandidate] = []
        conditions: list[ConditionCandidate] = []

        for page in pages:
            page_no = int(page.get("page", 0))
            for sent in _sentences(str(page.get("text", ""))):
                source_id = f"{paper_id}_P{page_no:03d}"
                self._extract_from_text(
                    paper_id,
                    sent,
                    "text",
                    source_id,
                    page_no,
                    mixtures,
                    components,
                    results,
                    conditions,
                )

        for csv_path in sorted((self.tables_dir / paper_id).glob("*.csv")):
            table_text = read_table_text(csv_path)
            if table_text:
                self._extract_from_text(
                    paper_id,
                    table_text,
                    "table",
                    csv_path.stem,
                    0,
                    mixtures,
                    components,
                    results,
                    conditions,
                )

        if not mixtures:
            mixtures["default"] = MixtureCandidate(
                mixture_id=f"{paper_id}_M000",
                paper_id=paper_id,
                mixture_name="unspecified",
                source_type="system",
                source_id=paper_id,
            )
        return {
            "mixtures": list(mixtures.values()),
            "components": components,
            "results": results,
            "conditions": conditions,
        }

    def _mixture_for_text(
        self,
        paper_id: str,
        text: str,
        source_type: str,
        source_id: str,
        page_number: int,
        mixtures: dict[str, MixtureCandidate],
    ) -> str:
        match = MIX_ID_RE.search(text)
        name = clean_text(match.group(0)) if match else "unspecified"
        key = name.lower()
        if key not in mixtures:
            mixture_id = f"{paper_id}_M{len(mixtures) + 1:03d}"
            mixtures[key] = MixtureCandidate(
                mixture_id=mixture_id,
                paper_id=paper_id,
                mixture_name=name,
                source_type=source_type,
                source_id=source_id,
                page_number=page_number,
                evidence_text=text[:500],
            )
        return mixtures[key].mixture_id

    def _extract_from_text(
        self,
        paper_id: str,
        text: str,
        source_type: str,
        source_id: str,
        page_number: int,
        mixtures: dict[str, MixtureCandidate],
        components: list[ComponentCandidate],
        results: list[ResultCandidate],
        conditions: list[ConditionCandidate],
    ) -> None:
        if not text:
            return
        mixture_id = self._mixture_for_text(paper_id, text, source_type, source_id, page_number, mixtures)

        age_match = AGE_RE.search(text)
        age = age_match.group("age") if age_match else ""
        strength_context = bool(STRENGTH_CONTEXT_RE.search(text))
        for match in STRENGTH_VALUE_RE.finditer(text):
            if strength_context or "MPa" in match.group("unit"):
                results.append(
                    ResultCandidate(
                        result_id=f"{paper_id}_R{len(results) + 1:05d}",
                        paper_id=paper_id,
                        mixture_id=mixture_id,
                        result_type="compressive_strength",
                        value=match.group("value"),
                        unit=match.group("unit"),
                        age=age,
                        source_type=source_type,
                        source_id=source_id,
                        page_number=page_number,
                        evidence_text=text[:700],
                        confidence=0.75 if strength_context else 0.55,
                    )
                )

        for comp_match in COMPONENT_RE.finditer(text):
            original = comp_match.group(0)
            standard, category = normalize_component_name(original)
            window = text[max(0, comp_match.start() - 80) : comp_match.end() + 100]
            amount_match = AMOUNT_RE.search(window)
            if source_type != "table" and not amount_match:
                continue
            components.append(
                ComponentCandidate(
                    component_id=f"{paper_id}_C{len(components) + 1:05d}",
                    paper_id=paper_id,
                    mixture_id=mixture_id,
                    original_name=original,
                    standard_name=standard,
                    category=category,
                    amount=amount_match.group("amount") if amount_match else "",
                    unit=amount_match.group("unit") if amount_match else "",
                    source_type=source_type,
                    source_id=source_id,
                    page_number=page_number,
                    evidence_text=window[:500],
                )
            )

        for condition_type, pattern in CONDITION_PATTERNS.items():
            if not pattern.search(text):
                continue
            value = ""
            unit = ""
            match = pattern.search(text)
            if match and match.groups():
                value = match.group(1)
                if condition_type == "relative_humidity":
                    unit = "%"
                elif condition_type == "temperature":
                    unit = "C"
            conditions.append(
                ConditionCandidate(
                    condition_id=f"{paper_id}_K{len(conditions) + 1:05d}",
                    paper_id=paper_id,
                    mixture_id=mixture_id,
                    condition_type=condition_type,
                    value=value,
                    unit=unit,
                    source_type=source_type,
                    source_id=source_id,
                    page_number=page_number,
                    evidence_text=text[:500],
                )
            )


def records_to_dicts(records: list[object]) -> list[dict[str, object]]:
    return [asdict(record) for record in records]
