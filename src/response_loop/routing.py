"""
routing.py — which team a question goes to (plan task 3.7, arch §8.4 "Routing note").

    route = Routing().route_for("account_money:withdrawals")
    route.team          # "Payments Ops · Withdrawals"
    route.product_owner # copied on a rising pattern

Loads ``config/routing.yaml``: a team per taxonomy ``theme_id`` with optional per-subtopic refinements. A key the
file does not cover (a taxonomy change not yet routed) gets the default team and ``matched = False`` so the
note can say so, never an exception. Priority is not decided here (it comes from Pattern).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "routing.yaml"


class Fallback(BaseModel):
    team: str
    product_owner: str


class ThemeRoute(BaseModel):
    team: str
    product_owner: str
    subtopics: dict[str, str] = Field(default_factory=dict)  # subtopic -> team


class RoutingConfig(BaseModel):
    version: int
    default: Fallback
    themes: dict[str, ThemeRoute]


@dataclass(frozen=True)
class Route:
    team: str
    product_owner: str
    cluster_key: str | None
    matched: bool  # False: the key is missing or unknown, so this is the default desk


def load_routing(path: Path = DEFAULT_PATH) -> RoutingConfig:
    with open(path, encoding="utf-8") as f:
        return RoutingConfig.model_validate(yaml.safe_load(f))


class Routing:
    def __init__(self, config: RoutingConfig | None = None) -> None:
        self.config = config or load_routing()

    def route_for(self, cluster_key: str | None) -> Route:
        default = self.config.default
        if not cluster_key or ":" not in cluster_key:
            return Route(default.team, default.product_owner, cluster_key, False)
        theme_id, subtopic = cluster_key.split(":", 1)
        theme = self.config.themes.get(theme_id)
        if theme is None:
            return Route(default.team, default.product_owner, cluster_key, False)
        return Route(
            theme.subtopics.get(subtopic, theme.team), theme.product_owner, cluster_key, True
        )
