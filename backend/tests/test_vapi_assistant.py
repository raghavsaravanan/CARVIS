"""The assistant's configuration: one prompt, real tools, and no answers written into it."""
from __future__ import annotations

import re

import conversation
import vapi_assistant


def config():
    return vapi_assistant.assistant_config("https://example.test/", "test-secret")


def server_tools(cfg):
    return [t for t in cfg["model"]["tools"] if t["type"] == "function"]


def test_one_system_prompt_and_no_scripted_first_line():
    cfg = config()
    assert [m["role"] for m in cfg["model"]["messages"]] == ["system"]
    assert "firstMessage" not in cfg
    assert cfg["firstMessageMode"] == "assistant-speaks-first-with-model-generated-message"


def test_prompt_contains_no_specification_values_or_vehicles():
    prompt = vapi_assistant.PROMPT_PATH.read_text()
    assert not re.search(r"\d", prompt), "numbers belong in the manual, not the prompt"
    assert not re.search(r"subaru|wrx|camry|toyota|simmotors|qzx", prompt, re.I)


def test_prompt_uses_the_session_variables_the_server_sends():
    prompt = vapi_assistant.PROMPT_PATH.read_text()
    for variable in ("owner_first_name", "vehicle_summary", "vehicle_model", "vehicle_confirmed", "memory_summary"):
        assert "{{" + variable + "}}" in prompt


def test_every_tool_is_a_real_authenticated_server_tool():
    tools = server_tools(config())
    assert sorted(t["function"]["name"] for t in tools) == ["confirm_vehicle", "look_at_part", "lookup_spec", "set_work_context"]
    for tool in tools:
        assert tool["server"]["url"] == "https://example.test/vapi-tool"
        assert tool["server"]["headers"] == {"x-vapi-secret": "test-secret"}
        assert tool["async"] is False
        assert all(not message.get("content") for message in tool.get("messages", [])), "no scripted tool speech"


def test_vapi_waits_longer_than_the_server_camera_deadline():
    look = next(t for t in server_tools(config()) if t["function"]["name"] == "look_at_part")
    assert look["server"]["timeoutSeconds"] > conversation.CAMERA_DEADLINE_SECONDS


def test_look_at_part_is_no_longer_a_client_side_tool():
    look = next(t for t in server_tools(config()) if t["function"]["name"] == "look_at_part")
    assert look["server"]["url"].endswith("/vapi-tool")


def test_dry_run_output_hides_the_secret():
    assert "test-secret" not in str(vapi_assistant.redacted(config()))


def test_tool_calls_do_not_trigger_stock_filler_lines():
    config = vapi_assistant.assistant_config("https://example.test", "secret")
    functions = [tool for tool in config["model"]["tools"] if tool["type"] == "function"]
    assert functions and all(tool["messages"] == [{"type": "request-start", "content": ""}] for tool in functions)


# --- The staging assistant for version 2 (M2 B10, staging plan gap 6 and step B3) -------------------------------------

import json  # noqa: E402

import pytest  # noqa: E402

CREDENTIAL = "cred-staging-1"


def staging(minutes=5):
    return vapi_assistant.staging_config("https://staging.example.test/", CREDENTIAL, minutes)


def test_staging_offers_only_the_v1_tools_and_ending_the_call():
    cfg = staging()
    assert sorted(t["function"]["name"] for t in server_tools(cfg)) == ["lookup_spec", "set_work_context"]
    assert [t for t in cfg["model"]["tools"] if t["type"] != "function"] == [{"type": "endCall"}]


def test_staging_writes_no_secret_into_the_assistant_only_the_credential_reference(monkeypatch):
    monkeypatch.setenv("VAPI_WEBHOOK_SECRET", "webhook-secret-value")
    monkeypatch.setenv("VAPI_PRIVATE_KEY", "private-key-value")
    cfg = staging()
    text = json.dumps(cfg)
    assert "webhook-secret-value" not in text and "private-key-value" not in text
    assert "headers" not in text and "secret" not in text.lower()
    for holder in [cfg["server"], *(t["server"] for t in server_tools(cfg))]:
        assert holder["url"] == "https://staging.example.test/vapi-tool"
        assert holder["credentialId"] == CREDENTIAL
        assert set(holder) == {"url", "credentialId", "timeoutSeconds"}


def test_staging_turns_recording_transcript_logs_and_capture_off():
    plan = staging()["artifactPlan"]
    assert plan == {"recordingEnabled": False, "videoRecordingEnabled": False, "pcapEnabled": False,
                    "loggingEnabled": False, "transcriptPlan": {"enabled": False}}
    # The same rule the server applies to Vapi's record of a call: this plan passes it.
    from vapi.client import _artifacts_off
    assert _artifacts_off(plan)
    assert "transcript" not in staging()["clientMessages"]


@pytest.mark.parametrize("minutes", [1, 5, 8])
def test_staging_limits_the_length_of_a_call(minutes):
    cfg = staging(minutes)
    assert cfg["maxDurationSeconds"] == minutes * 60
    assert cfg["silenceTimeoutSeconds"] <= cfg["maxDurationSeconds"]


