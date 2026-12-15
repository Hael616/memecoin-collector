from __future__ import annotations

import struct
from decimal import Decimal
from typing import Any

from app.detection.base58 import base58_encode

# Anchor account: 8-byte discriminator, then the packed LbPair fields.
ACTIVE_ID_OFFSET = 76
BIN_STEP_OFFSET = 80
TOKEN_X_MINT_OFFSET = 88
TOKEN_Y_MINT_OFFSET = 120
RESERVE_X_OFFSET = 152
RESERVE_Y_OFFSET = 184
MIN_POOL_SIZE = RESERVE_Y_OFFSET + 32

BASIS_POINT_MAX = Decimal(10000)


def decode_meteora_dlmm_pool(data: bytes) -> dict[str, Any] | None:
    """Decode mints, reserves, and active bin data for a Meteora DLMM pool."""
    if len(data) < MIN_POOL_SIZE:
        return None
    try:
        active_id = struct.unpack_from("<i", data, ACTIVE_ID_OFFSET)[0]
        bin_step = struct.unpack_from("<H", data, BIN_STEP_OFFSET)[0]
    except struct.error:
        return None

    return {
        "token_x_mint": base58_encode(
            data[TOKEN_X_MINT_OFFSET : TOKEN_X_MINT_OFFSET + 32]
        ),
        "token_y_mint": base58_encode(
            data[TOKEN_Y_MINT_OFFSET : TOKEN_Y_MINT_OFFSET + 32]
        ),
        "reserve_x": base58_encode(
            data[RESERVE_X_OFFSET : RESERVE_X_OFFSET + 32]
        ),
        "reserve_y": base58_encode(
            data[RESERVE_Y_OFFSET : RESERVE_Y_OFFSET + 32]
        ),
        "active_id": active_id,
        "bin_step": bin_step,
    }


def dlmm_price_token_y_per_token_x(
    active_id: int,
    bin_step: int,
    decimals_x: int,
    decimals_y: int,
) -> Decimal | None:
    """UI price of token X in token Y from the active DLMM bin."""
    if bin_step <= 0:
        return None
    base = Decimal(1) + Decimal(bin_step) / BASIS_POINT_MAX
    try:
        price = base**active_id
    except (ArithmeticError, ValueError):
        return None
    return price * (Decimal(10) ** (decimals_x - decimals_y))
