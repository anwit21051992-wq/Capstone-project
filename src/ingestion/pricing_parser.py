"""
pricing_parser.py — Groww pricing pages (plan task 1.17, Docs/source-mapping.md section 7).

    https://groww.in/pricing/stocks              -> ``stockPricingConfig``
    https://groww.in/pricing/futures-and-options -> ``fnoPricingConfig``
    https://groww.in/pricing/us-stocks           -> ``usStocksPricingConfig``
    https://groww.in/pricing/mutual-funds        -> ``mfPricingData``

Like the scheme pages these are Next.js pages that embed their data in ``__NEXT_DATA__``; the parser reads
that JSON and never HTML selectors. Each page yields facts grouped into the pricing sections of
``src/ingestion/sections.py``:

    account_charges, brokerage, regulatory_charges, penalty_charges, other_charges, broker_registration
    (stocks, futures and options, US stocks)        mf_transaction_charges, mf_commission_rates (mutual funds)

Rules this parser keeps:

* **Words come from the page.** A fact's label is the page's own title and its value is assembled from the
  page's own text and flags. The only words added are in ``PRICING_LABEL_WORDS`` (``Delivery`` and
  ``Intraday``, which are the page's table headers for ``diffDayValues`` and ``sameDayValues``; ``on buy and
  sell`` from the buy and sell flags; ``or`` where the page says "whichever is lower").
* **No marketing text.** The banner ("Zero Fixed Charges", "Zero Hidden Charges", "Zero Brokerage") is a
  headline, not a price, and on the US page it sits next to a brokerage of 0.1% or $1: it is not read.
* **Markup is removed, text is not interpreted.** ``<br>`` becomes a space and entities are decoded; nothing
  else is changed, so every figure is exactly as the page shows it.
* **A new line item is kept, not dropped.** An item that is not a known kind goes to ``other_charges``.

A page that fetched fine but yields nothing raises ``ParseEmpty`` (log code ``ingestion_parse_empty``).
"""

from __future__ import annotations

import html as htmllib
import re
from dataclasses import dataclass
from typing import Any

from src.ingestion.parser import ParseEmpty, _next_data

#: The page payload key and the product it describes.
PAGE_KINDS: dict[str, str] = {
    "stockPricingConfig": "stocks",
    "fnoPricingConfig": "futures-and-options",
    "usStocksPricingConfig": "us-stocks",
    "mfPricingData": "mutual-funds",
}

#: Every word the templates here may add; anything else in a chunk comes from the page.
PRICING_LABELS: tuple[str, ...] = (
    "Delivery",
    "Intraday",
    "Equity futures",
    "Equity options",
    "Commodity futures",
    "Commodity options",
    "on buy and sell",
    "on buy",
    "on sell",
    "or",
    "Note",
)
PRICING_LABEL_WORDS: frozenset[str] = frozenset(
    word.lower() for label in PRICING_LABELS for word in label.split()
)

_BR = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)
_REGISTRATION = re.compile(r"\bSEBI\s*-|\breg\s*no\b|\bDP\s*ID\b", re.IGNORECASE)
_LEADING_STARS = re.compile(r"^\s*\*+\s*")


@dataclass(frozen=True)
class PricingFact:
    label: str  # the page's own title for the line item
    value: str  # built from the page's own text and flags
    path: str  # where in pageProps it was read, for the "words come from the page" check


@dataclass(frozen=True)
class PricingPage:
    product: str  # stocks | futures-and-options | us-stocks | mutual-funds
    sections: dict[str, tuple[PricingFact, ...]]


# ── Value helpers ──────────────────────────────────────────────────────────────


def _t(value: Any) -> str | None:
    """Page text with ``<br>`` as a space, entities decoded, whitespace folded; None if nothing is left."""
    if not isinstance(value, str):
        return None
    text = " ".join(htmllib.unescape(_BR.sub(" ", value)).split())
    return text or None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _sides(flags: dict[str, Any]) -> str:
    buy, sell = bool(flags.get("buy")), bool(flags.get("sell"))
    return {(True, True): "on buy and sell", (True, False): "on buy", (False, True): "on sell"}.get(
        (buy, sell), ""
    )


def _lines(cell: dict[str, Any]) -> str:
    """Both lines of a table cell. A second line that qualifies the first ("on premium", "(per leg)")
    follows it with a space; one that is another item ("BSE: 0.00375%") follows after a semicolon."""
    first, second = _t(cell.get("titleLine1")), _t(cell.get("titleLine2"))
    if first and second:
        qualifier = second[0].islower() or second[0] == "("
        return f"{first}{' ' if qualifier else '; '}{second}"
    return first or second or ""


def _priced(cell: Any) -> str | None:
    """``0.1% on buy and sell``: the page's value and the sides it applies to."""
    if not isinstance(cell, dict):
        return None
    text = " ".join(p for p in (_lines(cell), _sides(cell)) if p)
    return text or None


def _joined(parts: list[tuple[str, str | None]]) -> str:
    return "; ".join(f"{name} {value}" for name, value in parts if value)


# ── Line items ─────────────────────────────────────────────────────────────────


def _main_section(title: str) -> str:
    low = title.lower()
    if "brokerage" in low:
        return "brokerage"
    if "opening" in low or "maintenance" in low:
        return "account_charges"
    return "other_charges"


