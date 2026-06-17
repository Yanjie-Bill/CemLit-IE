"""Command-line entry point for the scalable CemLit-IE pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from .database import CementDatabase
from .evidence_linker import EvidenceLinker
from .extractor import CandidateExtractor
from .knowledge_graph import export_kg
from .pdf_parser import discover_pdfs, extract_paper_text, read_manifest, write_papers_csv
from .review_queue import generate_review_items
from .table_parser import extract_tables_for_paper, write_table_registry


ROOT = Path(__file__).resolve().parents[2]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a traceable cement literature database.")
    parser.add_argument("--papers-dir", type=Path, default=None, help="Directory containing PDFs.")
    parser.add_argument("--manifest", type=Path, default=None, help="CSV manifest with paper_id,pdf_path,doi,title,...")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "outputs" / "cemlit_pipeline")
    parser.add_argument("--limit", type=int, default=0, help="Optional max number of papers for smoke tests.")
    parser.add_argument("--skip-tables", action="store_true", help="Skip Camelot/pdfplumber table extraction.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.manifest:
        papers = read_manifest(args.manifest)
    elif args.papers_dir:
        papers = discover_pdfs(args.papers_dir)
    else:
        default_manifest = ROOT / "data" / "manifests" / "cbm_subset_200.csv"
        papers = read_manifest(default_manifest)
    if args.limit:
        papers = papers[: args.limit]

    out_dir = args.out_dir
    text_dir = out_dir / "paper_text"
    table_dir = out_dir / "tables"
    export_dir = out_dir / "exports"
    kg_dir = out_dir / "cementkg"
    sqlite_path = out_dir / "database.sqlite"
    out_dir.mkdir(parents=True, exist_ok=True)
    if sqlite_path.exists():
        sqlite_path.unlink()

    processed_papers = []
    table_records = []
    all_mixtures = []
    all_components = []
    all_conditions = []
    all_results = []
    all_evidence = []
    all_reviews = []

    for index, paper in enumerate(papers, start=1):
        print(f"[{index}/{len(papers)}] {paper.paper_id}")
        paper = extract_paper_text(paper, text_dir)
        processed_papers.append(paper)
        if not args.skip_tables and paper.status == "ok":
            table_records.extend(extract_tables_for_paper(paper.paper_id, Path(paper.pdf_path), table_dir))

        extracted = CandidateExtractor(text_dir=text_dir, tables_dir=table_dir).extract_paper(paper.paper_id)
        mixtures = extracted["mixtures"]
        components = extracted["components"]
        conditions = extracted["conditions"]
        results = extracted["results"]
        evidence = EvidenceLinker(text_dir=text_dir).link_paper(paper.paper_id, results)
        reviews = generate_review_items(paper.paper_id, mixtures, components, results, evidence)

        all_mixtures.extend(mixtures)
        all_components.extend(components)
        all_conditions.extend(conditions)
        all_results.extend(results)
        all_evidence.extend(evidence)
        all_reviews.extend(reviews)

    write_papers_csv(processed_papers, out_dir / "papers.csv")
    write_table_registry(table_records, out_dir / "table_registry.csv")

    db = CementDatabase(sqlite_path)
    db.insert_many("papers", processed_papers)
    db.insert_many("mixtures", all_mixtures)
    db.insert_many("components", all_components)
    db.insert_many("conditions", all_conditions)
    db.insert_many("results", all_results)
    db.insert_many("evidence_links", all_evidence)
    db.insert_many("review_queue", all_reviews)
    db.export_csvs(export_dir)
    db.export_xlsx(out_dir / "database.xlsx")
    db.write_summary_report(out_dir / "summary_report.md")
    metrics = db.summary()
    db.close()
    export_kg(sqlite_path, kg_dir)

    print("Pipeline complete.")
    for key, value in metrics.items():
        print(f"{key}: {value}")
    print(f"SQLite: {sqlite_path}")
    print(f"Exports: {export_dir}")
    print(f"Knowledge graph: {kg_dir}")


if __name__ == "__main__":
    main()
