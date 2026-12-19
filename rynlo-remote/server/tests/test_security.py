"""Tests for tunnel-interface-only binding and shared-token authentication."""

from __future__ import annotations

import pytest

from server.auth import AuthRateLimiter, TokenAuthenticator
from server.config import Settings, is_allowed_tunnel_ip, resolve_bind_host


def test_allowed_tunnel_ips():
    assert is_allowed_tunnel_ip("127.0.0.1") is True
    assert is_allowed_tunnel_ip("::1") is True
    assert is_allowed_tunnel_ip("100.64.0.1") is True
    assert is_allowed_tunnel_ip("100.127.255.254") is True
    assert is_allowed_tunnel_ip("fd7a:115c:a1e0::1") is True

    assert is_allowed_tunnel_ip("0.0.0.0") is False
    assert is_allowed_tunnel_ip("::") is False
    assert is_allowed_tunnel_ip("192.168.1.50") is False
    assert is_allowed_tunnel_ip("8.8.8.8") is False


def test_resolve_bind_host_enforces_tunnel_only():
    assert resolve_bind_host("127.0.0.1") == "127.0.0.1"
    assert resolve_bind_host("localhost") == "127.0.0.1"
    assert resolve_bind_host("100.88.12.34") == "100.88.12.34"

    with pytest.raises(ValueError, match="Refusing to bind"):
        resolve_bind_host("0.0.0.0")

    with pytest.raises(ValueError, match="Refusing to bind"):
        resolve_bind_host("192.168.1.10")

    assert resolve_bind_host("0.0.0.0", allow_insecure_public_bind=True) == "0.0.0.0"


def test_settings_rejects_weak_or_placeholder_tokens():
    with pytest.raises(ValueError, match="RYNLO_REMOTE_TOKEN"):
        Settings(access_token="CHANGE_ME").validate()

    with pytest.raises(ValueError, match="at least 16 characters"):
        Settings(access_token="short-token").validate()

    Settings(access_token="a-valid-strong-secret-token-12345").validate()


def test_token_authenticator_and_cookie_rotation():
    auth1 = TokenAuthenticator("secret-token-one-1234567890")
    assert auth1.verify_token("secret-token-one-1234567890") is True
    assert auth1.verify_token("wrong-token") is False

    cookie = auth1.create_session_cookie_value()
    assert auth1.verify_session_cookie(cookie) is True
    assert auth1.verify_session_cookie(cookie + "tampered") is False

    # Rotating token invalidates previously issued cookies
    auth2 = TokenAuthenticator("secret-token-two-0987654321")
    assert auth2.verify_session_cookie(cookie) is False


def test_rate_limiter_blocks_after_threshold():
    limiter = AuthRateLimiter(max_failures=3, window_seconds=60)
    assert limiter.is_blocked("100.64.0.5") is False
    limiter.record_failure("100.64.0.5")
    limiter.record_failure("100.64.0.5")
    assert limiter.is_blocked("100.64.0.5") is False
    limiter.record_failure("100.64.0.5")
    assert limiter.is_blocked("100.64.0.5") is True
    limiter.reset("100.64.0.5")
    assert limiter.is_blocked("100.64.0.5") is False


def test_rate_limiter_preserves_active_lockouts_at_capacity():
    limiter = AuthRateLimiter(max_failures=2, window_seconds=60, max_tracked_keys=2)
    limiter.record_failure("attacker-1")
    limiter.record_failure("attacker-1")
    assert limiter.is_blocked("attacker-1") is True

    # Second key is not locked out yet; third key should evict the non-locked key, not attacker-1
    limiter.record_failure("other-1")
    limiter.record_failure("other-2")
    assert limiter.is_blocked("attacker-1") is True

    # Even if all tracked slots are locked out, new failures must not evict active lockouts
    # and must still be throttled via the shared overflow bucket
    limiter.record_failure("other-2")
    assert limiter.is_blocked("other-2") is True
    limiter.record_failure("other-3")
    limiter.record_failure("other-3")
    assert limiter.is_blocked("attacker-1") is True
    assert limiter.is_blocked("other-2") is True
    assert limiter.is_blocked("other-3") is True


def test_resolve_bind_host_auto_falls_back_to_loopback(monkeypatch):
    monkeypatch.setattr("server.config.detect_tailscale_ip", lambda allow_hostname_fallback=True: None)
    assert resolve_bind_host("auto") == "127.0.0.1"

    calls = []

    def fake_detect(allow_hostname_fallback=True):
        calls.append(allow_hostname_fallback)
        return "100.88.12.34"

    monkeypatch.setattr("server.config.detect_tailscale_ip", fake_detect)
    assert resolve_bind_host("auto") == "100.88.12.34"
    assert calls == [False]


def test_pairing_code_is_single_use_and_accepts_dash_formatting():
    auth = TokenAuthenticator("secret-token-one-1234567890")
    code, ttl = auth.create_pairing_code(ttl_seconds=60)
    assert len(code) == 6 and code.isdigit()
    assert ttl == 60

    formatted = f"{code[:3]}-{code[3:]}"
    assert auth.verify_login_credential(formatted) is True
    # Single-use: second attempt with same code must fail
    assert auth.verify_login_credential(code) is False
    # Full access token still works
    assert auth.verify_login_credential("secret-token-one-1234567890") is True


def test_pairing_codes_invalidate_after_global_failed_guesses():
    auth = TokenAuthenticator("secret-token-one-1234567890")
    code, _ = auth.create_pairing_code(ttl_seconds=60)
    wrong = "000000" if code != "000000" else "999999"
    for _ in range(5):
        assert auth.verify_login_credential(wrong) is False
    # After 5 global failed guesses, active pairing codes are invalidated
    assert auth.verify_login_credential(code) is False
