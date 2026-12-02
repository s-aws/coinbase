"""Strict, side-effect-free validation for new stealth-order policies.

Hydration remains tolerant of historical rows, but every newly originated
single order or span must cross this boundary before persistence.  The
validator returns canonical, detached dictionaries so callers cannot mutate a
reviewed policy after validation.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
import math
from typing import Any, Dict, Mapping, Optional, Sequence, Type, TypeVar

from core.enums import (
    Direction,
    RepricingDistanceType,
    RepricingReferenceSource,
    RepricingUpdateMode,
    RevealConditionOperator,
    RevealConditionType,
    RevealPricingPolicy,
    RevealSizingStrategyType,
)
from core.models import RepricingPolicy


class StealthCreationPolicyValidationError(ValueError):
    """Raised when a new creation policy is not safe to persist."""


@dataclass(frozen=True, slots=True)
class ValidatedStealthCreationPolicies:
    """Canonical policy payloads consumed by the application boundary."""

    reveal_condition: Dict[str, Any]
    sizing_strategy: Dict[str, Any]
    anchor_repricing_policy: Dict[str, Any]


_EnumT = TypeVar("_EnumT", bound=Enum)
_MAX_COMPOSITE_DEPTH = 4
_MAX_COMPOSITE_CONDITIONS = 16
_DEFERRED_REVEAL_CONDITION_TYPES = frozenset(
    {
        RevealConditionType.CUMULATIVE_VOLUME,
        RevealConditionType.PRODUCT_RATIO,
        RevealConditionType.COMPOSITE,
    }
)


def _fail(path: str, message: str) -> StealthCreationPolicyValidationError:
    return StealthCreationPolicyValidationError(f"{path} {message}")


def _mapping(value: Any, path: str) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise _fail(path, "must be an object")
    return deepcopy(dict(value))


def _known_fields(
    value: Mapping[str, Any],
    allowed: Sequence[str],
    path: str,
) -> None:
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise _fail(path, f"contains unsupported fields: {', '.join(unknown)}")


def _enum_value(
    enum_type: Type[_EnumT],
    value: Any,
    path: str,
    *,
    transform: str = "identity",
) -> _EnumT:
    candidate = str(value or "").strip()
    if transform == "lower":
        candidate = candidate.lower()
    elif transform == "upper":
        candidate = candidate.upper()
    try:
        return enum_type(candidate)
    except ValueError as exc:
        allowed = ", ".join(str(member.value) for member in enum_type)
        raise _fail(path, f"must be one of: {allowed}") from exc


def _decimal(value: Any, path: str) -> Decimal:
    if isinstance(value, bool):
        raise _fail(path, "must be a finite number")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise _fail(path, "must be a finite number") from exc
    if not parsed.is_finite():
        raise _fail(path, "must be a finite number")
    return parsed


def _positive_number(value: Any, path: str) -> float:
    parsed = _decimal(value, path)
    if parsed <= 0:
        raise _fail(path, "must be greater than 0")
    return float(parsed)


def _nonnegative_number(value: Any, path: str) -> float:
    parsed = _decimal(value, path)
    if parsed < 0:
        raise _fail(path, "must be zero or greater")
    return float(parsed)


def _whole_number(
    value: Any,
    path: str,
    *,
    minimum: int,
) -> int:
    parsed = _decimal(value, path)
    integral = parsed.to_integral_value()
    if parsed != integral or integral < minimum:
        qualifier = (
            "a positive integer" if minimum == 1 else "a non-negative integer"
        )
        raise _fail(path, f"must be {qualifier}")
    return int(integral)


def _required_string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _fail(path, "must be a non-empty string")
    return value.strip()


def _optional_embedded_reveal_policy(
    raw: Mapping[str, Any],
    output: Dict[str, Any],
    path: str,
) -> None:
    value = raw.get("reveal_pricing_policy")
    if value is None:
        return
    output["reveal_pricing_policy"] = _enum_value(
        RevealPricingPolicy,
        value,
        f"{path}.reveal_pricing_policy",
        transform="lower",
    ).value


def validate_reveal_condition(
    raw: Any,
    *,
    path: str = "reveal_condition",
    _depth: int = 0,
) -> Dict[str, Any]:
    """Return one canonical reveal condition or raise before persistence."""

    if _depth > _MAX_COMPOSITE_DEPTH:
        raise _fail(path, "exceeds the maximum composite nesting depth")
    condition = _mapping(raw, path)
    condition_type = _enum_value(
        RevealConditionType,
        condition.get("type"),
        f"{path}.type",
        transform="lower",
    )
    common = ("type", "reveal_pricing_policy")
    output: Dict[str, Any] = {"type": condition_type.value}

    if condition_type is RevealConditionType.PRICE_THRESHOLD:
        _known_fields(
            condition,
            (*common, "price_threshold", "direction", "hold_duration_seconds"),
            path,
        )
        output.update(
            price_threshold=_positive_number(
                condition.get("price_threshold"),
                f"{path}.price_threshold",
            ),
            direction=_enum_value(
                Direction,
                condition.get("direction"),
                f"{path}.direction",
                transform="lower",
            ).value,
            hold_duration_seconds=_whole_number(
                condition.get("hold_duration_seconds", 0),
                f"{path}.hold_duration_seconds",
                minimum=0,
            ),
        )
    elif condition_type is RevealConditionType.TIME_DELAY:
        _known_fields(
            condition,
            (*common, "delay_seconds", "jitter_seconds"),
            path,
        )
        delay = _whole_number(
            condition.get("delay_seconds", 0),
            f"{path}.delay_seconds",
            minimum=0,
        )
        jitter = _whole_number(
            condition.get("jitter_seconds", 0),
            f"{path}.jitter_seconds",
            minimum=0,
        )
        if jitter > delay:
            raise _fail(f"{path}.jitter_seconds", "must not exceed delay_seconds")
        output.update(delay_seconds=delay, jitter_seconds=jitter)
    elif condition_type is RevealConditionType.SPREAD:
        _known_fields(
            condition,
            (*common, "max_spread", "hold_duration_seconds"),
            path,
        )
        output.update(
            max_spread=_positive_number(
                condition.get("max_spread"),
                f"{path}.max_spread",
            ),
            hold_duration_seconds=_whole_number(
                condition.get("hold_duration_seconds", 0),
                f"{path}.hold_duration_seconds",
                minimum=0,
            ),
        )
    elif condition_type is RevealConditionType.CUMULATIVE_VOLUME:
        _known_fields(
            condition,
            (*common, "product_id", "price_level", "volume_threshold", "lookback_seconds"),
            path,
        )
        output.update(
            product_id=_required_string(
                condition.get("product_id"),
                f"{path}.product_id",
            ),
            price_level=_positive_number(
                condition.get("price_level"),
                f"{path}.price_level",
            ),
            volume_threshold=_positive_number(
                condition.get("volume_threshold"),
                f"{path}.volume_threshold",
            ),
            lookback_seconds=_whole_number(
                condition.get("lookback_seconds", 30),
                f"{path}.lookback_seconds",
                minimum=1,
            ),
        )
    elif condition_type is RevealConditionType.PRODUCT_RATIO:
        _known_fields(
            condition,
            (*common, "product_a", "product_b", "ratio_threshold", "direction"),
            path,
        )
        output.update(
            product_a=_required_string(
                condition.get("product_a"),
                f"{path}.product_a",
            ),
            product_b=_required_string(
                condition.get("product_b"),
                f"{path}.product_b",
            ),
            ratio_threshold=_positive_number(
                condition.get("ratio_threshold"),
                f"{path}.ratio_threshold",
            ),
            direction=_enum_value(
                Direction,
                condition.get("direction"),
                f"{path}.direction",
                transform="lower",
            ).value,
        )
    else:
        _known_fields(condition, (*common, "operator", "conditions"), path)
        children = condition.get("conditions")
        if not isinstance(children, list) or not children:
            raise _fail(f"{path}.conditions", "must be a non-empty array")
        if len(children) > _MAX_COMPOSITE_CONDITIONS:
            raise _fail(
                f"{path}.conditions",
                f"must contain at most {_MAX_COMPOSITE_CONDITIONS} entries",
            )
        output.update(
            operator=_enum_value(
                RevealConditionOperator,
                condition.get("operator", RevealConditionOperator.AND.value),
                f"{path}.operator",
                transform="upper",
            ).value,
            conditions=[
                validate_reveal_condition(
                    child,
                    path=f"{path}.conditions.{index}",
                    _depth=_depth + 1,
                )
                for index, child in enumerate(children)
            ],
        )

    _optional_embedded_reveal_policy(condition, output, path)
    return output


def validate_sizing_strategy(
    raw: Any,
    *,
    path: str = "sizing_strategy",
) -> Dict[str, Any]:
    """Return one canonical reveal sizing strategy."""

    if raw is None or raw == {}:
        return {"type": RevealSizingStrategyType.FIXED.value}
    strategy = _mapping(raw, path)
    strategy_type = _enum_value(
        RevealSizingStrategyType,
        strategy.get("type", RevealSizingStrategyType.FIXED.value),
        f"{path}.type",
        transform="lower",
    )
    if strategy_type is RevealSizingStrategyType.FIXED:
        _known_fields(strategy, ("type",), path)
        return {"type": strategy_type.value}

    if strategy_type is RevealSizingStrategyType.ADAPTIVE:
        _known_fields(
            strategy,
            (
                "type",
                "base_size",
                "reveal_multiplier",
                "max_reveal_percentage",
                "volume_window",
            ),
            path,
        )
        output = {
            "type": strategy_type.value,
            "reveal_multiplier": _positive_number(
                strategy.get("reveal_multiplier", 0.1),
                f"{path}.reveal_multiplier",
            ),
            "max_reveal_percentage": _positive_number(
                strategy.get("max_reveal_percentage", 0.5),
                f"{path}.max_reveal_percentage",
            ),
            "volume_window": _whole_number(
                strategy.get("volume_window", 60),
                f"{path}.volume_window",
                minimum=1,
            ),
        }
        if output["max_reveal_percentage"] > 1:
            raise _fail(f"{path}.max_reveal_percentage", "must be at most 1")
        if strategy.get("base_size") is not None:
            output["base_size"] = _positive_number(
                strategy.get("base_size"),
                f"{path}.base_size",
            )
        return output

    _known_fields(strategy, ("type", "tranches", "iceberg_mode"), path)
    tranches = strategy.get("tranches", [0.25, 0.5, 0.75, 1.0])
    if not isinstance(tranches, list) or not tranches:
        raise _fail(f"{path}.tranches", "must be a non-empty array")
    parsed = [
        _positive_number(value, f"{path}.tranches.{index}")
        for index, value in enumerate(tranches)
    ]
    if any(value > 1 for value in parsed):
        raise _fail(f"{path}.tranches", "values must be at most 1")
    if any(right <= left for left, right in zip(parsed, parsed[1:])):
        raise _fail(f"{path}.tranches", "values must be strictly increasing")
    if not math.isclose(parsed[-1], 1.0, rel_tol=0.0, abs_tol=1e-12):
        raise _fail(f"{path}.tranches", "the final cumulative value must be 1")
    iceberg_mode = strategy.get("iceberg_mode", True)
    if not isinstance(iceberg_mode, bool):
        raise _fail(f"{path}.iceberg_mode", "must be a boolean")
    return {
        "type": strategy_type.value,
        "tranches": parsed,
        "iceberg_mode": iceberg_mode,
    }


_ANCHOR_BOOLEAN_FIELDS = (
    "allow_revealed_reprice",
    "post_only_required",
    "converge_to_target",
    "inherit_to_follow_ups",
    "slide_mode",
    "enable_spread_monitoring",
)
_ANCHOR_INTEGER_FIELDS = (
    "fixed_interval_seconds",
    "min_reprice_interval_seconds",
    "max_reprices_per_hour",
    "max_reprice_window_seconds",
)
_ANCHOR_FIELDS = (
    "enabled",
    "reference_price_source",
    "distance_type",
    "target_distance",
    "max_distance",
    "update_mode",
    *_ANCHOR_INTEGER_FIELDS,
    *_ANCHOR_BOOLEAN_FIELDS,
    "min_price_change",
    "hysteresis_bps",
    "max_step_per_reprice",
    "volatility_sensitivity",
    "require_minimum_volume",
    "max_spread_bps",
    "follow_up_retreat_distance",
    "follow_up_retreat_jitter",
)

_ANCHOR_NONNEGATIVE_NUMBER_FIELDS = (
    "target_distance",
    "max_distance",
    "min_price_change",
    "hysteresis_bps",
    "max_step_per_reprice",
    "require_minimum_volume",
    "max_spread_bps",
    "follow_up_retreat_distance",
    "follow_up_retreat_jitter",
)


def validate_anchor_repricing_policy(
    raw: Any,
    *,
    path: str = "anchor_repricing_policy",
) -> Dict[str, Any]:
    """Validate and canonicalize one new anchor-repricing policy."""

    if raw is None or raw == {}:
        return RepricingPolicy.disabled().to_dict()
    payload = _mapping(raw, path)
    _known_fields(payload, _ANCHOR_FIELDS, path)
    enabled = payload.get("enabled", False)
    if not isinstance(enabled, bool):
        raise _fail(f"{path}.enabled", "must be a boolean")
    if not enabled:
        _known_fields(payload, ("enabled",), path)
        return RepricingPolicy.disabled().to_dict()

    enum_fields = (
        ("reference_price_source", RepricingReferenceSource, "lower"),
        ("distance_type", RepricingDistanceType, "upper"),
        ("update_mode", RepricingUpdateMode, "lower"),
    )
    for field_name, enum_type, transform in enum_fields:
        if field_name in payload and payload[field_name] is not None:
            _enum_value(
                enum_type,
                payload[field_name],
                f"{path}.{field_name}",
                transform=transform,
            )
    for field_name in _ANCHOR_BOOLEAN_FIELDS:
        if field_name in payload and not isinstance(payload[field_name], bool):
            raise _fail(f"{path}.{field_name}", "must be a boolean")
    for field_name in _ANCHOR_INTEGER_FIELDS:
        if field_name not in payload:
            continue
        minimum = 1 if field_name in {
            "fixed_interval_seconds",
            "max_reprices_per_hour",
            "max_reprice_window_seconds",
        } else 0
        _whole_number(payload[field_name], f"{path}.{field_name}", minimum=minimum)
    min_reprice_interval = _whole_number(
        payload.get("min_reprice_interval_seconds", 30),
        f"{path}.min_reprice_interval_seconds",
        minimum=0,
    )
    max_reprice_window = _whole_number(
        payload.get("max_reprice_window_seconds", 600),
        f"{path}.max_reprice_window_seconds",
        minimum=1,
    )
    if max_reprice_window < min_reprice_interval:
        raise _fail(
            f"{path}.max_reprice_window_seconds",
            "must be at least min_reprice_interval_seconds",
        )
    for field_name in _ANCHOR_NONNEGATIVE_NUMBER_FIELDS:
        if field_name in payload:
            _nonnegative_number(payload[field_name], f"{path}.{field_name}")
    if "volatility_sensitivity" in payload:
        sensitivity = _positive_number(
            payload["volatility_sensitivity"],
            f"{path}.volatility_sensitivity",
        )
        if sensitivity < 0.1 or sensitivity > 2:
            raise _fail(
                f"{path}.volatility_sensitivity",
                "must be between 0.1 and 2",
            )
    jitter = _nonnegative_number(
        payload.get("follow_up_retreat_jitter", 0.5),
        f"{path}.follow_up_retreat_jitter",
    )
    if jitter > 1:
        raise _fail(f"{path}.follow_up_retreat_jitter", "must be at most 1")
    try:
        RepricingPolicy.validate_storage_input(payload)
    except ValueError as exc:
        raise _fail(path, str(exc)) from exc
    canonical = RepricingPolicy.coerce(payload)
    if canonical.target_distance <= 0:
        raise _fail(f"{path}.target_distance", "must be greater than 0")
    return canonical.to_dict()


def validate_stealth_creation_policies(
    *,
    reveal_condition: Any,
    sizing_strategy: Any,
    anchor_repricing_policy: Any,
) -> ValidatedStealthCreationPolicies:
    """Validate every policy and its live operational support boundary.

    The individual validators remain structural decoders for historical
    projection and migration tooling.  New single orders and spans cross this
    combined boundary, which rejects policies whose live market-data semantics
    are not implemented.  This prevents structurally valid requests from
    persisting orders that cannot make runtime progress.
    """

    validated_reveal_condition = validate_reveal_condition(reveal_condition)
    condition_type = RevealConditionType(
        validated_reveal_condition["type"]
    )
    if condition_type in _DEFERRED_REVEAL_CONDITION_TYPES:
        raise _fail(
            "reveal_condition.type",
            (
                f"'{condition_type.value}' is not operationally supported "
                "for new orders"
            ),
        )

    validated_sizing_strategy = validate_sizing_strategy(sizing_strategy)
    sizing_type = RevealSizingStrategyType(
        validated_sizing_strategy["type"]
    )
    if sizing_type is RevealSizingStrategyType.ADAPTIVE:
        raise _fail(
            "sizing_strategy.type",
            "'adaptive' is not operationally supported for new orders",
        )

    return ValidatedStealthCreationPolicies(
        reveal_condition=validated_reveal_condition,
        sizing_strategy=validated_sizing_strategy,
        anchor_repricing_policy=validate_anchor_repricing_policy(
            anchor_repricing_policy
        ),
    )
