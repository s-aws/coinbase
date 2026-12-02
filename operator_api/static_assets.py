"""Verified production asset delivery for the unified operator console.

The Vite development server is intentionally absent from this adapter.  A
runtime instance receives one already-built directory, validates its manifest
before binding, and serves immutable files through the existing operator
listener's HTTP request hook.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import mimetypes
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional
from urllib.parse import unquote, urlsplit

from operator_api.access import (
    OperatorAccessPolicy,
    OperatorAccessRejected,
)


logger = logging.getLogger(__name__)


DEFAULT_BUILD_DIRECTORY = (
    Path(__file__).resolve().parents[1] / "dist" / "operator-console"
)
_INDEX_NAME = "index.html"
_MANIFEST_NAME = "manifest.json"
_HEALTH_PATH = "/healthz"
_BASE_SECURITY_HEADERS = (
    ("Referrer-Policy", "no-referrer"),
    ("Strict-Transport-Security", "max-age=31536000"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
)


@dataclass(frozen=True)
class StaticAssetVerification:
    """One immutable proof that a Vite production build is complete."""

    build_directory: Path
    entry_file: Path
    manifest_file: Path
    manifest_sha256: str
    asset_count: int


def _relative_asset_path(value: Any, *, field: str) -> PurePosixPath:
    if not isinstance(value, str) or not value:
        raise RuntimeError(f"Operator console manifest {field} must be a path")
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts or "\x00" in value:
        raise RuntimeError(
            f"Operator console manifest {field} escapes the build directory"
        )
    return relative


def _verified_file(build_directory: Path, value: Any, *, field: str) -> Path:
    relative = _relative_asset_path(value, field=field)
    candidate = (build_directory / Path(*relative.parts)).resolve()
    if not candidate.is_relative_to(build_directory) or not candidate.is_file():
        raise RuntimeError(
            f"Operator console manifest {field} is missing: {relative}"
        )
    return candidate


def verify_build_directory(
    build_directory: Path | str = DEFAULT_BUILD_DIRECTORY,
) -> StaticAssetVerification:
    """Fail closed unless ``build_directory`` is a complete Vite build."""

    root = Path(build_directory).resolve()
    if not root.is_dir():
        raise RuntimeError(
            f"Operator console build directory is missing: {root}; "
            "run ./scripts/operator_console.sh validate"
        )

    index_file = root / _INDEX_NAME
    manifest_file = root / _MANIFEST_NAME
    if not index_file.is_file():
        raise RuntimeError(f"Operator console entry file is missing: {index_file}")
    if not manifest_file.is_file():
        raise RuntimeError(
            f"Operator console asset manifest is missing: {manifest_file}"
        )

    manifest_bytes = manifest_file.read_bytes()
    try:
        manifest = json.loads(manifest_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"Operator console asset manifest is invalid: {manifest_file}"
        ) from exc
    if not isinstance(manifest, dict) or not manifest:
        raise RuntimeError("Operator console asset manifest must be a nonempty object")

    entry = manifest.get(_INDEX_NAME)
    if not isinstance(entry, dict) or entry.get("isEntry") is not True:
        raise RuntimeError(
            "Operator console manifest must contain an index.html entry"
        )

    referenced_assets: set[Path] = set()
    for manifest_key, item in manifest.items():
        if not isinstance(manifest_key, str) or not isinstance(item, dict):
            raise RuntimeError("Operator console manifest entries must be objects")
        referenced_assets.add(
            _verified_file(
                root,
                item.get("file"),
                field=f"{manifest_key}.file",
            )
        )
        for list_field in ("css", "assets"):
            values = item.get(list_field, [])
            if not isinstance(values, list):
                raise RuntimeError(
                    f"Operator console manifest {manifest_key}.{list_field} "
                    "must be an array"
                )
            for index, value in enumerate(values):
                referenced_assets.add(
                    _verified_file(
                        root,
                        value,
                        field=f"{manifest_key}.{list_field}[{index}]",
                    )
                )
        for import_field in ("imports", "dynamicImports"):
            imports = item.get(import_field, [])
            if not isinstance(imports, list) or any(
                not isinstance(value, str) or value not in manifest
                for value in imports
            ):
                raise RuntimeError(
                    f"Operator console manifest {manifest_key}.{import_field} "
                    "contains an unknown entry"
                )

    index_text = index_file.read_text(encoding="utf-8")
    entry_asset = _relative_asset_path(entry["file"], field="index.html.file")
    if entry_asset.as_posix() not in index_text:
        raise RuntimeError(
            "Operator console index does not reference its manifest entry asset"
        )
    if "@vite/client" in index_text or "localhost:" in index_text:
        raise RuntimeError(
            "Operator console index contains a development-server reference"
        )

    return StaticAssetVerification(
        build_directory=root,
        entry_file=index_file,
        manifest_file=manifest_file,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        asset_count=len(referenced_assets),
    )


class OperatorStaticAssets:
    """Serve one verified immutable operator-console production build."""

    def __init__(
        self,
        build_directory: Path | str = DEFAULT_BUILD_DIRECTORY,
        *,
        access_policy: OperatorAccessPolicy,
    ) -> None:
        self.verification = verify_build_directory(build_directory)
        self.build_directory = self.verification.build_directory
        self.access_policy = access_policy
        websocket_sources = " ".join(
            sorted(access_policy.allowed_websocket_origins)
        )
        self._security_headers = (
            ("Content-Security-Policy", (
                "default-src 'self'; "
                f"connect-src 'self' {websocket_sources}; "
                "img-src 'self' data:; "
                "style-src 'self'; "
                "script-src 'self'; "
                "object-src 'none'; "
                "base-uri 'none'; "
                "frame-ancestors 'none'"
            )),
            *_BASE_SECURITY_HEADERS,
        )
        self._health_body = json.dumps(
            {
                "asset_count": self.verification.asset_count,
                "manifest_sha256": self.verification.manifest_sha256,
                "service": "operator-console",
                "status": "ok",
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")

    def _response(
        self,
        status: HTTPStatus,
        body: bytes,
        *,
        content_type: str,
        cache_control: str,
    ) -> tuple[HTTPStatus, list[tuple[str, str]], bytes]:
        headers = [
            ("Cache-Control", cache_control),
            ("Content-Length", str(len(body))),
            ("Content-Type", content_type),
            *self._security_headers,
        ]
        return status, headers, body

    async def process_request(
        self,
        path: str,
        request_headers: Mapping[str, str],
    ) -> Optional[tuple[HTTPStatus, list[tuple[str, str]], bytes]]:
        """Serve HTTP while allowing WebSocket upgrades to continue."""

        request_path = unquote(urlsplit(path).path)
        if str(request_headers.get("Upgrade", "")).lower() == "websocket":
            try:
                self.access_policy.authorize_websocket(request_headers)
            except OperatorAccessRejected as exc:
                logger.warning(
                    "Rejected operator WebSocket upgrade path=%s status=%d: %s",
                    request_path,
                    int(exc.status),
                    exc,
                )
                return self._access_rejected(exc)
            return None

        if request_path == _HEALTH_PATH:
            return self._response(
                HTTPStatus.OK,
                self._health_body,
                content_type="application/json; charset=utf-8",
                cache_control="no-store",
            )

        try:
            self.access_policy.authorize_http(request_headers)
        except OperatorAccessRejected as exc:
            logger.warning(
                "Rejected operator asset request path=%s status=%d: %s",
                request_path,
                int(exc.status),
                exc,
            )
            return self._access_rejected(exc)

        if request_path in {"/", f"/{_INDEX_NAME}"}:
            target = self.verification.entry_file
        else:
            relative = PurePosixPath(request_path.lstrip("/"))
            if (
                not relative.parts
                or relative.is_absolute()
                or ".." in relative.parts
                or "\x00" in request_path
            ):
                return self._not_found()
            target = (
                self.build_directory / Path(*relative.parts)
            ).resolve()
            if not target.is_relative_to(self.build_directory):
                return self._not_found()
            if not target.is_file():
                if relative.suffix:
                    return self._not_found()
                target = self.verification.entry_file

        try:
            body = target.read_bytes()
        except OSError:
            return self._not_found()

        content_type, _encoding = mimetypes.guess_type(target.name)
        if content_type is None:
            content_type = "application/octet-stream"
        elif content_type.startswith("text/") or content_type in {
            "application/javascript",
            "application/json",
        }:
            content_type = f"{content_type}; charset=utf-8"

        no_store = target.name in {_INDEX_NAME, _MANIFEST_NAME}
        return self._response(
            HTTPStatus.OK,
            body,
            content_type=content_type,
            cache_control=(
                "no-store"
                if no_store
                else "public, max-age=31536000, immutable"
            ),
        )

    def _not_found(
        self,
    ) -> tuple[HTTPStatus, list[tuple[str, str]], bytes]:
        return self._response(
            HTTPStatus.NOT_FOUND,
            b"Not found\n",
            content_type="text/plain; charset=utf-8",
            cache_control="no-store",
        )

    def _access_rejected(
        self,
        error: OperatorAccessRejected,
    ) -> tuple[HTTPStatus, list[tuple[str, str]], bytes]:
        return self._response(
            error.status,
            b"Operator access denied\n",
            content_type="text/plain; charset=utf-8",
            cache_control="no-store",
        )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify a built operator-console asset directory.",
    )
    parser.add_argument(
        "--verify",
        metavar="DIRECTORY",
        required=True,
        help="Vite build directory to verify",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    verification = verify_build_directory(args.verify)
    print(
        "Operator console assets verified: "
        f"{verification.asset_count} asset(s), "
        f"manifest={verification.manifest_sha256}"
    )


if __name__ == "__main__":
    main()
