"""VC-3 (ADR-0013 M6, §4 and §8): the protected technical path without a database.

- The compiler's segment metadata (07 "Additive compiler output"): the segments join to exactly the text, and warnings,
  cautions and conditions are marked, on the synthetic manual's answers and on every refusal form.
- The spoken form and the inbound normalizer: golden tables; no digit ever reaches the voice; the spoken form of a text is
  the spoken forms of its segments joined (what the ticket hashes rely on).
- Speech tickets (A6, A8): the hash of ``spoken_form(turn.text)`` is the ticket's; forged, altered, expired, replayed,
  other-user, malformed and unknown-kind tickets are refused; a ticket is made only from the answer transaction's result,
  never from a string, and only the utterance handler makes one (the call-site check below).
- The signing key setting.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import json
import random
import uuid
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import settings
from api_v1.history import Turn
from api_v1.questions import QuestionReply, TypedAnswer
from brain import compile as words
from brain.questions import Question, Unclear
from tests.test_b7e_answers import JOB, NAME, TORQUE, Shelf
from voice import spoken, tickets

BACKEND = Path(__file__).resolve().parents[1]
USER, OTHER = uuid.uuid4(), uuid.uuid4()
KEY = tickets.SpeechKey.generate()


# --- the compiler's segments ------------------------------------------------------------------------------------------

def _compiled(shelf: Shelf, question=TORQUE) -> words.Compiled:
    found, verdict = shelf.look(question)
    return words.compiled_answer(found, verdict, NAME, True)


def _joined(compiled: words.Compiled) -> bool:
    return " ".join(s.text for s in compiled.segments) == compiled.text


def test_segments_join_to_exactly_the_text_and_mark_warnings_and_conditions():
    shelf = Shelf()
    for question in (TORQUE, JOB):
        compiled = _compiled(shelf, question)
        assert compiled.text == shelf.answer(question) and _joined(compiled)
        assert compiled.segments[0] == words.Segment("Simulated data.", words.STATEMENT)
        assert all(s.kind == words.WARNING for s in compiled.segments if s.text.startswith("Warning:"))
        assert all(s.kind in words.SEGMENT_KINDS for s in compiled.segments)
    assert any(s.kind == words.WARNING for s in _compiled(shelf, JOB).segments)

    requires = shelf.content("job")["requires"]
    requires[1]["when"] = "the wheel was off"
    requires[3]["when"] = "the car is lifted"
    shelf.change("job", requires=requires).change("stands", subject__operation="inspection")
    kinds = {s.text.split(":")[0].split(".")[0]: s.kind for s in _compiled(shelf, JOB).segments}
    assert kinds["Step 2, only when the wheel was off"] == words.CONDITION
    assert kinds["The next point applies when the car is lifted"] == words.CONDITION
    assert kinds["Step 1"] == words.STATEMENT


def test_a_specifications_qualifications_and_a_caution():
    shelf = Shelf()
    shelf.change("front", body__conditions=["With dry threads"], body__warnings=["CAUTION: hot hub", "Use new nuts"],
                 body__notes=["Check again later."])
    compiled = _compiled(shelf)
    assert _joined(compiled)
    marked = [(s.text, s.kind) for s in compiled.segments[2:6]]
    assert marked == [("With dry threads.", words.CONDITION), ("Warning: CAUTION: hot hub.", words.CAUTION),
                      ("Warning: Use new nuts.", words.WARNING), ("Check again later.", words.STATEMENT)]


@pytest.mark.parametrize("outcome", ["clarification", "unsupported", "incomplete", "conflict", "unverified",
                                     "brain_unavailable"])
def test_every_refusal_has_its_segments(outcome):
    question = Question("specification", "wheel_fastener", "torque", "installation", axle="front")
    for synthetic in (True, False):
        compiled = words.compiled_refusal(outcome, synthetic, question, "axle")
        assert _joined(compiled) and compiled.text == words.refusal(outcome, synthetic, question, "axle")
        assert len(compiled.segments) == (2 if synthetic else 1)
    unclear = words.compiled_unclear(Unclear("word", "flux"), True)
    assert _joined(unclear) and unclear.text == words.unclear(Unclear("word", "flux"), True)


# --- the spoken form --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, said", [
    ("Simulated data.", "Simulated data."),
    ("is 103 newton meters.", "is one hundred three newton meters."),
    ("For the 2021 SimMotors Sim One,", "For the two thousand twenty one SimMotors Sim One,"),
    ("minus 3 to plus 5 millimeters", "minus three to plus five millimeters"),
    ("0.05 mm", "zero point zero five millimeters"),
    ("±0.05 mm", "plus or minus zero point zero five millimeters"),
    ("−2.5", "minus two point five"),
    ("1,250 rpm", "one thousand two hundred fifty R P M"),
    ("12.50", "twelve point five zero"),
    ("007", "zero zero seven"),
    ("25mm 90°C 12V 50%", "twenty five millimeters ninety degrees Celsius twelve volts fifty percent"),
    ("150 N·m", "one hundred fifty newton meters"),
    ("(see step 3).", "(see step three)."),
    ("Step 1: Place the nut.", "Step one: Place the nut."),
    ("code P0420", "code P zero four two zero"),
    ("5W-30", "five W dash three zero"),
    ("M12x1.5", "M one two X one point five"),
    ("1HGCM82633A004352", "one H G C M eight two six three three A zero zero four three five two"),
    ("& % ± °F", "and percent plus or minus degrees Fahrenheit"),
    ("1000000", "one million"),
    ("1234567890123", "one two three four five six seven eight nine zero one two three"),
    ("a  b\n c", "a b c"),
    # Symbols outside the first tables keep their meaning (review N2).
    ("–40°C", "minus forty degrees Celsius"),
    ("≤ 5 mm", "at most five millimeters"),
    ("<5mm", "less than five millimeters"),
    ("≥12V", "at least twelve volts"),
    ("5 mm²", "five square millimeters"),
    ("5mm²", "five square millimeters"),
    ("1 1/2", "one and one half"),
    ("1 1/2.", "one and one half."),
    ("3/8 in", "three eighths in"),
    ("3⁄4", "three quarters"),
    ("25 Nm/18 ft-lb", "twenty five newton meters slash eighteen foot-pounds"),
    ("10–20 Nm", "ten to twenty newton meters"),
    ("10/20", "ten slash twenty"),
    ("the one in the rear", "the one in the rear"),
    ("x²", "X squared"),
    ("", ""),
])
def test_spoken_form_golden(text, said):
    assert spoken.spoken_form(text) == said


def test_the_version_is_pinned():
    """A change to any rule is a new version: tickets name the version they were made with."""
    assert spoken.VERSION == "carvis-spoken-1"


def _random_text(rng: random.Random) -> str:
    pieces = ["103", "-3.25", "+5", "±0.1", "1,250", "0.05", "25mm", "90°C", "P0420", "5W-30", "Step", "1:", "N·m", "%",
              "Warning:", "the", "rotor", "minimum", "(12)", "007", "½", "²", "٣", "x", "m", "in", "A", "...", "-", "/",
              "–40°C", "<5mm", "≤", "mm²", "1", "1/2", "3⁄8", "Nm/18", "10–20", "–", "—", "1/2/3", "x²"]
    return " ".join(rng.choice(pieces) + rng.choice(["", ".", ",", ":", "?"]) for _ in range(rng.randint(0, 12)))


def test_no_digit_reaches_the_voice():
    rng = random.Random(3)
    shelf = Shelf()
    texts = [shelf.answer(TORQUE), shelf.answer(JOB)] + [_random_text(rng) for _ in range(3000)]
    for text in texts:
        said = spoken.spoken_form(text)
        assert not any(c.isdigit() for c in said), (text, said)


def test_the_spoken_form_of_a_text_is_its_segments_spoken_forms_joined():
    shelf = Shelf()
    rng = random.Random(7)
    cases = [_compiled(shelf, q).segments for q in (TORQUE, JOB)]
    cases += [tuple(words.Segment(_random_text(rng) + ".", words.STATEMENT) for _ in range(rng.randint(1, 5)))
              for _ in range(2000)]
    for segments in cases:
        text = " ".join(s.text for s in segments)
        assert spoken.spoken_form(text) == tickets.spoken_text(tickets.spoken_segments(segments))


@pytest.mark.parametrize("heard, normalized", [
    ("what does P zero four two zero mean", "what does P0420 mean"),
    ("code B one two three?", "code B123?"),
    ("the VIN ends four five six seven", "the VIN ends 4567"),
    ("the upper one", "the upper one"),
    ("oh the rear", "oh the rear"),
    ("twenty nineteen F-150 lug nut torque", "twenty nineteen F-150 lug nut torque"),
    ("a two piece rotor", "a two piece rotor"),
    ("I one two", "I one two"),
    ("front brake rotor minimum thickness", "front brake rotor minimum thickness"),
    ("P 0 4 2 0", "P0420"),
    ("part number one two three four", "part number 1234"),
    # Runs of number words that are not codes stay words (review N3).
    ("steps one two three", "steps one two three"),
    ("cylinders one two three four", "cylinders one two three four"),
    ("torque the bolts one two three then four", "torque the bolts one two three then four"),
    ("P one two", "P one two"),
    ("A one two three four", "A one two three four"),
    ("P zero four two zero one", "P zero four two zero one"),
])
def test_normalize_heard(heard, normalized):
    assert spoken.normalize_heard(heard) == normalized


@pytest.mark.parametrize("text, values", [
    ("Warning: Support the car on stands.", False), ("is 103 newton meters.", True), ("Use a 19 socket.", True),
    ("Torque in two passes.", True), ("Code P0420.", True), ("Within ±5%.", True), ("Check again later.", False),
])
def test_which_segments_carry_values(text, values):
    assert spoken.carries_values(text) is values


# --- speech tickets ---------------------------------------------------------------------------------------------------

def _turn(text: str, outcome="answered", turn_id=None) -> Turn:
    return Turn(id=turn_id or uuid.uuid4(), conversation_id=uuid.uuid4(), created_at="2026-12-20T10:00:00Z",
                outcome=outcome, refusal_reason=None if outcome == "answered" else "unsupported", question_text="q",
                answer_text=text, text_available=True, evidence=[], feedback=None, simulated=True,
                resolved_question=None, delivery=None)


def _answered(compiled: words.Compiled, *, status="answered", turn: Turn | None | bool = True) -> TypedAnswer:
    if turn is True:
        turn = _turn(compiled.text, "answered" if status == "answered" else "refused")
    return TypedAnswer(QuestionReply(status=status, text=compiled.text, simulated=True, turn=turn or None),
                       compiled.segments)


def _binding(user=USER) -> tickets.Binding:
    return tickets.Binding(user=user, conversation=uuid.uuid4(), session=uuid.uuid4(), generation=3,
                           utterance=tickets.utterance("key-1"))


def _mint(answered: TypedAnswer, *, key=KEY, now=1_000_000.0, binding=None) -> str | None:
    return tickets.answer_ticket(key, answered, tickets.spoken_segments(answered.segments), binding or _binding(),
                                 now=now)


def _payload(ticket: str) -> dict:
    return json.loads(tickets.unb64url(ticket.split(".")[0]))


def test_a6_the_ticket_hashes_the_spoken_form_of_the_turns_text():
    shelf = Shelf()
    for compiled in (_compiled(shelf, TORQUE), _compiled(shelf, JOB),
                     words.compiled_refusal("unsupported", True, TORQUE)):
        answered = _answered(compiled, status="answered" if compiled.text.count("newton") or "Step" in compiled.text
                             else "unsupported")
        ticket = _mint(answered)
        payload = _payload(ticket)
        said = spoken.spoken_form(answered.reply.turn.answer_text)
        assert payload["spoken_sha256"] == hashlib.sha256(said.encode()).hexdigest()
        segments = tickets.spoken_segments(compiled.segments)
        assert payload["segments"] == [[s.kind, s.values, tickets.sha256(s.spoken)] for s in segments]
        assert payload["kind"] == "answer" and payload["turn"] == str(answered.reply.turn.id)
        assert payload["spoken_form"] == spoken.VERSION and payload["exp"] - payload["iat"] == tickets.LIFETIME_S
        assert tickets.verify(ticket, KEY.public, user=USER, ledger=tickets.NonceLedger(), now=1_000_001.0) == payload


def test_a_turnless_refusal_gets_a_refusal_ticket_and_an_answer_never_does():
    refusal = words.compiled_refusal("unverified", True, TORQUE)
    payload = _payload(_mint(_answered(refusal, status="unverified", turn=None)))
    assert (payload["kind"], payload["turn"], payload["status"]) == ("refusal", None, "unverified")
    answer = _compiled(Shelf())
    assert _mint(_answered(answer, turn=None)) is None  # an answer is spoken only as its recorded turn


def test_no_ticket_unless_the_spoken_text_is_the_turns_own():
    answer = _compiled(Shelf())
    other = _answered(answer, turn=_turn(answer.text + " Extra."))
    assert _mint(other) is None  # the turn's stored text is not the reply's
    wrong = TypedAnswer(_answered(answer).reply, (words.Segment("Simulated data.", "statement"),))
    assert _mint(wrong) is None  # segments that are not the text's
    empty = TypedAnswer(_answered(answer).reply, ())
    assert _mint(empty) is None


@pytest.mark.parametrize("source", ["Simulated data. The torque is 103 newton meters.", b"text", None, 3])
def test_a_ticket_is_never_made_from_a_string_or_a_bare_reply(source):
    with pytest.raises(TypeError):
        tickets.answer_ticket(KEY, source, (), _binding())
    reply = _answered(_compiled(Shelf())).reply
    with pytest.raises(TypeError):
        tickets.answer_ticket(KEY, reply, (), _binding())


def _resigned(ticket: str, key: Ed25519PrivateKey | None = None, **changes) -> str:
    """The ticket's payload with ``changes``, signed by ``key`` (another key: a forgery), or with the old signature."""
    body, signature = ticket.split(".")
    payload = {**_payload(ticket), **changes}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    new_signature = tickets.b64url(key.sign(raw)) if key else signature
    return f"{tickets.b64url(raw)}.{new_signature}"


