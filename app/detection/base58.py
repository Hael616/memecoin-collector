_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def base58_encode(value: bytes) -> str:
    """Encode bytes as base58, preserving leading zero bytes as '1'."""
    number = int.from_bytes(value, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = _ALPHABET[remainder] + encoded
    padding = len(value) - len(value.lstrip(b"\x00"))
    return "1" * padding + encoded


def base58_decode(value: str) -> bytes:
    """Decode base58 text back to bytes, preserving leading '1' zero bytes."""
    number = 0
    for character in value:
        number = number * 58 + _ALPHABET.index(character)
    decoded = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    padding = len(value) - len(value.lstrip("1"))
    return b"\x00" * padding + decoded
