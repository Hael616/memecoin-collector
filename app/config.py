import os

from dotenv import load_dotenv

from app.observation.horizons import parse_horizon_rules

load_dotenv()

SOLANA_RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet.solana.com")

SOLANA_WSS_URL = os.getenv(
    "SOLANA_WSS_URL",
    "wss://api.mainnet.solana.com",
)


def parse_endpoint_list(value: str | None) -> tuple[str, ...]:
    """Parse a comma-separated endpoint list, dropping empty entries."""
    return tuple(item.strip() for item in (value or "").split(",") if item.strip())


SOLANA_RPC_URLS = parse_endpoint_list(os.getenv("SOLANA_RPC_URLS")) or (
    SOLANA_RPC_URL,
)
SOLANA_WSS_URLS = parse_endpoint_list(os.getenv("SOLANA_WSS_URLS")) or (
    SOLANA_WSS_URL,
)


def parse_wallet_addresses(value: str | None) -> tuple[str, ...]:
    """Parse a comma-separated wallet list, dropping empty entries."""
    return tuple(
        wallet.strip() for wallet in (value or "").split(",") if wallet.strip()
    )


WALLET_ADDRESS = os.getenv("WALLET_ADDRESS")
_configured_wallets = parse_wallet_addresses(os.getenv("WALLET_ADDRESSES"))
WALLET_ADDRESSES = _configured_wallets or (
    (WALLET_ADDRESS,) if WALLET_ADDRESS else ()
)
if WALLET_ADDRESS is None and WALLET_ADDRESSES:
    WALLET_ADDRESS = WALLET_ADDRESSES[0]
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/memecoin_collector.db")
API_HOST = os.getenv("API_HOST", "127.0.0.1")
API_PORT = int(os.getenv("API_PORT", "8080"))
API_AUTO_START_COLLECTOR = os.getenv(
    "API_AUTO_START_COLLECTOR", "1"
).strip().lower() not in {"0", "false", "no", "off"}
DEMO_DATABASE_PATH = os.getenv(
    "DEMO_DATABASE_PATH", "fixtures/demo_collector.db"
)
OBSERVATION_SECONDS = int(os.getenv("OBSERVATION_SECONDS", "180"))
OBSERVATION_INTERVAL_SECONDS = int(os.getenv("OBSERVATION_INTERVAL_SECONDS", "10"))
SIGNATURE_BACKFILL_SECONDS = int(os.getenv("SIGNATURE_BACKFILL_SECONDS", "0"))
SIGNATURE_BACKFILL_LIMIT = int(os.getenv("SIGNATURE_BACKFILL_LIMIT", "50"))
SIGNATURE_BACKFILL_MAX_PER_CYCLE = int(
    os.getenv("SIGNATURE_BACKFILL_MAX_PER_CYCLE", "10")
)
RPC_RATE_LIMIT_COOLDOWN_SECONDS = float(
    os.getenv("RPC_RATE_LIMIT_COOLDOWN_SECONDS", "30")
)
RPC_PROVIDER_FAILURE_THRESHOLD = max(
    1, int(os.getenv("RPC_PROVIDER_FAILURE_THRESHOLD", "2"))
)
RPC_PROVIDER_UNHEALTHY_SECONDS = float(
    os.getenv("RPC_PROVIDER_UNHEALTHY_SECONDS", "30")
)
RPC_PROVIDER_BUDGET_REQUESTS = max(
    0, int(os.getenv("RPC_PROVIDER_BUDGET_REQUESTS", "0"))
)
RPC_PROVIDER_BUDGET_WINDOW_SECONDS = float(
    os.getenv("RPC_PROVIDER_BUDGET_WINDOW_SECONDS", "60")
)
RPC_HEALTH_CHECK_SECONDS = float(
    os.getenv("RPC_HEALTH_CHECK_SECONDS", "30")
)
FAILED_SIGNATURE_RETRY_SECONDS = float(
    os.getenv("FAILED_SIGNATURE_RETRY_SECONDS", "300")
)
ONCHAIN_STATE_REFRESH_SECONDS = float(
    os.getenv("ONCHAIN_STATE_REFRESH_SECONDS", "10")
)
SUPPLEMENTARY_STATE_REFRESH_SECONDS = float(
    os.getenv("SUPPLEMENTARY_STATE_REFRESH_SECONDS", "30")
)
SUPPLEMENTARY_MISSING_RETRY_SECONDS = float(
    os.getenv("SUPPLEMENTARY_MISSING_RETRY_SECONDS", "5")
)
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
LOG_FORMAT = os.getenv("LOG_FORMAT", "text")
METRICS_SUMMARY_SECONDS = float(
    os.getenv("METRICS_SUMMARY_SECONDS", "60")
)
INGEST_QUEUE_MAXSIZE = max(1, int(os.getenv("INGEST_QUEUE_MAXSIZE", "256")))
INGEST_WORKER_COUNT = max(1, int(os.getenv("INGEST_WORKER_COUNT", "1")))
OBSERVATION_INTERVALS = tuple(
    range(
        OBSERVATION_INTERVAL_SECONDS,
        OBSERVATION_SECONDS + 1,
        OBSERVATION_INTERVAL_SECONDS,
    )
)
OBSERVATION_HORIZON_RULES = parse_horizon_rules(
    os.getenv("OBSERVATION_HORIZON_RULES"),
    default_interval=OBSERVATION_INTERVAL_SECONDS,
)
# Keep observing the token after the wallet sells, so post-entry behavior is
# not censored by the exit. Set OBSERVE_AFTER_SELL=0 to stop at the sell.
OBSERVE_AFTER_SELL = os.getenv(
    "OBSERVE_AFTER_SELL", "1"
).strip().lower() not in {"0", "false", "no", "off"}

BITQUERY_GRAPHQL_URL = os.getenv(
    "BITQUERY_GRAPHQL_URL", "https://streaming.bitquery.io/graphql"
)
BITQUERY_API_KEY = os.getenv("BITQUERY_API_KEY")
DEXSCREENER_TOKEN_URL = "https://api.dexscreener.com/token-pairs/v1/solana/{}"

PUMP_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMP_AMM_PROGRAM_ID = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
RAYDIUM_AMM_PROGRAM_ID = "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8"
RAYDIUM_CPMM_PROGRAM_ID = "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C"
RAYDIUM_CLMM_PROGRAM_ID = "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK"
METEORA_DLMM_PROGRAM_ID = "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo"
ORCA_WHIRLPOOL_PROGRAM_ID = "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc"
WSOL_MINT = "So11111111111111111111111111111111111111112"