def test_a8_forged_altered_expired_replayed_and_other_user_tickets_are_refused():
    answered = _answered(_compiled(Shelf()))
    now = 1_000_000.0
    ticket = _mint(answered, now=now)

    def refused(token, *, user=USER, at=now + 1, ledger=None, public=KEY.public):
        with pytest.raises(tickets.TicketRefused) as caught:
            tickets.verify(token, public, user=user, ledger=ledger or tickets.NonceLedger(), now=at)
        return caught.value.reason

    stranger = Ed25519PrivateKey.generate()
    assert refused(_resigned(ticket, stranger)) == "forged"  # signed by another key
    assert refused(ticket, public=tickets.SpeechKey.generate().public) == "forged"  # another server's key
    assert refused(_resigned(ticket, spoken_sha256="0" * 64)) == "forged"  # altered hash, old signature
    assert refused(_resigned(ticket, turn=str(uuid.uuid4()))) == "forged"  # altered turn
    assert refused(_resigned(ticket, user=str(OTHER))) == "forged"  # altered user
    body, signature = ticket.split(".")
    flipped = bytearray(tickets.unb64url(signature))
    flipped[0] ^= 1
    assert refused(f"{body}.{tickets.b64url(bytes(flipped))}") == "forged"
    assert refused(ticket, at=now + tickets.LIFETIME_S) == "expired"
    assert refused(ticket, at=now + 3600) == "expired"
    assert refused(ticket, user=OTHER) == "other_user"
    other = _mint(answered, binding=_binding(OTHER))
    assert refused(other) == "other_user"
    ledger = tickets.NonceLedger()
    tickets.verify(ticket, KEY.public, user=USER, ledger=ledger, now=now + 1)
    assert refused(ticket, ledger=ledger, at=now + 2) == "replayed"
    for malformed in ("", "abc", "a.b.c", "!!.??", f"{body}.", f".{signature}", f"{body}={signature}"):
        assert refused(malformed) in ("malformed", "forged")
    # Well signed by the server's own key, but not a ticket this version accepts.
    raw = KEY.private
    assert refused(_resigned(ticket, raw, kind="phrase")) == "unknown_kind"
    assert refused(_resigned(ticket, raw, exp=_payload(ticket)["iat"] + tickets.LIFETIME_S + 1)) == "malformed"
    assert refused(_resigned(ticket, raw, v=2)) == "malformed"
    del_nonce = {k: v for k, v in _payload(ticket).items() if k != "nonce"}
    unsigned = json.dumps(del_nonce, sort_keys=True, separators=(",", ":")).encode()
    assert refused(f"{tickets.b64url(unsigned)}.{tickets.b64url(raw.sign(unsigned))}") == "malformed"


