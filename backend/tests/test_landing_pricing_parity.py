"""Phase 1C price-parity test: landing pages must match commercial_registry.py."""

from __future__ import annotations

from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
import re

import pytest

from backend.core.commercial_registry import LAUNCH_PLAN_SPECS

REPO_ROOT = Path(__file__).resolve().parents[2]
LANDING_PAGES = [
    ("ar", REPO_ROOT / "frontend" / "public" / "ar" / "index.html"),
    ("en", REPO_ROOT / "frontend" / "public" / "en" / "index.html"),
]
FORBIDDEN_CLAIMS = (
    "فروع متعددة",
    "الأكثر طلباً",
    "أولوية قصوى",
    "التأهيل الميداني",
    "Most Popular",
    "Priority onboarding",
    "operatory chair utilization",
)


class _PricingSectionParser(HTMLParser):
    """Extract #pricing text, trial banner metadata, and plan card specs."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_pricing = False
        self.pricing_depth = 0
        self.pricing_text_parts: list[str] = []

        self.in_trial = False
        self.trial_depth = 0
        self.trial_banner: dict[str, str] | None = None
        self.trial_text_parts: list[str] = []

        self.in_card = False
        self.card_depth = 0
        self.current_card: dict | None = None
        self.cards: list[dict] = []

        self.in_name = False
        self.in_price_value = False
        self.name_parts: list[str] = []
        self.price_value_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())

        if not self.in_pricing:
            if attr_map.get("id") == "pricing":
                self.in_pricing = True
                self.pricing_depth = 1
            return

        self.pricing_depth += 1

        if not self.in_trial and "data-trial-plan" in attr_map:
            self.in_trial = True
            self.trial_depth = 1
            self.trial_banner = {
                "plan": attr_map.get("data-trial-plan", ""),
                "days": attr_map.get("data-trial-days", ""),
            }
            self.trial_text_parts = []
        elif self.in_trial:
            self.trial_depth += 1

        if not self.in_card and tag == "article" and "pricing-card" in classes:
            self.in_card = True
            self.card_depth = 1
            self.current_card = {
                "plan": attr_map.get("data-plan", ""),
                "price_egp": attr_map.get("data-price-egp", ""),
                "max_users": attr_map.get("data-max-users", ""),
                "ai_daily_limit": attr_map.get("data-ai-daily-limit", ""),
                "text_parts": [],
                "name": "",
                "price_value": "",
            }
        elif self.in_card:
            self.card_depth += 1
            if "pricing-name" in classes:
                self.in_name = True
                self.name_parts = []
            if "pricing-value" in classes:
                self.in_price_value = True
                self.price_value_parts = []

    def handle_data(self, data: str) -> None:
        if not self.in_pricing:
            return
        self.pricing_text_parts.append(data)
        if self.in_trial:
            self.trial_text_parts.append(data)
        if self.in_card and self.current_card is not None:
            self.current_card["text_parts"].append(data)
            if self.in_name:
                self.name_parts.append(data)
            if self.in_price_value:
                self.price_value_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self.in_pricing:
            return

        if self.in_card and self.current_card is not None:
            if self.in_name and tag == "h3":
                self.current_card["name"] = " ".join("".join(self.name_parts).split())
                self.in_name = False
            if self.in_price_value and tag == "strong":
                self.current_card["price_value"] = " ".join(
                    "".join(self.price_value_parts).split()
                )
                self.in_price_value = False
            self.card_depth -= 1
            if self.card_depth == 0:
                self.current_card["text"] = " ".join(
                    "".join(self.current_card.pop("text_parts")).split()
                )
                self.cards.append(self.current_card)
                self.current_card = None
                self.in_card = False

        if self.in_trial:
            self.trial_depth -= 1
            if self.trial_depth == 0:
                if self.trial_banner is not None:
                    self.trial_banner["text"] = " ".join(
                        "".join(self.trial_text_parts).split()
                    )
                self.in_trial = False

        self.pricing_depth -= 1
        if self.pricing_depth == 0:
            self.in_pricing = False

    @property
    def pricing_text(self) -> str:
        return " ".join("".join(self.pricing_text_parts).split())


def _parse_decimal(raw: str) -> Decimal:
    cleaned = re.sub(r"[^\d.]", "", raw)
    assert cleaned, f"Expected numeric string, got {raw!r}"
    return Decimal(cleaned)


@pytest.mark.parametrize(("lang", "html_path"), LANDING_PAGES)
def test_landing_pricing_matches_commercial_registry(lang: str, html_path: Path) -> None:
    assert html_path.is_file(), f"Missing landing page: {html_path}"
    parser = _PricingSectionParser()
    parser.feed(html_path.read_text(encoding="utf-8"))

    assert parser.pricing_text, f"Missing #pricing section in {html_path}"

    cards_by_plan = {card["plan"]: card for card in parser.cards}
    assert len(parser.cards) == len(LAUNCH_PLAN_SPECS), (
        f"Expected {len(LAUNCH_PLAN_SPECS)} plan cards in {html_path}, found {len(parser.cards)}"
    )
    assert set(cards_by_plan) == set(LAUNCH_PLAN_SPECS), (
        f"Plan key mismatch in {html_path}: {set(cards_by_plan)} != {set(LAUNCH_PLAN_SPECS)}"
    )

    for plan_key, spec in LAUNCH_PLAN_SPECS.items():
        card = cards_by_plan[plan_key]
        expected_name = spec.display_name_ar if lang == "ar" else spec.display_name_en
        assert card["name"] == expected_name
        assert _parse_decimal(card["price_egp"]) == spec.price_egp
        assert _parse_decimal(card["price_value"]) == spec.price_egp
        assert int(card["max_users"]) == spec.max_active_users
        assert str(spec.max_active_users) in card["text"]
        assert int(card["ai_daily_limit"]) == spec.ai_daily_limit
        assert str(spec.ai_daily_limit) in card["text"]

    trial_plans = [k for k, v in LAUNCH_PLAN_SPECS.items() if v.is_trial_eligible]
    assert len(trial_plans) == 1
    trial_key = trial_plans[0]
    trial_spec = LAUNCH_PLAN_SPECS[trial_key]
    assert parser.trial_banner is not None, f"Missing trial banner in {html_path}"
    assert parser.trial_banner["plan"] == trial_key
    assert int(parser.trial_banner["days"]) == trial_spec.trial_duration_days
    assert str(trial_spec.trial_duration_days) in parser.trial_banner["text"]

    lower_text = parser.pricing_text.lower()
    for phrase in FORBIDDEN_CLAIMS:
        assert phrase.lower() not in lower_text, (
            f"Forbidden claim {phrase!r} found in #pricing of {html_path}"
        )
