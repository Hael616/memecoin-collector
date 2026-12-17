"""Per-entry observation horizon configuration and resolution.

The global `OBSERVATION_SECONDS` / `OBSERVATION_INTERVAL_SECONDS` settings
remain the default. `OBSERVATION_HORIZON_RULES` can override the schedule for
specific entries, signatures, mints, wallets, or trade programs. Rules are
matched deterministically with precedence:

    entry > signature > mint > wallet > program > default

Rule values may be a total number of seconds, an object with `seconds` and an
optional `interval`, or an object with an explicit `intervals` list.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

SELECTOR_KINDS = ("entry", "signature", "mint", "wallet", "program")


def normalize_intervals(intervals: Sequence[object]) -> tuple[int, ...]:
    """Validate positive checkpoint offsets and return sorted unique seconds."""
    values: list[int] = []
    for raw in intervals:
        if isinstance(raw, bool):
            raise ValueError("observation intervals must be positive integers")
        try:
            value = int(raw)
        except (TypeError, ValueError) as error:
            raise ValueError(
                "observation intervals must be positive integers"
            ) from error
        if value <= 0:
            raise ValueError("observation intervals must be positive integers")
        values.append(value)
    return tuple(sorted(set(values)))


def intervals_for_horizon(
    seconds: int, interval: int = 10
) -> tuple[int, ...]:
    """Build checkpoint offsets for a total horizon and checkpoint spacing."""
    if isinstance(seconds, bool) or isinstance(interval, bool):
        raise ValueError("observation horizon and interval must be positive integers")
    try:
        seconds_value = int(seconds)
        interval_value = int(interval)
    except (TypeError, ValueError) as error:
        raise ValueError(
            "observation horizon and interval must be positive integers"
        ) from error
    if seconds_value <= 0 or interval_value <= 0:
        raise ValueError("observation horizon and interval must be positive integers")
    if interval_value >= seconds_value:
        return (seconds_value,)
    offsets = list(range(interval_value, seconds_value, interval_value))
    offsets.append(seconds_value)
    return tuple(offsets)


def parse_horizon_rules(
    raw: str | None, *, default_interval: int
) -> dict[str, tuple[int, ...]]:
    """Parse the `OBSERVATION_HORIZON_RULES` JSON setting into intervals."""
    if raw is None or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ValueError("OBSERVATION_HORIZON_RULES must be valid JSON") from error
    if not isinstance(payload, dict):
        raise ValueError("OBSERVATION_HORIZON_RULES must be a JSON object")

    rules: dict[str, tuple[int, ...]] = {}
    for selector, spec in payload.items():
        if not isinstance(selector, str) or ":" not in selector:
            raise ValueError(
                "OBSERVATION_HORIZON_RULES selectors must be kind:value"
            )
        kind, value = selector.split(":", 1)
        kind = kind.strip().lower()
        value = value.strip()
        if kind not in SELECTOR_KINDS or not value:
            raise ValueError(
                "OBSERVATION_HORIZON_RULES selector must use one of "
                f"{', '.join(SELECTOR_KINDS)}"
            )

        if isinstance(spec, bool):
            raise ValueError(
                f"OBSERVATION_HORIZON_RULES[{selector}] must be an object or seconds"
            )
        if isinstance(spec, int):
            intervals = intervals_for_horizon(spec, default_interval)
        elif isinstance(spec, dict):
            if "intervals" in spec:
                if "seconds" in spec or "interval" in spec:
                    raise ValueError(
                        f"OBSERVATION_HORIZON_RULES[{selector}] cannot combine "
                        "intervals with seconds/interval"
                    )
                raw_intervals = spec.get("intervals")
                if not isinstance(raw_intervals, list) or not raw_intervals:
                    raise ValueError(
                        f"OBSERVATION_HORIZON_RULES[{selector}].intervals "
                        "must be a non-empty list"
                    )
                intervals = normalize_intervals(raw_intervals)
            else:
                if "seconds" not in spec:
                    raise ValueError(
                        f"OBSERVATION_HORIZON_RULES[{selector}] requires "
                        "seconds or intervals"
                    )
                interval = spec.get("interval", default_interval)
                intervals = intervals_for_horizon(spec["seconds"], interval)
        else:
            raise ValueError(
                f"OBSERVATION_HORIZON_RULES[{selector}] must be an object or seconds"
            )
        rules[f"{kind}:{value}"] = intervals
    return rules


def resolve_observation_intervals(
    *,
    signature: str,
    wallet_address: str,
    token_mint: str,
    program: str | None = None,
    rules: Mapping[str, Sequence[int]] | None = None,
    default_intervals: Sequence[int],
) -> tuple[int, ...]:
    """Resolve the planned checkpoint offsets for one entry."""
    active = rules or {}
    entry_key = f"{signature}:{wallet_address}"
    selectors = (
        f"entry:{entry_key}",
        f"signature:{signature}",
        f"mint:{token_mint}",
        f"wallet:{wallet_address}",
    )
    for selector in selectors:
        if selector in active:
            return tuple(active[selector])
    if program is not None:
        selector = f"program:{program}"
        if selector in active:
            return tuple(active[selector])
    return tuple(default_intervals)
