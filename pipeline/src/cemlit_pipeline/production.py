"""Production-style table-text-image extraction pipeline.

The pipeline is intentionally staged:
prepare -> extract -> validate -> verify -> review workbook.
Every stage writes durable JSON so a large corpus can resume without repeating
completed API calls.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .pdf_parser import PaperRecord, discover_pdfs, read_manifest


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SCHEMA = ROOT / "schemas" / "production_extraction.schema.json"
DEFAULT_VERIFY_SCHEMA = ROOT / "schemas" / "record_verification.schema.json"

STRENGTH_TERMS = re.compile(r"compressive strength|cube strength|cylinder strength|抗压强度", re.I)
MIX_TERMS = re.compile(r"mix(?:ture)? proportions?|mix design|kg\s*/?\s*m[³3]|water[/ -]binder|w[/ -][bc]", re.I)
AGE_TERMS = re.compile(r"\b(?:1|3|7|14|28|56|90|91|180|365)\s*(?:d|day|days)\b", re.I)
UNIT_TERMS = re.compile(r"\b(?:MPa|N\s*/\s*mm2|N\s*/\s*mm²)\b", re.I)
TABLE_CAPTION = re.compile(r"\btable\s+\d+|\bfig(?:ure)?\.?\s*\d+", re.I)
NEGATIVE_PROPERTY = re.compile(r"flexural|splitting tensile|bond strength|modulus|density|impact strength", re.I)


@dataclass
class ProductionConfig:
    provider: str = "openai"
    model: str = "gpt-4.1"
    vision_model: str = "gpt-4.1"
    verifier_model: str = "gpt-4.1-mini"
    max_candidate_pages: int = 8
    neighbor_pages: int = 1
    render_dpi: int = 160
    send_page_images: bool = True
    # Vision image compression: resize so the longer edge <= vision_max_px,
    # then encode as JPEG at vision_jpeg_quality. Set vision_max_px=0 to disable resize.
    # Default: 1400px / q=80 gives ~120-180 KB/page vs ~500-800 KB PNG at 160 dpi.
    vision_max_px: int = 1400
    vision_jpeg_quality: int = 80
    # Ablation flags (do NOT set in production)
    ablation_no_tables: bool = False      # strip all tables from context packet
    ablation_random_pages: bool = False   # replace page-score selection with sequential pages
    ablation_no_neighbor: bool = False    # disable neighbor-page expansion (neighbor_pages ignored)
    ablation_full_doc: bool = False       # send ALL pages (no scoring/selection), baseline
    ablation_simple_prompt: bool = False  # use minimal prompt (no schema rules), baseline
    max_tables_per_packet: int = 4
    max_text_chars: int = 30000
    max_concurrency: int = 3
    max_retries: int = 4
    request_timeout_seconds: int = 180
    strength_min_mpa: float = 0.1
    strength_max_mpa: float = 300.0
    auto_accept_confidence: float = 0.95
    review_confidence: float = 0.85
    prompt_version: str = "cemlit-extractor-v1"
    schema_version: str = "cemlit-production-v1"

    @classmethod
    def load(cls, path: Path | None) -> "ProductionConfig":
        if not path:
            return cls()
        values = json.loads(path.read_text(encoding="utf-8"))
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in values.items() if key in allowed})


@dataclass
class PageArtifact:
    page: int
    text: str
    image_path: str
    score: float
    reasons: list[str] = field(default_factory=list)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_json_hash(value: object) -> str:
    return sha256_bytes(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def page_score(text: str) -> tuple[float, list[str]]:
    reasons: list[str] = []
    score = 0.0
    counts = {
        "strength": len(STRENGTH_TERMS.findall(text)),
        "mix": len(MIX_TERMS.findall(text)),
        "age": len(AGE_TERMS.findall(text)),
        "unit": len(UNIT_TERMS.findall(text)),
        "caption": len(TABLE_CAPTION.findall(text)),
    }
    weights = {"strength": 4, "mix": 3, "age": 1.5, "unit": 1.5, "caption": 0.5}
    for name, count in counts.items():
        if count:
            reasons.append(f"{name}:{count}")
            score += weights[name] * min(count, 8)
    return score, reasons


def parse_and_render_pdf(record: PaperRecord, paper_dir: Path, config: ProductionConfig) -> list[PageArtifact]:
    import fitz  # type: ignore

    pages_dir = paper_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(record.pdf_path)
    artifacts: list[PageArtifact] = []
    zoom = config.render_dpi / 72.0
    for page_number, page in enumerate(doc, start=1):
        text = page.get_text("text")
        score, reasons = page_score(text)
        image_path = pages_dir / f"page_{page_number:03d}.png"
        if not image_path.exists():
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            pix.save(image_path)
        (pages_dir / f"page_{page_number:03d}.txt").write_text(text, encoding="utf-8")
        artifacts.append(PageArtifact(page_number, text, str(image_path), score, reasons))
    return artifacts


def extract_tables(pdf_path: Path, paper_id: str, paper_dir: Path) -> list[dict[str, Any]]:
    """Extract candidate tables with pdfplumber and preserve page provenance.

    For each table, also captures up to 400 characters of preceding page text
    (from the same page and the page before) as `preceding_context`.  This lets
    the LLM pick up fixed parameters stated in prose before a table, e.g.:
    "The water-to-binder ratio was fixed at 0.35 for all mixtures."
    (Technique ported from llm_for_cement table_extractor.find_tables)
    """
    import pdfplumber  # type: ignore

    tables_dir = paper_dir / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    counter = 0

    with pdfplumber.open(str(pdf_path)) as pdf:
        # Pre-extract page texts for preceding_context lookup
        page_texts: dict[int, str] = {}
        for page_number, page in enumerate(pdf.pages, start=1):
            page_texts[page_number] = page.extract_text() or ""

        for page_number, page in enumerate(pdf.pages, start=1):
            for table in page.extract_tables() or []:
                cleaned = [["" if cell is None else str(cell).strip() for cell in row] for row in table]
                flattened = "\n".join(" | ".join(cell for cell in row if cell) for row in cleaned)
                if len(flattened.strip()) < 20:
                    continue
                counter += 1
                table_id = f"{paper_id}_T{counter:03d}"
                csv_path = tables_dir / f"{table_id}.csv"
                with csv_path.open("w", newline="", encoding="utf-8") as stream:
                    csv.writer(stream).writerows(cleaned)

                # Preceding context: last 400 chars of current page text +
                # last 200 chars of previous page text (where available).
                # Prioritise text on the same page (table caption / preceding paragraph).
                ctx_parts: list[str] = []
                if page_number > 1 and page_texts.get(page_number - 1):
                    ctx_parts.append(page_texts[page_number - 1][-200:])
                if page_texts.get(page_number):
                    ctx_parts.append(page_texts[page_number][-400:])
                preceding_context = " ".join(ctx_parts).strip()[-400:]

                records.append({
                    "table_id": table_id,
                    "page": page_number,
                    "csv_path": str(csv_path),
                    "text": flattened,
                    "score": page_score(flattened)[0],
                    "preceding_context": preceding_context,
                })
    return records


def select_pages(pages: list[PageArtifact], config: ProductionConfig) -> list[PageArtifact]:
    if config.ablation_full_doc:
        # Baseline: send all pages, no selection
        return pages
    if config.ablation_random_pages:
        # Ablation: first K pages sequentially, ignoring score
        return pages[: config.max_candidate_pages]
    ranked = sorted(pages, key=lambda page: (-page.score, page.page))
    anchors = [page.page for page in ranked[: config.max_candidate_pages] if page.score > 0]
    selected_numbers: set[int] = set()
    nb = 0 if config.ablation_no_neighbor else config.neighbor_pages
    for page_number in anchors:
        for neighbor in range(page_number - nb, page_number + nb + 1):
            if 1 <= neighbor <= len(pages):
                selected_numbers.add(neighbor)
    if not selected_numbers:
        selected_numbers.update(range(1, min(len(pages), 3) + 1))
    return [page for page in pages if page.page in selected_numbers]


def build_context_packet(
    record: PaperRecord,
    pages: list[PageArtifact],
    tables: list[dict[str, Any]],
    config: ProductionConfig,
) -> dict[str, Any]:
    selected = select_pages(pages, config)
    selected_numbers = {page.page for page in selected}
    if config.ablation_no_tables:
        relevant_tables: list[dict[str, Any]] = []
    else:
        relevant_tables = sorted(
            [table for table in tables if table["page"] in selected_numbers],
            key=lambda item: (-float(item["score"]), int(item["page"])),
        )[: config.max_tables_per_packet]
    text_budget = config.max_text_chars
    page_payload = []
    for page in selected:
        text = page.text[: min(len(page.text), text_budget)]
        text_budget -= len(text)
        page_payload.append({
            "source_id": f"{record.paper_id}_P{page.page:03d}",
            "page": page.page,
            "score": page.score,
            "reasons": page.reasons,
            "text": text,
            "image_path": page.image_path,
        })
        if text_budget <= 0:
            break
    packet = {
        "paper_id": record.paper_id,
        "pdf_path": record.pdf_path,
        "pdf_sha256": sha256_file(Path(record.pdf_path)),
        "doi": record.doi,
        "title": record.title,
        "task": "extract_mixture_components_conditions_and_compressive_strength",
        "pages": page_payload,
        "tables": relevant_tables,
        "rules": {
            "only_property": "compressive_strength",
            "preserve_original_mixture_ids": True,
            "never_guess_missing_age": True,
            "never_convert_ratios_to_kg_m3_without_derivation": True,
            "prefer_exact_table_over_text_over_figure": True,
            "figure_values_are_approximate": True,
        },
        "created_at": utc_now(),
    }
    packet["input_hash"] = canonical_json_hash(packet)
    return packet


EXTRACTOR_INSTRUCTIONS = """You are a scientific information extraction system for cement and concrete papers.
Extract only the paper's own experimental mixture components, curing/testing conditions, and compressive-strength results.
Use the supplied JSON schema exactly.

