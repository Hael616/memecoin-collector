import json

import pytest

from app.observation.horizons import (
    intervals_for_horizon,
    normalize_intervals,
    parse_horizon_rules,
    resolve_observation_intervals,
)


def test_intervals_for_horizon_includes_endpoint_and_spacing():
    assert intervals_for_horizon(30, 10) == (10, 20, 30)
    assert intervals_for_horizon(25, 10) == (10, 20, 25)
    assert intervals_for_horizon(5, 10) == (5,)
    assert intervals_for_horizon(10, 10) == (10,)


def test_normalize_intervals_sorts_deduplicates_and_rejects_invalid():
    assert normalize_intervals([30, 10, 30, 20]) == (10, 20, 30)

    with pytest.raises(ValueError):
        normalize_intervals([0])
    with pytest.raises(ValueError):
        normalize_intervals([True])
    with pytest.raises(ValueError):
        normalize_intervals(["abc"])


def test_parse_horizon_rules_supports_seconds_intervals_and_selectors():
    raw = json.dumps(
        {
            "entry:sig-a:wallet-a": 25,
            "signature:sig-a": {"seconds": 45, "interval": 15},
            "mint:mint-a": {"intervals": [30, 10, 30]},
            "wallet:wallet-a": {"seconds": 5, "interval": 10},
            "program:pump_amm": 120,
        }
    )

    rules = parse_horizon_rules(raw, default_interval=10)

    assert rules == {
        "entry:sig-a:wallet-a": (10, 20, 25),
        "signature:sig-a": (15, 30, 45),
        "mint:mint-a": (10, 30),
        "wallet:wallet-a": (5,),
        "program:pump_amm": tuple(range(10, 121, 10)),
    }


def test_parse_horizon_rules_empty_and_malformed():
    assert parse_horizon_rules(None, default_interval=10) == {}
    assert parse_horizon_rules("  ", default_interval=10) == {}

    invalid_values = [
        "not json",
        "[]",
        json.dumps({"wallet-a": 10}),
        json.dumps({"bogus:value": 10}),
        json.dumps({"wallet:wallet-a": 0}),
        json.dumps({"wallet:wallet-a": True}),
        json.dumps({"wallet:wallet-a": "60"}),
        json.dumps({"wallet:wallet-a": {"interval": 10}}),
        json.dumps(
            {
                "wallet:wallet-a": {
                    "seconds": 30,
                    "intervals": [10, 20],
                }
            }
        ),
        json.dumps({"wallet:wallet-a": {"intervals": []}}),
    ]
    for raw in invalid_values:
        with pytest.raises(ValueError):
            parse_horizon_rules(raw, default_interval=10)


def test_resolve_observation_intervals_precedence():
    def resolve(rules):
        return resolve_observation_intervals(
            signature="sig",
            wallet_address="wallet",
            token_mint="mint",
            program="pump_amm",
            rules=rules,
            default_intervals=(9,),
        )

    assert resolve(
        {
            "entry:sig:wallet": (1,),
            "signature:sig": (2,),
            "mint:mint": (3,),
            "wallet:wallet": (4,),
            "program:pump_amm": (5,),
        }
    ) == (1,)
    assert resolve(
        {
            "signature:sig": (2,),
            "mint:mint": (3,),
            "wallet:wallet": (4,),
            "program:pump_amm": (5,),
        }
    ) == (2,)
    assert resolve(
        {
            "mint:mint": (3,),
            "wallet:wallet": (4,),
            "program:pump_amm": (5,),
        }
    ) == (3,)
    assert resolve(
        {
            "wallet:wallet": (4,),
            "program:pump_amm": (5,),
        }
    ) == (4,)
    assert resolve({"program:pump_amm": (5,)}) == (5,)
    assert resolve({}) == (9,)
    assert (
        resolve_observation_intervals(
            signature="other",
            wallet_address="other",
            token_mint="other",
            rules={"program:pump_amm": (5,)},
            default_intervals=(9,),
        )
        == (9,)
    )
