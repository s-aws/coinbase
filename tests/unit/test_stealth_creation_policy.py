"""Strict creation-policy validation at the pre-persistence boundary."""

from copy import deepcopy

import pytest

from business.stealth_creation_policy import (
    StealthCreationPolicyValidationError,
    validate_anchor_repricing_policy,
    validate_reveal_condition,
    validate_sizing_strategy,
    validate_stealth_creation_policies,
)


@pytest.mark.parametrize(
    ("condition", "message"),
    (
        ({"type": "unknown"}, "reveal_condition.type must be one of"),
        ({"type": "price", "price_threshold": 10}, "direction"),
        (
            {
                "type": "time_delay",
                "delay_seconds": 2,
                "jitter_seconds": 3,
            },
            "must not exceed delay_seconds",
        ),
        (
            {"type": "spread", "max_spread": 1, "typo": True},
            "unsupported fields: typo",
        ),
        (
            {"type": "composite", "operator": "AND", "conditions": []},
            "must be a non-empty array",
        ),
    ),
)
def test_reveal_condition_rejects_malformed_policies(condition, message) -> None:
    with pytest.raises(StealthCreationPolicyValidationError, match=message):
        validate_reveal_condition(condition)


def test_reveal_condition_canonicalizes_nested_composite_without_aliasing() -> None:
    raw = {
        "type": "composite",
        "operator": "or",
        "conditions": [
            {
                "type": "PRICE",
                "price_threshold": "100.5",
                "direction": "ABOVE",
            },
            {"type": "time_delay", "delay_seconds": "30"},
        ],
    }
    original = deepcopy(raw)

    canonical = validate_reveal_condition(raw)
    raw["conditions"][0]["price_threshold"] = 1

    assert original["conditions"][0]["price_threshold"] == "100.5"
    assert canonical == {
        "type": "composite",
        "operator": "OR",
        "conditions": [
            {
                "type": "price",
                "price_threshold": 100.5,
                "direction": "above",
                "hold_duration_seconds": 0,
            },
            {
                "type": "time_delay",
                "delay_seconds": 30,
                "jitter_seconds": 0,
            },
        ],
    }


@pytest.mark.parametrize(
    ("strategy", "message"),
    (
        ({"type": "mystery"}, "sizing_strategy.type must be one of"),
        (
            {"type": "tranche", "tranches": [0.5, 0.5, 1]},
            "must be strictly increasing",
        ),
        (
            {"type": "tranche", "tranches": [0.25, 0.75]},
            "final cumulative value must be 1",
        ),
        (
            {"type": "adaptive", "max_reveal_percentage": 1.1},
            "must be at most 1",
        ),
    ),
)
def test_sizing_strategy_rejects_unsafe_configuration(strategy, message) -> None:
    with pytest.raises(StealthCreationPolicyValidationError, match=message):
        validate_sizing_strategy(strategy)


def test_tranche_strategy_is_canonical_and_retains_explicit_pacing() -> None:
    assert validate_sizing_strategy(
        {
            "type": "TRANCHE",
            "tranches": ["0.25", "0.5", 1],
            "iceberg_mode": False,
        }
    ) == {
        "type": "tranche",
        "tranches": [0.25, 0.5, 1.0],
        "iceberg_mode": False,
    }


@pytest.mark.parametrize(
    ("policy", "message"),
    (
        ({"enabled": True}, "target_distance must be greater than 0"),
        (
            {"enabled": True, "target_distance": 0.01, "distance_type": "x"},
            "distance_type must be one of",
        ),
        (
            {
                "enabled": True,
                "target_distance": 0.01,
                "volatility_sensitivity": 2.1,
            },
            "must be between 0.1 and 2",
        ),
        (
            {
                "enabled": True,
                "target_distance": 0.01,
                "follow_up_retreat_jitter": 1.1,
            },
            "must be at most 1",
        ),
        (
            {
                "enabled": True,
                "target_distance": 0.01,
                "min_reprice_interval_seconds": 60,
                "max_reprice_window_seconds": 30,
            },
            "must be at least min_reprice_interval_seconds",
        ),
        (
            {"enabled": False, "target_distance": "ignored-before-stage-4"},
            "unsupported fields: target_distance",
        ),
    ),
)
def test_anchor_policy_rejects_values_the_hydrator_would_clamp(
    policy,
    message,
) -> None:
    with pytest.raises(StealthCreationPolicyValidationError, match=message):
        validate_anchor_repricing_policy(policy)


def test_complete_policy_validation_returns_canonical_detached_payloads() -> None:
    reveal = {"type": "time_delay", "delay_seconds": 0}
    sizing = {"type": "fixed"}
    anchor = {"enabled": False}

    validated = validate_stealth_creation_policies(
        reveal_condition=reveal,
        sizing_strategy=sizing,
        anchor_repricing_policy=anchor,
    )
    reveal["delay_seconds"] = 99
    sizing["type"] = "adaptive"
    anchor["enabled"] = True

    assert validated.reveal_condition == {
        "type": "time_delay",
        "delay_seconds": 0,
        "jitter_seconds": 0,
    }
    assert validated.sizing_strategy == {"type": "fixed"}
    assert validated.anchor_repricing_policy == {"enabled": False}


@pytest.mark.parametrize(
    ("reveal_condition", "sizing_strategy", "message"),
    (
        (
            {
                "type": "cumulative_volume",
                "product_id": "BTC-USD",
                "price_level": 100,
                "volume_threshold": 5,
            },
            {"type": "fixed"},
            "cumulative_volume.*not operationally supported",
        ),
        (
            {
                "type": "product_ratio",
                "product_a": "BTC-USD",
                "product_b": "ETH-USD",
                "ratio_threshold": 20,
                "direction": "above",
            },
            {"type": "fixed"},
            "product_ratio.*not operationally supported",
        ),
        (
            {
                "type": "composite",
                "operator": "AND",
                "conditions": [
                    {"type": "time_delay", "delay_seconds": 0},
                ],
            },
            {"type": "fixed"},
            "composite.*not operationally supported",
        ),
        (
            {"type": "time_delay", "delay_seconds": 0},
            {"type": "adaptive"},
            "adaptive.*not operationally supported",
        ),
    ),
)
def test_complete_policy_validation_rejects_deferred_runtime_semantics(
    reveal_condition,
    sizing_strategy,
    message,
) -> None:
    with pytest.raises(StealthCreationPolicyValidationError, match=message):
        validate_stealth_creation_policies(
            reveal_condition=reveal_condition,
            sizing_strategy=sizing_strategy,
            anchor_repricing_policy={"enabled": False},
        )
