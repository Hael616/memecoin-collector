from app.config import parse_endpoint_list, parse_wallet_addresses


def test_parse_wallet_addresses_handles_empty_values():
    assert parse_wallet_addresses(None) == ()
    assert parse_wallet_addresses("") == ()
    assert parse_wallet_addresses(" , , ") == ()


def test_parse_wallet_addresses_trims_and_drops_empty_entries():
    assert parse_wallet_addresses(" wallet-a ,wallet-b, ") == (
        "wallet-a",
        "wallet-b",
    )


def test_parse_endpoint_list_trims_and_drops_empty_entries():
    assert parse_endpoint_list(None) == ()
    assert parse_endpoint_list(" , ") == ()
    assert parse_endpoint_list(" https://a , wss://b, ") == (
        "https://a",
        "wss://b",
    )
