"""
sections.py — The fixed section_key vocabulary (plan task 1.2, "Chunking Strategy").

Every chunk carries one of SECTION_KEYS. Registry ``topics`` may use these keys
plus KNOWN_ABSENT_TOPICS: topics that are on the required list but that no
registered source contains, kept in the registry so every run logs them as
``topic_missing`` instead of silently forgetting them.

Kept free of heavy imports: scripts/validate_registry.py imports it.
"""

from __future__ import annotations

SECTION_KEYS: tuple[str, ...] = (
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
    # Groww pricing pages (document_type "pricing_page"). The first six are shared by the stocks, futures-and-options
    # and US-stocks pages; the last two belong to the mutual-funds page.
    "account_charges",
    "brokerage",
    "regulatory_charges",
    "penalty_charges",
    "other_charges",
    "broker_registration",
    "mf_transaction_charges",
    "mf_commission_rates",
)

#: Required topics with no source today (source-mapping §4).
KNOWN_ABSENT_TOPICS: frozenset[str] = frozenset({"section_80c"})

VALID_TOPICS: frozenset[str] = frozenset(SECTION_KEYS) | KNOWN_ABSENT_TOPICS

#: Sections a help article can produce.
HELP_ARTICLE_SECTIONS: frozenset[str] = frozenset({"statement_download"})

#: Sections a pricing page can produce (source-mapping section 7).
PRICING_SECTIONS: frozenset[str] = frozenset(
    {
        "account_charges",
        "brokerage",
        "regulatory_charges",
        "penalty_charges",
        "other_charges",
        "broker_registration",
        "mf_transaction_charges",
        "mf_commission_rates",
    }
)

DOCUMENT_TYPES: frozenset[str] = frozenset({"scheme_page", "help_article", "pricing_page"})