def test_every_ticket_is_unique_and_the_ledger_forgets_only_expired_nonces():
    answered = _answered(_compiled(Shelf()))
    nonces = {_payload(_mint(answered))["nonce"] for _ in range(50)}
    assert len(nonces) == 50
    ledger = tickets.NonceLedger()
    ledger.consume("n", 100, 50)
    with pytest.raises(tickets.TicketRefused):
        ledger.consume("n", 100, 99)
    ledger.consume("n", 200, 101)  # its ticket had expired, so it could never be accepted again anyway


def _calls(name: str) -> list[str]:
    """Every call of ``name`` (a function or attribute) in the backend's code outside the tests, as ``path:line``."""
    found = []
    for path in sorted(BACKEND.rglob("*.py")):
        if "tests" in path.relative_to(BACKEND).parts or ".venv" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(), str(path))):
            if isinstance(node, ast.Call):
                called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
                if called == name:
                    found.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
    return found


def test_no_other_producer_of_answer_tickets():
    """M6: only the utterance handler makes an answer ticket, only from the answer transaction's result, and nothing else
    in the backend signs anything with an Ed25519 key."""
    assert [c.split(":")[0] for c in _calls("answer_ticket")] == ["api_v1/voice_sessions.py"]
    assert [c.split(":")[0] for c in _calls("_sign")] == ["voice/tickets.py"]
    assert [c.split(":")[0] for c in _calls("TypedAnswer")] == ["api_v1/questions.py"]
    signers = [c for c in _calls("sign") if not c.startswith("voice/tickets.py")]
    assert signers == []
    tree = ast.parse((BACKEND / "voice" / "tickets.py").read_text())
    signing = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
               and any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_sign" for n in ast.walk(node))}
    assert signing == {"answer_ticket"}
    users = [str(p.relative_to(BACKEND)) for p in BACKEND.rglob("*.py")
             if "tests" not in p.relative_to(BACKEND).parts and "Ed25519PrivateKey" in p.read_text()]
    assert users == ["voice/tickets.py"]


