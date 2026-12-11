from __future__ import annotations

from app.detection.base58 import base58_encode

# Raydium AMM v4 `AmmInfo` is a packed, non-Anchor account.
COIN_VAULT_OFFSET = 336
PC_VAULT_OFFSET = 368
COIN_MINT_OFFSET = 400
PC_MINT_OFFSET = 432
MIN_POOL_SIZE = PC_MINT_OFFSET + 32


def decode_raydium_amm_pool(data: bytes) -> dict[str, str] | None:
    """Decode the vaults and mints needed to price a Raydium AMM v4 pool."""
    if len(data) < MIN_POOL_SIZE:
        return None
    return {
        "coin_vault": base58_encode(
            data[COIN_VAULT_OFFSET : COIN_VAULT_OFFSET + 32]
        ),
        "pc_vault": base58_encode(data[PC_VAULT_OFFSET : PC_VAULT_OFFSET + 32]),
        "coin_mint": base58_encode(
            data[COIN_MINT_OFFSET : COIN_MINT_OFFSET + 32]
        ),
        "pc_mint": base58_encode(data[PC_MINT_OFFSET : PC_MINT_OFFSET + 32]),
    }
