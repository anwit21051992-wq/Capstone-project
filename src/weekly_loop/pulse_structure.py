"""
pulse_structure.py — the pulse as data, stored next to its text (plan tasks 5.5 and 5.8).

The pulse text is what Docs and Gmail carry. The interface needs the same content as structured fields: each theme
with its count, window, trend, review ids, the quote (with its review id) and the action idea, plus the support
signals and the share of reviews that fell into ``other``. It is built from the :class:`PulseDraft` the pulse was
written from, so the screen and the text cannot disagree, and stored as ``PULSE.structure_json``.

Reviews are already redacted, and the quote text is the same text the pulse prints. No author, no store id.
"""

from __future__ import annotations

import json
from typing import Any

from src.weekly_loop.pulse_generator import PulseDraft


def build_structure(draft: PulseDraft, other_share: float | None = None) -> dict[str, Any]:
    quotes = {q.theme_id: q for q in draft.quotes}
    actions = {a.theme_id: a for a in draft.actions}
    trend_by_theme = draft.trends.by_theme() if draft.trends is not None else {}
    themes = []
    for t in draft.themes:
        q, a, tr = quotes.get(t.theme_id), actions.get(t.theme_id), trend_by_theme.get(t.theme_id)
        themes.append(
            {
                "rank": t.rank,
                "theme_id": t.theme_id,
                "label": t.label,
                "count": t.count,
                "low_rated": t.low_rated,
                "review_ids": list(t.review_ids),
                "quote": {"review_id": q.synthetic_review_id, "text": q.text, "rating": q.rating}
                if q
                else None,
                "action": a.text if a else None,
                "trend": (
                    {
                        "share": tr.share,
                        "previous_share": tr.previous_share,
                        "previous_count": tr.previous_count,
                        "delta_points": tr.delta_points,
                        "direction": tr.direction,
                    }
                    if tr
                    else None
                ),
            }
        )
    return {
        "quiet": draft.quiet or None,
        "window_start": draft.window_start.isoformat(),
        "window_end": draft.window_end.isoformat(),
        "review_count": draft.review_count,
        "first_review_date": draft.first_review_date.isoformat()
        if draft.first_review_date
        else None,
        "last_review_date": draft.last_review_date.isoformat() if draft.last_review_date else None,
        "taxonomy_version": draft.taxonomy_version,
        "taxonomy_note": draft.taxonomy_note,
        "trend_status": draft.trends.status if draft.trends is not None else None,
        "other_share": other_share,
        "themes": themes,
        "support_signals": [
            {
                "signal_id": s.signal_id,
                "cluster_key": s.cluster_key,
                "count": s.count,
                "window_start": s.window_start.isoformat(),
                "window_end": s.window_end.isoformat(),
            }
            for s in draft.support_signals
        ],
    }


def structure_json(draft: PulseDraft, other_share: float | None = None) -> str:
    return json.dumps(build_structure(draft, other_share), sort_keys=True)