# --- the signing key setting ------------------------------------------------------------------------------------------

def test_the_signing_key_setting():
    seed = bytes(range(32))
    for encoded in (base64.b64encode(seed).decode(), base64.urlsafe_b64encode(seed).decode().rstrip("=")):
        key = settings.load_speech_key("production", True, {"CARVIS_SPEECH_SIGNING_KEY": encoded})
        assert key.public == Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
        assert not key.ephemeral and seed.hex() not in repr(key) and encoded not in repr(key)
    local = settings.load_speech_key("local", True, {})
    assert local.ephemeral and local.key_id != settings.load_speech_key("local", False, {}).key_id
    assert settings.load_speech_key("staging", False, {}) is None
    for environment in ("staging", "production"):
        with pytest.raises(settings.SpeechKeyConfigurationError, match="required"):
            settings.load_speech_key(environment, True, {"CARVIS_SPEECH_SIGNING_KEY": "  "})
    for environment in ("local", "staging", "production"):
        for bad in ("not base64!", base64.b64encode(b"short").decode(), base64.b64encode(bytes(33)).decode()):
            with pytest.raises(settings.SpeechKeyConfigurationError) as caught:
                settings.load_speech_key(environment, False, {"CARVIS_SPEECH_SIGNING_KEY": bad})
            assert bad not in str(caught.value)
