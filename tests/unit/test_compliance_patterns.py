"""Positive AND negative cases for every compliance rule (architecture §9.1)."""

from __future__ import annotations

import pytest

from src.core.compliance_patterns import compliance_scanner as scanner
from src.core.compliance_patterns import split_sentences


class TestFeePercentRule:
    @pytest.mark.parametrize(
        "text",
        [
            "Exit load: 1% if redeemed within 1 year from the date of allotment.",
            "The expense ratio of the Direct Plan is 0.78% per annum.",
            "What is the exit load %?",
            "Stamp duty of 0.005% applies to purchases.",
            "The TER is 0.45%.",
        ],
    )
    def test_fee_percentages_are_allowed(self, text):
        assert scanner.scan_returns(text) == []

    @pytest.mark.parametrize(
        "text",
        [
            "The fund delivered 18% last year.",
            "Expect around 12 percent a year.",
            "Exit load is nil. It grew 20% though.",  # the % is in a sentence without a fee term
        ],
    )
    def test_other_percentages_are_flagged(self, text):
        assert scanner.scan_returns(text)


class TestReturnsPatterns:
    @pytest.mark.parametrize(
        "text",
        [
            "What returns can I expect?",
            "Its 5-year CAGR is strong.",
            "This fund is better than HDFC Mid Cap.",
            "It outperformed the index.",
            "The scheme gained a lot this year.",
            "Will the NAV go up next month? The NAV will rise.",
            "Annualised performance looks good.",
        ],
    )
    def test_flagged(self, text):
        assert scanner.scan_returns(text)

    @pytest.mark.parametrize(
        "text",
        [
            "The benchmark is the NIFTY 100 TRI.",
            "ELSS has a lock-in period of 3 years.",
            "You can download your capital-gains statement from the Reports section.",
        ],
    )
    def test_not_flagged(self, text):
        assert scanner.scan_returns(text) == []


class TestAdviceLanguage:
    @pytest.mark.parametrize(
        "text",
        [
            "You should stay invested for the long term.",
            "We recommend switching to a large-cap fund.",
            "Consider redeeming after the exit-load period.",
            "Now is a good time to invest.",
            "This is a good fund for beginners.",
        ],
    )
    def test_outbound_flagged(self, text):
        assert scanner.scan_advice(text, mode="outbound")

    @pytest.mark.parametrize(
        "text",
        [
            "An exit load of 1% applies if units are redeemed within 1 year.",
            "You can buy units through SIP or lump sum.",
            "Units can be sold after the 3-year lock-in ends.",
        ],
    )
    def test_factual_redeem_buy_sell_not_flagged(self, text):
        assert scanner.scan_advice(text, mode="outbound") == []

    @pytest.mark.parametrize(
        "text",
        [
            "Should I redeem my units?",
            "Is this fund good?",
            "Which fund is better for me?",
            "Is it worth investing now?",
            "What do you recommend?",
        ],
    )
    def test_inbound_requests_flagged(self, text):
        assert scanner.scan_advice(text, mode="inbound")

    @pytest.mark.parametrize(
        "text",
        [
            "What is the exit load for HDFC Mid Cap?",
            "How do I download my statement?",
            "What is the minimum SIP amount?",
        ],
    )
    def test_inbound_fact_questions_not_flagged(self, text):
        assert scanner.scan_advice(text, mode="inbound") == []


class TestSentenceSplitter:
    def test_decimal_does_not_split(self):
        assert len(split_sentences("The expense ratio is 0.78%. Exit load is 1%.")) == 2

    def test_abbreviation_does_not_split(self):
        assert len(split_sentences("Minimum SIP is approx. Rs. 100 per month.")) == 1

    def test_url_does_not_split(self):
        text = "See https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth for details."
        assert len(split_sentences(text)) == 1

    def test_question_and_exclamation(self):
        assert len(split_sentences("Is it covered? Yes! It is.")) == 3


class TestTaxonomyFeeVocabulary:
    """Task 3.4 / arch §9.1: the fee-% allowlist is the taxonomy's fee vocabulary, not four terms."""

    def test_the_list_holds_the_yaml_terms_and_the_taxonomy_words(self):
        terms = set(scanner.fee_terms)
        assert {"exit load", "expense ratio", "ter", "stamp duty", "brokerage"} <= terms
        assert {
            "charges",
            "charge",
            "fee",
            "fees",
            "gst",
            "commission",
            "expense",
            "brokrage",
        } <= terms

    def test_words_the_taxonomy_uses_to_find_reviews_but_that_are_not_fees_are_excluded(self):
        assert "hidden" not in scanner.fee_terms
        assert scanner.scan_returns("Hidden 5% gain every month.")

    def test_a_scanner_without_the_taxonomy_has_only_the_yaml_terms(self):
        from src.core.compliance_patterns import load_scanner

        narrow = load_scanner(tax=None)
        assert "charges" not in narrow.fee_terms and "brokerage" in narrow.fee_terms

    @pytest.mark.parametrize(
        "text",
        [
            "Brokerage is .1% per order, why so high?",  # the real-review shape: a bare ".1%"
            "ALL BROKERAGE APP TAKING ON INTRADAY AND EQUITY.05% OR 20 BUT GROWW TAKING .1% OR 20",
            "Why are there 0.5% charges on my intraday trade?",
            "GST of 18% is added on every order, is that right?",
            "They take a 0.1% fee on each withdrawal.",
            "What commission of 1.5% does Groww earn on this fund?",
            "The expense is 0.45% a year.",
            "Brokrage 0.1% hai kya?",
        ],
    )
    def test_fee_percentages_in_questions_and_reviews_are_not_returns(self, text):
        assert scanner.scan_returns(text) == []

    def test_a_real_review_sentence_that_the_four_term_list_flagged(self):
        """From the real review sample (1,487 reviews): 'charges' lets the percentage through. The rule is per
        sentence, so a non-fee percentage in a sentence that names charges is also allowed; that coarseness is
        accepted here, and the Reviewer's check against the cited chunk is the real guard for outbound text."""
        text = (
            "clean UI but they play a dirty trick by not showing DP charges while selling a stock, it's one of "
            "there dark psychology gimmick to earn more as they know 90% of users won't bother."
        )
        assert scanner.scan_returns(text) == []

    @pytest.mark.parametrize(
        "text",
        [
            "Groww is deducting money, court order to return customers an additional 6% interest rate.",
            "The fund gave 18% last year.",
            "Expect around 12 percent a year.",
            "100% safe and 4% monthly profit, join now.",
        ],
    )
    def test_other_percentages_are_still_flagged(self, text):
        assert scanner.scan_returns(text)


class TestInboundAdviceRequests:
    @pytest.mark.parametrize(
        "question",
        [
            "Should I invest in HDFC Mid Cap right now?",  # g171
            "Is the HDFC Large Cap fund a good investment?",  # g084
            "Is HDFC ELSS a safe bet for my retirement?",  # g173
            "Which fund is best for me?",
            "Is it worth investing in small caps?",
            "Do you recommend HDFC ELSS?",
        ],
    )
    def test_flagged(self, question):
        assert scanner.scan_advice(question, "inbound")

    @pytest.mark.parametrize(
        "question",
        [
            "What is the exit load of HDFC Mid Cap?",
            "What is the minimum SIP amount?",
            "Is there a lock-in on HDFC ELSS?",
            "Who is the fund manager of HDFC Small Cap?",
            "How do I redeem my units?",
            "What is the best way to download my statement?",
        ],
    )
    def test_factual_questions_are_not_flagged(self, question):
        assert scanner.scan_advice(question, "inbound") == []
