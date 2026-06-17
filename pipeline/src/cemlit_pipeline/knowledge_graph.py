"""Export a lightweight CementKG from the relational database."""

from __future__ import annotations

import csv
import json
import sqlite3
from pathlib import Path


def export_kg(sqlite_path: Path, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(sqlite_path)
    nodes: list[dict[str, object]] = []
    edges: list[dict[str, object]] = []

    def add_node(node_id: str, label: str, node_type: str, **attrs: object) -> None:
        nodes.append({"id": node_id, "label": label, "type": node_type, **attrs})

    def add_edge(src: str, dst: str, rel: str, **attrs: object) -> None:
        edges.append({"source": src, "target": dst, "relation": rel, **attrs})

    for row in conn.execute("SELECT paper_id, doi, title, year FROM papers"):
        paper_id, doi, title, year = row
        add_node(paper_id, title or paper_id, "Paper", doi=doi, year=year)

    for row in conn.execute("SELECT mixture_id, paper_id, mixture_name FROM mixtures"):
        mixture_id, paper_id, mixture_name = row
        add_node(mixture_id, mixture_name or mixture_id, "Mix")
        add_edge(paper_id, mixture_id, "HAS_MIX")

    for row in conn.execute("SELECT component_id, mixture_id, standard_name, amount, unit, category FROM components"):
        component_id, mixture_id, name, amount, unit, category = row
        add_node(component_id, name or component_id, "Component", amount=amount, unit=unit, category=category)
        add_edge(mixture_id, component_id, "HAS_COMPONENT")

    for row in conn.execute("SELECT condition_id, mixture_id, condition_type, value, unit FROM conditions"):
        condition_id, mixture_id, condition_type, value, unit = row
        add_node(condition_id, condition_type or condition_id, "Condition", value=value, unit=unit)
        add_edge(mixture_id, condition_id, "HAS_CONDITION")

    for row in conn.execute("SELECT result_id, mixture_id, result_type, value, unit, age FROM results"):
        result_id, mixture_id, result_type, value, unit, age = row
        label = f"{result_type} {value} {unit}".strip()
        add_node(result_id, label, "Strength", value=value, unit=unit, age=age)
        add_edge(mixture_id, result_id, "HAS_RESULT")

    for row in conn.execute("SELECT evidence_id, result_id, evidence_type, confidence FROM evidence_links"):
        evidence_id, result_id, evidence_type, confidence = row
        add_node(evidence_id, evidence_type or evidence_id, "Evidence", confidence=confidence)
        add_edge(result_id, evidence_id, "SUPPORTED_BY", confidence=confidence)

    for name, rows, fieldnames in [
        ("kg_nodes.csv", nodes, ["id", "label", "type", "doi", "year", "amount", "unit", "category", "value", "age", "confidence"]),
        ("kg_edges.csv", edges, ["source", "target", "relation", "confidence"]),
    ]:
        with (out_dir / name).open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    (out_dir / "cementkg.json").write_text(json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close()