Critical rules:
1. Tables and nearby prose must be interpreted together.
2. Preserve the original mixture ID exactly. Create a system ID only if no author ID exists.
3. Do not classify flexural, tensile, bond, impact, modulus, or density values as compressive strength.
4. A listed test age without a numeric result is not a result.
5. Never infer an age solely from common practice. Use null and create an unresolved item.
6. Value source priority: exact_table_value > explicit_text_value > approximate_figure_value.
   - Always prefer exact table or text values when available.
   - If a value appears ONLY in a figure/chart (no text or table equivalent exists), you MUST
     still extract it using value_status="approximate_figure_value", is_approximate=true, and
     a realistic estimated_error_mpa (typically ±3–10 MPa for bar/line charts).
   - Never replace or override an exact value with a figure estimate.
7. Preserve units and amount basis. Ratios are not kg/m3.
8. Every mixture, component, condition, and result must cite evidence_ids present in the evidence list.
9. For figure-derived values: read the axis scale carefully, estimate the bar/point position as
   precisely as possible, and set estimated_error_mpa to reflect your reading uncertainty.
10. Return null rather than guessing non-visible information (ages, mixture IDs, etc.)."""

VERIFIER_INSTRUCTIONS = """Independently verify one proposed cement/concrete record against only the supplied cited evidence.
Do not trust the extractor. Check mixture identity, property type, age, value, unit, and amount basis.
If the evidence is a chart and the value is visually approximate, it may be supported but must remain approximate.
Return the verification schema exactly."""

SIMPLE_EXTRACTOR_INSTRUCTIONS = """Extract compressive strength measurements from the provided cement/concrete paper.
For each measurement return: mixture name, curing age in days, strength value in MPa.
Use the supplied JSON schema. Return null for unknown fields."""


def _compress_image(image_path: str, max_px: int = 1400, quality: int = 80) -> bytes:
    """Resize and JPEG-compress a page PNG to reduce vision API payload.

    With max_px=1400, q=80: ~120-200 KB/page vs 400-800 KB raw PNG.
    This cuts vision token cost ~60-70% with negligible OCR quality loss.
    Set max_px=0 to skip resize (returns raw PNG bytes).
    """
    if max_px <= 0:
        return Path(image_path).read_bytes()
    from PIL import Image as PILImage  # type: ignore
    import io as _io
    img = PILImage.open(image_path).convert("RGB")
    w, h = img.size
    if max(w, h) > max_px:
        scale = max_px / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), PILImage.LANCZOS)
    buf = _io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


class ResponsesAPIClient:
    """Small dependency-free OpenAI Responses API client with structured output."""

    def __init__(self, config: ProductionConfig):
        self.config = config
        self.api_key = os.environ.get("OPENAI_API_KEY")
        self.base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is required for API mode.")

    def _image_part(self, image_path: str) -> dict[str, str]:
        raw = _compress_image(
            image_path,
            max_px=self.config.vision_max_px,
            quality=self.config.vision_jpeg_quality,
        )
        encoded = base64.b64encode(raw).decode("ascii")
        mime = "image/jpeg" if self.config.vision_max_px > 0 else "image/png"
        return {"type": "input_image", "image_url": f"data:{mime};base64,{encoded}", "detail": "high"}

    def structured_response(
        self,
        *,
        model: str,
        instructions: str,
        user_text: str,
        schema_path: Path,
        schema_name: str,
        image_paths: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        content: list[dict[str, str]] = [{"type": "input_text", "text": user_text}]
        for image_path in image_paths or []:
            content.append(self._image_part(image_path))
        payload = {
            "model": model,
            "instructions": instructions,
            "input": [{"role": "user", "content": content}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        request_body = json.dumps(payload).encode("utf-8")
        last_error = ""
        started = time.perf_counter()
        for attempt in range(1, self.config.max_retries + 1):
            request = urllib.request.Request(
                f"{self.base_url}/responses",
                data=request_body,
                headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.config.request_timeout_seconds) as response:
                    body = json.loads(response.read().decode("utf-8"))
                output_text = body.get("output_text")
                if not output_text:
                    texts = []
                    for item in body.get("output", []):
                        for part in item.get("content", []):
                            if part.get("type") == "output_text":
                                texts.append(part.get("text", ""))
                    output_text = "".join(texts)
                parsed = json.loads(output_text)
                metadata = {
                    "response_id": body.get("id"),
                    "model": body.get("model", model),
                    "usage": body.get("usage", {}),
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "attempt": attempt,
                }
                return parsed, metadata
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                if attempt < self.config.max_retries:
                    time.sleep(min(30, 2 ** attempt))
        raise RuntimeError(f"Responses API failed after retries: {last_error}")


class ChatCompletionsClient:
    """Client for OpenAI-compatible /chat/completions endpoints.

    Converts the schema into a system-level JSON-mode constraint and returns
    a dict identical in structure to what ResponsesAPIClient returns.
    """

    def __init__(self, config: ProductionConfig):
        self.config = config
        self.api_key = os.environ.get("OPENAI_API_KEY", "")
        self.base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")

    def _image_part(self, image_path: str) -> dict:
        raw = _compress_image(
            image_path,
            max_px=self.config.vision_max_px,
            quality=self.config.vision_jpeg_quality,
        )
        encoded = base64.b64encode(raw).decode("ascii")
        mime = "image/jpeg" if self.config.vision_max_px > 0 else "image/png"
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{encoded}", "detail": "high"},
        }

    def structured_response(
        self,
        *,
        model: str,
        instructions: str,
        user_text: str,
        schema_path: Path,
        schema_name: str,
        image_paths: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        schema_hint = json.dumps(schema, ensure_ascii=False)

        system_content = (
            f"{instructions}\n\n"
            "You MUST respond with a single valid JSON object that strictly conforms to the "
            "following JSON Schema. No markdown, no commentary — raw JSON only.\n\n"
            f"SCHEMA:\n{schema_hint}"
        )

        user_parts: list[dict] = [{"type": "text", "text": user_text}]
        for img_path in image_paths or []:
            user_parts.append(self._image_part(img_path))

        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": user_parts},
        ]

        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": 32768,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
        }
        request_body = json.dumps(payload).encode("utf-8")
        headers: dict[str, str] = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        last_error = ""
        started = time.perf_counter()
        for attempt in range(1, self.config.max_retries + 1):
            request = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=request_body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.config.request_timeout_seconds) as response:
                    body = json.loads(response.read().decode("utf-8"))
                content = body["choices"][0]["message"]["content"]
                # Primary parse
                try:
                    parsed = json.loads(content)
                except json.JSONDecodeError:
                    # Truncated output recovery (ported from llm_for_cement)
                    parsed = _recover_truncated_json(content)
                    if parsed is None:
                        raise
                # Coerce range strings like "30-40" → 35.0 in numeric fields
                parsed = _coerce_numeric_strings(parsed)
                usage = body.get("usage", {})
                metadata = {
                    "response_id": body.get("id"),
                    "model": body.get("model", model),
                    "usage": usage,
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "attempt": attempt,
                }
                return parsed, metadata
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
                last_error = str(exc)
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                    time.sleep(min(60, 5 * attempt))
                elif attempt < self.config.max_retries:
                    time.sleep(min(30, 2 ** attempt))
            except json.JSONDecodeError as exc:
                last_error = f"JSON parse error: {exc}"
                if attempt < self.config.max_retries:
                    time.sleep(2)
        raise RuntimeError(f"ChatCompletions API failed after {self.config.max_retries} retries: {last_error}")


def _recover_truncated_json(text: str) -> dict[str, Any] | None:
    """
    Recover a valid JSON object from a truncated LLM response.

    The model occasionally hits max_tokens mid-output.  Strategy:
    1. Walk string tracking depth + string escapes.
    2. Record every position where a '}' brings depth back to exactly 2
       (an array-element object just closed inside a top-level array).
       Also record positions where depth returns to 1 (a top-level value closed).
    3. For each salvage point (last → first), truncate there, strip trailing
       comma, then recompute open-bracket stack and append closing sequence.
    4. Return the first candidate that parses cleanly as a dict.

    This handles the most common case: the results[] or mixtures[] array is
    truncated mid-entry, so we keep everything up to the last complete entry.
    """
    text = text.strip()
    if not text.startswith("{"):
        return None

    # Fast path: already valid
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    depth = 0
    in_string = False
    escape_next = False
    salvage_points: list[int] = []   # candidate cut positions, ascending

    for i, ch in enumerate(text):
        if escape_next:
            escape_next = False
            continue
        if ch == "\\" and in_string:
            escape_next = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch in "{[":
            depth += 1
        elif ch in "]}":
            depth -= 1
            # Collect positions where a complete sub-object/sub-array just closed
            # depth==2: element of a top-level array (results/mixtures/etc.) closed
            # depth==1: a top-level key's value closed
            if depth in (1, 2):
                salvage_points.append(i)
            elif depth == 0:
                # whole object closed — full parse
                try:
                    return json.loads(text[: i + 1])
                except json.JSONDecodeError:
                    pass

    if not salvage_points:
        return None

    def _close_suffix(stub: str) -> str:
        """Return the minimal bracket sequence to close all open containers."""
        ins = False
        en = False
        stack: list[str] = []
        bs = chr(92)
        for ch in stub:
            if en:
                en = False
                continue
            if ch == bs and ins:
                en = True
                continue
            if ch == '"':
                ins = not ins
                continue
            if ins:
                continue
            if ch == "{":
                stack.append("}")
            elif ch == "[":
                stack.append("]")
            elif ch in "]}":
                if stack:
                    stack.pop()
        return "".join(reversed(stack))

    for cut in reversed(salvage_points):
        stub = text[: cut + 1].rstrip().rstrip(",")
        suffix = _close_suffix(stub)
        candidate = stub + suffix
        try:
            result = json.loads(candidate)
            if isinstance(result, dict):
                return result
        except json.JSONDecodeError:
            continue

    return None


_RANGE_RE = re.compile(r"^\s*([\d]+(?:\.\d+)?)\s*[-–]\s*([\d]+(?:\.\d+)?)\s*$")


def _coerce_numeric_strings(obj: Any) -> Any:
    """
    Recursively walk extracted JSON, converting numeric-looking strings to float.

    Two cases handled (ported from llm_for_cement table_extractor):
    1. Range strings: "30-40" or "30–40" → midpoint float 35.0
    2. Plain numeric strings: "42.5" → 42.5

    Only applied to leaf values in dicts/lists; does not touch keys.
    Strings that represent non-numeric content (mix IDs, units, etc.) are left alone.
    """
    if isinstance(obj, dict):
        return {k: _coerce_numeric_strings(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_coerce_numeric_strings(item) for item in obj]
    if isinstance(obj, str):
        stripped = obj.strip()
        m = _RANGE_RE.match(stripped)
        if m:
            try:
                lo, hi = float(m.group(1)), float(m.group(2))
                return (lo + hi) / 2.0
            except ValueError:
                pass
        # plain numeric
        try:
            return float(stripped)
        except ValueError:
            pass
    return obj


def make_api_client(config: ProductionConfig) -> "ResponsesAPIClient | ChatCompletionsClient":
    """Return the appropriate client based on config.provider."""
    if config.provider == "litellm_chat":
        return ChatCompletionsClient(config)
    return ResponsesAPIClient(config)


def extraction_user_text(packet: dict[str, Any]) -> str:
    compact = dict(packet)
    compact["pages"] = [{key: value for key, value in page.items() if key != "image_path"} for page in packet["pages"]]
    compact["tables"] = [
        {key: value for key, value in table.items() if key not in {"csv_path"}}
        for table in packet["tables"]
    ]
    return "CONTEXT_PACKET_JSON:\n" + json.dumps(compact, ensure_ascii=False)


def evidence_index(extraction: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["evidence_id"]: item for item in extraction.get("evidence", [])}


def _parse_mix_components(mixture: dict[str, Any]) -> dict[str, float | None]:
    """
    Parse a mixture's component list into normalised floats for physical checks.
    Only reads components where basis='kg/m3' (or blank, which defaults to kg/m3)
    and unit is a mass-per-volume unit.  Returns None for any field not found.
    """
    KGM3_UNITS = {"kg/m3", "kg/m³", "kg m-3", "kgm-3", ""}
    cat_kg: dict[str, float] = {}
    wb_from_components: float | None = None

    water_kg: float | None = None
    binder_kg: float | None = None

    for comp in mixture.get("components", []):
        amt = comp.get("amount")
        if amt is None:
            continue
        unit = (comp.get("unit") or "").lower().replace(" ", "")
        basis = (comp.get("basis") or "").lower().replace(" ", "")
        if unit not in KGM3_UNITS or basis not in {"kg/m3", "kg/m³", ""}:
            continue  # skip %, ratio, g/L, etc.
        cat = (comp.get("category") or "").lower()
        role = (comp.get("role_in_mix") or "").lower()
        if cat == "liquid" or "water" in role:
            water_kg = float(amt)
        elif cat == "binder":
            cat_kg["binder"] = cat_kg.get("binder", 0.0) + float(amt)

    # try to reconstruct binder total from per-binder components
    binder_total = cat_kg.get("binder")

    # compute w/b if both available
    if water_kg is not None and binder_total and binder_total > 0:
        wb_from_components = water_kg / binder_total

    return {
        "water_kg": water_kg,
        "binder_kg": binder_total,
        "wb_computed": wb_from_components,
    }


def deterministic_validate(extraction: dict[str, Any], config: ProductionConfig) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    mixture_ids = {mix.get("mixture_id") for mix in extraction.get("mixtures", [])}
    evidence_ids = set(evidence_index(extraction))
    seen: set[tuple[Any, ...]] = set()

    # ── build per-mixture result lists for cross-age checks ──────────────
    mix_results: dict[str, list[dict[str, Any]]] = {}
    for result in extraction.get("results", []):
        mid = result.get("mixture_id")
        mix_results.setdefault(mid, []).append(result)

    # ── per-result checks ─────────────────────────────────────────────────
    for result in extraction.get("results", []):
        rid = result.get("result_id")

        # --- existing 8 rules (unchanged) ---
        if result.get("mixture_id") not in mixture_ids:
            issues.append({"record_id": rid, "code": "UNKNOWN_MIXTURE", "priority": "high"})
        missing_evidence = [eid for eid in result.get("evidence_ids", []) if eid not in evidence_ids]
        if not result.get("evidence_ids") or missing_evidence:
            issues.append({"record_id": rid, "code": "INVALID_EVIDENCE_LINK", "priority": "high"})
        value = result.get("value")
        if value is not None and not (config.strength_min_mpa <= float(value) <= config.strength_max_mpa):
            issues.append({"record_id": rid, "code": "IMPLAUSIBLE_STRENGTH", "priority": "high"})
        if result.get("age_days") is None:
            issues.append({"record_id": rid, "code": "MISSING_AGE", "priority": "high"})
        unit = (result.get("unit") or "").lower().replace(" ", "")
        if unit not in {"mpa", "n/mm2", "n/mm²"}:
            issues.append({"record_id": rid, "code": "INVALID_STRENGTH_UNIT", "priority": "high"})
        key = (result.get("mixture_id"), result.get("property"), result.get("age_days"), result.get("value"))
        if key in seen:
            issues.append({"record_id": rid, "code": "DUPLICATE_RESULT", "priority": "medium"})
        seen.add(key)
        cited_text = " ".join(evidence_index(extraction).get(eid, {}).get("evidence_text", "") for eid in result.get("evidence_ids", []))
        if NEGATIVE_PROPERTY.search(cited_text) and not STRENGTH_TERMS.search(cited_text):
            issues.append({"record_id": rid, "code": "PROPERTY_CONTEXT_CONFLICT", "priority": "high"})
        if result.get("is_approximate") or result.get("is_derived"):
            issues.append({"record_id": rid, "code": "APPROXIMATE_OR_DERIVED", "priority": "medium"})

        # --- NEW: unit-value plausibility (catches kPa, kN mis-mapped to MPa field) ---
        # If unit passes the MPa check above but the value is suspiciously large,
        # flag it — compressive strength >300 MPa is physically implausible for
        # normal/HPC concrete (UHPC upper bound ~250 MPa, RPC ~350 MPa max ever recorded)
        if value is not None and unit in {"mpa", "n/mm2", "n/mm²"} and float(value) > 300:
            issues.append({
                "record_id": rid,
                "code": "STRENGTH_EXCEEDS_PHYSICAL_UPPER_BOUND",
                "priority": "high",
                "detail": f"value={value} MPa > 300 — possible kPa→MPa unit confusion or figure axis misread",
            })

    # ── per-mixture checks (need full result set for this mixture) ────────
    for mixture in extraction.get("mixtures", []):
        mid = mixture.get("mixture_id")
        results_for_mix = mix_results.get(mid, [])

        # build age→value map (only exact/text values, skip figure estimates for Abrams)
        age_val: dict[int, float] = {}
        for r in results_for_mix:
            a = r.get("age_days")
            v = r.get("value")
            vs = r.get("value_status", "")
            if a is not None and v is not None and vs not in ("approximate_figure_value", "derived_value"):
                age_val[int(a)] = float(v)

        # parse components into wb/binder/water
        comp_info = _parse_mix_components(mixture)
        wb_computed = comp_info["wb_computed"]

        fc28 = age_val.get(28)
        fc7  = age_val.get(7)
        fc56 = age_val.get(56)
        fc90 = age_val.get(90)

        # --- NEW: Abrams law (4-tier, ported from llm_for_cement) ---
        # Only applied when w/b can be computed from components in kg/m³ basis.
        # Thresholds from Abrams law calibration (llm_for_cement physical_rules.py):
        #   w/b ≥ 0.65 → fc28 <= 100 MPa physically
        #   w/b ≥ 0.55 → fc28 <= 130 MPa
        #   w/b ≥ 0.45 → fc28 <= 160 MPa
        #   w/b ≥ 0.35 → fc28 <= 200 MPa
        if wb_computed is not None and fc28 is not None:
            _abrams_tiers = [
                (0.65, 100.0),
                (0.55, 130.0),
                (0.45, 160.0),
                (0.35, 200.0),
            ]
            for wb_thresh, fc_thresh in _abrams_tiers:
                if wb_computed >= wb_thresh and fc28 > fc_thresh:
                    issues.append({
                        "record_id": mid,
                        "code": "ABRAMS_LAW_VIOLATION",
                        "priority": "high",
                        "detail": (
                            f"computed w/b={wb_computed:.3f} >= {wb_thresh} "
                            f"but fc28={fc28} MPa > {fc_thresh} — "
                            "violates Abrams law; likely figure axis misread or cross-row error"
                        ),
                    })
                    break

        # --- NEW: strength monotonicity (7d ≤ 28d ≤ 56d ≤ 90d) ---
        # A 28d value < 50% of 7d value is physically impossible under normal curing.
        # Ported from llm_for_cement: cs.d7 and cs.d28 and cs.d28 < cs.d7 * 0.5
        if fc7 is not None and fc28 is not None and fc28 < fc7 * 0.5:
            issues.append({
                "record_id": mid,
                "code": "STRENGTH_MONOTONICITY_VIOLATED",
                "priority": "high",
                "detail": (
                    f"fc28={fc28} MPa < 50% of fc7={fc7} MPa — "
                    "strength regressed severely between 7d and 28d; "
                    "likely cross-row extraction or legend swap"
                ),
            })
        if fc28 is not None and fc90 is not None and fc90 < fc28 * 0.7:
            issues.append({
                "record_id": mid,
                "code": "STRENGTH_MONOTONICITY_VIOLATED",
                "priority": "medium",
                "detail": (
                    f"fc90={fc90} MPa < 70% of fc28={fc28} MPa — "
                    "strength regressed from 28d to 90d; unusual unless retrogression mix"
                ),
            })

        # --- NEW: fc7 == fc28 and both > 50 MPa (strength frozen — possible misread) ---
        # Ported from llm_for_cement: cs.d7 == cs.d28 and cs.d7 > 50
        if fc7 is not None and fc28 is not None and fc7 == fc28 and fc7 > 50:
            issues.append({
                "record_id": mid,
                "code": "STRENGTH_FROZEN_AT_7D",
                "priority": "medium",
                "detail": (
                    f"fc7 = fc28 = {fc7} MPa > 50 — "
                    "zero strength gain from 7d to 28d is physically implausible; "
                    "possible figure axis or legend misread"
                ),
            })

        # --- NEW: w/b internal consistency check ---
        # If both wb_computed (from components) and a stated w/b ratio exist in
        # evidence text, a large discrepancy suggests partial binder extraction.
        # CemLit-IE does not store a separate w/b field, so we only check
        # when wb_computed is available and flag if binder seems incomplete
        # (water / binder > 1.5 when computed from kg/m³ components).
        water_kg = comp_info["water_kg"]
        binder_kg = comp_info["binder_kg"]
        if (water_kg is not None and binder_kg is not None
                and binder_kg > 100 and water_kg / binder_kg > 1.5):
            issues.append({
                "record_id": mid,
                "code": "WB_IMPLAUSIBLY_HIGH",
                "priority": "medium",
                "detail": (
                    f"water={water_kg:.0f} / binder={binder_kg:.0f} = "
                    f"{water_kg/binder_kg:.2f} > 1.5 — "
                    "likely partial binder extraction (SCMs not captured as binder) "
                    "or water component mis-categorised"
                ),
            })

        # ── component checks ───────────────────────────────────────────────
        for component in mixture.get("components", []):
            if component.get("amount") is not None and (not component.get("unit") or not component.get("basis")):
                issues.append({
                    "record_id": mid,
                    "code": "COMPONENT_UNIT_OR_BASIS_MISSING",
                    "priority": "high",
                })

    return issues


def build_review_items(extraction: dict[str, Any], issues: list[dict[str, Any]], verifications: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    counter = 1
    paper_id = extraction.get("paper_id", "")
    for issue in issues:
        items.append({
            "review_id": f"{paper_id}_Q{counter:04d}",
            "target_record_ids": issue.get("record_id"),
            "priority": issue.get("priority", "medium"),
            "reason_code": issue.get("code"),
            "question": f"Please verify record {issue.get('record_id')}: {issue.get('code')}.",
            "suggested_action": "Accept, correct, reject, or mark uncertain using the cited evidence.",
            "human_answer": None,
            "final_decision": None,
        })
        counter += 1
    for verification in verifications:
        if verification.get("verdict") == "supported" and float(verification.get("confidence", 0)) >= 0.95:
            continue
        items.append({
            "review_id": f"{paper_id}_Q{counter:04d}",
            "target_record_ids": verification.get("record_id"),
            "priority": "high" if verification.get("verdict") == "contradicted" else "medium",
            "reason_code": f"VERIFIER_{str(verification.get('verdict', '')).upper()}",
            "question": "; ".join(verification.get("review_reasons", [])) or "Verifier did not fully support this record.",
            "suggested_action": "Compare the proposed record with its exact cited evidence.",
            "human_answer": None,
            "final_decision": None,
        })
        counter += 1
    for unresolved in extraction.get("unresolved_items", []):
        items.append({
            "review_id": f"{paper_id}_Q{counter:04d}",
            "target_record_ids": unresolved.get("target_id"),
            "priority": unresolved.get("priority", "medium"),
            "reason_code": unresolved.get("reason_code"),
            "question": unresolved.get("question"),
            "suggested_action": "Review the source page and fill only if explicitly supported.",
            "human_answer": None,
            "final_decision": None,
        })
        counter += 1
    return items


def derive_fc28_from_other_ages(extraction: dict[str, Any]) -> dict[str, Any]:
    """
    For mixtures with no 28d compressive-strength result, derive a fc28-equivalent
    from results at other ages using calibrated age-conversion ratios.

    Rationale (ported from llm_for_cement backfill_estimate_fc28_from_age):
    - OPC concrete strength development follows a well-known maturity curve.
    - If a paper reports only 7d or 56d results, we can estimate fc28 with
      reasonable confidence.
    - The derived result is tagged value_status="derived_value", is_derived=True,
      and age_days=28 so it flows into downstream ML pipelines without manual edits.
    - Only applied to exact_table_value or explicit_text_value results (not figure
      estimates, which are already approximate).

    Calibrated ratios (fc_age / fc28) — from llm_for_cement OPC DB calibration
    and Neville 2011 concrete strength tables:
      d1: 0.40   d3: 0.65   d7: 0.76   d14: 0.90
      d56: 1.07  d90: 1.10  d180: 1.15  d365: 1.20

    SCM blends develop strength more slowly; ratios are reduced by ~10%.
    Heuristic: if any component is categorised as 'activator' (AAM/geopolymer),
    skip derivation (maturity curve is different).
    """
    # Ratios: fc_at_age / fc28  →  fc28 = fc_at_age / ratio
    OPC_RATIOS: dict[int, float] = {
        1: 0.40, 3: 0.65, 7: 0.76, 14: 0.90,
        56: 1.07, 90: 1.10, 180: 1.15, 365: 1.20,
    }
    # Reduce ratios for SCM-heavy blends (activator → skip entirely)
    SCM_PENALTY = 0.90  # multiply OPC ratio by this factor for SCM blends

    # Index existing results by (mixture_id, age_days)
    existing: dict[tuple[str, int], bool] = {}
    for r in extraction.get("results", []):
        mid = r.get("mixture_id", "")
        age = r.get("age_days")
        if age is not None:
            existing[(mid, int(age))] = True

    # Determine which mixtures are SCM or AAM
    mix_is_aam: set[str] = set()
    mix_has_scm: set[str] = set()
    for mixture in extraction.get("mixtures", []):
        mid = mixture.get("mixture_id", "")
        for comp in mixture.get("components", []):
            cat = (comp.get("category") or "").lower()
            if cat == "activator":
                mix_is_aam.add(mid)
            if cat == "binder" and (comp.get("component_standard") or "").lower() not in (
                "cement", "opc", "ordinary portland cement", "portland cement"
            ):
                mix_has_scm.add(mid)

    new_results: list[dict[str, Any]] = []
    result_counter = len(extraction.get("results", []))

    for mixture in extraction.get("mixtures", []):
        mid = mixture.get("mixture_id", "")
        if mid in mix_is_aam:
            continue  # AAM maturity curve unknown, skip
        if (mid, 28) in existing:
            continue  # already have a 28d result

        # Find the best donor age for this mixture
        # Prefer: 56d (closest post-28d) > 14d > 7d > 90d > 3d
        PREFERRED_ORDER = [56, 14, 7, 90, 3, 1, 180, 365]
        donor: dict[str, Any] | None = None
        donor_age: int | None = None
        for age in PREFERRED_ORDER:
            if (mid, age) not in existing:
                continue
            # find the actual result record
            for r in extraction.get("results", []):
                if (r.get("mixture_id") == mid
                        and r.get("age_days") == age
                        and r.get("value") is not None
                        and r.get("value_status") in (
                            "exact_table_value", "explicit_text_value")):
                    donor = r
                    donor_age = age
                    break
            if donor:
                break

        if not donor or donor_age is None:
            continue

        ratio = OPC_RATIOS.get(donor_age)
        if ratio is None:
            continue
        if mid in mix_has_scm:
            ratio *= SCM_PENALTY

        fc28_est = round(float(donor["value"]) / ratio, 2)
        # Safety bounds: 1–350 MPa
        if not (1.0 <= fc28_est <= 350.0):
            continue

        result_counter += 1
        new_id = f"{mid}_D{result_counter:03d}_fc28est"
        new_results.append({
            "result_id": new_id,
            "mixture_id": mid,
            "mixture_original_id": donor.get("mixture_original_id"),
            "property": "compressive_strength",
            "age_days": 28,
            "age_text_original": f"derived from {donor_age}d result",
            "value": fc28_est,
            "unit": "MPa",
            "unit_original": "MPa",
            "specimen_type": donor.get("specimen_type"),
            "condition_ids": donor.get("condition_ids", []),
            "value_status": "derived_value",
            "is_derived": True,
            "is_approximate": True,
            "estimated_error_mpa": round(abs(fc28_est * 0.10), 2),  # ±10% conservative
            "evidence_ids": donor.get("evidence_ids", []),
        })

    if new_results:
        extraction = dict(extraction)
        extraction["results"] = list(extraction.get("results", [])) + new_results
        existing_meta = extraction.get("_provenance", {})
        extraction["_provenance"] = {
            **existing_meta,
            "derived_fc28_count": len(new_results),
        }

    return extraction


def verify_results(
    extraction: dict[str, Any],
    client: ResponsesAPIClient,
    config: ProductionConfig,
) -> list[dict[str, Any]]:
    evidence = evidence_index(extraction)
    outputs: list[dict[str, Any]] = []
    for result in extraction.get("results", []):
        cited = [evidence[eid] for eid in result.get("evidence_ids", []) if eid in evidence]
        user_text = json.dumps({"record": result, "cited_evidence": cited}, ensure_ascii=False)
        verified, metadata = client.structured_response(
            model=config.verifier_model,
            instructions=VERIFIER_INSTRUCTIONS,
            user_text=user_text,
            schema_path=DEFAULT_VERIFY_SCHEMA,
            schema_name="cemlit_record_verification",
        )
        verified["_api_metadata"] = metadata
        outputs.append(verified)
    return outputs


def export_review_workbook(
    paper: PaperRecord,
    packet: dict[str, Any],
    extraction: dict[str, Any],
    review_items: list[dict[str, Any]],
    out_path: Path,
) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    navy, yellow, white, blue = "1F4E78", "FFF2CC", "FFFFFF", "D9EAF7"

    def add_sheet(name: str, headers: list[str], rows: list[list[Any]], review_start: int | None = None):
        ws = wb.create_sheet(name)
        ws.append(headers)
        for row in rows:
            ws.append(row)
        for cell in ws[1]:
            cell.font = Font(bold=True, color=white)
            cell.fill = PatternFill("solid", fgColor=navy)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for row in ws.iter_rows():
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        if review_start:
            fill = PatternFill("solid", fgColor=yellow)
            for row in range(2, ws.max_row + 1):
                for col in range(review_start, len(headers) + 1):
                    ws.cell(row, col).fill = fill
        for col, header in enumerate(headers, start=1):
            width = min(70, max(12, len(header) + 3))
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.sheet_view.showGridLines = False
        return ws

    readme = wb.create_sheet("README")
    for row in [
        ["CemLit-IE API Review Workbook", ""],
        ["paper_id", paper.paper_id],
        ["doi", paper.doi],
        ["input_hash", packet.get("input_hash")],
        ["review rule", "Figure/derived/ambiguous values always require human review."],
        ["decision labels", "accept / correct / reject / uncertain"],
    ]:
        readme.append(row)
    readme["A1"].font = Font(size=14, bold=True, color=white)
    readme["A1"].fill = PatternFill("solid", fgColor=navy)
    readme.merge_cells("A1:B1")
    readme.column_dimensions["A"].width = 24
    readme.column_dimensions["B"].width = 100

    add_sheet("paper", ["paper_id", "pdf_filename", "doi", "title", "authors", "journal", "year", "status", "notes"], [[
        paper.paper_id, Path(paper.pdf_path).name, paper.doi, paper.title, paper.authors, paper.journal,
        paper.year, "prefilled_for_human_review", None,
    ]], 8)

    component_rows = []
    for mixture in extraction.get("mixtures", []):
        for index, component in enumerate(mixture.get("components", []), start=1):
            component_rows.append([
                f"{mixture.get('mixture_id')}_C{index:03d}", paper.paper_id, mixture.get("mixture_id"),
                mixture.get("mixture_original_id"), mixture.get("description"),
                component.get("component_original"), component.get("component_standard"),
                component.get("category"), component.get("role_in_mix"), component.get("amount"),
                component.get("unit"), component.get("basis"), component.get("replacement_target"),
                component.get("replacement_pct"), ";".join(component.get("evidence_ids", [])),
                None, None, component.get("derivation"),
            ])
    add_sheet("mixture_components", [
        "component_id", "paper_id", "mixture_id", "mixture_original_id", "mixture_description",
        "component_original", "component_standard", "category", "role_in_mix", "amount", "unit",
        "basis", "replacement_target", "replacement_pct", "evidence_ids", "human_decision",
        "corrected_amount", "notes",
    ], component_rows, 16)

    result_rows = []
    for result in extraction.get("results", []):
        result_rows.append([
            result.get("result_id"), paper.paper_id, result.get("mixture_id"),
            result.get("mixture_original_id"), result.get("property"), result.get("age_days"),
            result.get("unit"), result.get("value") if result.get("value_status") == "exact_table_value" else None,
            result.get("value"), result.get("value"), result.get("value_status"), result.get("is_approximate"),
            result.get("estimated_error_mpa"), ";".join(result.get("condition_ids", [])),
            ";".join(result.get("evidence_ids", [])), "uncertain" if result.get("is_approximate") else None, None,
        ])
    add_sheet("strength_results", [
        "result_id", "paper_id", "mixture_id", "mixture_original_id", "property", "age_days", "unit",
        "table_value", "recommended_value", "final_value", "value_status", "is_approximate",
        "estimated_error_mpa", "condition_ids", "evidence_ids", "human_decision", "notes",
    ], result_rows, 16)

    condition_rows = []
    for condition in extraction.get("conditions", []):
        condition_rows.append([
            condition.get("condition_id"), paper.paper_id, condition.get("condition_type"),
            ";".join(condition.get("applies_to", [])), condition.get("temperature_c"),
            condition.get("temperature_tolerance_c"), condition.get("rh_pct"), condition.get("curing_method"),
            condition.get("demould_time_days"), ";".join(map(str, condition.get("test_age_days", []))),
            condition.get("test_method"), condition.get("test_standard"), condition.get("specimen_geometry"),
            condition.get("replicate_count"), condition.get("is_inferred"),
            ";".join(condition.get("evidence_ids", [])), None, None,
        ])
    add_sheet("conditions", [
        "condition_id", "paper_id", "condition_type", "applies_to", "temperature_c",
        "temperature_tolerance_c", "rh_pct", "curing_method", "demould_time_days", "test_age_days",
        "test_method", "test_standard", "specimen_geometry", "replicate_count", "is_inferred",
        "evidence_ids", "human_decision", "notes",
    ], condition_rows, 17)

    evidence_rows = [[
        item.get("evidence_id"), paper.paper_id, item.get("source_modality"), item.get("page"),
        item.get("source_location"), item.get("evidence_text"), None, None,
    ] for item in extraction.get("evidence", [])]
    add_sheet("evidence", [
        "evidence_id", "paper_id", "source_modality", "page", "source_location",
        "evidence_text", "human_decision", "notes",
    ], evidence_rows, 7)

    review_rows = [[
        item.get("review_id"), paper.paper_id, item.get("target_record_ids"), item.get("priority"),
        item.get("reason_code"), item.get("question"), item.get("suggested_action"),
        item.get("human_answer"), item.get("final_decision"),
    ] for item in review_items]
    add_sheet("review_queue", [
        "review_id", "paper_id", "target_record_ids", "priority", "reason_code", "question",
        "suggested_action", "human_answer", "final_decision",
    ], review_rows, 8)

    figure_rows = [[
        f"{paper.paper_id}_P{page['page']:03d}", paper.paper_id, page["page"], ";".join(page.get("reasons", [])),
        "candidate_page", page.get("image_path"), "included_in_context_packet", None, None,
    ] for page in packet.get("pages", [])]
    add_sheet("figures", [
        "figure_id", "paper_id", "page", "caption_or_reason", "figure_type", "image_path",
        "extraction_status", "human_decision", "notes",
    ], figure_rows, 8)

    add_sheet("data_dictionary", ["field_or_concept", "definition"], [
        ["table_value", "Only populated for exact values read from a source table."],
        ["recommended_value", "Model prefill proposed for human review."],
        ["final_value", "Human-approved gold value."],
        ["value_status", "exact_table_value, explicit_text_value, approximate_figure_value, derived_value, or ambiguous."],
        ["human_decision", "accept, correct, reject, or uncertain."],
    ])

    preview = wb.create_sheet("table_preview")
    preview["A1"] = f"{paper.paper_id} selected source pages"
    preview["A1"].font = Font(size=14, bold=True, color=white)
    preview["A1"].fill = PatternFill("solid", fgColor=navy)
    preview.merge_cells("A1:J1")
    preview["A2"] = "These pages were sent to the extractor because they contain mixture/strength/age evidence."
    preview["A2"].fill = PatternFill("solid", fgColor=blue)
    preview.merge_cells("A2:J2")
    row = 4
    for page in packet.get("pages", []):
        path = Path(page["image_path"])
        preview.cell(row, 1, f"PDF page {page['page']} | score={page['score']} | {page['reasons']}").font = Font(bold=True)
        if path.exists():
            image = Image(str(path))
            scale = 780 / image.width
            image.width = 780
            image.height = int(image.height * scale)
            preview.add_image(image, f"A{row + 1}")
            row += int(image.height / 20) + 5
    for col in "ABCDEFGHIJ":
        preview.column_dimensions[col].width = 12
    preview.sheet_view.showGridLines = False

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    load_workbook(out_path, data_only=False)


def process_paper(
    paper: PaperRecord,
    out_dir: Path,
    config: ProductionConfig,
    mode: str,
    overwrite: bool = False,
) -> dict[str, Any]:
    paper_dir = out_dir / "papers" / paper.paper_id
    paper_dir.mkdir(parents=True, exist_ok=True)
    packet_path = paper_dir / "context_packet.json"
    extraction_path = paper_dir / "extraction.json"
    verification_path = paper_dir / "verifications.json"
    validation_path = paper_dir / "validation_issues.json"
    review_path = paper_dir / "review_queue.json"
    workbook_path = out_dir / "review_workbooks" / f"{paper.paper_id}_annotation_for_review.xlsx"

    pages = parse_and_render_pdf(paper, paper_dir, config)
    tables = extract_tables(Path(paper.pdf_path), paper.paper_id, paper_dir)
    packet = build_context_packet(paper, pages, tables, config)
    packet_path.write_text(json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")

    if mode == "prepare":
        return {"paper_id": paper.paper_id, "status": "prepared", "packet": str(packet_path)}

    if extraction_path.exists() and not overwrite:
        extraction = json.loads(extraction_path.read_text(encoding="utf-8"))
        api_metadata = {"cache_hit": True}
    else:
        client = make_api_client(config)
        image_paths = [page["image_path"] for page in packet["pages"]] if config.send_page_images else []
        _instructions = (SIMPLE_EXTRACTOR_INSTRUCTIONS
                         if config.ablation_simple_prompt
                         else EXTRACTOR_INSTRUCTIONS)
        extraction, api_metadata = client.structured_response(
            model=config.vision_model if image_paths else config.model,
            instructions=_instructions,
            user_text=extraction_user_text(packet),
            schema_path=DEFAULT_SCHEMA,
            schema_name="cemlit_production_extraction",
            image_paths=image_paths,
        )
        extraction["_provenance"] = {
            "provider": config.provider,
            "model": api_metadata.get("model"),
            "prompt_version": config.prompt_version,
            "schema_version": config.schema_version,
            "input_hash": packet["input_hash"],
            "request_timestamp": utc_now(),
            **api_metadata,
        }
        extraction_path.write_text(json.dumps(extraction, ensure_ascii=False, indent=2), encoding="utf-8")

    issues = deterministic_validate(extraction, config)
    # Derive fc28-equivalent from other ages for mixtures that lack a 28d result
    extraction = derive_fc28_from_other_ages(extraction)
    validation_path.write_text(json.dumps(issues, ensure_ascii=False, indent=2), encoding="utf-8")
    verifications: list[dict[str, Any]] = []
    if mode == "full":
        client = make_api_client(config)
        verifications = verify_results(extraction, client, config)
        verification_path.write_text(json.dumps(verifications, ensure_ascii=False, indent=2), encoding="utf-8")
    elif verification_path.exists():
        verifications = json.loads(verification_path.read_text(encoding="utf-8"))
    reviews = build_review_items(extraction, issues, verifications)
    review_path.write_text(json.dumps(reviews, ensure_ascii=False, indent=2), encoding="utf-8")
    export_review_workbook(paper, packet, extraction, reviews, workbook_path)
    return {
        "paper_id": paper.paper_id,
        "status": "complete",
        "mixtures": len(extraction.get("mixtures", [])),
        "results": len(extraction.get("results", [])),
        "validation_issues": len(issues),
        "review_items": len(reviews),
        "workbook": str(workbook_path),
    }


def run_batch(
    *,
    papers_dir: Path | None,
    manifest: Path | None,
    out_dir: Path,
    config: ProductionConfig,
    mode: str,
    limit: int = 0,
    overwrite: bool = False,
) -> list[dict[str, Any]]:
    papers = read_manifest(manifest) if manifest else discover_pdfs(papers_dir)  # type: ignore[arg-type]
    if limit:
        papers = papers[:limit]
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    log_path = out_dir / "run_log.jsonl"

    def run_one(index: int, paper: PaperRecord) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            result = process_paper(paper, out_dir, config, mode, overwrite)
        except Exception as exc:
            result = {"paper_id": paper.paper_id, "status": "error", "error": str(exc)}
        result["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        result["position"] = f"{index}/{len(papers)}"
        result["_index"] = index
        return result

    with log_path.open("a", encoding="utf-8") as log:
        workers = max(1, min(config.max_concurrency, len(papers) or 1))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(run_one, index, paper): index
                for index, paper in enumerate(papers, start=1)
            }
            for future in as_completed(futures):
                result = future.result()
                index = int(result.pop("_index"))
                result["position"] = f"{index}/{len(papers)}"
                results.append(result)
                log.write(json.dumps(result, ensure_ascii=False) + "\n")
                log.flush()
                print(json.dumps(result, ensure_ascii=False))
    results.sort(key=lambda item: int(str(item["position"]).split("/", 1)[0]))
    (out_dir / "run_summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return results
