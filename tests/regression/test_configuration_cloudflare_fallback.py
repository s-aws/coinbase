"""Regression coverage for transient malformed Coinbase gateway responses."""

import logging
import json

import pytest

import main
from configuration import (
    ProductConfiguration,
    Subscription,
    persist_product_configuration,
)
from core.exceptions import CoinbaseAPIError
from core.orderbook import OrderBook
from external.coinbase_client import CoinbaseRestClient
from external.runtime import fetch_products


def _product_configuration(tmp_path, *, metadata):
    return ProductConfiguration(
        spot_product_ids=("BTC-USDC",),
        derivatives_product_ids=(),
        metadata=metadata,
        ticker_to_trading={},
        path=tmp_path / "products.json",
    )


def test_rest_get_products_rejects_malformed_gateway_response():
    class MalformedRestClient:
        @staticmethod
        def get_product_dict(_product_id):
            return None

    with pytest.raises(CoinbaseAPIError, match="malformed product response"):
        fetch_products(MalformedRestClient(), ("TEST-CDE",))


def test_rest_adapter_preserves_product_not_found_as_typed_404() -> None:
    class MissingProductSdk:
        @staticmethod
        def get_product(_product_id):
            raise RuntimeError("HTTP 404 product not found")

    rest_client = CoinbaseRestClient(MissingProductSdk())

    with pytest.raises(CoinbaseAPIError) as error:
        rest_client.get_product_dict("BTC-USDC")

    assert error.value.status_code == 404
    assert error.value.api_error_code == "product_not_found"


def test_composition_falls_back_to_cached_products_on_gateway_failure(
    tmp_path,
    caplog,
):
    settings = _product_configuration(
        tmp_path,
        metadata={
            "BTC-USDC": {
                "type": "SPOT",
                "base_increment": "0.00000001",
                "price_increment": "0.01",
                "trading_disabled": False,
            }
        },
    )

    class UnavailableRestClient:
        @staticmethod
        def get_product_dict(_product_id):
            raise CoinbaseAPIError("temporary upstream failure", status_code=502)

        @staticmethod
        def list_futures_positions():
            raise CoinbaseAPIError("temporary upstream failure", status_code=502)

    rest_client = UnavailableRestClient()
    with caplog.at_level(logging.WARNING):
        products = main._load_startup_products(rest_client, settings)
        positions = main._load_startup_positions(rest_client)

    orderbook = OrderBook(products=products, positions={"FUTURE": positions})
    assert orderbook.product["BTC-USDC"]["product_type"] == "SPOT"
    assert orderbook.get_product_metadata("BTC-USDC")["price_increment"] == "0.01"
    assert orderbook.positions == {"FUTURE": {}}
    assert "using cached products.json metadata" in caplog.text
    assert "starting with an empty position snapshot" in caplog.text


def test_composition_installs_live_catalog_for_canonical_price_reads(tmp_path):
    live_product = {
        "product_id": "BTC-USDC",
        "product_type": "SPOT",
        "base_increment": "0.01",
        "base_min_size": "0.01",
        "quote_min_size": "1",
        "price_increment": "5",
        "trading_disabled": False,
    }
    settings = _product_configuration(
        tmp_path,
        metadata={"BTC-USDC": {"price_increment": "0.01"}},
    )

    class LiveRestClient:
        @staticmethod
        def get_product_dict(_product_id):
            return live_product

    products = main._load_startup_products(LiveRestClient(), settings)
    orderbook = OrderBook(products=products)

    assert orderbook.product["BTC-USDC"]["price_increment"] == "5"
    assert orderbook.get_product_metadata("BTC-USDC")["price_increment"] == "5"

    persisted = json.loads(settings.path.read_text(encoding="utf-8"))
    assert persisted["spot"] == ["BTC-USDC"]
    assert persisted["default_spot_product_id"] == "BTC-USDC"


