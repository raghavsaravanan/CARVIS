"""M2 B10, staging plan gap 3: the staging Render specification starts the API, and holds no secret.

``backend/ops/staging/render.yaml`` is what the owner enters at steps A7 and A9. These tests boot the real settings with
its values, and with an invented value for each setting the owner enters, so a missing or wrong setting fails here and
not on Render.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

import settings

OPS = Path(__file__).resolve().parents[1] / "ops" / "staging"
SPEC = yaml.safe_load((OPS / "render.yaml").read_text())
WEB, CRON = SPEC["services"]
SECRETS = {"CARVIS_DATABASE_URL", "QDRANT_URL", "QDRANT_API_KEY", "VAPI_WEBHOOK_SECRET", "BACKUP_DATABASE_URL",
           "RCLONE_CONFIG_R2_ACCESS_KEY_ID", "RCLONE_CONFIG_R2_SECRET_ACCESS_KEY", "RCLONE_CONFIG_R2_ENDPOINT",
           "AGE_RECIPIENT", "CARVIS_AUTH_ISSUER", "CARVIS_AUTH_AUDIENCE", "CARVIS_AUTH_JWKS_URL"}
LEFT_OUT = ("CARVIS_LEGACY_DEMO", "CARVIS_OPERATOR_TOKEN", "NVIDIA_API_KEY", "OPENAI_API_KEY", "SPACETIMEDB")


def variables(service) -> dict:
    return {v["key"]: v.get("value") for v in service["envVars"]}


def test_nothing_deploys_by_itself_and_nothing_is_free_or_scaled():
    for service in SPEC["services"]:
        assert service["autoDeploy"] is False and service["branch"] == "main" and service["region"] == "oregon"
        assert service["plan"] != "free"
    assert WEB["numInstances"] == 1 and WEB["healthCheckPath"] == "/readyz"
    assert "fastembed" in WEB["buildCommand"], "the model is downloaded at build, not at start"


def test_every_secret_is_entered_by_the_owner_and_nothing_left_out_is_declared():
    declared = {**variables(WEB), **variables(CRON)}
    for name in SECRETS:
        assert name in declared and declared[name] is None, name
    assert not [name for name in declared if name.startswith(LEFT_OUT)]
    text = (OPS / "render.yaml").read_text()
    assert not re.search(r"(?i)(password|secret|key)\s*[:=]\s*['\"]?[A-Za-z0-9/+]{16,}", text)


def test_the_api_boots_in_staging_with_these_settings(monkeypatch, tmp_path):
    root = tmp_path / "supabase-ca.crt"
    root.write_text("not checked at boot")
    entered = {
        "CARVIS_AUTH_ISSUER": "https://project.supabase.co/auth/v1", "CARVIS_AUTH_AUDIENCE": "authenticated",
        "CARVIS_AUTH_JWKS_URL": "https://project.supabase.co/auth/v1/.well-known/jwks.json",
        "CARVIS_DATABASE_URL": "postgresql://api_staging.project:pw@pooler.example.test:5432/postgres"
                               f"?sslmode=verify-full&sslrootcert={root}",
        "QDRANT_URL": "https://qdrant.example.test", "QDRANT_API_KEY": "k", "VAPI_WEBHOOK_SECRET": "w" * 64}
    for name in list(__import__("os").environ):
        if name.startswith(("CARVIS_", "SPACETIMEDB", "VAPI_", "QDRANT_")):
            monkeypatch.delenv(name, raising=False)
    for name, value in {**variables(WEB), **entered}.items():
        assert value is not None, name
        monkeypatch.setenv(name, value)
    loaded = settings.load_settings()
    assert loaded.environment == "staging" and loaded.database_status == "configured" and loaded.auth.configured
    assert loaded.decoder.kind == "none" and loaded.local_defaults == ()


def test_the_cron_job_runs_the_tested_scripts_from_a_pinned_image():
    assert CRON["runtime"] == "docker" and CRON["schedule"] == "0 * * * *"
    assert (Path(__file__).resolve().parents[2] / CRON["dockerfilePath"]).is_file()
    dockerfile = (OPS / "Dockerfile").read_text()
    assert re.search(r"^FROM postgres:17-alpine@sha256:[0-9a-f]{64}$", dockerfile, re.M)
    assert "COPY backend/ops/staging/ /carvis/" in dockerfile and 'CMD ["sh", "/carvis/cron.sh"]' in dockerfile
    assert "USER postgres" in dockerfile
    assert variables(CRON)["BACKUP_HOUR_UTC"] == "09"


@pytest.mark.parametrize("script", ["backup.sh", "restore.sh", "retention-check.sh", "cron.sh"])
def test_no_script_traces_its_commands(script):
    """``set -x`` would print the database address with its password."""
    text = (OPS / script).read_text()
    assert "set -x" not in text and "set -eux" not in text and "set -xe" not in text
