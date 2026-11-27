from app.worker.costs import QWEN_TARIFFS, estimate_call_cost, summarize_cost


def _call(**overrides):
    return {
        "provider": "qwen", "model": "qwen-flash", "input_tokens": 1000,
        "cached_input_tokens": 0, "output_tokens": 500, "status": "succeeded",
        **overrides,
    }


def test_cost_uses_request_input_tier_for_all_input_tokens():
    call = _call(input_tokens=129_000, cached_input_tokens=0, output_tokens=1_000)
    assert estimate_call_cost(call) == (129_000 * .6 + 1_000 * 6) / 1_000_000


def test_missing_cache_breakdown_keeps_cost_unknown():
    assert estimate_call_cost(_call(cached_input_tokens=None)) is None


def test_failed_retry_calls_are_included_in_total_cost():
    failed = _call(status="failed", input_tokens=800, output_tokens=80)
    successful_retry = _call(input_tokens=1000, output_tokens=200)
    report = summarize_cost([failed, successful_retry], qualified_groups=1)
    expected = ((800 * .15 + 80 * 1.5) + (1000 * .15 + 200 * 1.5)) / 1_000_000
    assert report["totalCostYuan"] == expected
    assert report["costPerQualifiedGroupYuan"] == expected


def test_cost_is_unknown_for_missing_usage_or_unpriced_provider():
    report = summarize_cost([_call(input_tokens=None), _call(provider="deepseek")], 2)
    assert report["knownSubtotalYuan"] == 0
    assert report["totalCostYuan"] is None
    assert report["costPerQualifiedGroupYuan"] is None


def test_zero_qualified_groups_has_no_unit_cost():
    report = summarize_cost([_call()], qualified_groups=0)
    assert report["totalCostYuan"] is not None
    assert report["costPerQualifiedGroupYuan"] is None


def test_missing_price_does_not_become_zero():
    call = _call(model="new-model")
    assert estimate_call_cost(call, QWEN_TARIFFS) is None