def test_product_persistence_is_stable_across_input_mapping_order(tmp_path) -> None:
    products = {
        "BTC-USD": {
            "product_type": "SPOT",
            "display_name": "BTC-USD",
            "trading_disabled": False,
        },
        "BTC-USDC": {
            "product_type": "SPOT",
            "display_name": "BTC-USDC",
            "trading_disabled": False,
        },
        "BIP-20DEC30-CDE": {
            "product_type": "FUTURE",
            "display_name": "BIP-20DEC30-CDE",
            "trading_disabled": False,
        },
    }
    reversed_products = dict(reversed(tuple(products.items())))
    first_path = tmp_path / "first-products.json"
    second_path = tmp_path / "second-products.json"
    persistence_arguments = {
        "spot_product_ids": ("BTC-USDC",),
        "derivatives_product_ids": ("BIP-20DEC30-CDE",),
        "ticker_to_trading": {"BTC-USD": "BTC-USDC"},
        "default_spot_product_id": "BTC-USDC",
    }

    persist_product_configuration(
        products,
        path=first_path,
        **persistence_arguments,
    )
    persist_product_configuration(
        reversed_products,
        path=second_path,
        **persistence_arguments,
    )

    assert first_path.read_bytes() == second_path.read_bytes()
    persisted = json.loads(first_path.read_text(encoding="utf-8"))
    assert tuple(persisted["metadata"]) == (
        "BIP-20DEC30-CDE",
        "BTC-USDC",
        "BTC-USD",
    )


def test_product_configuration_splits_public_source_and_execution_product() -> None:
    products = ProductConfiguration(
        spot_product_ids=("BTC-USDC",),
        derivatives_product_ids=("BIP-20DEC30-CDE",),
        metadata={},
        ticker_to_trading={"BTC-USD": "BTC-USDC"},
        default_spot_product_id="BTC-USDC",
    )

    assert products.product_ids == ("BIP-20DEC30-CDE", "BTC-USDC")
    assert products.public_product_ids == (
        "BIP-20DEC30-CDE",
        "BTC-USD",
    )
    assert products.catalog_product_ids == (
        "BIP-20DEC30-CDE",
        "BTC-USDC",
        "BTC-USD",
    )
    subscription = Subscription.from_products(products)
    assert subscription.private_product_ids == products.product_ids
    assert subscription.public_product_ids == products.public_product_ids

    orderbook = OrderBook(
        products={
            "BTC-USD": {"price_increment": "0.1"},
            "BTC-USDC": {"price_increment": "0.01"},
        },
        ticker_to_trading=products.ticker_to_trading,
    )
    assert orderbook.get_product_metadata("BTC-USD")["price_increment"] == "0.01"


@pytest.mark.parametrize(
    "mapping, error",
    [
        ({"BTC-USD": "ETH-USDC"}, "configured execution product"),
        (
            {"BTC-USD": "BTC-USDC", "BTC-GBP": "BTC-USDC"},
            "multiple ticker sources",
        ),
        ({"BTC-USD": "BTC-USDC"}, "cannot also be a configured execution"),
    ],
)
def test_product_configuration_rejects_ambiguous_routes(mapping, error) -> None:
    spot = (
        ("BTC-USDC", "BTC-USD")
        if mapping == {"BTC-USD": "BTC-USDC"}
        else ("BTC-USDC",)
    )
    with pytest.raises(ValueError, match=error):
        ProductConfiguration(
            spot_product_ids=spot,
            derivatives_product_ids=(),
            metadata={},
            ticker_to_trading=mapping,
        )


def test_live_disabled_execution_product_fails_without_cached_fallback(
    tmp_path,
) -> None:
    settings = _product_configuration(
        tmp_path,
        metadata={
            "BTC-USDC": {
                "type": "SPOT",
                "trading_disabled": False,
            }
        },
    )

    class DisabledRestClient:
        @staticmethod
        def get_product_dict(product_id):
            return {
                "product_id": product_id,
                "product_type": "SPOT",
                "trading_disabled": True,
            }

    with pytest.raises(RuntimeError, match="disabled_or_unknown=BTC-USDC"):
        main._load_startup_products(DisabledRestClient(), settings)


def test_live_missing_execution_product_fails_without_cached_fallback(
    tmp_path,
) -> None:
    settings = _product_configuration(
        tmp_path,
        metadata={
            "BTC-USDC": {
                "type": "SPOT",
                "trading_disabled": False,
            }
        },
    )

    class MissingRestClient:
        @staticmethod
        def get_product_dict(_product_id):
            raise CoinbaseAPIError("missing", status_code=404)

    with pytest.raises(RuntimeError, match="reported a configured product"):
        main._load_startup_products(MissingRestClient(), settings)
