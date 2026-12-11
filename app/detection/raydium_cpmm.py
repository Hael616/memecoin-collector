from __future__ import annotations

from app.detection.base58 import base58_encode

# Anchor account: 8-byte discriminator, then bincode-packed PoolState.
TOKEN_0_VAULT_OFFSET = 72
TOKEN_1_VAULT_OFFSET = 104
TOKEN_0_MINT_OFFSET = 168
TOKEN_1_MINT_OFFSET = 200
MIN_POOL_SIZE = TOKEN_1_MINT_OFFSET + 32


def decode_raydium_cpmm_pool(data: bytes) -> dict[str, str] | None:
    """Decode the vaults and mints needed to price a Raydium CPMM pool."""
    if len(data) < MIN_POOL_SIZE:
        return None
    return {
        "token_0_vault": base58_encode(
            data[TOKEN_0_VAULT_OFFSET : TOKEN_0_VAULT_OFFSET + 32]
        ),
        "token_1_vault": base58_encode(
            data[TOKEN_1_VAULT_OFFSET : TOKEN_1_VAULT_OFFSET + 32]
        ),
        "token_0_mint": base58_encode(
            data[TOKEN_0_MINT_OFFSET : TOKEN_0_MINT_OFFSET + 32]
        ),
        "token_1_mint": base58_encode(
            data[TOKEN_1_MINT_OFFSET : TOKEN_1_MINT_OFFSET + 32]
        ),
    }
