#!/usr/bin/env python3
"""Poll the production operator-console static health endpoint."""

from __future__ import annotations

import argparse
import json
import math
import re
import time
from typing import Any, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def validate_console_health(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the stable health proof or raise for an incomplete response."""

    if payload.get("status") != "ok":
        raise RuntimeError("operator console static health is not ok")
    if payload.get("service") != "operator-console":
        raise RuntimeError("operator console static health service is invalid")
    manifest_sha256 = payload.get("manifest_sha256")
    if not isinstance(manifest_sha256, str) or not _SHA256_PATTERN.fullmatch(
        manifest_sha256
    ):
        raise RuntimeError("operator console manifest proof is invalid")
    asset_count = payload.get("asset_count")
    if isinstance(asset_count, bool) or not isinstance(asset_count, int):
        raise RuntimeError("operator console asset count is invalid")
    if asset_count < 1:
        raise RuntimeError("operator console has no verified production assets")
    return {
        "asset_count": asset_count,
        "manifest_sha256": manifest_sha256,
        "service": "operator-console",
        "status": "ok",
    }


def _fetch(url: str, timeout_seconds: float) -> dict[str, Any]:
    request = Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=timeout_seconds) as response:
        if response.status != 200:
            raise RuntimeError(
                f"operator console static health returned HTTP {response.status}"
            )
        content_type = response.headers.get_content_type()
        if content_type != "application/json":
            raise RuntimeError(
                "operator console static health did not return application/json"
            )
        payload = json.load(response)
    if not isinstance(payload, dict):
        raise RuntimeError("operator console static health payload must be an object")
    return validate_console_health(payload)


def wait_for_console_health(url: str, timeout_seconds: float) -> dict[str, Any]:
    """Poll until a complete static health proof is available."""

    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be finite and greater than zero")
    deadline = time.monotonic() + timeout_seconds
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            return _fetch(url, min(1.0, remaining))
        except (HTTPError, URLError, OSError, RuntimeError, ValueError) as exc:
            last_error = exc
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    raise RuntimeError(
        f"operator console static health unavailable at {url}: {last_error}"
    ) from last_error


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Wait for verified operator-console static health.",
    )
    parser.add_argument("--url", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=60.0)
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    result = wait_for_console_health(args.url, args.timeout_seconds)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