@pytest.mark.parametrize("minutes", [0, 9, 30, -1])
def test_staging_refuses_a_longer_or_empty_limit(minutes):
    with pytest.raises(ValueError):
        staging(minutes)


@pytest.mark.parametrize("credential", ["", "  ", "has space", "x" * 200, "a/b"])
def test_staging_refuses_an_unusable_credential_reference(credential):
    with pytest.raises(ValueError):
        vapi_assistant.staging_config("https://staging.example.test", credential, 5)


def test_staging_uses_the_version_2_prompt_without_session_variables_or_removed_tools():
    cfg = staging()
    assert [m["role"] for m in cfg["model"]["messages"]] == ["system"]
    prompt = cfg["model"]["messages"][0]["content"]
    assert prompt == vapi_assistant.STAGING_PROMPT_PATH.read_text().strip()
    assert "{{" not in prompt, "version 2 sends only carvis_call_id and bind_nonce, which the prompt must not use"
    assert not re.search(r"\d", prompt), "numbers belong in the evidence, not the prompt"
    assert not re.search(r"subaru|wrx|camry|toyota", prompt, re.I)
    assert "lookup_spec" in prompt and "set_work_context" in prompt
    for removed in ("confirm_vehicle", "look_at_part", "camera", "photo"):
        assert removed not in prompt.lower()


def test_the_legacy_assistant_is_unchanged_by_the_staging_mode():
    assert sorted(t["function"]["name"] for t in server_tools(config())) == [
        "confirm_vehicle", "look_at_part", "lookup_spec", "set_work_context"]
    assert "artifactPlan" not in config() and config()["maxDurationSeconds"] == 1800


def run_main(monkeypatch, capsys, *argv, env=None, answer="yes"):
    sent = []
    monkeypatch.setattr(vapi_assistant, "apply", lambda cfg, key, assistant_id: sent.append((cfg, key, assistant_id))
                        or {"id": "assistant-new"})
    monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    for name in ("VAPI_PRIVATE_KEY", "VAPI_WEBHOOK_SECRET", "VAPI_ASSISTANT_ID", "VAPI_CREDENTIAL_ID"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["vapi_assistant.py", *argv])
    try:
        vapi_assistant.main()
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, sent, capsys.readouterr()


STAGING_ARGS = ("--staging", "--public-url", "https://staging.example.test", "--credential-id", CREDENTIAL)


def test_staging_shows_the_settings_then_creates_after_a_typed_yes(monkeypatch, capsys):
    code, sent, out = run_main(monkeypatch, capsys, *STAGING_ARGS, env={"VAPI_PRIVATE_KEY": "pk"})
    assert code == 0 and len(sent) == 1
    cfg, key, assistant_id = sent[0]
    assert key == "pk" and assistant_id is None and cfg == staging()
    assert '"recordingEnabled": false' in out.out and "assistant-new" in out.out and "pk" not in out.out


@pytest.mark.parametrize("answer", ["", "no", "y", "YES please"])
def test_staging_sends_nothing_without_a_typed_yes(monkeypatch, capsys, answer):
    code, sent, _ = run_main(monkeypatch, capsys, *STAGING_ARGS, env={"VAPI_PRIVATE_KEY": "pk"}, answer=answer)
    assert sent == [] and code != 0


def test_staging_dry_run_needs_no_key_and_sends_nothing(monkeypatch, capsys):
    code, sent, out = run_main(monkeypatch, capsys, *STAGING_ARGS, "--dry-run")
    assert code == 0 and sent == [] and json.loads(out.out) == staging()


def test_staging_never_updates_an_existing_assistant(monkeypatch, capsys):
    """An update could reach the legacy assistant if the key were the wrong organization's; staging creates only."""
    code, sent, out = run_main(monkeypatch, capsys, *STAGING_ARGS,
                               env={"VAPI_PRIVATE_KEY": "pk", "VAPI_ASSISTANT_ID": "legacy-assistant"})
    assert sent == [] and code != 0 and "VAPI_ASSISTANT_ID" in str(code) + out.err


def test_staging_needs_the_credential_reference_and_the_key(monkeypatch, capsys):
    code, sent, _ = run_main(monkeypatch, capsys, "--staging", "--public-url", "https://staging.example.test",
                             env={"VAPI_PRIVATE_KEY": "pk"})
    assert sent == [] and code != 0
    code, sent, _ = run_main(monkeypatch, capsys, *STAGING_ARGS)
    assert sent == [] and code != 0


def test_staging_credential_reference_may_come_from_the_environment(monkeypatch, capsys):
    code, sent, _ = run_main(monkeypatch, capsys, "--staging", "--public-url", "https://staging.example.test",
                             env={"VAPI_PRIVATE_KEY": "pk", "VAPI_CREDENTIAL_ID": CREDENTIAL})
    assert code == 0 and sent[0][0] == staging()
