import base64
import struct
from dataclasses import dataclass
from decimal import Decimal

LAMPORTS_PER_SOL = Decimal("1000000000")
TRADE_EVENT_DISCRIMINATOR = bytes.fromhex("bddb7fd34ee661ee")
_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_MIN_TRADE_EVENT_SIZE = 225


@dataclass(frozen=True)
class PumpTradeEvent:
    mint: str
    sol_amount: int
    token_amount: int
    is_buy: bool
    user: str
    timestamp: int
    virtual_sol_reserves: int
    virtual_token_reserves: int
    real_sol_reserves: int
    real_token_reserves: int
    fee_recipient: str
    fee_basis_points: int
    fee: int
    creator: str
    creator_fee_basis_points: int
    creator_fee: int


def _base58_encode(value: bytes) -> str:
    number = int.from_bytes(value, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = _BASE58_ALPHABET[remainder] + encoded
    padding = len(value) - len(value.lstrip(b"\x00"))
    return "1" * padding + encoded


def _decode_program_data(log: str) -> bytes | None:
    prefix = "Program data:"
    if not log.startswith(prefix):
        return None
    try:
        return base64.b64decode(log[len(prefix) :].strip(), validate=True)
    except Exception:
        return None


def parse_trade_events(log_messages: list[str] | None) -> list[PumpTradeEvent]:
    """Decode Pump.fun TradeEvent payloads emitted in a transaction."""
    events: list[PumpTradeEvent] = []
    for log in log_messages or []:
        raw = _decode_program_data(log)
        if (
            raw is None
            or len(raw) < _MIN_TRADE_EVENT_SIZE
            or not raw.startswith(TRADE_EVENT_DISCRIMINATOR)
        ):
            continue
        try:
            sol_amount = struct.unpack_from("<Q", raw, 40)[0]
            token_amount = struct.unpack_from("<Q", raw, 48)[0]
            is_buy = raw[56] == 1
            timestamp = struct.unpack_from("<q", raw, 89)[0]
            virtual_sol, virtual_token, real_sol, real_token = struct.unpack_from(
                "<QQQQ", raw, 97
            )
            fee_basis_points = struct.unpack_from("<Q", raw, 161)[0]
            fee = struct.unpack_from("<Q", raw, 169)[0]
            creator_fee_basis_points = struct.unpack_from("<Q", raw, 209)[0]
            creator_fee = struct.unpack_from("<Q", raw, 217)[0]
        except (IndexError, struct.error):
            continue

        events.append(
            PumpTradeEvent(
                mint=_base58_encode(raw[8:40]),
                sol_amount=sol_amount,
                token_amount=token_amount,
                is_buy=is_buy,
                user=_base58_encode(raw[57:89]),
                timestamp=timestamp,
                virtual_sol_reserves=virtual_sol,
                virtual_token_reserves=virtual_token,
                real_sol_reserves=real_sol,
                real_token_reserves=real_token,
                fee_recipient=_base58_encode(raw[129:161]),
                fee_basis_points=fee_basis_points,
                fee=fee,
                creator=_base58_encode(raw[177:209]),
                creator_fee_basis_points=creator_fee_basis_points,
                creator_fee=creator_fee,
            )
        )
    return events


def trade_event_state(
    event: PumpTradeEvent, token_decimals: int
) -> dict[str, Decimal | int]:
    """Build exact post-trade curve state from the transaction event."""
    sol_reserves = Decimal(event.virtual_sol_reserves) / LAMPORTS_PER_SOL
    token_reserves = Decimal(event.virtual_token_reserves) / (
        Decimal(10) ** token_decimals
    )
    real_sol_reserves = Decimal(event.real_sol_reserves) / LAMPORTS_PER_SOL
    real_token_reserves = Decimal(event.real_token_reserves) / (
        Decimal(10) ** token_decimals
    )
    price_sol = sol_reserves / token_reserves if token_reserves else None
    return {
        "virtual_sol_reserves": event.virtual_sol_reserves,
        "virtual_token_reserves": event.virtual_token_reserves,
        "real_sol_reserves": event.real_sol_reserves,
        "real_token_reserves": event.real_token_reserves,
        "virtual_sol_reserves_sol": sol_reserves,
        "virtual_token_reserves_ui": token_reserves,
        "real_sol_reserves_sol": real_sol_reserves,
        "real_token_reserves_ui": real_token_reserves,
        "price_sol": price_sol,
        "liquidity_sol": sol_reserves * 2,
    }
