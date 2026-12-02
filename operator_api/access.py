"""Fail-closed authentication and authorization for operator ingress."""

from __future__ import annotations

from dataclasses import dataclass
from email.header import decode_header, make_header
from hmac import compare_digest
from http import HTTPStatus
from typing import Mapping
from urllib.parse import urlsplit

from core.enums import OperatorConnectionKind, OperatorRpcMethod


TAILSCALE_USER_LOGIN_HEADER = "Tailscale-User-Login"
OPERATOR_ORIGIN_HEADER = "Origin"
OPERATOR_INTERNAL_HEALTH_HEADER = "X-Coinbase-Operator-Health"

_BROWSER_DENIED_METHODS = frozenset({
    OperatorRpcMethod.RUNTIME_PAUSE,
    OperatorRpcMethod.RUNTIME_SHUTDOWN,
})
BROWSER_OPERATOR_METHODS = frozenset(
    method
    for method in OperatorRpcMethod
    if method not in _BROWSER_DENIED_METHODS
)
INTERNAL_HEALTH_METHODS = frozenset({
    OperatorRpcMethod.RUNTIME_STATUS,
})


class OperatorAccessRejected(Exception):
    """One HTTP/WebSocket access decision that failed closed."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class OperatorPrincipal:
    """Authenticated identity and exact RPC capability set for one socket."""

    kind: OperatorConnectionKind
    identifier: str
    allowed_methods: frozenset[OperatorRpcMethod]
    requires_bootstrap: bool

    @property
    def rate_limit_key(self) -> str:
        return f"{self.kind.value}:{self.identifier.casefold()}"


def _validated_origin(value: str) -> str:
    origin = value.strip()
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "operator browser origins must be exact HTTPS origins without "
            "credentials, paths, queries, or fragments"
        )
    return origin


def _header(
    request_headers: Mapping[str, str],
    name: str,
) -> str | None:
    try:
        value = request_headers.get(name)
    except Exception as exc:
        raise OperatorAccessRejected(
            HTTPStatus.BAD_REQUEST,
            "Operator request contained ambiguous security headers",
        ) from exc
    if value is None:
        return None
    normalized = str(value).strip()
    return normalized or None


def _decoded_login(value: str) -> str:
    try:
        return str(make_header(decode_header(value))).strip()
    except (LookupError, UnicodeError, ValueError) as exc:
        raise OperatorAccessRejected(
            HTTPStatus.BAD_REQUEST,
            "Operator identity header is invalid",
        ) from exc


class OperatorAccessPolicy:
    """Authenticate Tailscale browsers and a narrow local health principal."""

    def __init__(
        self,
        *,
        allowed_tailscale_logins: tuple[str, ...] = (),
        allowed_origins: tuple[str, ...] = (),
        internal_health_token: str | None = None,
    ) -> None:
        logins = {
            login.strip().casefold(): login.strip()
            for login in allowed_tailscale_logins
            if login.strip()
        }
        origins = frozenset(
            _validated_origin(origin)
            for origin in allowed_origins
            if origin.strip()
        )
        if bool(logins) != bool(origins):
            raise ValueError(
                "operator access requires both allowed Tailscale logins and "
                "allowed HTTPS origins"
            )
        token = (internal_health_token or "").strip()
        if token and len(token) < 32:
            raise ValueError(
                "operator internal health token must contain at least 32 "
                "characters"
            )
        self._allowed_logins = logins
        self.allowed_origins = origins
        self.allowed_websocket_origins = frozenset(
            f"wss://{urlsplit(origin).netloc}"
            for origin in origins
        )
        self._internal_health_token = token or None

    @property
    def browser_methods(self) -> frozenset[OperatorRpcMethod]:
        return BROWSER_OPERATOR_METHODS

    def _authorize_browser(
        self,
        request_headers: Mapping[str, str],
        *,
        require_origin: bool,
    ) -> OperatorPrincipal:
        if not self._allowed_logins or not self.allowed_origins:
            raise OperatorAccessRejected(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "Remote operator access is not configured",
            )
        encoded_login = _header(
            request_headers,
            TAILSCALE_USER_LOGIN_HEADER,
        )
        if encoded_login is None:
            raise OperatorAccessRejected(
                HTTPStatus.UNAUTHORIZED,
                "Tailscale operator identity is required",
            )
        login = _decoded_login(encoded_login)
        allowed_login = self._allowed_logins.get(login.casefold())
        if allowed_login is None:
            raise OperatorAccessRejected(
                HTTPStatus.FORBIDDEN,
                "Tailscale operator identity is not authorized",
            )
        if require_origin:
            origin = _header(request_headers, OPERATOR_ORIGIN_HEADER)
            if origin not in self.allowed_origins:
                raise OperatorAccessRejected(
                    HTTPStatus.FORBIDDEN,
                    "Operator browser origin is not authorized",
                )
        return OperatorPrincipal(
            kind=OperatorConnectionKind.TAILSCALE_BROWSER,
            identifier=allowed_login,
            allowed_methods=BROWSER_OPERATOR_METHODS,
            requires_bootstrap=True,
        )

    def authorize_http(
        self,
        request_headers: Mapping[str, str],
    ) -> OperatorPrincipal:
        """Authorize one static browser request from Tailscale Serve."""

        return self._authorize_browser(
            request_headers,
            require_origin=False,
        )

    def authorize_websocket(
        self,
        request_headers: Mapping[str, str],
    ) -> OperatorPrincipal:
        """Authorize one WebSocket upgrade and return its RPC principal."""

        supplied_token = _header(
            request_headers,
            OPERATOR_INTERNAL_HEALTH_HEADER,
        )
        if supplied_token is not None:
            if (
                self._internal_health_token is None
                or not compare_digest(
                    supplied_token,
                    self._internal_health_token,
                )
            ):
                raise OperatorAccessRejected(
                    HTTPStatus.UNAUTHORIZED,
                    "Operator health credential is invalid",
                )
            if (
                _header(request_headers, OPERATOR_ORIGIN_HEADER) is not None
                or _header(
                    request_headers,
                    TAILSCALE_USER_LOGIN_HEADER,
                )
                is not None
            ):
                raise OperatorAccessRejected(
                    HTTPStatus.FORBIDDEN,
                    "Operator health credential cannot be used by a browser",
                )
            return OperatorPrincipal(
                kind=OperatorConnectionKind.INTERNAL_HEALTH,
                identifier=OperatorConnectionKind.INTERNAL_HEALTH.value,
                allowed_methods=INTERNAL_HEALTH_METHODS,
                requires_bootstrap=False,
            )
        return self._authorize_browser(
            request_headers,
            require_origin=True,
        )


def browser_test_policy() -> OperatorAccessPolicy:
    """Return deterministic credentials for isolated transport tests."""

    return OperatorAccessPolicy(
        allowed_tailscale_logins=("operator@example.test",),
        allowed_origins=("https://console.example.test",),
        internal_health_token="h" * 32,
    )
