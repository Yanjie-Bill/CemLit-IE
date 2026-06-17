"""SQLite schema, loading, and export utilities."""

from __future__ import annotations

import csv
import math
import re
import sqlite3
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Iterable


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS papers (
    paper_id TEXT PRIMARY KEY,
    pdf_path TEXT,
    doi TEXT,
    title TEXT,
    authors TEXT,
    journal TEXT,
    year TEXT,
    pages INTEGER,
    status TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS mixtures (
    mixture_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    mixture_name TEXT,
    source_type TEXT,
    source_id TEXT,
    page_number INTEGER,
    evidence_text TEXT,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id)
);

CREATE TABLE IF NOT EXISTS components (
    component_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    mixture_id TEXT,
    original_name TEXT,
    standard_name TEXT,
    category TEXT,
    amount TEXT,
    unit TEXT,
    basis TEXT,
    source_type TEXT,
    source_id TEXT,
    page_number INTEGER,
    evidence_text TEXT,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id),
    FOREIGN KEY (mixture_id) REFERENCES mixtures(mixture_id)
);

CREATE TABLE IF NOT EXISTS conditions (
    condition_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    mixture_id TEXT,
    condition_type TEXT,
    value TEXT,
    unit TEXT,
    source_type TEXT,
    source_id TEXT,
    page_number INTEGER,
    evidence_text TEXT,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id),
    FOREIGN KEY (mixture_id) REFERENCES mixtures(mixture_id)
);

CREATE TABLE IF NOT EXISTS results (
    result_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    mixture_id TEXT,
    result_type TEXT,
    value TEXT,
    unit TEXT,
    age TEXT,
    source_type TEXT,
    source_id TEXT,
    page_number INTEGER,
    evidence_text TEXT,
    confidence REAL,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id),
    FOREIGN KEY (mixture_id) REFERENCES mixtures(mixture_id)
);

CREATE TABLE IF NOT EXISTS evidence_links (
    evidence_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    result_id TEXT NOT NULL,
    evidence_type TEXT,
    source_type TEXT,
    source_id TEXT,
    page_number INTEGER,
    evidence_text TEXT,
    confidence REAL,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id),
    FOREIGN KEY (result_id) REFERENCES results(result_id)
);

