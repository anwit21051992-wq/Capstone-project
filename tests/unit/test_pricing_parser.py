"""Groww pricing-page parser (task 1.17): the figures as the page shows them, no marketing, nothing invented."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from src.ingestion.parser import ParseEmpty
from src.ingestion.pricing_parser import (
    PAGE_KINDS,
    PRICING_LABEL_WORDS,
    PricingPage,
    parse_pricing_page,
)
from src.ingestion.sections import PRICING_SECTIONS

FIXTURES = Path("tests/fixtures/groww")
PAGES = {
    "stocks": "pricing-stocks",
    "futures-and-options": "pricing-fno",
    "us-stocks": "pricing-us-stocks",
    "mutual-funds": "pricing-mutual-funds",
}


def data(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def html(payload: dict | None) -> str:
    script = (
        ""
        if payload is None
        else f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script>'
    )
    return f"<html><body>{script}</body></html>"


def parsed(product: str) -> PricingPage:
    return parse_pricing_page(html(data(PAGES[product])))


def facts(page: PricingPage, section: str) -> dict[str, str]:
    return {f.label: f.value for f in page.sections[section]}


def payload_of(blob: dict) -> dict:
    return next(iter(blob["props"]["pageProps"].values()))


class TestStocks:
    def test_sections(self):
        page = parsed("stocks")
        assert page.product == "stocks"
        assert set(page.sections) == {
            "account_charges", "brokerage", "regulatory_charges", "penalty_charges",
            "other_charges", "broker_registration",
        }  # fmt: skip

    def test_brokerage_is_the_pages_own_figures_joined_by_the_pages_own_words(self):
        assert facts(parsed("stocks"), "brokerage") == {
            "Equity Brokerage": "₹20 or 0.1% per executed order, whichever is lower, minimum ₹5"
        }

    def test_account_charges(self):
        assert facts(parsed("stocks"), "account_charges") == {
            "Account Opening": "₹0 trading & demat opening",
            "Account Maintenance Charges": "₹0 maintenance charges",
        }

    def test_regulatory_charges_use_the_tables_own_column_names(self):
        reg = facts(parsed("stocks"), "regulatory_charges")
        # The page's table: columns "Intraday" and "Delivery"; the JSON calls them sameDay and diffDay.
        assert (
            reg["STT (Securities Transaction Tax)"]
            == "Delivery 0.1% on buy and sell; Intraday 0.025% on sell"
        )
        assert reg["Stamp Duty"] == "Delivery 0.015% on buy; Intraday 0.003% on buy"
        assert (
            reg["SEBI Turnover charge"]
            == "Delivery 0.0001% on buy and sell; Intraday 0.0001% on buy and sell"
        )

    def test_line_breaks_in_a_cell_become_spaces_and_nothing_else_changes(self):
        dp = facts(parsed("stocks"), "regulatory_charges")["DP charges (per sell transaction)"]
        assert dp == (
            "Delivery Depository: ₹3.5 (male) and ₹3.25 (female); Groww: ₹16.5 (₹0 for < 100 debit value) on sell; "
            "Intraday ₹0 on buy and sell"
        )
        assert "<br>" not in dp

    def test_two_lines_that_are_two_items_use_a_semicolon(self):
        exchange = facts(parsed("stocks"), "regulatory_charges")["Exchange Transaction charge"]
        assert exchange.startswith("Delivery NSE: 0.00307%; BSE: 0.00375% on buy and sell")

    def test_penalties_keep_their_qualifier_in_brackets(self):
        pen = facts(parsed("stocks"), "penalty_charges")
        assert (
            pen["Auto Square-off charges"]
            == "₹50 per position (for open intraday positions by system)"
        )
        assert pen["Delayed payment charges (DPC)"].startswith("0.05% per day")

    def test_other_charges_hold_the_mtf_rate(self):
        other = facts(parsed("stocks"), "other_charges")
        assert "14.95% per annum" in other["MTF charges"]
        assert other["Pledge"] == "₹20 per ISIN, for Pledge/Unpledge order"

    def test_the_gst_item_is_not_mistaken_for_a_registration_because_it_names_sebi_charges(self):
        page = parsed("stocks")
        assert "18% GST" in facts(page, "other_charges")
        assert "18% GST" not in facts(page, "broker_registration")

    def test_registration_is_its_own_section(self):
        (fact,) = parsed("stocks").sections["broker_registration"]
        assert "INZ000301838" in fact.value and "NSE (ID – 90187)" in fact.value


class TestFuturesAndOptions:
    def test_brokerage_without_a_whichever_is_not_given_an_or(self):
        assert facts(parsed("futures-and-options"), "brokerage") == {
            "Futures & Options Brokerage": "₹20 per executed order (Equity/Commodity F&O)"
        }

    def test_a_qualifier_line_follows_its_figure_with_a_space(self):
        stt = facts(parsed("futures-and-options"), "regulatory_charges")["STT/CTT"]
        assert "Equity options 0.15% on premium on sell" in stt
        assert "; on premium" not in stt

    def test_every_asset_and_instrument_is_named(self):
        stamp = facts(parsed("futures-and-options"), "regulatory_charges")["Stamp Duty"]
        for part in ("Equity futures", "Equity options", "Commodity futures", "Commodity options"):
            assert part in stamp

    def test_penalties_and_api_charges(self):
        page = parsed("futures-and-options")
        assert facts(page, "penalty_charges")["Cash shortfall charges"] == "0.038% + GST per day"
        assert "₹499 per month" in facts(page, "other_charges")["API charges"]


class TestUsStocks:
    def test_brokerage_is_higher_of_the_two(self):
        assert facts(parsed("us-stocks"), "brokerage") == {
            "US Stocks Brokerage": "0.1% or $1 per executed order, whichever is higher"
        }

    def test_regulatory_fees(self):
        reg = facts(parsed("us-stocks"), "regulatory_charges")
        assert reg["SEC Fee"] == "0.00206% of trade value on sell"
        assert reg["CAT Fee"] == "$0.000003 per share on buy and sell"

    def test_no_penalty_section_when_the_page_has_none(self):
        assert "penalty_charges" not in parsed("us-stocks").sections

    def test_registration(self):
        (fact,) = parsed("us-stocks").sections["broker_registration"]
        assert "IFSC/BD/2022-23/0009" in fact.value


class TestMutualFunds:
    def test_sections(self):
        page = parsed("mutual-funds")
        assert set(page.sections) == {
            "mf_transaction_charges",
            "account_charges",
            "mf_commission_rates",
        }

    def test_transaction_charges(self):
        assert facts(parsed("mutual-funds"), "mf_transaction_charges") == {
            "Transaction Charges": "₹0 No charge for investing in or redeeming from mutual funds"
        }

    def test_commission_rates_by_category(self):
        rates = facts(parsed("mutual-funds"), "mf_commission_rates")
        assert rates["Commission Rates (All Equity Funds)"] == "0.00% - 2.00%"
        assert rates["Commission Rates (ELSS/Tax Saving Funds)"] == "0.00% - 1.75%"
        assert rates["Commission Rates (Liquid Fund)"] == "0.00% - 0.25%"

    def test_footnote_markers_are_dropped_and_the_notes_kept(self):
        notes = [
            f.value
            for f in parsed("mutual-funds").sections["mf_commission_rates"]
            if f.label == "Note"
        ]
        assert any(n.startswith("All Equity Funds include") for n in notes)
        assert not any(n.startswith("*") for n in notes)
        assert "Above rates are on an annualized basis." in notes


class TestNeverMarketing:
    @pytest.mark.parametrize("product", list(PAGES))
    def test_the_banner_headlines_are_not_read(self, product):
        text = " ".join(
            f.label + " " + f.value for fs in parsed(product).sections.values() for f in fs
        )
        for headline in ("Zero Fixed Charges", "Zero Hidden Charges", "Zero Brokerage"):
            assert headline not in text

    def test_the_us_banner_says_zero_brokerage_but_the_table_does_not(self):
        """The page contradicts itself; only the priced table is a fact the corpus keeps."""
        raw = json.dumps(data("pricing-us-stocks"))
        assert "Zero Brokerage" in raw and "0.1%" in raw
        assert facts(parsed("us-stocks"), "brokerage")["US Stocks Brokerage"].startswith("0.1%")


class TestEveryFactComesFromTheFixture:
    @pytest.mark.parametrize("product", list(PAGES))
    def test_each_path_points_at_a_real_record(self, product):
        blob = data(PAGES[product])
        props = blob["props"]["pageProps"]
        for section in parsed(product).sections.values():
            for fact in section:
                values = [props]
                for part in fact.path.split("."):
                    name, _, idx = part.partition("[")
                    values = [v.get(name) for v in values if isinstance(v, dict)]
                    if idx:
                        values = [
                            v[int(idx.rstrip("]"))]
                            for v in values
                            if isinstance(v, list) and len(v) > int(idx.rstrip("]"))
                        ]
                assert values and values[0] is not None, fact.path

    @pytest.mark.parametrize("product", list(PAGES))
    def test_only_known_sections_are_produced(self, product):
        assert set(parsed(product).sections) <= PRICING_SECTIONS

    def test_the_added_words_are_only_the_listed_labels(self):
        assert {
            "delivery",
            "intraday",
            "buy",
            "sell",
            "and",
            "on",
            "or",
            "note",
        } <= PRICING_LABEL_WORDS


class TestRobustness:
    def test_a_new_line_item_is_kept_not_dropped(self):
        blob = data("pricing-stocks")
        payload_of(blob)["otherCharges"].append(
            {"title": "Platform fee", "description": "₹10 per month"}
        )
        page = parse_pricing_page(html(blob))
        assert facts(page, "other_charges")["Platform fee"] == "₹10 per month"

    def test_a_new_main_item_that_is_not_brokerage_or_account_goes_to_other_charges(self):
        blob = data("pricing-stocks")
        payload_of(blob)["mainPricingList"].append(
            {
                "title": "Margin pledge",
                "amount": "5",
                "prefix": "₹",
                "description1": "per ISIN",
                "description2": "",
            }
        )
        assert (
            facts(parse_pricing_page(html(blob)), "other_charges")["Margin pledge"] == "₹5 per ISIN"
        )

    def test_html_in_a_value_is_not_interpreted(self):
        blob = data("pricing-stocks")
        payload_of(blob)["otherCharges"].append(
            {"title": "Note", "description": "less than <b>5</b>&nbsp;units &amp; more"}
        )
        value = facts(parse_pricing_page(html(blob)), "other_charges")["Note"]
        assert value == "less than <b>5</b> units & more"  # entities decoded, tags left alone

    def test_a_flag_with_neither_side_adds_no_suffix(self):
        blob = data("pricing-us-stocks")
        payload_of(blob)["regulatoryChargesList"][0]["charges"].update(
            {"buy": False, "sell": False}
        )
        assert (
            facts(parse_pricing_page(html(blob)), "regulatory_charges")["SEC Fee"]
            == "0.00206% of trade value"
        )

    def test_missing_lists_are_tolerated(self):
        blob = data("pricing-fno")
        for key in ("penalities", "otherCharges", "regulatoryChargesList"):
            payload_of(blob).pop(key)
        assert set(parse_pricing_page(html(blob)).sections) == {"account_charges", "brokerage"}

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda b: b["props"]["pageProps"].clear(),
            lambda b: b["props"]["pageProps"].update(stockPricingConfig={}),
            lambda b: b["props"]["pageProps"].update(stockPricingConfig="oops"),
            lambda b: (
                b["props"]["pageProps"].update(unrelated={"a": 1})
                or b["props"]["pageProps"].pop("stockPricingConfig")
            ),
        ],
    )
    def test_a_page_without_readable_pricing_raises_parse_empty(self, mutate):
        blob = copy.deepcopy(data("pricing-stocks"))
        mutate(blob)
        with pytest.raises(ParseEmpty):
            parse_pricing_page(html(blob))

    def test_a_page_without_the_embedded_json_raises_parse_empty(self):
        with pytest.raises(ParseEmpty):
            parse_pricing_page(html(None))

    def test_the_page_kinds_cover_the_four_urls(self):
        assert set(PAGE_KINDS.values()) == set(PAGES)
