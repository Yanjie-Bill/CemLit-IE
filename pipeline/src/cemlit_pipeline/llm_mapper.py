"""LLM mapping interface.

The default mapper is deterministic and local so the pipeline is immediately
runnable. `OpenAICompatibleMapper` can call OpenAI-compatible chat-completion
endpoints when credentials are supplied through environment variables.
"""

from __future__ import annotations

import csv
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass
class LLMMappingResult:
    table_id: str
    json_text: str
    status: str = "ok"
    error: str = ""

    def as_json(self) -> dict[str, object]:
        try:
            return json.loads(self.json_text)
        except json.JSONDecodeError:
            return {"mixture_name": "", "components": [], "compressive_strength": []}


class RuleBasedMapper:
    """Strict-JSON placeholder mapper for table candidates."""

    def map_table(self, table_id: str, table_text: str) -> LLMMappingResult:
        payload = {
            "table_id": table_id,
            "mixture_name": "",
            "components": [],
            "compressive_strength": [],
        }
        return LLMMappingResult(table_id=table_id, json_text=json.dumps(payload, ensure_ascii=False))


class OpenAICompatibleMapper:
    """Minimal OpenAI-compatible JSON mapper using only the standard library."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: int = 90,
        max_retries: int = 3,
    ):
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY") or os.environ.get("CEMLIT_LLM_API_KEY")
        self.base_url = (base_url or os.environ.get("CEMLIT_LLM_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.model = model or os.environ.get("CEMLIT_LLM_MODEL") or "gpt-4.1-mini"
        self.timeout = timeout
        self.max_retries = max_retries
        if not self.api_key:
            raise ValueError("Missing OPENAI_API_KEY or CEMLIT_LLM_API_KEY.")

    def map_table(self, table_id: str, table_text: str) -> LLMMappingResult:
        messages = [
            {"role": "system", "content": EXTRACTION_PROMPT},
            {"role": "user", "content": f"table_id: {table_id}\n\nTABLE_TEXT:\n{table_text[:12000]}"},
        ]
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        last_error = ""
        for attempt in range(1, self.max_retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                text = data["choices"][0]["message"]["content"]
                json.loads(text)
                return LLMMappingResult(table_id=table_id, json_text=text, status="ok")
            except (urllib.error.URLError, urllib.error.HTTPError, KeyError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                if attempt < self.max_retries:
                    time.sleep(2**attempt)
        return LLMMappingResult(table_id=table_id, json_text="{}", status="error", error=last_error)


def read_table_csv_as_text(csv_path: Path) -> str:
    cells = []
    with csv_path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.reader(f):
            cells.append(" | ".join(cell.strip() for cell in row if cell and cell.strip()))
    return "\n".join(line for line in cells if line)


def build_mapper(provider: str) -> RuleBasedMapper | OpenAICompatibleMapper:
    if provider == "openai-compatible":
        return OpenAICompatibleMapper()
    return RuleBasedMapper()


EXTRACTION_PROMPT = """You are extracting cement/concrete material data.
Return strict JSON only, with no natural language.

Schema:
{
  "mixture_name": "M1",
  "components": [
    {"name": "cement", "amount": 400, "unit": "kg/m3", "basis": ""}
  ],
  "compressive_strength": [
    {"value": 52, "unit": "MPa", "age": 28, "age_unit": "d"}
  ]
}

Rules:
- Preserve original mixture names.
- Use null for missing numeric values.
- Do not infer age unless the table caption or nearby prose states it.
- Return JSON only.
"""
