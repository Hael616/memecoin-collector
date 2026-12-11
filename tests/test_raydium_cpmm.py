from app.detection.base58 import base58_decode
from app.detection.raydium_cpmm import (
    MIN_POOL_SIZE,
    TOKEN_0_MINT_OFFSET,
    TOKEN_0_VAULT_OFFSET,
    TOKEN_1_MINT_OFFSET,
    TOKEN_1_VAULT_OFFSET,
    decode_raydium_cpmm_pool,
)

TOKEN_0_MINT = "AhDD6unAYkm43KRS3X55KUcEupUQGctHoAWP1FJRLyXN"
TOKEN_1_MINT = "So11111111111111111111111111111111111111112"
TOKEN_0_VAULT = "ALNYooYjFUWESkTpeZKN6HU4heVQxbiiDfsy9kbFXC3a"
TOKEN_1_VAULT = "Hc6Pcphy8VbTpJQJTMuYtk7Xtsx8XzkKfsu48V69XPwd"


def build_cpmm_pool() -> bytes:
    data = bytearray(MIN_POOL_SIZE)
    data[TOKEN_0_VAULT_OFFSET : TOKEN_0_VAULT_OFFSET + 32] = base58_decode(
        TOKEN_0_VAULT
    )
    data[TOKEN_1_VAULT_OFFSET : TOKEN_1_VAULT_OFFSET + 32] = base58_decode(
        TOKEN_1_VAULT
    )
    data[TOKEN_0_MINT_OFFSET : TOKEN_0_MINT_OFFSET + 32] = base58_decode(
        TOKEN_0_MINT
    )
    data[TOKEN_1_MINT_OFFSET : TOKEN_1_MINT_OFFSET + 32] = base58_decode(
        TOKEN_1_MINT
    )
    return bytes(data)


def test_decode_raydium_cpmm_pool_reads_vaults_and_mints():
    pool = decode_raydium_cpmm_pool(build_cpmm_pool())

    assert pool == {
        "token_0_vault": TOKEN_0_VAULT,
        "token_1_vault": TOKEN_1_VAULT,
        "token_0_mint": TOKEN_0_MINT,
        "token_1_mint": TOKEN_1_MINT,
    }


def test_decode_raydium_cpmm_pool_rejects_short_data():
    assert decode_raydium_cpmm_pool(b"\x00" * (MIN_POOL_SIZE - 1)) is None
