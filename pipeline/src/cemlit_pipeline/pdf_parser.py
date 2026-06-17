"""PDF discovery, metadata parsing, and page-text extraction."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable

from .patterns import DOI_RE, clean_text


@dataclass
class PaperRecord:
    paper_id: str
    pdf_path: str
    doi: str = ""
    title: str = ""
    authors: str = ""
    journal: str = ""
    year: str = ""
    pages: int = 0
    status: str = "pending"
    error: str = ""


def slugify(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return value[:80] or "paper"


def doi_from_filename(path: Path) -> str:
    name = path.stem.replace("@", "/").replace("#", "/").replace("__", "/")
    match = DOI_RE.search(name)
    return match.group(0) if match else ""


def paper_id_from_path(path: Path, index: int) -> str:
    doi = doi_from_filename(path)
    if doi:
        return slugify(doi.lower())
    return f"P{index:05d}_{slugify(path.stem)}"


def discover_pdfs(papers_dir: Path) -> list[PaperRecord]:
    records = []
    for index, pdf_path in enumerate(sorted(papers_dir.rglob("*.pdf")), start=1):
        records.append(
            PaperRecord(
                paper_id=paper_id_from_path(pdf_path, index),
                pdf_path=str(pdf_path),
                doi=doi_from_filename(pdf_path),
            )
        )
    return records


def read_manifest(path: Path) -> list[PaperRecord]:
    records = []
    with path.open(newline="", encoding="utf-8") as f:
        for index, row in enumerate(csv.DictReader(f), start=1):
            pdf_path = Path(row.get("pdf_path", ""))
            paper_id = row.get("paper_id") or paper_id_from_path(pdf_path, index)
            records.append(
                PaperRecord(
                    paper_id=paper_id,
                    pdf_path=str(pdf_path),
                    doi=row.get("doi", "") or doi_from_filename(pdf_path),
                    title=row.get("title", ""),
                    authors=row.get("authors", ""),
                    journal=row.get("journal", ""),
                    year=row.get("year", ""),
                )
            )
    return records


def _extract_with_pymupdf(pdf_path: Path) -> tuple[list[dict[str, object]], dict[str, str]]:
    import fitz  # type: ignore

    doc = fitz.open(str(pdf_path))
    metadata = doc.metadata or {}
    pages = []
    for page_index, page in enumerate(doc, start=1):
        pages.append({"page": page_index, "text": clean_text(page.get_text("text"))})
    return pages, {str(k): str(v or "") for k, v in metadata.items()}


def _extract_with_pypdf(pdf_path: Path) -> tuple[list[dict[str, object]], dict[str, str]]:
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    metadata_obj = reader.metadata or {}
    metadata = {str(k).lstrip("/"): str(v or "") for k, v in metadata_obj.items()}
    pages = []
    for page_index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        pages.append({"page": page_index, "text": clean_text(text)})
    return pages, metadata


def extract_paper_text(record: PaperRecord, text_dir: Path) -> PaperRecord:
    pdf_path = Path(record.pdf_path)
    paper_dir = text_dir / record.paper_id
    paper_dir.mkdir(parents=True, exist_ok=True)
    try:
        try:
            pages, metadata = _extract_with_pymupdf(pdf_path)
        except Exception:
            pages, metadata = _extract_with_pypdf(pdf_path)
        record.pages = len(pages)
        record.status = "ok"
        record.title = record.title or metadata.get("title", "")
        record.authors = record.authors or metadata.get("author", "")
        if not record.doi:
            blob = " ".join([pdf_path.name, record.title, " ".join(page["text"][:1000] for page in pages[:2])])
            match = DOI_RE.search(blob)
            record.doi = match.group(0) if match else ""
        out = {"paper_id": record.paper_id, "metadata": asdict(record), "pages": pages}
        (paper_dir / "paper_text.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        for page in pages:
            (paper_dir / f"page_{int(page['page']):03d}.txt").write_text(str(page["text"]) + "\n", encoding="utf-8")
    except Exception as exc:
        record.status = "pdf_error"
        record.error = str(exc)
        (paper_dir / "paper_text.json").write_text(
            json.dumps({"paper_id": record.paper_id, "metadata": asdict(record), "pages": []}, indent=2),
            encoding="utf-8",
        )
    return record


def write_papers_csv(records: Iterable[PaperRecord], path: Path) -> None:
    rows = [asdict(record) for record in records]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else [field.name for field in PaperRecord.__dataclass_fields__.values()])
        writer.writeheader()
        writer.writerows(rows)
