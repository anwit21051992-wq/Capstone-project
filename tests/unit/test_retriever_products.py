"""Retriever and Groww pricing pages (task 1.17): products are named like schemes, never confused with them."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from src.core.embedder import FakeEmbedder
from src.core.registry import SourceRegistry
from src.core.retriever import UNKNOWN_SCHEME, Retriever
from src.core.vector_store import Chunk, VectorStore

STOCKS, FNO = "groww-pricing-stocks", "groww-pricing-fno"
US, MF = "groww-pricing-us-stocks", "groww-pricing-mutual-funds"


@pytest.fixture(scope="module")
def retriever() -> Retriever:
    embedder = FakeEmbedder()
    store = VectorStore.in_memory("t_retriever_products")
    ident = embedder.identity
    store.bind_model(ident.model, ident.revision, ident.dimension)  # the model guard
    chunk = Chunk(
        "c1", "hdfc-large-cap", "https://groww.in/x", "scheme_page", date(2026, 12, 1), "h", "x"
    )
    store.upsert([chunk], embedder.embed_passages(["x"]))
    registry = SourceRegistry(path=Path("config/source_registry.yaml"))
    return Retriever(store, embedder, registry)


class TestNamingAProduct:
    @pytest.mark.parametrize(
        ("question", "named"),
        [
            ("What is the brokerage on US stocks?", [US]),
            ("What is the brokerage for stocks?", [STOCKS]),
            ("What is the brokerage for F&O trades?", [FNO]),
            ("Brokerage on futures and options", [FNO]),
            ("What is the STT on intraday trades?", [STOCKS]),
            ("What are the charges for options?", [FNO]),
            ("Is there an annual charge for a demat account?", [STOCKS]),
            ("What is the SEC fee for US shares?", [US]),
            ("What are the mutual fund commission rates?", [MF]),
            ("What is the mutual fund pricing on Groww?", [MF]),
        ],
    )
    def test_one_product(self, retriever, question, named):
        assert retriever.resolve_schemes(question) == named

    def test_us_stocks_do_not_also_name_the_indian_stocks_page(self, retriever):
        """ "us stocks" contains "stocks": the shorter alias is inside the longer one and is dropped."""
        assert STOCKS not in retriever.resolve_schemes("brokerage on US stocks")
        assert US not in retriever.resolve_schemes("brokerage on Indian stocks")

    def test_two_products_named_separately_are_both_named(self, retriever):
        assert retriever.resolve_schemes("brokerage on US stocks and on F&O") == [FNO, US]

    def test_a_product_named_twice_is_named_once(self, retriever):
        assert retriever.resolve_schemes("stocks brokerage, stocks charges") == [STOCKS]

    def test_no_product_named(self, retriever):
        assert retriever.resolve_schemes("What is the brokerage charged by Groww?") == []


class TestSchemesAreUnaffected:
    @pytest.mark.parametrize(
        ("question", "named"),
        [
            ("What is the exit load of HDFC Mid Cap?", ["hdfc-mid-cap"]),
            ("What is the expense ratio of HDFC Large Cap fund?", ["hdfc-large-cap"]),
            ("Lock-in of HDFC ELSS Tax Saver", ["hdfc-elss"]),
        ],
    )
    def test_scheme_questions_name_only_the_scheme(self, retriever, question, named):
        assert retriever.resolve_schemes(question) == named

    @pytest.mark.parametrize(
        "question",
        [
            "What is the exit load of an HDFC mutual fund?",
            "What is the expense ratio of HDFC mutual funds?",
            "Which mutual fund has the lowest exit load?",
        ],
    )
    def test_a_bare_mutual_fund_never_names_the_pricing_page(self, retriever, question):
        """If it did, an ambiguous scheme question would be narrowed to a page with no exit load at all."""
        assert retriever.resolve_schemes(question) == []

    def test_a_generic_word_that_names_a_product_does_not_hide_an_unknown_scheme(self, retriever):
        question = "What is the exit load of HDFC Flexi Cap Fund, an equity fund?"
        assert STOCKS in retriever.resolve_schemes(question)  # "equity" is a stocks alias
        result = retriever.retrieve(question)
        assert (result.status, result.reason) == ("not_covered", UNKNOWN_SCHEME)

    @pytest.mark.parametrize(
        "question",
        ["What is Zerodha's brokerage?", "What are Upstox charges?", "Angel One brokerage"],
    )
    def test_other_brokers_are_unknown_not_answered_with_groww_pricing(self, retriever, question):
        result = retriever.retrieve(question)
        assert (result.status, result.reason) == ("not_covered", UNKNOWN_SCHEME)

    @pytest.mark.parametrize(
        "question",
        ["Can I trade crypto on Groww?", "Brokerage on IPO applications", "Groww bonds charges"],
    )
    def test_groww_products_with_no_source_are_unknown_too(self, retriever, question):
        result = retriever.retrieve(question)
        assert (result.status, result.reason) == ("not_covered", UNKNOWN_SCHEME)


class TestRoutingText:
    def test_a_products_own_words_stay_in_the_routing_text(self, retriever):
        question = "stamp duty on delivery trades in stocks"
        text = retriever._strip_scheme_words(question, [STOCKS])
        assert "delivery" in text and "stocks" in text

    def test_a_schemes_name_is_still_removed(self, retriever):
        text = retriever._strip_scheme_words("exit load of HDFC Mid Cap", ["hdfc-mid-cap"])
        assert "mid cap" not in text.lower() and "exit load" in text.lower()

    def test_a_scheme_and_a_product_together_strip_only_the_scheme(self, retriever):
        text = retriever._strip_scheme_words(
            "HDFC Mid Cap equity brokerage", ["hdfc-mid-cap", STOCKS]
        )
        assert "mid cap" not in text.lower() and "equity" in text.lower()


class TestRegistry:
    def test_active_products_are_the_four_pricing_pages(self):
        registry = SourceRegistry(path=Path("config/source_registry.yaml"))
        assert [s.scheme_id for s in registry.active_products()] == [STOCKS, FNO, US, MF]
        assert not {s.scheme_id for s in registry.active_schemes()} & {STOCKS, FNO, US, MF}

    def test_pricing_pages_are_citable(self):
        registry = SourceRegistry(path=Path("config/source_registry.yaml"))
        for source in registry.active_products():
            assert registry.is_citation_allowed(source.source_url)
