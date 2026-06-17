"""Table extraction with optional Camelot/pdfplumber backends."""

from __future__ import annotations

import csv
from dataclasses import dataclass, asdict
from pathlib import Path


@dataclass
class TableRecord:
    table_id: str
    paper_id: str
    page_number: int
    csv_path: str
    parser: str
    rows: int = 0
    cols: int = 0
    status: str = "ok"
    error: str = ""


def _write_rows(path: Path, rows: list[list[object]]) -> tuple[int, int]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        for row in rows:
            writer.writerow(["" if cell is None else str(cell) for cell in row])
    return len(rows), max((len(row) for row in rows), default=0)


def extract_tables_for_paper(paper_id: str, pdf_path: Path, table_dir: Path) -> list[TableRecord]:
    records: list[TableRecord] = []
    paper_dir = table_dir / paper_id
    paper_dir.mkdir(parents=True, exist_ok=True)

    try:
        import camelot  # type: ignore

        tables = camelot.read_pdf(str(pdf_path), pages="all", flavor="stream")
        for i, table in enumerate(tables, start=1):
            page_number = int(getattr(table, "page", 0) or 0)
            table_id = f"{paper_id}_T{i:03d}"
            csv_path = paper_dir / f"{table_id}.csv"
            table.df.to_csv(csv_path, index=False, header=False)
            records.append(
                TableRecord(
                    table_id=table_id,
                    paper_id=paper_id,
                    page_number=page_number,
                    csv_path=str(csv_path),
                    parser="camelot",
                    rows=int(table.df.shape[0]),
                    cols=int(table.df.shape[1]),
                )
            )
        if records:
            return records
    except Exception:
        pass

    try:
        import pdfplumber  # type: ignore

        with pdfplumber.open(str(pdf_path)) as pdf:
            counter = 0
            for page_number, page in enumerate(pdf.pages, start=1):
                for table in page.extract_tables() or []:
                    counter += 1
                    table_id = f"{paper_id}_T{counter:03d}"
                    csv_path = paper_dir / f"{table_id}.csv"
                    rows, cols = _write_rows(csv_path, table)
                    records.append(
                        TableRecord(
                            table_id=table_id,
                            paper_id=paper_id,
                            page_number=page_number,
                            csv_path=str(csv_path),
                            parser="pdfplumber",
                            rows=rows,
                            cols=cols,
                        )
                    )
    except Exception as exc:
        records.append(
            TableRecord(
                table_id=f"{paper_id}_T000",
                paper_id=paper_id,
                page_number=0,
                csv_path="",
                parser="none",
                status="table_error",
                error=str(exc),
            )
        )
    return records


def write_table_registry(records: list[TableRecord], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = list(asdict(records[0]).keys()) if records else list(TableRecord.__dataclass_fields__.keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(asdict(record))
