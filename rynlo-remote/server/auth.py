"""Shared-token authentication, signed HttpOnly session cookies, and rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, Response, WebSocket, status

SESSION_COOKIE_NAME = "rynlo_remote_session"


class AuthRateLimiter:
    """Simple per-IP sliding-window rate limiter for failed login attempts."""

    def __init__(self, max_failures: int = 10, window_seconds: int = 300) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket

    def is_blocked(self, key: str) -> bool:
        bucket = self._prune(key, time.monotonic())
        return len(bucket) >= self.max_failures

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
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

    def verify_token(self, candidate: str | None) -> bool:
        if not candidate:
            return False
        return hmac.compare_digest(candidate.strip(), self._access_token)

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

    def verify_session_cookie(self, cookie_value: str | None) -> bool:
        if not cookie_value:
            return False
        parts = cookie_value.split(".")
        if len(parts) != 3 or parts[0] != "v1":
            return False
        try:
            expires_at = int(parts[1])
        except ValueError:
            return False
        if expires_at < int(time.time()):
            return False
        payload = f"{parts[0]}.{parts[1]}"
        expected_sig = self._sign(payload)
        return hmac.compare_digest(parts[2], expected_sig)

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
        bearer = self._extract_bearer(request.headers.get("authorization"))
        if bearer and self.verify_token(bearer):
            return True
        cookie = request.cookies.get(SESSION_COOKIE_NAME)
        if cookie and self.verify_session_cookie(cookie):
            return True
        return False

    def require_request_auth(self, request: Request) -> None:
        if not self.is_request_authenticated(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def is_websocket_authenticated(self, websocket: WebSocket) -> bool:
        bearer = self._extract_bearer(websocket.headers.get("authorization"))
        if bearer and self.verify_token(bearer):
            return True
        cookie = websocket.cookies.get(SESSION_COOKIE_NAME)
        if cookie and self.verify_session_cookie(cookie):
            return True
        query_token = websocket.query_params.get("token")
        if query_token and self.verify_token(query_token):
            return True
        return False
