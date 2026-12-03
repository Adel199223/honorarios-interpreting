"""Published-rate AI usage cost estimator aligned with LegalPDF Translate."""

from __future__ import annotations

from typing import Any

PRICING_SNAPSHOT_ID = "gemini_public_standard_2026_11_28"
PRICING_VERIFIED_AT = "2026-11-28"
PRICING_DISCLAIMER = "Published-rate estimate only; separate from provider account billing."

# USD per 1M tokens.
_MODEL_RATES: dict[tuple[str, str], dict[str, float]] = {
    ("gemini", "gemini-4-neon"): {"input_per_1m": 3.0, "cached_input_per_1m": 0.15, "output_per_1m": 15.0},
    ("gemini", "gemini-4-hydrogen"): {"input_per_1m": 1.50, "cached_input_per_1m": 0.075, "output_per_1m": 7.50},
    ("gemini", "gemini-3.8-flash"): {"input_per_1m": 0.75, "cached_input_per_1m": 0.075, "output_per_1m": 3.75},
    ("gemini", "gemini-3.5-flash-lite"): {"input_per_1m": 0.30, "cached_input_per_1m": 0.03, "output_per_1m": 2.50},
    ("gemini", "gemini-decision-1"): {"input_per_1m": 0.10, "cached_input_per_1m": 0.10, "output_per_1m": 0.0},
    ("openai", "gpt-4o-mini"): {"input_per_1m": 0.15, "cached_input_per_1m": 0.075, "output_per_1m": 0.60},
    ("openai", "gpt-4o-mini-2024-07-18"): {"input_per_1m": 0.15, "cached_input_per_1m": 0.075, "output_per_1m": 0.60},
    ("openai", "gpt-5.2"): {"input_per_1m": 1.75, "cached_input_per_1m": 0.175, "output_per_1m": 14.0},
    ("openai", "gpt-5.2-2025-12-11"): {"input_per_1m": 1.75, "cached_input_per_1m": 0.175, "output_per_1m": 14.0},
}


def _non_negative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _lookup_rate(provider: str, model: str | None) -> dict[str, float] | None:
    cleaned_provider = str(provider or "").strip().lower()
    cleaned_model = str(model or "").strip().lower()
    if not cleaned_provider or not cleaned_model:
        return None
    direct = _MODEL_RATES.get((cleaned_provider, cleaned_model))
    if direct is not None:
        return direct
    for (rate_provider, rate_model), rates in _MODEL_RATES.items():
        if rate_provider == cleaned_provider and cleaned_model.startswith(f"{rate_model}-"):
            return rates
    return None


def _single_call_usd(
    *,
    provider: str,
    model: str | None,
    input_tokens: int | None,
    cached_tokens: int | None,
    output_tokens: int | None,
) -> tuple[float | None, str]:
    rates = _lookup_rate(provider, model)
    if rates is None:
        return None, "unknown_model"
    if input_tokens is None or output_tokens is None:
        return None, "unknown_usage"
    cached = 0
    if cached_tokens is not None:
        if cached_tokens > input_tokens:
            return None, "unknown_usage"
        cached = cached_tokens
    uncached = input_tokens - cached
    usd = (
        (uncached * rates["input_per_1m"])
        + (cached * rates["cached_input_per_1m"])
        + (output_tokens * rates["output_per_1m"])
    ) / 1_000_000.0
    return round(usd, 6), "estimated"


def estimate_usage_cost(
    *,
    provider: str,
    model: str | None,
    usage: dict[str, Any] | None,
    decisions_usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a published-rate USD cost estimate without inventing unknown usage."""
    cleaned_provider = str(provider or "").strip().lower()
    if cleaned_provider == "windows_ocr":
        return {
            "snapshot_id": PRICING_SNAPSHOT_ID,
            "verified_at": PRICING_VERIFIED_AT,
            "currency": "USD",
            "estimated_usd": 0.0,
            "primary_usd": 0.0,
            "decisions_usd": None,
            "pricing_status": "estimated",
            "disclaimer": PRICING_DISCLAIMER,
        }

    usage_block = usage.get("usage") if isinstance(usage, dict) and isinstance(usage.get("usage"), dict) else (usage if isinstance(usage, dict) else {})
    actual_model = (usage.get("model") if isinstance(usage, dict) else None) or model
    input_details = usage_block.get("input_tokens_details") if isinstance(usage_block.get("input_tokens_details"), dict) else {}
    raw_input = usage_block.get("input_tokens")
    if raw_input is None:
        raw_input = usage_block.get("total_input_tokens")
    raw_cached = input_details.get("cached_tokens")
    if raw_cached is None:
        raw_cached = usage_block.get("total_cached_tokens")
    if raw_cached is None:
        raw_cached = usage_block.get("cached_tokens")
    raw_output = usage_block.get("output_tokens")
    if raw_output is None:
        raw_output = usage_block.get("total_output_tokens")
    primary_usd, primary_status = _single_call_usd(
        provider=cleaned_provider,
        model=str(actual_model or "") or None,
        input_tokens=_non_negative_int(raw_input),
        cached_tokens=_non_negative_int(raw_cached),
        output_tokens=_non_negative_int(raw_output),
    )

    decisions_usd: float | None = None
    decisions_status: str | None = None
    if isinstance(decisions_usage, dict) and decisions_usage:
        d_block = decisions_usage.get("usage") if isinstance(decisions_usage.get("usage"), dict) else decisions_usage
        d_input = _non_negative_int(d_block.get("total_input_tokens"))
        if d_input is None:
            d_input = _non_negative_int(d_block.get("input_tokens"))
        if d_input is not None:
            d_model = str(decisions_usage.get("model") or "gemini-decision-1")
            d_output = _non_negative_int(d_block.get("total_output_tokens"))
            if d_output is None:
                d_output = _non_negative_int(d_block.get("output_tokens"))
            decisions_usd, decisions_status = _single_call_usd(
                provider="gemini",
                model=d_model,
                input_tokens=d_input,
                cached_tokens=0,
                output_tokens=d_output if d_output is not None else 0,
            )

    estimated_usd: float | None = primary_usd
    final_status = primary_status
    if primary_usd is not None and decisions_usd is not None:
        estimated_usd = round(primary_usd + decisions_usd, 6)
    elif primary_usd is not None and decisions_status in {"unknown_model", "unknown_usage"}:
        # Primary usage is valid; keep total unknown if a billed Decisions call lacked valid usage.
        estimated_usd = None
        final_status = decisions_status

    return {
        "snapshot_id": PRICING_SNAPSHOT_ID,
        "verified_at": PRICING_VERIFIED_AT,
        "currency": "USD",
        "estimated_usd": estimated_usd,
        "primary_usd": primary_usd,
        "decisions_usd": decisions_usd,
        "pricing_status": final_status,
        "disclaimer": PRICING_DISCLAIMER,
    }
