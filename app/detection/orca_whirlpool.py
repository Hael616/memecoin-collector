from __future__ import annotations

import struct
from decimal import Decimal
from typing import Any

from app.detection.base58 import base58_encode

# Anchor account: 8-byte discriminator, then the packed Whirlpool fields.
SQRT_PRICE_OFFSET = 65
TOKEN_MINT_A_OFFSET = 101
TOKEN_VAULT_A_OFFSET = 133
TOKEN_MINT_B_OFFSET = 181
TOKEN_VAULT_B_OFFSET = 213
MIN_POOL_SIZE = TOKEN_VAULT_B_OFFSET + 32

Q64 = Decimal(2) ** 64


def decode_orca_whirlpool_pool(data: bytes) -> dict[str, Any] | None:
    """Decode mints, vaults, and sqrt price for an Orca Whirlpool."""
    if len(data) < MIN_POOL_SIZE:
        return None
    try:
        sqrt_low, sqrt_high = struct.unpack_from(
            "<QQ", data, SQRT_PRICE_OFFSET
        )
    except struct.error:
        return None

    return {
        "token_mint_a": base58_encode(
            data[TOKEN_MINT_A_OFFSET : TOKEN_MINT_A_OFFSET + 32]
        ),
        "token_mint_b": base58_encode(
            data[TOKEN_MINT_B_OFFSET : TOKEN_MINT_B_OFFSET + 32]
        ),
        "token_vault_a": base58_encode(
            data[TOKEN_VAULT_A_OFFSET : TOKEN_VAULT_A_OFFSET + 32]
        ),
        "token_vault_b": base58_encode(
            data[TOKEN_VAULT_B_OFFSET : TOKEN_VAULT_B_OFFSET + 32]
        ),
        "sqrt_price": sqrt_low + (sqrt_high << 64),
    }


def whirlpool_price_token_b_per_token_a(
    sqrt_price: int,
    decimals_a: int,
    decimals_b: int,
) -> Decimal | None:
    """UI price of token A in token B from a Q64.64 sqrt price."""
    if sqrt_price <= 0:
        return None
    sqrt_price_ui = Decimal(sqrt_price) / Q64
    return sqrt_price_ui**2 * (Decimal(10) ** (decimals_a - decimals_b))
