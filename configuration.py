"""Passive runtime configuration loading.

Importing this module performs no environment reads, file reads, network I/O,
logging configuration, or runtime-object construction.  ``main.py`` calls the
loaders explicitly and remains the sole owner of live application composition.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from core.enums import ProductType


logger = logging.getLogger(__name__)

PRODUCTS_FILE = Path(__file__).parent / "products.json"

DEFAULT_DASHBOARD_HOST = "127.0.0.1"
DEFAULT_DASHBOARD_PORT = 8765
DEFAULT_DASHBOARD_STATE_PUBLISH_INTERVAL_SECONDS = 0.25

ORDER_POST_ONLY: Mapping[str, bool] = {
    "BUY": False,
    "SELL": False,
}


def _ordered_public_product_ids(
    execution_product_ids: Sequence[str],
    ticker_to_trading: Mapping[str, str],
) -> tuple[str, ...]:
    """Return public sources in their configured execution-product order."""

    source_by_target = {
        target: source
        for source, target in ticker_to_trading.items()
    }
    return tuple(
        dict.fromkeys(
            source_by_target.get(product_id, product_id)
            for product_id in execution_product_ids
        )
    )


def _ordered_catalog_product_ids(
    execution_product_ids: Sequence[str],
    ticker_to_trading: Mapping[str, str],
) -> tuple[str, ...]:
    """Return the canonical execution-then-public catalog order."""

    execution = tuple(execution_product_ids)
    public = _ordered_public_product_ids(execution, ticker_to_trading)
    return tuple(dict.fromkeys(execution + public))


@dataclass(frozen=True)
class ProductConfiguration:
    """Immutable process-start snapshot of product configuration."""

    spot_product_ids: tuple[str, ...]
    derivatives_product_ids: tuple[str, ...]
    metadata: Mapping[str, Mapping[str, Any]]
    ticker_to_trading: Mapping[str, str]
    default_spot_product_id: Optional[str] = None
    path: Path = PRODUCTS_FILE

    def __post_init__(self) -> None:
        """Validate one direct public-source to execution-product topology."""

        spot = self._validated_product_ids("spot", self.spot_product_ids)
        derivatives = self._validated_product_ids(
            "derivatives",
            self.derivatives_product_ids,
        )
        overlap = set(spot).intersection(derivatives)
        if overlap:
            raise ValueError(
                "product IDs cannot be both spot and derivatives: "
                + ", ".join(sorted(overlap))
            )

        execution_ids = set(derivatives + spot)
        normalized_mapping: dict[str, str] = {}
        source_by_target: dict[str, str] = {}
        for source, target in self.ticker_to_trading.items():
            source_id = self._validated_product_id(
                "ticker_to_trading source",
                source,
            )
            target_id = self._validated_product_id(
                "ticker_to_trading target",
                target,
            )
            if target_id not in execution_ids:
                raise ValueError(
                    "ticker_to_trading target must be a configured execution "
                    f"product: {target_id!r}"
                )
            if source_id != target_id and source_id in execution_ids:
                raise ValueError(
                    "a non-identity ticker source cannot also be a configured "
                    f"execution product: {source_id!r}"
                )
            previous_source = source_by_target.get(target_id)
            if previous_source is not None and previous_source != source_id:
                raise ValueError(
                    "an execution product cannot have multiple ticker sources: "
                    f"{target_id!r}"
                )
            normalized_mapping[source_id] = target_id
            source_by_target[target_id] = source_id

        default_spot_product_id = self.default_spot_product_id
        if default_spot_product_id is None and spot:
            default_spot_product_id = spot[0]
        elif default_spot_product_id is not None:
            default_spot_product_id = self._validated_product_id(
                "default_spot_product_id",
                default_spot_product_id,
            )
            if default_spot_product_id not in spot:
                raise ValueError(
                    "default_spot_product_id must be one of the configured "
                    "spot execution products"
                )

        object.__setattr__(self, "spot_product_ids", spot)
        object.__setattr__(self, "derivatives_product_ids", derivatives)
        object.__setattr__(self, "ticker_to_trading", normalized_mapping)
        object.__setattr__(
            self,
            "default_spot_product_id",
            default_spot_product_id,
        )

    @staticmethod
    def _validated_product_id(label: str, product_id: Any) -> str:
        if not isinstance(product_id, str) or not product_id.strip():
            raise ValueError(f"{label} must be a non-empty string")
        normalized = product_id.strip()
        if normalized != product_id:
            raise ValueError(f"{label} cannot contain surrounding whitespace")
        return normalized

    @classmethod
    def _validated_product_ids(
        cls,
        label: str,
        product_ids: Sequence[Any],
    ) -> tuple[str, ...]:
        normalized = tuple(
            cls._validated_product_id(f"{label} product ID", product_id)
            for product_id in product_ids
        )
        if len(normalized) != len(set(normalized)):
            raise ValueError(f"{label} product IDs must be unique")
        return normalized

    @property
    def product_ids(self) -> tuple[str, ...]:
        """Return exact execution products (legacy read-only alias)."""

        return self.derivatives_product_ids + self.spot_product_ids

    @property
    def public_product_ids(self) -> tuple[str, ...]:
        """Return the one public market source for each execution product."""

        return _ordered_public_product_ids(
            self.product_ids,
            self.ticker_to_trading,
        )

    @property
    def catalog_product_ids(self) -> tuple[str, ...]:
        """Return every execution and public-source product needing metadata."""

        return _ordered_catalog_product_ids(
            self.product_ids,
            self.ticker_to_trading,
        )

    def resolve_trading_product_id(self, product_id: str) -> str:
        return self.ticker_to_trading.get(product_id, product_id)

    def local_products(self) -> dict[str, dict[str, Any]]:
        """Return cached metadata normalized to the REST product shape."""

        products: dict[str, dict[str, Any]] = {}
        for product_id in self.catalog_product_ids:
            metadata = self.metadata.get(product_id)
            if not isinstance(metadata, Mapping):
                continue
            product_type = (
                metadata.get("product_type")
                or metadata.get("type")
                or ProductType.SPOT.value
            )
            product = {
                **deepcopy(dict(metadata)),
                "product_id": product_id,
                "product_type": product_type,
                "trading_disabled": metadata.get("trading_disabled"),
            }
            if product_type == ProductType.FUTURE.value:
                product.setdefault(
                    "future_product_details",
                    {"contract_size": metadata.get("contract_size") or 1},
                )
            if product["trading_disabled"] is False:
                products[product_id] = product
        return products


@dataclass(frozen=True)
class RuntimeSettings:
    """All environment and file configuration read for one process start."""

    api_key: Optional[str]
    api_secret: Optional[str]
    products: ProductConfiguration
    dashboard_host: str
    dashboard_port: int
    dashboard_state_publish_interval_seconds: float
    order_post_only: Mapping[str, bool]
    operator_allowed_tailscale_logins: tuple[str, ...] = ()
    operator_allowed_origins: tuple[str, ...] = ()
    operator_internal_health_token: Optional[str] = None


@dataclass(frozen=True)
class Subscription:
    """Immutable WebSocket subscription topology for one runtime."""

    public_product_ids: tuple[str, ...]
    private_product_ids: tuple[str, ...]
    derivatives_product_ids: tuple[str, ...]
    public_channels: tuple[str, ...] = ("heartbeats", "ticker")
    private_channels: tuple[str, ...] = (
        "heartbeats",
        "user",
        "futures_balance_summary",
    )

    @property
    def channels(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.public_channels + self.private_channels))

    @classmethod
    def from_products(cls, products: ProductConfiguration) -> "Subscription":
        return cls(
            public_product_ids=products.public_product_ids,
            private_product_ids=products.product_ids,
            derivatives_product_ids=products.derivatives_product_ids,
        )


def load_product_configuration(
    path: Path = PRODUCTS_FILE,
) -> ProductConfiguration:
    """Read one product configuration snapshot from ``path``."""

    try:
        with path.open("r", encoding="utf-8") as product_file:
            raw = json.load(product_file)
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to load product configuration %s: %s", path, exc)
        raw = {}

    metadata = raw.get("metadata") if isinstance(raw, dict) else {}
    ticker_mapping = raw.get("ticker_to_trading") if isinstance(raw, dict) else {}
    return ProductConfiguration(
        spot_product_ids=tuple(raw.get("spot", ()) if isinstance(raw, dict) else ()),
        derivatives_product_ids=tuple(
            raw.get("derivatives", ()) if isinstance(raw, dict) else ()
        ),
        metadata=deepcopy(metadata) if isinstance(metadata, Mapping) else {},
        ticker_to_trading=(
            dict(ticker_mapping) if isinstance(ticker_mapping, Mapping) else {}
        ),
        default_spot_product_id=(
            raw.get("default_spot_product_id")
            if isinstance(raw, dict)
            else None
        ),
        path=path,
    )


def load_runtime_settings(
    *,
    environ: Optional[Mapping[str, str]] = None,
    products_path: Path = PRODUCTS_FILE,
) -> RuntimeSettings:
    """Read environment and product-file settings for one process start."""

    source = os.environ if environ is None else environ
    dashboard_host = source.get(
        "DASHBOARD_SERVER_HOST",
        DEFAULT_DASHBOARD_HOST,
    )
    if dashboard_host != DEFAULT_DASHBOARD_HOST:
        raise ValueError(
            "DASHBOARD_SERVER_HOST must be 127.0.0.1; remote operator "
            "access must use the authenticated Tailscale Serve proxy"
        )
    dashboard_port = int(
        source.get("DASHBOARD_SERVER_PORT", str(DEFAULT_DASHBOARD_PORT))
    )
    if not 1 <= dashboard_port <= 65535:
        raise ValueError("DASHBOARD_SERVER_PORT must be between 1 and 65535")
    publish_interval = max(
        0.01,
        float(
            source.get(
                "DASHBOARD_STATE_PUBLISH_INTERVAL_SECONDS",
                str(DEFAULT_DASHBOARD_STATE_PUBLISH_INTERVAL_SECONDS),
            )
        ),
    )
    return RuntimeSettings(
        api_key=source.get("COINBASE_API_KEY"),
        api_secret=source.get("COINBASE_API_SECRET"),
        products=load_product_configuration(products_path),
        dashboard_host=dashboard_host,
        dashboard_port=dashboard_port,
        dashboard_state_publish_interval_seconds=publish_interval,
        order_post_only=dict(ORDER_POST_ONLY),
        operator_allowed_tailscale_logins=tuple(
            value.strip()
            for value in source.get(
                "OPERATOR_ALLOWED_TAILSCALE_LOGINS",
                "",
            ).split(",")
            if value.strip()
        ),
        operator_allowed_origins=tuple(
            value.strip()
            for value in source.get(
                "OPERATOR_ALLOWED_ORIGINS",
                "",
            ).split(",")
            if value.strip()
        ),
        operator_internal_health_token=(
            source.get("OPERATOR_INTERNAL_HEALTH_TOKEN") or None
        ),
    )


def build_persisted_product_document(
    products: Mapping[str, Mapping[str, Any]],
    *,
    spot_product_ids: Sequence[str],
    derivatives_product_ids: Sequence[str],
    ticker_to_trading: Mapping[str, str],
    default_spot_product_id: Optional[str],
) -> dict[str, Any]:
    """Build a catalog cache without rewriting configured execution intent."""

    metadata: dict[str, dict[str, Any]] = {}
    execution_product_ids = (
        tuple(derivatives_product_ids) + tuple(spot_product_ids)
    )
    catalog_product_ids = _ordered_catalog_product_ids(
        execution_product_ids,
        ticker_to_trading,
    )

    for product_id in catalog_product_ids:
        product_data = products[product_id]
        product_type = str(product_data.get("product_type") or "").upper()
        metadata[product_id] = {
            "type": (
                product_type
                if product_type in {"SPOT", "FUTURE", "PERPETUAL_FUTURE"}
                else "UNKNOWN"
            ),
            "base_currency": product_data.get("base_currency"),
            "quote_currency": product_data.get("quote_currency"),
            "base_increment": str(product_data.get("base_increment", "")),
            "quote_increment": str(product_data.get("quote_increment", "")),
            "price_increment": str(product_data.get("price_increment", "")),
            "base_min_size": str(product_data.get("base_min_size", "")),
            "quote_min_size": str(product_data.get("quote_min_size", "")),
            "display_name": product_data.get("display_name"),
            "status": product_data.get("status"),
            "mid_price": product_data.get("mid_price"),
            "trading_disabled": product_data.get("trading_disabled", False),
            "contract_size": (
                str(product_data.get("contract_size", ""))
                if "contract_size" in product_data
                else None
            ),
            "expiry": product_data.get("expiry"),
        }

    return {
        "spot": list(spot_product_ids),
        "derivatives": list(derivatives_product_ids),
        "ticker_to_trading": dict(ticker_to_trading),
        "default_spot_product_id": default_spot_product_id,
        "metadata": metadata,
    }


def persist_product_configuration(
    products: Mapping[str, Mapping[str, Any]],
    *,
    spot_product_ids: Sequence[str],
    derivatives_product_ids: Sequence[str],
    ticker_to_trading: Mapping[str, str],
    default_spot_product_id: Optional[str],
    path: Path = PRODUCTS_FILE,
) -> None:
    """Atomically persist a successful live product refresh."""

    document = build_persisted_product_document(
        products,
        spot_product_ids=spot_product_ids,
        derivatives_product_ids=derivatives_product_ids,
        ticker_to_trading=ticker_to_trading,
        default_spot_product_id=default_spot_product_id,
    )
    temporary_path = path.with_name(f".{path.name}.tmp")
    try:
        with temporary_path.open("w", encoding="utf-8") as product_file:
            json.dump(document, product_file, indent=2)
            product_file.write("\n")
        os.replace(temporary_path, path)
    finally:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove product-config temporary file %s", temporary_path)
