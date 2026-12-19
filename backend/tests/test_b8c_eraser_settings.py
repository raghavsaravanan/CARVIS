"""M2 B8c: ``CARVIS_IDENTITY_ADMIN_KEY`` reaches the account pass.

``load_settings`` builds the identity eraser's settings next to the Brain's pin, and the lifespan gives the
``IdentityEraser`` to ``Accounts``. Without the key nothing changes. No database, provider or network: the lifespan runs
with the model, Qdrant, the retention loop and the account pass faked.
"""
from __future__ import annotations

import pytest

import db.accounts
import db.retention
from settings import IdentityConfigurationError, IdentityEraserSettings, load_settings
from tests.test_b1_settings import env  # noqa: F401
from tests.test_deployment_config import REQUIRED, boot, set_env  # noqa: F401

ISSUER = "https://project.example.test/auth/v1"
ERASER = IdentityEraserSettings(ISSUER + "/admin/users/", "sb_secret_TEST-not-a-real-key")
AUTH = {"CARVIS_AUTH_ISSUER": ISSUER, "CARVIS_AUTH_AUDIENCE": "authenticated",
        "CARVIS_AUTH_JWKS_URL": ISSUER + "/.well-known/jwks.json"}
KEY = ERASER.key
PIN = "ab" * 32


@pytest.fixture
def configured(env):  # noqa: F811
    env.delenv("CARVIS_IDENTITY_ADMIN_KEY", raising=False)
    env.delenv("CARVIS_BRAIN_PIN", raising=False)
    set_env(env, AUTH)
    return env


def test_the_key_gives_the_eraser_its_derived_address(configured):
    configured.setenv("CARVIS_IDENTITY_ADMIN_KEY", KEY)
    assert load_settings().identity_eraser == ERASER


def test_the_pin_and_the_eraser_are_both_kept(configured):
    configured.setenv("CARVIS_IDENTITY_ADMIN_KEY", KEY)
    configured.setenv("CARVIS_BRAIN_PIN", PIN)
    loaded = load_settings()
    assert loaded.brain_pin == PIN and loaded.identity_eraser == ERASER


def test_without_the_key_there_is_no_eraser(configured):
    configured.setenv("CARVIS_BRAIN_PIN", PIN)
    loaded = load_settings()
    assert loaded.identity_eraser is None and loaded.brain_pin == PIN


@pytest.mark.parametrize("key, issuer", [("not one token", True), (KEY, False)], ids=["unusable-key", "no-issuer"])
def test_an_unusable_key_still_refuses_the_boot_outside_local(configured, key, issuer):
    configured.setenv("CARVIS_IDENTITY_ADMIN_KEY", key)
    if not issuer:
        for name in AUTH:
            configured.delenv(name)
    with pytest.raises(IdentityConfigurationError, match="CARVIS_IDENTITY_ADMIN_KEY"):
        load_settings()
    configured.setenv("CARVIS_ENV", "local")
    assert load_settings().identity_eraser is None


class FakeRetention:
    def __init__(self, url, *args, after=None, **kwargs):
        self.after = after

    def start(self):
        pass

    async def close(self):
        pass


def test_the_lifespan_gives_the_account_pass_its_identity_eraser(boot, monkeypatch, tmp_path):  # noqa: F811
    """The settings reach ``Accounts``: the eraser it gets has the derived address and the key."""
    root = tmp_path / "ca.crt"
    root.write_text("not read at boot")
    given = []

    class FakeAccounts:
        def __init__(self, url, identity, vapi, local):
            given.append(identity)

        async def run_once(self):
            return True

        async def close(self):
            pass

    monkeypatch.setattr(db.accounts, "Accounts", FakeAccounts)
    monkeypatch.setattr(db.retention, "Retention", FakeRetention)
    monkeypatch.setenv("CARVIS_ENV", "production")
    set_env(monkeypatch, {**REQUIRED, **AUTH, "CARVIS_IDENTITY_ADMIN_KEY": KEY, "CARVIS_DATABASE_URL":
                          f"postgresql://u:pw@db.example.test:5432/carvis?sslmode=verify-full&sslrootcert={root}"})
    assert boot()
    identity, = given
    assert isinstance(identity, db.accounts.IdentityEraser)
    assert identity._url == ISSUER + "/admin/users/" and identity._headers["apikey"] == KEY
