from router.model_resolver import get_reasoning_capability, resolve_reasoning_effort


def test_mistral_large_4_clamps_off_to_low():
    cap = get_reasoning_capability("nvidia", "mistralai/mistral-large-4-1t-a52b")
    assert cap["can_disable"] is False
    assert cap["floor"] == "low"

    res = resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap", requested="off")
    assert res["effort"] == "low"
    assert res["clamped"] is True
    assert res["env"]["ATOOLS_REASONING_EFFORT"] == "low"
    assert res["env"]["GOOSE_REASONING_EFFORT"] == "low"


def test_mistral_large_4_tier_defaults():
    assert resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap")["effort"] == "low"
    assert resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="balanced")["effort"] == "medium"
    assert resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="smart")["effort"] == "high"


def test_gemini_3_supports_none_and_exports_gemini_env():
    res = resolve_reasoning_effort("google", "gemini-3.8-flash", tier="cheap", requested="none")
    assert res["effort"] == "none"
    assert res["clamped"] is False
    assert res["env"]["GEMINI3_THINKING_LEVEL"] == "none"
    assert res["env"]["ATOOLS_REASONING_EFFORT"] == "none"


def test_provider_prefix_in_model_string():
    res = resolve_reasoning_effort("", "nvidia:mistralai/mistral-large-4-1t-a52b", tier="cheap", requested="disabled")
    assert res["provider"] == "nvidia"
    assert res["effort"] == "low"
    assert res["clamped"] is True


def test_role_defaults_l1_plans_higher_l2_executes_low():
    # L2 Runner defaults to low even if invoked on smart tier
    l2 = resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="smart", role="L2")
    assert l2["effort"] == "low"

    # L1 Pacer floors at medium even on cheap tier so planning isn't starved
    l1_cheap = resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap", role="L1")
    assert l1_cheap["effort"] == "medium"

    l1_smart = resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="smart", role="L1")
    assert l1_smart["effort"] == "high"

    # Explicit override always wins (subject to model floor)
    l2_hi = resolve_reasoning_effort("nvidia", "mistralai/mistral-large-4-1t-a52b", tier="cheap", requested="high", role="L2")
    assert l2_hi["effort"] == "high"


def test_unknown_model_omits_provider_thinking_env():
    res = resolve_reasoning_effort("openai", "gpt-4o-mini", tier="smart", requested="high", role="L1")
    assert res["supported"] is False
    assert res["effort"] is None
    assert res["env"] == {}
    assert res["clamped"] is True
