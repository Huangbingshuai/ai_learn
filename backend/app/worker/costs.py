"""Conservative token-cost estimates; unknown usage or pricing stays unknown."""

from dataclasses import dataclass
from typing import Any

MILLION = 1_000_000
PRICE_SOURCE = "https://help.aliyun.com/zh/model-studio/model-pricing"
PRICE_VERIFIED_ON = "2026-11-26"


@dataclass(frozen=True)
class Tier:
    max_input_tokens: int
    input_yuan_per_million: float
    output_yuan_per_million: float


@dataclass(frozen=True)
class Tariff:
    tiers: tuple[Tier, ...]
    cache_supported: bool


# Official Beijing on-demand list prices. Context cache is supported for these
# models and is billed at a distinct rate, so a missing cache split is unknown.
QWEN_TARIFFS = {
    ("qwen", "qwen-flash"): Tariff((
        Tier(128_000, .15, 1.5), Tier(256_000, .6, 6), Tier(1_000_000, 1.2, 12),
    ), True),
    ("qwen", "qwen-flash-2025-07-28"): Tariff((
        Tier(128_000, .15, 1.5), Tier(256_000, .6, 6), Tier(1_000_000, 1.2, 12),
    ), True),
    ("qwen", "qwen3.7-flash-2026-07-15"): Tariff((
        Tier(32_000, .2, .8), Tier(256_000, .6, 2.4), Tier(1_000_000, 1.2, 4.8),
    ), True),
    ("qwen", "qwen3.7-flash"): Tariff((
        Tier(32_000, .2, .8), Tier(256_000, .6, 2.4), Tier(1_000_000, 1.2, 4.8),
    ), True),
    ("qwen", "qwen-plus-2025-12-01"): Tariff((
        Tier(128_000, .8, 2), Tier(256_000, 2.4, 20), Tier(1_000_000, 4.8, 48),
    ), True),
}


def estimate_call_cost(call: dict[str, Any], tariffs: dict | None = None) -> float | None:
    tariffs = QWEN_TARIFFS if tariffs is None else tariffs
    tariff = tariffs.get((call.get("provider"), call.get("model")))
    input_tokens = call.get("input_tokens")
    output_tokens = call.get("output_tokens")
    if tariff is None or type(input_tokens) is not int or type(output_tokens) is not int:
        return None
    if input_tokens < 0 or output_tokens < 0:
        return None
    cached = call.get("cached_input_tokens")
    if tariff.cache_supported and cached is None and input_tokens:
        return None
    if cached is None:
        cached = 0
    if type(cached) is not int or not 0 <= cached <= input_tokens:
        return None
    tier = next((item for item in tariff.tiers if input_tokens <= item.max_input_tokens), None)
    if tier is None:
        return None
    return ((input_tokens * tier.input_yuan_per_million)
            + (output_tokens * tier.output_yuan_per_million)) / MILLION


def summarize_cost(calls: list[dict[str, Any]], qualified_groups: int,
                   tariffs: dict | None = None) -> dict:
    costs = [estimate_call_cost(call, tariffs) for call in calls]
    known = [value for value in costs if value is not None]
    total = sum(known) if calls and len(known) == len(calls) else None
    return {
        "calls": len(calls),
        "knownCallCosts": len(known),
        "unknownCallCosts": len(calls) - len(known),
        "knownSubtotalYuan": sum(known),
        "totalCostYuan": total,
        "qualifiedGroups": qualified_groups,
        "costPerQualifiedGroupYuan": (
            total / qualified_groups if total is not None and qualified_groups > 0 else None
        ),
        "priceSource": PRICE_SOURCE,
        "priceVerifiedOn": PRICE_VERIFIED_ON,
    }
