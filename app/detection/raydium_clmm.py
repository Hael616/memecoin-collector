from __future__ import annotations

import struct
from decimal import Decimal
from typing import Any

from app.detection.base58 import base58_encode

# Anchor account: 8-byte discriminator, then the packed PoolState fields.
TOKEN_MINT_0_OFFSET = 73
TOKEN_MINT_1_OFFSET = 105
TOKEN_VAULT_0_OFFSET = 137
TOKEN_VAULT_1_OFFSET = 169
MINT_DECIMALS_0_OFFSET = 233
MINT_DECIMALS_1_OFFSET = 234
LIQUIDITY_OFFSET = 237
SQRT_PRICE_X64_OFFSET = 253
TICK_CURRENT_OFFSET = 269
MIN_POOL_SIZE = TICK_CURRENT_OFFSET + 4

Q64 = Decimal(2) ** 64


def decode_raydium_clmm_pool(data: bytes) -> dict[str, Any] | None:
    """Decode mints, vaults, liquidity, and price fields for a CLMM pool."""
    if len(data) < MIN_POOL_SIZE:
        return None
    try:
        liquidity_low, liquidity_high = struct.unpack_from(
            "<QQ", data, LIQUIDITY_OFFSET
        )
        sqrt_low, sqrt_high = struct.unpack_from(
            "<QQ", data, SQRT_PRICE_X64_OFFSET
        )
        tick_current = struct.unpack_from("<i", data, TICK_CURRENT_OFFSET)[0]
    except struct.error:
        return None

    return {
        "token_mint_0": base58_encode(
            data[TOKEN_MINT_0_OFFSET : TOKEN_MINT_0_OFFSET + 32]
        ),
        "token_mint_1": base58_encode(
            data[TOKEN_MINT_1_OFFSET : TOKEN_MINT_1_OFFSET + 32]
        ),
        "token_vault_0": base58_encode(
            data[TOKEN_VAULT_0_OFFSET : TOKEN_VAULT_0_OFFSET + 32]
        ),
        "token_vault_1": base58_encode(
            data[TOKEN_VAULT_1_OFFSET : TOKEN_VAULT_1_OFFSET + 32]
        ),
        "mint_decimals_0": data[MINT_DECIMALS_0_OFFSET],
        "mint_decimals_1": data[MINT_DECIMALS_1_OFFSET],
        "liquidity": liquidity_low + (liquidity_high << 64),
        "sqrt_price_x64": sqrt_low + (sqrt_high << 64),
        "tick_current": tick_current,
    }


def clmm_price_token1_per_token0(
    sqrt_price_x64: int,
    decimals_0: int,
    decimals_1: int,
) -> Decimal | None:
    """UI price of token_0 in token_1 from a Q64.64 sqrt price."""
    if sqrt_price_x64 <= 0:
        return None
    sqrt_price = Decimal(sqrt_price_x64) / Q64
    return sqrt_price**2 * (Decimal(10) ** (decimals_0 - decimals_1))
