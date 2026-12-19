"""Shared-token authentication, signed HttpOnly session cookies, and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, Response, WebSocket, status

SESSION_COOKIE_NAME = "rynlo_remote_session"

_TRUSTED_TUNNEL_PROXY_NETS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)


def get_client_ip(conn: Request | WebSocket) -> str:
    """Resolve the client IP, honoring CF-Connecting-IP only behind a loopback tunnel proxy."""
    peer = conn.client.host if conn.client else "unknown"
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    if any(peer_ip in net for net in _TRUSTED_TUNNEL_PROXY_NETS):
        cf_ip = conn.headers.get("cf-connecting-ip", "").strip()
        if cf_ip:
            return cf_ip
    return peer


class AuthRateLimiter:
    """Simple per-IP sliding-window rate limiter for failed login attempts."""

    _OVERFLOW_KEY = "__overflow__"

    def __init__(
        self,
        max_failures: int = 10,
        window_seconds: int = 300,
        max_tracked_keys: int = 4096,
    ) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.max_tracked_keys = max_tracked_keys
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if not bucket:
            self._failures.pop(key, None)
        return bucket

    def is_blocked(self, key: str) -> bool:
        now = time.monotonic()
        if key in self._failures:
            return len(self._prune(key, now)) >= self.max_failures
        if (
            self._OVERFLOW_KEY in self._failures
            and len(self._failures) >= self.max_tracked_keys
        ):
            return len(self._prune(self._OVERFLOW_KEY, now)) >= self.max_failures
        return False

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        target_key = key
        if key not in self._failures and len(self._failures) >= self.max_tracked_keys:
            for existing_key in list(self._failures.keys()):
                self._prune(existing_key, now)
            if len(self._failures) >= self.max_tracked_keys:
                evict_key = next(
                    (
                        existing_key
                        for existing_key, existing_bucket in self._failures.items()
                        if existing_key != self._OVERFLOW_KEY
                        and len(existing_bucket) < self.max_failures
                    ),
                    None,
                )
                if evict_key is None:
                    target_key = self._OVERFLOW_KEY
                else:
                    self._failures.pop(evict_key, None)
        bucket = self._failures[target_key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        bucket.append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


class TokenAuthenticator:
    """Verifies shared access tokens and stateless HMAC-signed session cookies."""

    def __init__(
        self,
        access_token: str,
        session_ttl_seconds: int = 60 * 60 * 24 * 7,
        secure_cookie: bool = False,
    ) -> None:
        self._access_token = access_token
        self._session_ttl = session_ttl_seconds
        self._secure_cookie = secure_cookie
        self.rate_limiter = AuthRateLimiter()
        self._pairing_codes: dict[str, float] = {}
        self._pairing_failed_attempts: int = 0
        self._max_global_pairing_failures: int = 5

    def verify_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(candidate.strip(), self._access_token)

    def _prune_pairing_codes(self, now: float) -> None:
        expired = [code for code, exp in self._pairing_codes.items() if exp <= now]
        for code in expired:
            self._pairing_codes.pop(code, None)

    def create_pairing_code(self, ttl_seconds: int = 300) -> tuple[str, int]:
        """Create a short-lived, single-use 6-digit pairing code for easy login."""
        now = time.monotonic()
        self._prune_pairing_codes(now)
        while len(self._pairing_codes) >= 5:
            oldest = next(iter(self._pairing_codes))
            self._pairing_codes.pop(oldest, None)
        code = f"{secrets.randbelow(1_000_000):06d}"
        self._pairing_codes[code] = now + ttl_seconds
        self._pairing_failed_attempts = 0
        return code, ttl_seconds

    def consume_pairing_code(self, candidate: str | None) -> bool:
        """Verify and consume a single-use 6-digit pairing code."""
        if not candidate:
            return False
        normalized = candidate.strip().replace("-", "").replace(" ", "")
        if len(normalized) != 6 or not normalized.isdigit():
            return False
        now = time.monotonic()
        self._prune_pairing_codes(now)
        if not self._pairing_codes:
            return False
        matched_code: str | None = None
        for active_code in list(self._pairing_codes.keys()):
            if hmac.compare_digest(normalized, active_code):
                matched_code = active_code
        if matched_code is not None:
            self._pairing_codes.pop(matched_code, None)
            self._pairing_failed_attempts = 0
            return True
        self._pairing_failed_attempts += 1
        if self._pairing_failed_attempts >= self._max_global_pairing_failures:
            self._pairing_codes.clear()
        return False

    def verify_login_credential(self, candidate: str | None) -> bool:
        """Accept either the full access token or a single-use 6-digit pairing code."""
        return self.verify_token(candidate) or self.consume_pairing_code(candidate)

    def _sign(self, payload: str) -> str:
        return hmac.new(
            self._access_token.encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def create_session_cookie_value(self) -> str:
        expires_at = int(time.time()) + self._session_ttl
        payload = f"v1.{expires_at}"
        sig = self._sign(payload)
        return f"{payload}.{sig}"

    def get_session_expiry(self, cookie_value: str | None) -> int | None:
        """Verify session cookie signature and expiry; return expiry timestamp or None."""
        if not cookie_value:
            return None
        parts = cookie_value.split(".")
        if len(parts) != 3 or parts[0] != "v1":
            return None
        try:
            expires_at = int(parts[1])
        except ValueError:
            return None
        if expires_at <= int(time.time()):
            return None
        payload = f"{parts[0]}.{parts[1]}"
        expected_sig = self._sign(payload)
        if not hmac.compare_digest(parts[2], expected_sig):
            return None
        return expires_at

    def verify_session_cookie(self, cookie_value: str | None) -> bool:
        return self.get_session_expiry(cookie_value) is not None

    def set_session_cookie(self, response: Response) -> None:
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=self.create_session_cookie_value(),
            max_age=self._session_ttl,
            httponly=True,
            samesite="lax",
            secure=self._secure_cookie,
            path="/",
        )

    def clear_session_cookie(self, response: Response) -> None:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")

    @staticmethod
    def _extract_bearer(auth_header: str | None) -> str | None:
        if not auth_header:
            return None
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return None
        return token.strip()

    def is_request_authenticated(self, request: Request) -> bool:
        cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie and self.verify_session_cookie(cookie):
            return True
        client_ip = get_client_ip(request)
        if self.rate_limiter.is_blocked(client_ip):
            return False
        bearer = self._extract_bearer(request.headers.get("authorization"))
        if bearer is not None:
            if self.verify_token(bearer):
                self.rate_limiter.reset(client_ip)
                return True
            self.rate_limiter.record_failure(client_ip)
            return False
        return False

    def require_request_auth(self, request: Request) -> None:
        cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie and self.verify_session_cookie(cookie):
            return
        client_ip = get_client_ip(request)
        if self.rate_limiter.is_blocked(client_ip):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed authentication attempts. Try again in a few minutes.",
            )
        if not self.is_request_authenticated(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def authenticate_websocket(self, websocket: WebSocket) -> tuple[bool, int | None]:
        """Authenticate a WebSocket via HttpOnly session cookie or Bearer header (never URL query)."""
        cookie = websocket.cookies.get(SESSION_COOKIE_NAME)
        expires_at = self.get_session_expiry(cookie)
        if expires_at is not None:
            return True, expires_at
        client_ip = get_client_ip(websocket)
        if self.rate_limiter.is_blocked(client_ip):
            return False, None
        bearer = self._extract_bearer(websocket.headers.get("authorization"))
        if bearer is not None:
            if self.verify_token(bearer):
                self.rate_limiter.reset(client_ip)
                return True, None
            self.rate_limiter.record_failure(client_ip)
            return False, None
        return False, None

    def is_websocket_authenticated(self, websocket: WebSocket) -> bool:
        ok, _ = self.authenticate_websocket(websocket)
        return ok
