from app.detection.base58 import base58_decode, base58_encode
from app.detection.raydium_amm import (
    COIN_MINT_OFFSET,
    COIN_VAULT_OFFSET,
    MIN_POOL_SIZE,
    PC_MINT_OFFSET,
    PC_VAULT_OFFSET,
    decode_raydium_amm_pool,
)

COIN_MINT = "AhDD6unAYkm43KRS3X55KUcEupUQGctHoAWP1FJRLyXN"
PC_MINT = "So11111111111111111111111111111111111111112"
COIN_VAULT = "ALNYooYjFUWESkTpeZKN6HU4heVQxbiiDfsy9kbFXC3a"
PC_VAULT = "Hc6Pcphy8VbTpJQJTMuYtk7Xtsx8XzkKfsu48V69XPwd"


def build_raydium_pool() -> bytes:
    data = bytearray(MIN_POOL_SIZE)
    data[COIN_VAULT_OFFSET : COIN_VAULT_OFFSET + 32] = base58_decode(COIN_VAULT)
    data[PC_VAULT_OFFSET : PC_VAULT_OFFSET + 32] = base58_decode(PC_VAULT)
    data[COIN_MINT_OFFSET : COIN_MINT_OFFSET + 32] = base58_decode(COIN_MINT)
    data[PC_MINT_OFFSET : PC_MINT_OFFSET + 32] = base58_decode(PC_MINT)
    return bytes(data)


def test_decode_raydium_amm_pool_reads_vaults_and_mints():
    pool = decode_raydium_amm_pool(build_raydium_pool())

    assert pool == {
        "coin_vault": COIN_VAULT,
        "pc_vault": PC_VAULT,
        "coin_mint": COIN_MINT,
        "pc_mint": PC_MINT,
    }
    assert base58_encode(base58_decode(COIN_VAULT)) == COIN_VAULT


def test_decode_raydium_amm_pool_rejects_short_data():
    assert decode_raydium_amm_pool(b"\x00" * (MIN_POOL_SIZE - 1)) is None
