import base64
import json
from decimal import Decimal
from pathlib import Path

from app.detection.raydium_clmm import (
    MIN_POOL_SIZE,
    clmm_price_token1_per_token0,
    decode_raydium_clmm_pool,
)

FIXTURE = json.loads(
    (
        Path(__file__).parent / "fixtures" / "raydium_clmm_pool.json"
    ).read_text()
)


def test_decode_raydium_clmm_real_pool_fixture():
    pool = decode_raydium_clmm_pool(base64.b64decode(FIXTURE["data_b64"]))

    assert pool is not None
    assert pool["token_mint_0"] == FIXTURE["mint_0"]
    assert pool["token_mint_1"] == FIXTURE["mint_1"]
    assert pool["token_vault_0"] == FIXTURE["vault_0"]
    assert pool["token_vault_1"] == FIXTURE["vault_1"]
    assert pool["mint_decimals_0"] == FIXTURE["vault_0_decimals"]
    assert pool["mint_decimals_1"] == FIXTURE["vault_1_decimals"]
    assert pool["sqrt_price_x64"] > 0
    assert pool["liquidity"] > 0


def test_clmm_price_matches_real_fixture():
    pool = decode_raydium_clmm_pool(base64.b64decode(FIXTURE["data_b64"]))
    price = clmm_price_token1_per_token0(
        pool["sqrt_price_x64"],
        FIXTURE["vault_0_decimals"],
        FIXTURE["vault_1_decimals"],
    )

    assert price == Decimal(FIXTURE["expected_price_token1_per_token0"])


def test_decode_raydium_clmm_rejects_short_data():
    assert decode_raydium_clmm_pool(b"\x00" * (MIN_POOL_SIZE - 1)) is None
    assert clmm_price_token1_per_token0(0, 6, 9) is None
