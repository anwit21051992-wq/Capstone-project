"""config/routing.yaml contract (task 3.7): every taxonomy theme has a route, and nothing routes to a theme that is gone."""

from __future__ import annotations

import pytest
import yaml

from src.core.taxonomy import taxonomy
from src.response_loop.routing import DEFAULT_PATH, Routing, load_routing

routing = Routing()
CONFIG = load_routing()


class TestContractWithTheTaxonomy:
    def test_every_taxonomy_theme_has_a_route(self):
        assert set(taxonomy.themes) <= set(CONFIG.themes), set(taxonomy.themes) - set(CONFIG.themes)

    def test_every_cluster_key_resolves_to_a_matched_route(self):
        unrouted = [k for k in taxonomy.cluster_keys if not routing.route_for(k).matched]
        assert unrouted == []

    def test_no_route_names_a_theme_the_taxonomy_does_not_have(self):
        assert set(CONFIG.themes) <= set(taxonomy.themes), set(CONFIG.themes) - set(taxonomy.themes)

    def test_no_subtopic_refinement_names_a_subtopic_the_taxonomy_does_not_have(self):
        for theme_id, route in CONFIG.themes.items():
            assert set(route.subtopics) <= set(taxonomy.themes[theme_id].subtopics), theme_id

    def test_every_team_and_owner_is_named(self):
        assert CONFIG.default.team and CONFIG.default.product_owner
        for theme_id, route in CONFIG.themes.items():
            assert route.team.strip() and route.product_owner.strip(), theme_id
            assert all(t.strip() for t in route.subtopics.values()), theme_id

    def test_a_taxonomy_theme_with_no_route_would_fail_this_contract(self):
        """The check has teeth: remove a theme from the routes and the first test would fail."""
        thin = {k: v for k, v in CONFIG.themes.items() if k != "account_money"}
        assert not set(taxonomy.themes) <= set(thin)

    def test_the_file_is_the_one_the_loader_reads(self):
        assert yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))["version"] == CONFIG.version


class TestRouteFor:
    @pytest.mark.parametrize(
        ("key", "team"),
        [
            ("fees_charges:brokerage", "Support · Fees · Brokerage"),
            ("fees_charges:exit_load", "Support · Fees"),
            ("support_trust:fraud_privacy", "Trust & Safety · Fraud and Privacy"),
            ("account_money:withdrawals", "Payments Ops · Withdrawals"),
            ("account_money:kyc", "Onboarding · KYC"),
            ("account_money:sip_payments", "Payments Ops · SIP and Payments"),
            ("trading_investing:general", "Support · Trading"),
            ("app_performance:general", "Tech Support · App"),
            ("other:general", "Support · General"),
            ("generic_feedback:general", "Support · General"),
        ],
    )
    def test_the_team(self, key, team):
        r = routing.route_for(key)
        assert r.team == team and r.matched and r.cluster_key == key

    def test_a_subtopic_without_a_refinement_gets_the_theme_team(self):
        assert (
            routing.route_for("account_money:statements_tax").team == "Support · Statements and Tax"
        )
        assert routing.route_for("fees_charges:stamp_duty").team == "Support · Fees"

    @pytest.mark.parametrize("key", [None, "", "nonsense", "made_up:thing"])
    def test_an_unknown_key_gets_the_default_desk_not_an_exception(self, key):
        r = routing.route_for(key)
        assert r.team == CONFIG.default.team and not r.matched

    def test_the_product_owner_follows_the_theme(self):
        assert routing.route_for("fees_charges:brokerage").product_owner == "Product · Pricing"
        assert routing.route_for("account_money:kyc").product_owner == "Product · Payments"
