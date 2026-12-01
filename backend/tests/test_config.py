"""Settings behavior: secure_cookies fail-closed in non-dev environments.

Approach: construct fresh Settings instances per test (get_settings() is
lru_cached and app.main was already imported with test env, so cache
manipulation is not needed). SECURE_COOKIES is set through the real
pydantic-settings env path via monkeypatch where the deployment scenario
requires it; explicit init kwargs cover the validator-override cases.
"""

import pytest

JWT = "test-secret-not-for-production-use"


def _settings(**kwargs: object):
    from app.core.config import Settings

    return Settings(jwt_secret=JWT, _env_file=None, **kwargs)


@pytest.mark.parametrize("env", ["prod", "PROD", "staging"])
def test_prod_forces_secure_cookies_despite_false(
    monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("SECURE_COOKIES", "false")
    s = _settings()
    assert s.secure_cookies is True
    assert s.environment == env.lower()


def test_explicit_false_kwarg_cannot_downgrade_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    s = _settings(secure_cookies=False)
    assert s.secure_cookies is True


def test_prod_default_secure_cookies_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.delenv("SECURE_COOKIES", raising=False)
    assert _settings().secure_cookies is True


def test_dev_respects_explicit_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("SECURE_COOKIES", "false")
    assert _settings().secure_cookies is False

    monkeypatch.setenv("SECURE_COOKIES", "true")
    assert _settings().secure_cookies is True


def test_default_environment_is_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert _settings().environment == "dev"


def test_prod_forces_mock_payments_off_despite_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "prod")
    monkeypatch.setenv("MOCK_PAYMENTS", "true")
    s = _settings()
    assert s.mock_payments is False
    # End-to-end cookie gate (auth.py: `secure_cookies and not mock_payments`)
    # therefore builds Secure cookies in prod even with MOCK_PAYMENTS=true set.
    assert s.secure_cookies is True
    assert s.secure_cookies and not s.mock_payments


def test_dev_respects_mock_payments_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("MOCK_PAYMENTS", "true")
    assert _settings().mock_payments is True

    monkeypatch.setenv("MOCK_PAYMENTS", "false")
    assert _settings().mock_payments is False


async def test_cors_preflight_put_allowed(client) -> None:
    """OPTIONS preflight for PUT passes the CORS middleware (200 + allow-methods)."""
    async with client() as ac:
        resp = await ac.options(
            "/api/v1/health",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "PUT",
            },
        )
    assert resp.status_code == 200
    assert "PUT" in resp.headers.get("access-control-allow-methods", "")
