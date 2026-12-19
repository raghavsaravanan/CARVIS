"""M2 B7f preparation: the switch of the Brain's answers, ``CARVIS_BRAIN_PIN`` (protocol 13, section 1). Off by default.

Nothing here contacts a database or a provider. That a runtime without a pin answers every question of a synthetic workspace
with ``brain_unavailable`` is shown on real PostgreSQL by ``test_b7e_stage_s.py`` and ``test_b7e_answer_path.py`` (case 8).
"""
from __future__ import annotations

import asyncio
import traceback

import pytest

from api_v1.auth import build_v1_runtime
from settings import BRAIN_PIN_ENV, BrainConfigurationError, load_brain_pin, load_settings

PIN = "0123456789abcdef" * 4


@pytest.fixture
def env(monkeypatch):
    """A complete configuration without a database, so that nothing is built that could connect."""
    for name in ("CARVIS_ENV", "RENDER", "CARVIS_DATABASE_URL", "CARVIS_VAPI_INGRESS", BRAIN_PIN_ENV, "CARVIS_AUTH_ISSUER",
                 "CARVIS_AUTH_AUDIENCE", "CARVIS_AUTH_JWKS_URL", "SPACETIMEDB_URI", "SPACETIMEDB_TOKEN", "SPACETIMEDB_DB_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CARVIS_ENV", "production")
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", "test-secret")
    monkeypatch.setenv("CARVIS_DEFAULT_SHOP_ID", "shop_test")
    monkeypatch.setenv("CARVIS_QDRANT_COLLECTION", "carvis_specs_v2")
    monkeypatch.setenv("CARVIS_VIN_DECODER", "none")
    return monkeypatch


def runtime_pin(settings) -> str | None:
    runtime = build_v1_runtime(settings)
    try:
        return runtime.brain_pin
    finally:
        asyncio.run(runtime.close())


@pytest.mark.parametrize("value", [None, "", "   "])
def test_off_by_default(env, value):
    if value is not None:
        env.setenv(BRAIN_PIN_ENV, value)
    settings = load_settings()
    assert settings.brain_pin is None and runtime_pin(settings) is None


@pytest.mark.parametrize("environment", ["local", "staging", "production"])
def test_a_pin_reaches_the_runtime(env, environment):
    env.setenv("CARVIS_ENV", environment)
    env.setenv(BRAIN_PIN_ENV, f"  {PIN}\n")
    settings = load_settings()
    assert settings.brain_pin == PIN and runtime_pin(settings) == PIN


@pytest.mark.parametrize("environment", ["local", "staging", "production"])
@pytest.mark.parametrize("value", [
    "on", "true", "1", "off", "false", "0", PIN.upper(), PIN[:-1], PIN + "0", PIN[:-1] + "g", PIN[:32] + " " + PIN[33:],
    f"deploy CARVIS_BRAIN_PIN={PIN}", f"CARVIS_BRAIN_PIN={PIN}", f"{PIN},{PIN}", "0x" + PIN[2:], f"{PIN[:-1]}٠",
])
def test_anything_else_refuses_boot(env, environment, value):
    """A mistyped pin never looks like a switch that is off, and the error does not repeat the value."""
    env.setenv("CARVIS_ENV", environment)
    env.setenv(BRAIN_PIN_ENV, value)
    with pytest.raises(BrainConfigurationError) as refused:
        load_settings()
    shown = "".join(traceback.format_exception(refused.value))
    assert BRAIN_PIN_ENV in str(refused.value) and (len(value) < 8 or value.strip() not in shown)


def test_the_pin_is_read_from_the_given_environment():
    assert load_brain_pin({}) is None and load_brain_pin({BRAIN_PIN_ENV: PIN}) == PIN


def test_a_runtime_built_from_other_settings_is_off():
    """Settings objects of older tests have no pin at all."""
    class Old:
        environment, auth, database_ready_to_probe = "local", type("A", (), {"configured": False})(), False

    assert runtime_pin(Old()) is None