CREATE TABLE IF NOT EXISTS review_queue (
    review_id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    target_table TEXT,
    target_id TEXT,
    question TEXT,
    priority TEXT,
    reason TEXT,
    status TEXT,
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id)
);
"""


TABLE_COLUMNS = {
    "papers": ["paper_id", "pdf_path", "doi", "title", "authors", "journal", "year", "pages", "status", "error"],
    "mixtures": ["mixture_id", "paper_id", "mixture_name", "source_type", "source_id", "page_number", "evidence_text"],
    "components": [
        "component_id",
        "paper_id",
        "mixture_id",
        "original_name",
        "standard_name",
        "category",
        "amount",
        "unit",
        "basis",
        "source_type",
        "source_id",
        "page_number",
        "evidence_text",
    ],
    "conditions": ["condition_id", "paper_id", "mixture_id", "condition_type", "value", "unit", "source_type", "source_id", "page_number", "evidence_text"],
    "results": ["result_id", "paper_id", "mixture_id", "result_type", "value", "unit", "age", "source_type", "source_id", "page_number", "evidence_text", "confidence"],
    "evidence_links": ["evidence_id", "paper_id", "result_id", "evidence_type", "source_type", "source_id", "page_number", "evidence_text", "confidence"],
    "review_queue": ["review_id", "paper_id", "target_table", "target_id", "question", "priority", "reason", "status"],
}

EXCEL_CELL_LIMIT = 32767
EXCEL_ILLEGAL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x0c\x0e-\x1f]")


def to_dict(record: object) -> dict[str, object]:
    if is_dataclass(record):
        return asdict(record)
    return dict(record)  # type: ignore[arg-type]


def _excel_safe_value(value: object) -> object:
    """Return a value that Excel can open without repairing workbook XML."""
    if value is None:
        return ""
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return ""
    if not isinstance(value, str):
        return value
    cleaned = EXCEL_ILLEGAL_CHARS_RE.sub(" ", value)
    cleaned = "".join(ch for ch in cleaned if not (0xD800 <= ord(ch) <= 0xDFFF))
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned[:EXCEL_CELL_LIMIT]


class CementDatabase:
    def __init__(self, sqlite_path: Path):
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self.sqlite_path = sqlite_path
        self.conn = sqlite3.connect(sqlite_path)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    def insert_many(self, table: str, records: Iterable[object]) -> None:
        rows = [to_dict(record) for record in records]
        if not rows:
            return
        cols = TABLE_COLUMNS[table]
        placeholders = ", ".join(["?"] * len(cols))
        sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
        values = [[row.get(col, "") for col in cols] for row in rows]
        self.conn.executemany(sql, values)
        self.conn.commit()

    def count(self, table: str) -> int:
        return int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])

    def summary(self) -> dict[str, int]:
        return {
            "total_papers": self.count("papers"),
            "total_mixtures": self.count("mixtures"),
            "total_components": self.count("components"),
            "total_conditions": self.count("conditions"),
            "total_strength_records": self.count("results"),
            "total_evidence_links": self.count("evidence_links"),
            "total_review_items": self.count("review_queue"),
        }

    def export_csvs(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        for table, cols in TABLE_COLUMNS.items():
            rows = self.conn.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
            with (out_dir / f"{table}.csv").open("w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(cols)
                writer.writerows(rows)

    def export_xlsx(self, path: Path) -> None:
        try:
            import pandas as pd
        except Exception:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            sheets = {
                "README": self._readme_sheet(pd),
                "papers": self._papers_workbook_sheet(pd),
                "mixtures": self._mixtures_workbook_sheet(pd),
                "conditions": self._conditions_workbook_sheet(pd),
                "results": self._results_workbook_sheet(pd),
                "review_queue": self._review_workbook_sheet(pd),
                "controlled_vocab": self._controlled_vocab_sheet(pd),
                "context_links": self._context_links_workbook_sheet(pd),
                "mixture_components": self._mixture_components_workbook_sheet(pd),
                "component_properties": self._component_properties_workbook_sheet(pd),
            }
            for sheet_name, df in sheets.items():
                safe_df = df.map(_excel_safe_value)
                safe_df.to_excel(writer, sheet_name=sheet_name, index=False)
                worksheet = writer.sheets[sheet_name]
                worksheet.freeze_panes = "A2"
                for column_cells in worksheet.columns:
                    header = str(column_cells[0].value or "")
                    width = min(max(len(header) + 2, 12), 36)
                    worksheet.column_dimensions[column_cells[0].column_letter].width = width

    def _readme_sheet(self, pd):
        metrics = self.summary()
        rows = [
            ("Cement Material Literature Database - Auto Extracted Candidate Database", ""),
            ("Item", "Value"),
            ("total_papers", metrics["total_papers"]),
            ("total_mixtures", metrics["total_mixtures"]),
            ("total_component_records", metrics["total_components"]),
            ("total_conditions", metrics["total_conditions"]),
            ("total_compressive_strength_records", metrics["total_strength_records"]),
            ("total_context_links", metrics["total_evidence_links"]),
            ("total_review_items", metrics["total_review_items"]),
            ("status_note", "Automatic candidate extraction; not manually verified unless review_status/status says checked."),
        ]
        return pd.DataFrame(rows, columns=["Cement Material Literature Database - Extracted Sample", "Unnamed: 1"])

    def _papers_workbook_sheet(self, pd):
        papers = pd.read_sql_query("SELECT * FROM papers", self.conn)
        if papers.empty:
            return pd.DataFrame(columns=[
                "paper_id", "doi", "title", "authors", "year", "journal", "material_topic", "study_type",
                "country_or_region", "pdf_file", "notes", "mixture_count", "component_record_count",
                "component_property_count", "compressive_strength_result_count", "component_model_status"
            ])
        mix_counts = pd.read_sql_query("SELECT paper_id, COUNT(*) AS mixture_count FROM mixtures GROUP BY paper_id", self.conn)
        comp_counts = pd.read_sql_query("SELECT paper_id, COUNT(*) AS component_record_count FROM components GROUP BY paper_id", self.conn)
        result_counts = pd.read_sql_query("SELECT paper_id, COUNT(*) AS compressive_strength_result_count FROM results GROUP BY paper_id", self.conn)
        out = papers.merge(mix_counts, on="paper_id", how="left").merge(comp_counts, on="paper_id", how="left").merge(result_counts, on="paper_id", how="left")
        out["material_topic"] = ""
        out["study_type"] = ""
        out["country_or_region"] = ""
        out["pdf_file"] = out["pdf_path"].fillna("").map(lambda p: str(p).split("/")[-1])
        out["notes"] = out.apply(lambda r: f"status={r.get('status','')}; error={r.get('error','')}".strip("; "), axis=1)
        out["component_property_count"] = 0
        out["component_model_status"] = "auto_candidate_extracted"
        for col in ["mixture_count", "component_record_count", "compressive_strength_result_count"]:
            out[col] = out[col].fillna(0).astype(int)
        cols = [
            "paper_id", "doi", "title", "authors", "year", "journal", "material_topic", "study_type",
            "country_or_region", "pdf_file", "notes", "mixture_count", "component_record_count",
            "component_property_count", "compressive_strength_result_count", "component_model_status"
        ]
        return out.reindex(columns=cols)

    def _mixtures_workbook_sheet(self, pd):
        mixtures = pd.read_sql_query("SELECT * FROM mixtures", self.conn)
        components = pd.read_sql_query("SELECT * FROM components", self.conn)
        if mixtures.empty:
            return pd.DataFrame(columns=[
                "mixture_id", "paper_id", "original_mix_name", "mixture_record_type", "binder_type", "cement_type",
                "w_b_ratio", "w_c_ratio", "main_binder_components", "component_categories", "component_count",
                "has_scm", "has_nano_material", "has_recycled_aggregate", "has_frp_or_fiber", "component_summary",
                "composition_source_sheet", "source_detail", "evidence_text", "extraction_confidence", "notes"
            ])
        if not components.empty:
            grouped = components.groupby("mixture_id").agg(
                component_count=("component_id", "count"),
                component_categories=("category", lambda s: "; ".join(sorted(set(str(x) for x in s if str(x) != "nan")))),
                component_summary=("standard_name", lambda s: "; ".join(list(dict.fromkeys(str(x) for x in s if str(x) != "nan"))[:12])),
            ).reset_index()
            mixtures = mixtures.merge(grouped, on="mixture_id", how="left")
        out = mixtures.copy()
        out["original_mix_name"] = out["mixture_name"]
        out["mixture_record_type"] = "candidate_mixture_or_specimen"
        out["binder_type"] = ""
        out["cement_type"] = ""
        out["w_b_ratio"] = ""
        out["w_c_ratio"] = ""
        out["main_binder_components"] = ""
        out["component_count"] = out.get("component_count", 0).fillna(0).astype(int)
        out["component_categories"] = out.get("component_categories", "").fillna("")
        out["has_scm"] = out["component_categories"].str.contains("scm", case=False, na=False).map(lambda v: "yes" if v else "no")
        out["has_nano_material"] = out["component_categories"].str.contains("nano", case=False, na=False).map(lambda v: "yes" if v else "no")
        out["has_recycled_aggregate"] = "unknown"
        out["has_frp_or_fiber"] = out["component_categories"].str.contains("fiber|frp", case=False, na=False).map(lambda v: "yes" if v else "no")
        out["component_summary"] = out.get("component_summary", "").fillna("")
        out["composition_source_sheet"] = out["source_type"]
        out["source_detail"] = out["source_id"]
        out["extraction_confidence"] = "low"
        out["notes"] = "Automatically generated candidate mixture. Needs review before modeling."
        cols = [
            "mixture_id", "paper_id", "original_mix_name", "mixture_record_type", "binder_type", "cement_type",
            "w_b_ratio", "w_c_ratio", "main_binder_components", "component_categories", "component_count",
            "has_scm", "has_nano_material", "has_recycled_aggregate", "has_frp_or_fiber", "component_summary",
            "composition_source_sheet", "source_detail", "evidence_text", "extraction_confidence", "notes"
        ]
        return out.reindex(columns=cols)

    def _conditions_workbook_sheet(self, pd):
        raw = pd.read_sql_query("SELECT * FROM conditions", self.conn)
        cols = [
            "condition_id", "mixture_id", "curing_age_days", "curing_temp_c", "curing_rh_pct", "curing_method",
            "exposure_type", "exposure_solution", "exposure_concentration", "exposure_duration_days",
            "co2_concentration_pct", "test_age_days", "test_method", "source_detail", "evidence_text",
            "extraction_confidence", "notes", "context_ids", "context_summary"
        ]
        if raw.empty:
            return pd.DataFrame(columns=cols)
        out = pd.DataFrame(columns=cols)
        out["condition_id"] = raw["condition_id"]
        out["mixture_id"] = raw["mixture_id"]
        out["curing_age_days"] = ""
        out["curing_temp_c"] = raw.apply(lambda r: r["value"] if r["condition_type"] == "temperature" else "", axis=1)
        out["curing_rh_pct"] = raw.apply(lambda r: r["value"] if r["condition_type"] == "relative_humidity" else "", axis=1)
        out["curing_method"] = raw.apply(lambda r: "mentioned" if r["condition_type"] == "curing" else "", axis=1)
        out["exposure_type"] = raw.apply(lambda r: r["condition_type"] if r["condition_type"] in ["exposure", "co2"] else "", axis=1)
        out["exposure_solution"] = ""
        out["exposure_concentration"] = ""
        out["exposure_duration_days"] = ""
        out["co2_concentration_pct"] = ""
        out["test_age_days"] = ""
        out["test_method"] = raw.apply(lambda r: "mentioned" if r["condition_type"] == "testing" else "", axis=1)
        out["source_detail"] = raw["source_id"]
        out["evidence_text"] = raw["evidence_text"]
        out["extraction_confidence"] = "low"
        out["notes"] = "Automatically generated condition candidate."
        out["context_ids"] = ""
        out["context_summary"] = raw["condition_type"]
        return out

    def _results_workbook_sheet(self, pd):
        raw = pd.read_sql_query("SELECT * FROM results", self.conn)
        cols = [
            "result_id", "paper_id", "mixture_id", "condition_id", "property", "strength_age", "value", "unit",
            "mean_or_single", "std_dev", "sample_size", "test_method", "data_source", "source_detail",
            "evidence_text", "extraction_confidence", "extraction_status", "reviewer", "notes", "context_ids",
            "context_summary"
        ]
        if raw.empty:
            return pd.DataFrame(columns=cols)
        links = pd.read_sql_query("SELECT result_id, evidence_id, evidence_type FROM evidence_links", self.conn)
        if not links.empty:
            grouped = links.groupby("result_id").agg(
                context_ids=("evidence_id", lambda s: "; ".join(s)),
                context_summary=("evidence_type", lambda s: "; ".join(sorted(set(s)))),
            ).reset_index()
            raw = raw.merge(grouped, on="result_id", how="left")
        out = pd.DataFrame(columns=cols)
        out["result_id"] = raw["result_id"]
        out["paper_id"] = raw["paper_id"]
        out["mixture_id"] = raw["mixture_id"]
        out["condition_id"] = ""
        out["property"] = raw["result_type"]
        out["strength_age"] = raw["age"].fillna("").map(lambda x: f"{x} d" if str(x).strip() and str(x).strip().isdigit() else str(x))
        out["value"] = raw["value"]
        out["unit"] = raw["unit"]
        out["mean_or_single"] = "single"
        out["std_dev"] = ""
        out["sample_size"] = ""
        out["test_method"] = ""
        out["data_source"] = raw["source_type"]
        out["source_detail"] = raw["source_id"]
        out["evidence_text"] = raw["evidence_text"]
        out["extraction_confidence"] = raw["confidence"].fillna("").map(lambda x: "medium" if x and float(x) >= 0.7 else "low")
        out["extraction_status"] = "raw"
        out["reviewer"] = ""
        out["notes"] = "Automatically extracted candidate."
        out["context_ids"] = raw.get("context_ids", "").fillna("")
        out["context_summary"] = raw.get("context_summary", "").fillna("")
        return out

    def _review_workbook_sheet(self, pd):
        raw = pd.read_sql_query("SELECT * FROM review_queue", self.conn)
        cols = [
            "item_id", "paper_id", "source_type", "source_label", "page", "candidate_record_type",
            "extracted_content", "keep", "issue_type", "reviewer_comment", "linked_result_id", "review_status"
        ]
        if raw.empty:
            return pd.DataFrame(columns=cols)
        out = pd.DataFrame(columns=cols)
        out["item_id"] = raw["review_id"]
        out["paper_id"] = raw["paper_id"]
        out["source_type"] = raw["target_table"]
        out["source_label"] = raw["target_id"]
        out["page"] = ""
        out["candidate_record_type"] = raw["target_table"]
        out["extracted_content"] = raw["question"]
        out["keep"] = "unclear"
        out["issue_type"] = raw["reason"]
        out["reviewer_comment"] = raw["priority"]
        out["linked_result_id"] = raw.apply(lambda r: r["target_id"] if r["target_table"] == "results" else "", axis=1)
        out["review_status"] = raw["status"]
        return out

    def _controlled_vocab_sheet(self, pd):
        rows = [
            {
                "material_topic": "sulfate_attack", "binder_type": "OPC", "scm_type": "fly_ash",
                "curing_method": "water_curing", "exposure_type": "ambient",
                "property": "compressive_strength", "unit": "MPa", "data_source": "table",
                "confidence": "medium", "status": "raw", "yes_no": "yes", "issue_type": "age_missing",
                "component_category": "cement", "role_in_mix": "binder", "amount_basis": "per_m3_concrete",
            },
            {
                "material_topic": "carbonation", "binder_type": "blended_cement", "scm_type": "slag",
                "curing_method": "sealed", "exposure_type": "accelerated_carbonation",
                "property": "unconfined_compressive_strength", "unit": "%", "data_source": "text",
                "confidence": "low", "status": "checked", "yes_no": "no", "issue_type": "unit_missing",
                "component_category": "water", "role_in_mix": "mixing_water", "amount_basis": "binder_mass",
            },
        ]
        return pd.DataFrame(rows)

    def _context_links_workbook_sheet(self, pd):
        raw = pd.read_sql_query("SELECT * FROM evidence_links", self.conn)
        cols = [
            "context_id", "paper_id", "applies_to_sheet", "applies_to_record_pattern", "source_table_or_text",
            "context_type", "normalized_field", "normalized_value", "text_evidence", "how_to_apply",
            "confidence", "review_status"
        ]
        if raw.empty:
            return pd.DataFrame(columns=cols)
        out = pd.DataFrame(columns=cols)
        out["context_id"] = raw["evidence_id"]
        out["paper_id"] = raw["paper_id"]
        out["applies_to_sheet"] = "results"
        out["applies_to_record_pattern"] = "result_id=" + raw["result_id"].astype(str)
        out["source_table_or_text"] = raw["source_id"]
        out["context_type"] = raw["evidence_type"]
        out["normalized_field"] = raw["evidence_type"].map(lambda x: "test_age_days" if x == "age" else x)
        out["normalized_value"] = ""
        out["text_evidence"] = raw["evidence_text"]
        out["how_to_apply"] = "Use as supporting context for linked result candidate."
        out["confidence"] = raw["confidence"]
        out["review_status"] = "raw"
        return out

    def _mixture_components_workbook_sheet(self, pd):
        raw = pd.read_sql_query("SELECT * FROM components", self.conn)
        cols = [
            "component_id", "mixture_id", "paper_id", "component_name_original", "component_name_standard",
            "component_category", "role_in_mix", "amount_value", "amount_unit", "basis", "replacement_target",
            "replacement_pct", "physical_form", "solid_content_pct", "density", "particle_size", "source_detail",
            "evidence_text", "notes"
        ]
        if raw.empty:
            return pd.DataFrame(columns=cols)
        out = pd.DataFrame(columns=cols)
        out["component_id"] = raw["component_id"]
        out["mixture_id"] = raw["mixture_id"]
        out["paper_id"] = raw["paper_id"]
        out["component_name_original"] = raw["original_name"]
        out["component_name_standard"] = raw["standard_name"]
        out["component_category"] = raw["category"]
        out["role_in_mix"] = raw["category"].map(lambda x: "binder" if x in ["cement", "scm"] else ("mixing_water" if x == "water" else x))
        out["amount_value"] = raw["amount"]
        out["amount_unit"] = raw["unit"]
        out["basis"] = raw["basis"]
        out["replacement_target"] = ""
        out["replacement_pct"] = ""
        out["physical_form"] = ""
        out["solid_content_pct"] = ""
        out["density"] = ""
        out["particle_size"] = ""
        out["source_detail"] = raw["source_id"]
        out["evidence_text"] = raw["evidence_text"]
        out["notes"] = "Automatically extracted component candidate."
        return out

    def _component_properties_workbook_sheet(self, pd):
        return pd.DataFrame(columns=[
            "component_property_id", "paper_id", "component_name_standard", "property", "value", "unit",
            "test_method", "source_detail", "evidence_text", "notes"
        ])

    def write_summary_report(self, path: Path) -> None:
        metrics = self.summary()
        lines = ["# Cement Literature Mining Summary", ""]
        for key, value in metrics.items():
            lines.append(f"- {key}: {value}")
        lines.extend(
            [
                "",
                "Notes:",
                "- Counts are automatically extracted records unless a downstream review status marks them as checked.",
                "- Review items identify fields that should be validated before release or modeling.",
            ]
        )
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
