"""
test_sections_registry.py — Section vocabulary and registry rules for task 1.2.

Covers: the fixed section_key vocabulary, help articles as scheme-independent
sources, the production registry's topics, and validate_registry.py rejecting
topics outside the vocabulary.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

from src.core.registry import SchemeSource, SourceRegistry
from src.ingestion.sections import KNOWN_ABSENT_TOPICS, SECTION_KEYS, VALID_TOPICS

REGISTRY_PATH = Path("config/source_registry.yaml")


def _load_validate():
    spec = importlib.util.spec_from_file_location(
        "validate_registry", Path("scripts/validate_registry.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate


def _source(**overrides) -> SchemeSource:
    base = {
        "scheme_id": "x",
        "scheme_name": "X",
        "source_url": "https://groww.in/x",
        "document_type": "scheme_page",
        "domain": "groww.in",
    }
    return SchemeSource(**{**base, **overrides})


# ── Vocabulary ────────────────────────────────────────────────────────────────


def test_section_vocabulary_matches_the_plan():
    assert SECTION_KEYS == (
        "overview",
        "expense_ratio",
        "exit_load",
        "minimum_sip",
        "minimum_lumpsum",
        "elss_lock_in",
        "riskometer",
        "benchmark",
        "fund_manager",
        "underlying_etf",
        "tax",
        "statement_download",
        "account_charges",
        "brokerage",
        "regulatory_charges",
        "penalty_charges",
        "other_charges",
        "broker_registration",
        "mf_transaction_charges",
        "mf_commission_rates",
    )


def test_section_80c_is_a_valid_topic_known_to_have_no_source():
    assert "section_80c" in KNOWN_ABSENT_TOPICS
    assert "section_80c" not in SECTION_KEYS
    assert frozenset(SECTION_KEYS) | KNOWN_ABSENT_TOPICS == VALID_TOPICS


# ── Help articles are sources, not schemes ───────────────────────────────────


def test_help_article_is_scheme_independent():
    assert _source(document_type="help_article").is_scheme_independent
    assert not _source(document_type="scheme_page").is_scheme_independent


def test_active_schemes_excludes_help_articles_but_active_sources_includes_them(tmp_path):
    raw = {
        "sources": [
            {**_source(scheme_id="fund").model_dump()},
            {**_source(scheme_id="help", document_type="help_article").model_dump()},
            {**_source(scheme_id="off", active=False).model_dump()},
        ],
        "allowed_citation_domains": ["groww.in"],
        "refusal_link_domains": ["amfiindia.com"],
    }
    path = tmp_path / "reg.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    registry = SourceRegistry(path=path)

    assert [s.scheme_id for s in registry.active_schemes()] == ["fund"]
    assert [s.scheme_id for s in registry.active_sources()] == ["fund", "help"]


# ── Production registry ───────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def production() -> SourceRegistry:
    return SourceRegistry(path=REGISTRY_PATH)


def test_production_registry_has_five_schemes_two_help_articles_and_four_pricing_pages(production):
    assert len(production.active_schemes()) == 5  # mutual-fund schemes only
    help_ids = {s.scheme_id for s in production.active_sources() if s.is_scheme_independent}
    assert help_ids == {"groww-help-elss-tax-statement", "groww-help-cas"}
    products = {s.scheme_id: s.document_type for s in production.active_products()}
    assert products == dict.fromkeys(
        (
            "groww-pricing-stocks",
            "groww-pricing-fno",
            "groww-pricing-us-stocks",
            "groww-pricing-mutual-funds",
        ),
        "pricing_page",
    )
    assert len(production.active_sources()) == 11


def test_every_production_topic_is_in_the_vocabulary(production):
    for source in production.all_schemes():
        unknown = set(source.topics) - VALID_TOPICS
        assert not unknown, f"{source.scheme_id}: {sorted(unknown)}"


TRADING = {
    "account_charges",
    "brokerage",
    "regulatory_charges",
    "penalty_charges",
    "other_charges",
    "broker_registration",
}


def test_production_topics_list_every_section_each_page_has(production):
    common = {
        "overview",
        "expense_ratio",
        "exit_load",
        "minimum_sip",
        "minimum_lumpsum",
        "riskometer",
        "benchmark",
        "fund_manager",
        "tax",
    }
    expected = {
        "hdfc-large-cap": common,
        "hdfc-mid-cap": common,
        "hdfc-small-cap": common,
        "hdfc-elss": common | {"elss_lock_in", "section_80c"},
        # Minimums stay listed so their absence is logged (source-mapping §4).
        "hdfc-gold-etf-fof": common | {"underlying_etf"},
        "groww-help-elss-tax-statement": {"statement_download"},
        "groww-help-cas": {"statement_download"},
        "groww-pricing-stocks": TRADING,
        "groww-pricing-fno": TRADING,
        "groww-pricing-us-stocks": TRADING - {"penalty_charges"},
        "groww-pricing-mutual-funds": {
            "account_charges",
            "mf_transaction_charges",
            "mf_commission_rates",
        },
    }
    actual = {s.scheme_id: set(s.topics) for s in production.all_schemes()}
    assert actual == expected


def test_production_scheme_names_match_the_pages(production):
    names = {s.scheme_id: s.scheme_name for s in production.active_schemes()}
    assert names == {
        "hdfc-large-cap": "HDFC Large Cap Fund Direct Growth",
        "hdfc-mid-cap": "HDFC Mid Cap Fund Direct Growth",
        "hdfc-small-cap": "HDFC Small Cap Fund Direct Growth",
        "hdfc-elss": "HDFC ELSS Tax Saver Fund Direct Plan Growth",
        "hdfc-gold-etf-fof": "HDFC Gold ETF Fund of Fund Direct Plan Growth",
    }


# ── validate_registry.py ──────────────────────────────────────────────────────


def _write_variant(tmp_path: Path, mutate) -> Path:
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    mutate(raw)
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_validate_registry_passes_on_production():
    assert _load_validate()(REGISTRY_PATH)


def test_validate_registry_rejects_a_topic_outside_the_vocabulary(tmp_path):
    def mutate(raw):
        raw["sources"][0]["topics"].append("risk_classification")

    assert not _load_validate()(_write_variant(tmp_path, mutate))


def test_validate_registry_rejects_a_help_article_with_a_scheme_topic(tmp_path):
    def mutate(raw):
        help_entry = next(s for s in raw["sources"] if s["document_type"] == "help_article")
        help_entry["topics"] = ["exit_load"]

    assert not _load_validate()(_write_variant(tmp_path, mutate))


def test_validate_registry_rejects_a_pricing_page_with_a_scheme_topic(tmp_path):
    def mutate(raw):
        entry = next(s for s in raw["sources"] if s["document_type"] == "pricing_page")
        entry["topics"] = [*entry["topics"], "exit_load"]

    assert not _load_validate()(_write_variant(tmp_path, mutate))


def test_validate_registry_rejects_a_scheme_page_with_a_pricing_topic(tmp_path):
    def mutate(raw):
        raw["sources"][0]["topics"].append("brokerage")

    assert not _load_validate()(_write_variant(tmp_path, mutate))


def test_a_pricing_page_is_a_product_not_a_scheme():
    stocks = _source(document_type="pricing_page")
    assert stocks.is_product and not stocks.is_scheme_independent
    assert not _source(document_type="scheme_page").is_product
    assert not _source(document_type="help_article").is_product
