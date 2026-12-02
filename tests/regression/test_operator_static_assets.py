"""Production build and HTTP-delivery contracts for the operator console."""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from unittest.mock import Mock
from urllib.request import Request, urlopen

import pytest

from operator_api.static_assets import (
    OperatorStaticAssets,
    verify_build_directory,
)
from operator_api.access import (
    OPERATOR_ORIGIN_HEADER,
    TAILSCALE_USER_LOGIN_HEADER,
    browser_test_policy,
)
from scripts.operator_console_healthcheck import validate_console_health
from tests.regression.operator_rpc_test_support import operator_transport


pytestmark = pytest.mark.regression


def _write_build(root: Path) -> Path:
    build = root / "operator-console"
    assets = build / "assets"
    assets.mkdir(parents=True)
    (assets / "index-a1b2c3.js").write_text(
        'document.querySelector("#app").textContent = "ready";\n',
        encoding="utf-8",
    )
    (assets / "index-d4e5f6.css").write_text(
        "body { color: white; }\n",
        encoding="utf-8",
    )
    (build / "index.html").write_text(
        "<!doctype html><div id=\"app\"></div>"
        '<script type="module" src="/assets/index-a1b2c3.js"></script>'
        '<link rel="stylesheet" href="/assets/index-d4e5f6.css">',
        encoding="utf-8",
    )
    (build / "manifest.json").write_text(
        json.dumps({
            "index.html": {
                "file": "assets/index-a1b2c3.js",
                "css": ["assets/index-d4e5f6.css"],
                "isEntry": True,
                "src": "index.html",
            }
        }),
        encoding="utf-8",
    )
    return build


def _headers(response) -> dict[str, str]:
    return {name.lower(): value for name, value in response[1]}


def test_build_verification_requires_manifest_entry_and_every_asset(
    tmp_path: Path,
) -> None:
    build = _write_build(tmp_path)

    verification = verify_build_directory(build)

    assert verification.asset_count == 2
    assert len(verification.manifest_sha256) == 64
    assert verification.entry_file == build / "index.html"

    (build / "assets" / "index-d4e5f6.css").unlink()
    with pytest.raises(RuntimeError, match="is missing"):
        verify_build_directory(build)


def test_build_verification_rejects_missing_and_escaping_manifests(
    tmp_path: Path,
) -> None:
    with pytest.raises(RuntimeError, match="build directory is missing"):
        verify_build_directory(tmp_path / "missing")

    build = _write_build(tmp_path)
    (build / "manifest.json").write_text(
        json.dumps({
            "index.html": {
                "file": "../outside.js",
                "isEntry": True,
            }
        }),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="escapes the build directory"):
        verify_build_directory(build)


def test_static_adapter_serves_health_assets_and_spa_without_intercepting_ws(
    tmp_path: Path,
) -> None:
    adapter = OperatorStaticAssets(
        _write_build(tmp_path),
        access_policy=browser_test_policy(),
    )
    browser_headers = {
        TAILSCALE_USER_LOGIN_HEADER: "operator@example.test",
    }
    websocket_headers = {
        **browser_headers,
        OPERATOR_ORIGIN_HEADER: "https://console.example.test",
        "Upgrade": "websocket",
    }

    websocket = asyncio.run(
        adapter.process_request("/", websocket_headers)
    )
    health = asyncio.run(adapter.process_request("/healthz", {}))
    unauthorized = asyncio.run(adapter.process_request("/", {}))
    index = asyncio.run(adapter.process_request("/", browser_headers))
    asset = asyncio.run(
        adapter.process_request(
            "/assets/index-a1b2c3.js",
            browser_headers,
        )
    )
    spa = asyncio.run(
        adapter.process_request("/strategies", browser_headers)
    )
    traversal = asyncio.run(
        adapter.process_request("/%2e%2e/secret", browser_headers)
    )

    assert websocket is None
    assert health is not None
    assert health[0] is HTTPStatus.OK
    assert validate_console_health(json.loads(health[2]))["asset_count"] == 2
    assert _headers(health)["cache-control"] == "no-store"
    assert unauthorized is not None
    assert unauthorized[0] is HTTPStatus.UNAUTHORIZED
    assert index is not None and b"index-a1b2c3.js" in index[2]
    content_security_policy = _headers(index)["content-security-policy"]
    assert "connect-src 'self' wss://console.example.test" in (
        content_security_policy
    )
    assert " ws: " not in content_security_policy
    assert " wss: " not in content_security_policy
    assert spa is not None and spa[2] == index[2]
    assert asset is not None
    assert _headers(asset)["cache-control"].endswith("immutable")
    assert traversal is not None and traversal[0] is HTTPStatus.NOT_FOUND


def test_transport_serves_verified_console_on_the_websocket_listener(
    tmp_path: Path,
) -> None:
    adapter = OperatorStaticAssets(
        _write_build(tmp_path),
        access_policy=browser_test_policy(),
    )
    projection = Mock(name="projection")
    transport = operator_transport(
        Mock(name="execution_core"),
        projection,
        static_assets=adapter,
    )

    try:
        transport.start()
        port = transport.server.sockets[0].getsockname()[1]
        with urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
            payload = json.load(response)
            assert response.status == 200
            assert response.headers.get_content_type() == "application/json"
        assert validate_console_health(payload)["asset_count"] == 2

        request = Request(
            f"http://127.0.0.1:{port}/",
            headers={
                TAILSCALE_USER_LOGIN_HEADER: "operator@example.test",
            },
        )
        with urlopen(request, timeout=2) as response:
            assert b"index-a1b2c3.js" in response.read()
            assert response.headers["X-Content-Type-Options"] == "nosniff"
    finally:
        transport.stop()
