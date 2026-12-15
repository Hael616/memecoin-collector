import base64
import json
from decimal import Decimal
from pathlib import Path

from app.detection.orca_whirlpool import (
    MIN_POOL_SIZE,
    decode_orca_whirlpool_pool,
    whirlpool_price_token_b_per_token_a,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "orca_whirlpool_pool.json").read_text()
)


def test_decode_orca_whirlpool_real_pool_fixture():
    pool = decode_orca_whirlpool_pool(base64.b64decode(FIXTURE["data_b64"]))

    assert pool is not None
    assert pool["token_mint_a"] == FIXTURE["mint_0"]
    assert pool["token_mint_b"] == FIXTURE["mint_1"]
    assert pool["token_vault_a"] == FIXTURE["vault_0"]
    assert pool["token_vault_b"] == FIXTURE["vault_1"]
    assert pool["sqrt_price"] > 0


def test_whirlpool_price_matches_real_fixture():
    pool = decode_orca_whirlpool_pool(base64.b64decode(FIXTURE["data_b64"]))
    price = whirlpool_price_token_b_per_token_a(
        pool["sqrt_price"],
        FIXTURE["vault_0_decimals"],
        FIXTURE["vault_1_decimals"],
    )

    assert price == Decimal(FIXTURE["expected_price_token1_per_token0"])


def test_decode_orca_whirlpool_rejects_short_data_and_zero_price():
    assert decode_orca_whirlpool_pool(b"\x00" * (MIN_POOL_SIZE - 1)) is None
    assert whirlpool_price_token_b_per_token_a(0, 6, 9) is None
