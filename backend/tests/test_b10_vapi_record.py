"""M2 B10, staging plan gap 5: the fields of Vapi's call record, decided one by one before the first staging call.

Vapi's published ``Call`` schema (``https://api.vapi.ai/api-json``, read 2026-12-13, not fetched by these tests) has fields
that B5c's list lacked. Each one is now in exactly one group (``vapi/client.py``):

- descriptive output that cannot change who answers: permitted with any value;
- a field that would name another assistant, version, squad, workflow, phone leg or customer: permitted only absent or null;
- ``artifactPlan``: permitted absent or null (the assistant's own plan applies), or when it names each switch (recording,
  video, packet capture, logs, transcript) and each is exactly false. Vapi's default is on, so a missing switch is on.

Every other unknown field still refuses the record. Call 1 of the live test (gate G-V2) confirms the shape.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from vapi import client
from vapi.client import LIVE, UNCLEAR, classify

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
ASSISTANT = "assistant-ours"
CALL = "01900000-0000-7000-8000-000000000001"
NONCE = "nonce"


def record(**change) -> dict:
    base = {"id": "vapi-1", "orgId": "org", "type": "webCall", "status": "in-progress", "assistantId": ASSISTANT,
            "createdAt": NOW.isoformat(),
            "assistantOverrides": {"variableValues": {"carvis_call_id": CALL, "bind_nonce": NONCE}}}
    return {**base, **change}


def classified(value: dict) -> tuple[str, str]:
    """First bind and an already bound call."""
    common = dict(vapi_call_id="vapi-1", assistant_id=ASSISTANT, call_id=CALL, now=NOW)
    return (classify(value, nonce_hash=client.nonce_digest(NONCE), **common),
            classify(value, nonce_hash=None, **common))


DESCRIPTIVE = {"name": "Carvis staging", "endedMessage": "Customer ended the call.",
               "compliance": {"recordingConsent": {"type": "verbal"}}}
ABSENT_OR_NULL = ("assistant", "assistantVersion", "squad", "squadId", "squadOverrides", "workflow", "workflowId",
                  "workflowOverrides", "phoneNumber", "phoneNumberId", "phoneCallProvider", "phoneCallProviderId",
                  "phoneCallTransport", "customer", "customerId", "destination", "schedulePlan", "campaignId")
ALL_OFF = {"recordingEnabled": False, "videoRecordingEnabled": False, "pcapEnabled": False, "loggingEnabled": False,
           "transcriptPlan": {"enabled": False}}


def test_the_groups_are_disjoint_and_name_every_published_field_the_plan_found():
    assert not client.PERMITTED_FIELDS & client.ABSENT_OR_NULL_FIELDS
    assert client.ARTIFACT_PLAN in client.PERMITTED_FIELDS
    assert set(ABSENT_OR_NULL) == client.ABSENT_OR_NULL_FIELDS
    for name in ("artifactPlan", "endedMessage", "assistantVersion", "compliance", "name"):
        assert name in client.PERMITTED_FIELDS | client.ABSENT_OR_NULL_FIELDS, name


@pytest.mark.parametrize("name", sorted(DESCRIPTIVE))
def test_descriptive_output_is_permitted(name):
    assert classified(record(**{name: DESCRIPTIVE[name]})) == (LIVE, LIVE)
    assert classified(record(**{name: None})) == (LIVE, LIVE)


@pytest.mark.parametrize("name", ABSENT_OR_NULL)
def test_another_executor_is_permitted_only_absent_or_null(name):
    assert classified(record(**{name: None})) == (LIVE, LIVE)
    for value in ("x", 1, {}, [], {"model": {}}, False, 0, ""):
        assert classified(record(**{name: value})) == (UNCLEAR, UNCLEAR), (name, value)


@pytest.mark.parametrize("plan", [None, ALL_OFF, {**ALL_OFF, "recordingFormat": "wav;l16"},
                                  {**ALL_OFF, "transcriptPlan": {"enabled": False, "assistantName": "Carvis"}}])
def test_an_artifact_plan_that_keeps_everything_off_is_permitted(plan):
    assert classified(record(artifactPlan=plan)) == (LIVE, LIVE)


@pytest.mark.parametrize("plan", [
    *({**ALL_OFF, name: True} for name in ("recordingEnabled", "videoRecordingEnabled", "pcapEnabled", "loggingEnabled")),
    *({name: value} for name in ("recordingEnabled", "videoRecordingEnabled", "pcapEnabled", "loggingEnabled")
      for value in (True, "true", 1, "yes", [])),
    *({name: value for name, value in ALL_OFF.items() if name != missing} for missing in ALL_OFF),
    *({**ALL_OFF, "transcriptPlan": plan} for plan in (
        {"enabled": True}, {}, {"enabled": "false"}, {"enabled": 0}, {"enabled": None}, "on", [], None)),
    {}, "off", [], 0, False, True])
def test_an_artifact_plan_that_turns_anything_on_or_is_not_understood_refuses(plan):
    """Recording, transcript, logs and packet capture stay off (staging plan B3; D-4). A missing switch is Vapi's default,
    which is on, and a shape we cannot read refuses too."""
    assert classified(record(artifactPlan=plan)) == (UNCLEAR, UNCLEAR)


def test_an_ended_call_with_recording_on_is_still_unclear():
    assert classified(record(status="ended", artifactPlan={"recordingEnabled": True})) == (UNCLEAR, UNCLEAR)


def test_an_unknown_field_still_refuses_even_when_null():
    for name in ("anythingNew", "server", "model", "voice", "tools"):
        assert classified(record(**{name: None})) == (UNCLEAR, UNCLEAR), name