def _main_value(item: dict[str, Any]) -> str | None:
    amount = _t(item.get("amount"))
    first, second = _t(item.get("description1")), _t(item.get("description2"))
    head = f"{_t(item.get('prefix')) or ''}{amount}" if amount else None
    if head and first and second and "whichever" in second.lower():
        return f"{head} or {first}, {second}"  # "₹20 or 0.1% per executed order, whichever is lower, ..."
    return " ".join(p for p in (head, first, second) if p) or None


def _stocks_regulatory(item: dict[str, Any]) -> str | None:
    return (
        _joined(
            [
                ("Delivery", _priced(item.get("diffDayValues"))),
                ("Intraday", _priced(item.get("sameDayValues"))),
            ]
        )
        or None
    )


def _fno_regulatory(item: dict[str, Any]) -> str | None:
    parts = []
    for asset in ("equity", "commodity"):
        record = item.get(asset)
        if not isinstance(record, dict):
            continue
        for kind, plural in (("future", "futures"), ("option", "options")):
            parts.append((f"{asset.capitalize()} {plural}", _priced(record.get(kind))))
    return _joined(parts) or None


def _us_regulatory(item: dict[str, Any]) -> str | None:
    return _priced(item.get("charges"))


_REGULATORY = {
    "stocks": _stocks_regulatory,
    "futures-and-options": _fno_regulatory,
    "us-stocks": _us_regulatory,
}


def _trading_page(root: str, kind: str, config: dict[str, Any]) -> dict[str, list[PricingFact]]:
    sections: dict[str, list[PricingFact]] = {}

    def add(section: str, label: str | None, value: str | None, path: str) -> None:
        if label and value:
            sections.setdefault(section, []).append(PricingFact(label, value, path))

    for i, item in enumerate(_dicts(config.get("mainPricingList"))):
        title = _t(item.get("title"))
        if title:
            add(_main_section(title), title, _main_value(item), f"{root}.mainPricingList[{i}]")

    for i, item in enumerate(_dicts(config.get("penalities"))):  # sic: the page's own key
        heading, value, sub = (
            _t(item.get("heading")),
            _t(item.get("value")),
            _t(item.get("subHeading")),
        )
        add(
            "penalty_charges",
            heading,
            f"{value} ({sub})" if value and sub else value,
            f"{root}.penalities[{i}]",
        )

    for i, item in enumerate(_dicts(config.get("otherCharges"))):
        title, description = _t(item.get("title")), _t(item.get("description"))
        section = (
            "broker_registration"
            if description and _REGISTRATION.search(description)
            else "other_charges"
        )
        add(section, title, description, f"{root}.otherCharges[{i}]")

    value_of = _REGULATORY[kind]
    for i, item in enumerate(_dicts(config.get("regulatoryChargesList"))):
        add(
            "regulatory_charges",
            _t(item.get("title")),
            value_of(item),
            f"{root}.regulatoryChargesList[{i}]",
        )
    return sections


def _mutual_fund_page(root: str, data: dict[str, Any]) -> dict[str, list[PricingFact]]:
    pricing = data.get("pricing") if isinstance(data.get("pricing"), dict) else {}
    sections: dict[str, list[PricingFact]] = {}

    def add(section: str, label: str | None, value: str | None, path: str) -> None:
        if label and value:
            sections.setdefault(section, []).append(PricingFact(label, value, path))

    basic = pricing.get("basic") if isinstance(pricing.get("basic"), dict) else {}
    amount = _t(basic.get("amount"))
    notes = [t for t in (_t(d) for d in basic.get("description") or []) if t]
    value = " ".join(
        p for p in (f"{_t(basic.get('prefix')) or ''}{amount}" if amount else None, *notes) if p
    )
    add("mf_transaction_charges", _t(basic.get("title")), value or None, f"{root}.pricing.basic")

    common = pricing.get("common") if isinstance(pricing.get("common"), dict) else {}
    amount = _t(common.get("amount"))
    if amount:
        add(
            "account_charges",
            _t(common.get("title")),
            f"{_t(common.get('prefix')) or ''}{amount}",
            f"{root}.pricing.common",
        )

    prime = pricing.get("prime") if isinstance(pricing.get("prime"), dict) else {}
    title = _t(prime.get("title"))
    for i, row in enumerate(_dicts(prime.get("charges"))):
        category, rate = _t(row.get("category")), _t(row.get("amount"))
        if title and category:
            add(
                "mf_commission_rates",
                f"{title} ({category})",
                rate,
                f"{root}.pricing.prime.charges[{i}]",
            )
    for i, note in enumerate(prime.get("description") or []):
        text = _t(note)
        if text:
            add(
                "mf_commission_rates",
                "Note",
                _LEADING_STARS.sub("", text),
                f"{root}.pricing.prime.description[{i}]",
            )
    return sections


# ── Public API ─────────────────────────────────────────────────────────────────


def parse_pricing_page(html: str) -> PricingPage:
    props = _next_data(html)
    found = next(
        ((key, kind) for key, kind in PAGE_KINDS.items() if isinstance(props.get(key), dict)), None
    )
    if found is None:
        raise ParseEmpty(
            "no pricing payload on the page (expected one of: " + ", ".join(PAGE_KINDS) + ")"
        )
    key, kind = found
    payload = props[key]

    built = (
        _mutual_fund_page(key, payload)
        if kind == "mutual-funds"
        else _trading_page(key, kind, payload)
    )
    sections = {name: tuple(facts) for name, facts in built.items() if facts}
    if not sections:
        raise ParseEmpty(f"{key} has no readable line items")
    return PricingPage(kind, sections)
