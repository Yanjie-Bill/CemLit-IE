"""Review queue generation for ambiguous extracted records."""

from __future__ import annotations

from dataclasses import dataclass, asdict

from .evidence_linker import EvidenceLink
from .extractor import ComponentCandidate, MixtureCandidate, ResultCandidate


@dataclass
class ReviewItem:
    review_id: str
    paper_id: str
    target_table: str
    target_id: str
    question: str
    priority: str
    reason: str
    status: str = "open"


def generate_review_items(
    paper_id: str,
    mixtures: list[MixtureCandidate],
    components: list[ComponentCandidate],
    results: list[ResultCandidate],
    evidence_links: list[EvidenceLink],
) -> list[ReviewItem]:
    items: list[ReviewItem] = []
    evidence_by_result = {link.result_id for link in evidence_links}

    def add(target_table: str, target_id: str, question: str, priority: str, reason: str) -> None:
        items.append(
            ReviewItem(
                review_id=f"{paper_id}_Q{len(items) + 1:05d}",
                paper_id=paper_id,
                target_table=target_table,
                target_id=target_id,
                question=question,
                priority=priority,
                reason=reason,
            )
        )

    for result in results:
        label = f"{result.value} {result.unit}".strip()
        if not result.age:
            add("results", result.result_id, f"Is {label} a 28-day compressive strength or another age?", "high", "Age not found")
        if not result.unit:
            add("results", result.result_id, f"What is the unit for strength value {result.value}?", "high", "Unit not found")
        if result.result_id not in evidence_by_result:
            add("results", result.result_id, f"Find textual evidence supporting {label}.", "medium", "No linked evidence")
        if result.mixture_id.endswith("M000"):
            add("results", result.result_id, f"Which mixture/specimen does {label} belong to?", "high", "Mixture not identified")

    for component in components:
        if not component.amount:
            add("components", component.component_id, f"What is the dosage for {component.original_name}?", "low", "Component amount not found")
        if component.standard_name in {"nano_silica", "nano_alumina"} and not component.basis:
            add("components", component.component_id, f"Is {component.original_name} dosage based on cement, binder, or solution solids?", "high", "Nanomaterial basis ambiguous")

    for mixture in mixtures:
        if mixture.mixture_name == "unspecified":
            add("mixtures", mixture.mixture_id, "Does this paper contain a clear mix/specimen identifier?", "medium", "Mixture name unspecified")

    return items


def review_to_dicts(records: list[ReviewItem]) -> list[dict[str, object]]:
    return [asdict(record) for record in records]
