"""Shared regex patterns and vocabularies for cement literature mining."""

from __future__ import annotations

import re

DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")

MIX_ID_RE = re.compile(
    r"\b(?:M\d{1,3}|Mix\s*[A-Z0-9]+|Mixture\s*[A-Z0-9]+|Control|CTRL|REF|FA\d{1,3}|NS\d{1,3}|SF\d{1,3}|S\d{1,3})\b",
    re.I,
)

AGE_RE = re.compile(
    r"\b(?P<age>1|3|7|14|21|28|56|60|90|120|180|365)\s*[- ]?\s*(?:d|day|days)\b",
    re.I,
)

STRENGTH_VALUE_RE = re.compile(
    r"(?P<value>\d{1,3}(?:\.\d+)?)\s*(?P<unit>MPa|N/mm2|N/mm\^2|psi)\b",
    re.I,
)

STRENGTH_CONTEXT_RE = re.compile(
    r"compressive\s+strength|compression\s+strength|cube\s+strength|cylinder\s+strength|f['’]?\s*c",
    re.I,
)

COMPONENT_TERMS = {
    "cement": ["cement", "ordinary portland cement", "opc", "portland cement", "gu cement"],
    "water": ["water"],
    "fly_ash": ["fly ash", "fa"],
    "slag": ["slag", "ggbs", "gGBS", "ground granulated blast furnace slag"],
    "silica_fume": ["silica fume", "sf"],
    "nano_silica": ["nano silica", "nano-silica", "nanosilica", "ns"],
    "nano_alumina": ["nano alumina", "nano-alumina", "nanoalumina"],
    "sand": ["sand", "fine aggregate"],
    "aggregate": ["aggregate", "coarse aggregate", "gravel", "crushed stone"],
    "fiber": ["fiber", "fibre", "frp", "afrp", "cfrp", "gfrp"],
    "admixture": ["admixture", "superplasticizer", "plasticizer", "water reducer"],
    "limestone": ["limestone", "limestone powder"],
    "metakaolin": ["metakaolin", "calcined clay"],
}

COMPONENT_RE = re.compile(
    r"\b(" + "|".join(re.escape(term) for terms in COMPONENT_TERMS.values() for term in terms) + r")\b",
    re.I,
)

AMOUNT_RE = re.compile(
    r"(?P<amount>\d{1,5}(?:\.\d+)?)\s*(?P<unit>kg/m3|kg/m\^3|kg m-3|kg/m³|%|wt%|g|kg)\b",
    re.I,
)

CONDITION_PATTERNS = {
    "relative_humidity": re.compile(r"\b(?:RH|relative humidity)\s*(?:=|of|:)?\s*(\d{1,3})\s*%", re.I),
    "temperature": re.compile(r"\b(\d{1,3}(?:\.\d+)?)\s*(?:°C|℃|degrees?\s*C|C)\b", re.I),
    "co2": re.compile(r"\bCO2|CO₂|carbon dioxide\b", re.I),
    "curing": re.compile(r"\bcur(?:e|ed|ing)\b", re.I),
    "exposure": re.compile(r"\bexpos(?:e|ed|ure)|sulfate|chloride|carbonation|freeze[- ]thaw\b", re.I),
    "testing": re.compile(r"\bASTM|EN\s*\d+|BS\s*\d+|test(?:ed|ing)?|load(?:ing)? rate\b", re.I),
}


def normalize_component_name(name: str) -> tuple[str, str]:
    """Return standardized component name and broad category."""
    lower = name.lower().strip()
    for standard, terms in COMPONENT_TERMS.items():
        if any(lower == term.lower() for term in terms):
            if standard in {"cement"}:
                return standard, "cement"
            if standard in {"water"}:
                return standard, "water"
            if standard in {"fly_ash", "slag", "silica_fume", "limestone", "metakaolin"}:
                return standard, "scm"
            if standard in {"nano_silica", "nano_alumina"}:
                return standard, "nano_material"
            if standard in {"sand", "aggregate"}:
                return standard, "aggregate"
            if standard == "fiber":
                return standard, "fiber_or_confinement"
            if standard == "admixture":
                return standard, "admixture"
            return standard, "other"
    return lower.replace(" ", "_"), "other"


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\x00", " ")).strip()
