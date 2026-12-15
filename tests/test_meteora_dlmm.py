import base64
import json
from decimal import Decimal
from pathlib import Path

from app.detection.meteora_dlmm import (
    MIN_POOL_SIZE,
    decode_meteora_dlmm_pool,
    dlmm_price_token_y_per_token_x,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "meteora_dlmm_pool.json").read_text()
)


def test_decode_meteora_dlmm_real_pool_fixture():
    pool = decode_meteora_dlmm_pool(base64.b64decode(FIXTURE["data_b64"]))

    assert pool is not None
    assert pool["token_x_mint"] == FIXTURE["mint_0"]
    assert pool["token_y_mint"] == FIXTURE["mint_1"]
    assert pool["reserve_x"] == FIXTURE["vault_0"]
    assert pool["reserve_y"] == FIXTURE["vault_1"]
    assert pool["active_id"] == FIXTURE["active_id"]
    assert pool["bin_step"] == FIXTURE["bin_step"]


def test_dlmm_price_matches_real_fixture():
    pool = decode_meteora_dlmm_pool(base64.b64decode(FIXTURE["data_b64"]))
    price = dlmm_price_token_y_per_token_x(
        pool["active_id"],
        pool["bin_step"],
        FIXTURE["vault_0_decimals"],
        FIXTURE["vault_1_decimals"],
    )

    assert price == Decimal(FIXTURE["expected_price_token1_per_token0"])


def test_decode_meteora_dlmm_rejects_short_data_and_zero_step():
    assert decode_meteora_dlmm_pool(b"\x00" * (MIN_POOL_SIZE - 1)) is None
    assert dlmm_price_token_y_per_token_x(100, 0, 6, 9) is None
