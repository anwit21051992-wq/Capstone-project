"""
compliance_patterns.py — Deterministic advice / return-figure detectors (architecture §9.1).

Layer-1 (code) enforcement shared by the Compliance Agent, the Reviewer and the
weekly-loop validators. Patterns live in config/compliance_patterns.yaml.

The fee-% rule: a percentage is allowed only in a sentence that names a fee term
("Exit load: 1% if redeemed within 1 year"). Any other percentage is flagged.

The fee terms are the YAML list **plus the taxonomy's fee vocabulary** (the ``fees_charges`` subtopic
keywords and prefilter words: brokerage, charges, fee, GST, commission, expense, exit load, stamp duty).
With the four terms alone, 9 of 350 real substantive reviews (2.6%) were flagged as returns because they
stated a brokerage percentage such as ".1%" (task 3.4, arch §9.1). ``fee_terms_exclude`` removes words
that the taxonomy uses to find reviews but that are not fee terms ("hidden").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from src.core.taxonomy import FEE_THEME, Taxonomy, taxonomy

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "compliance_patterns.yaml"

_PERCENT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|percent\b)", re.IGNORECASE)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+")
_ABBREVIATIONS = ("approx.", "no.", "e.g.", "i.e.", "rs.", "vs.", "etc.", "inc.", "ltd.")


class PatternConfig(BaseModel):
    version: int
    fee_terms: list[str]
    fee_terms_exclude: list[str] = Field(default_factory=list)
    returns_exceptions: list[str] = Field(default_factory=list)
    returns_patterns: list[str]
    advice_language_patterns: list[str]
    advice_request_patterns: list[str]


@dataclass(frozen=True)
class Hit:
    kind: Literal["returns", "advice"]
    match: str
    sentence: str


def split_sentences(text: str) -> list[str]:
    """Sentence splitter for the reply cap (architecture §5.3).

    Splits after . ! ? followed by whitespace. Decimals ("0.78%") and URLs never
    contain that, and a fixed abbreviation list does not end a sentence.
    """
    parts = [p for p in _SENTENCE_END_RE.split(text.strip()) if p]
    sentences: list[str] = []
    for part in parts:
        if sentences and sentences[-1].lower().endswith(_ABBREVIATIONS):
            sentences[-1] = f"{sentences[-1]} {part}"
        else:
            sentences.append(part)
    return sentences


def _compile(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(rf"\b(?:{p})\b", re.IGNORECASE) for p in patterns]


def taxonomy_fee_terms(tax: Taxonomy) -> list[str]:
    """The fee vocabulary of the taxonomy: ``fees_charges`` keywords and prefilter words."""
    theme = tax.themes[FEE_THEME]
    words = [
        kw for sub in theme.subtopics.values() for kw in sub.keywords
    ] + theme.prefilter_keywords
    return list(dict.fromkeys(w.lower() for w in words))


class ComplianceScanner:
    def __init__(self, config: PatternConfig, tax: Taxonomy | None = None) -> None:
        self.config = config
        excluded = {t.lower() for t in config.fee_terms_exclude}
        terms = [t.lower() for t in config.fee_terms] + (taxonomy_fee_terms(tax) if tax else [])
        self.fee_terms: tuple[str, ...] = tuple(
            t for t in dict.fromkeys(terms) if t not in excluded
        )
        self._fee_terms = _compile([re.escape(t) for t in self.fee_terms])
        self._returns = _compile(config.returns_patterns)
        self._returns_exceptions = [re.compile(p, re.IGNORECASE) for p in config.returns_exceptions]
        self._advice_language = _compile(config.advice_language_patterns)
        self._advice_request = _compile(config.advice_request_patterns)

    def _names_fee(self, sentence: str) -> bool:
        return any(p.search(sentence) for p in self._fee_terms)

    def scan_returns(self, text: str) -> list[Hit]:
        hits: list[Hit] = []
        for sentence in split_sentences(text):
            excused = [m.span() for p in self._returns_exceptions for m in p.finditer(sentence)]
            for pattern in self._returns:
                hits += [
                    Hit("returns", m.group(0), sentence)
                    for m in pattern.finditer(sentence)
                    if not any(a <= m.start() and m.end() <= b for a, b in excused)
                ]
            if not self._names_fee(sentence):
                hits += [
                    Hit("returns", m.group(0), sentence) for m in _PERCENT_RE.finditer(sentence)
                ]
        return hits

    def scan_advice(self, text: str, mode: Literal["inbound", "outbound"]) -> list[Hit]:
        patterns = self._advice_request if mode == "inbound" else self._advice_language
        return [
            Hit("advice", m.group(0), sentence)
            for sentence in split_sentences(text)
            for pattern in patterns
            for m in pattern.finditer(sentence)
        ]


def load_scanner(path: Path = DEFAULT_PATH, tax: Taxonomy | None = taxonomy) -> ComplianceScanner:
    with open(path, encoding="utf-8") as f:
        return ComplianceScanner(PatternConfig.model_validate(yaml.safe_load(f)), tax)


compliance_scanner = load_scanner()
