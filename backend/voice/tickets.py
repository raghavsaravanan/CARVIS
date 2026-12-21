"""Signed speech tickets (ADR-0013 M6; VC-3): the only way a protected text reaches a voice.

A ticket is ``base64url(payload) "." base64url(signature)`` without padding. The payload is canonical JSON (sorted keys, no
spaces, ASCII), signed with Ed25519, so the app verifies it with the public key before it speaks, and a server that renders
speech later (``POST /v1/speech``, VC-11) verifies it with :func:`verify`. The payload binds:

- ``kind``: ``answer`` (a recorded turn's text: an answer or a refusal) or ``refusal`` (a refusal of the Brain's that is
  no turn's text: a repeat whose evaluation changed, protocol 13 §5);
- ``user``, ``conversation``, ``session`` and ``generation``: whose speech it is, in which voice session and call
  generation (A13: a ticket of another generation is never spoken as current);
- ``turn``: the recorded turn whose text it is (``answer``; for ``refusal`` the turn is null), and ``utterance``: the
  SHA-256 of the app's ``Idempotency-Key`` for the utterance it answers;
- ``status``: ``answered`` or the refusal's reason;
- ``spoken_form`` (the version of :mod:`voice.spoken`), ``spoken_sha256`` (the SHA-256 of the spoken text) and ``segments``:
  for each compiler segment, in order, ``[kind, values, sha256 of its spoken form]``; the spoken text is the segments'
  spoken forms joined by single spaces;
- ``iat`` and ``exp`` (at most :data:`LIFETIME_S` later), and a random ``nonce``: a ticket is single use.

**One producer of answer tickets.** :func:`answer_ticket` is the only function that signs a ticket, and it takes only the
typed transaction's result (``api_v1.questions.TypedAnswer``, which only ``answer_turn`` builds, after ``brain.answer.respond``
returned), never a string. Only the utterance handler calls it (``api_v1.voice_sessions``); a test enforces both.

Phrase and action read-back tickets (M6's other kinds) are not made yet: reviewed phrases carry no ticket in VC-3, and the
app speaks only verified ``answer``/``refusal`` tickets and its own bundled phrases.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from voice import spoken

FORMAT = 1
ALGORITHM = "Ed25519"
LIFETIME_S = 60
ANSWER, REFUSAL = "answer", "refusal"
KINDS = (ANSWER, REFUSAL)


class SpeechKeyError(ValueError):
    """The signing key setting is not a key. Names nothing of the value."""


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    if not isinstance(text, str) or any(c not in _B64URL for c in text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


_B64URL = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SpeechKey:
    """The server's signing key. ``ephemeral``: generated at boot (local only); every restart makes a new one."""
    private: Ed25519PrivateKey = field(repr=False)
    ephemeral: bool = False

    @classmethod
    def generate(cls) -> SpeechKey:
        return cls(Ed25519PrivateKey.generate(), ephemeral=True)

    @classmethod
    def from_setting(cls, value: str) -> SpeechKey:
        """The 32-byte Ed25519 seed, base64 (standard or URL alphabet, padding optional)."""
        text = value.strip()
        try:
            raw = base64.b64decode(text.replace("-", "+").replace("_", "/") + "=" * (-len(text) % 4), validate=True)
        except (binascii.Error, ValueError):
            raise SpeechKeyError("not base64") from None
        if len(raw) != 32:
            raise SpeechKeyError("not a 32-byte Ed25519 seed")
        return cls(Ed25519PrivateKey.from_private_bytes(raw))

    @property
    def public(self) -> bytes:
        return self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.public).hexdigest()[:16]


@dataclass(frozen=True)
class SpokenSegment:
    """A compiler segment as it is read: its spoken form, its kind, and whether it carries a value (a number, a unit, a
    symbol or a code), so that a duck over it means reading it again from its start."""
    spoken: str
    kind: str
    values: bool


def spoken_segments(segments) -> tuple[SpokenSegment, ...]:
    """The compiler's segments (``brain.compile.Segment``) as they are read."""
    return tuple(SpokenSegment(spoken.spoken_form(s.text), s.kind, spoken.carries_values(s.text)) for s in segments)


def spoken_text(segments: tuple[SpokenSegment, ...]) -> str:
    return " ".join(s.spoken for s in segments)


@dataclass(frozen=True)
class Binding:
    """Whose speech: from the authenticated caller and the session row, never from the request body."""
    user: UUID
    conversation: UUID
    session: UUID
    generation: int
    utterance: str  # sha256 of the client's Idempotency-Key


def utterance(key: str) -> str:
    return sha256(key)


def _sign(key: SpeechKey, payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return f"{b64url(body)}.{b64url(key.private.sign(body))}"


def answer_ticket(key: SpeechKey, answered: Any, segments: tuple[SpokenSegment, ...], binding: Binding, *,
                  now: float | None = None) -> str | None:
    """The ticket of the typed transaction's result (``api_v1.questions.TypedAnswer``), or ``None`` when its text may not
    be spoken as a protected text: an answer without its recorded turn, or a turn whose stored text is not the reply's.
    ``segments`` are :func:`spoken_segments` of the result's own compiler segments; they must join to the spoken form of the
    reply's text (A6), or nothing is signed."""
    from api_v1.questions import TypedAnswer  # the route module imports this one

    if type(answered) is not TypedAnswer:
        raise TypeError("an answer ticket is made only from the answer transaction's result")
    reply = answered.reply
    turn = reply.turn
    if turn is not None and turn.answer_text != reply.text:
        return None
    if turn is None and reply.status == "answered":
        return None  # an answer is spoken only as its recorded turn
    said = spoken_text(segments)
    if not segments or said != spoken.spoken_form(reply.text):
        return None
    issued = int(time.time() if now is None else now)
    return _sign(key, {
        "v": FORMAT, "kid": key.key_id, "kind": ANSWER if turn is not None else REFUSAL, "status": reply.status,
        "user": str(binding.user), "conversation": str(binding.conversation), "session": str(binding.session),
        "generation": binding.generation, "turn": str(turn.id) if turn is not None else None,
        "utterance": binding.utterance, "spoken_form": spoken.VERSION, "spoken_sha256": sha256(said),
        "segments": [[s.kind, s.values, sha256(s.spoken)] for s in segments],
        "iat": issued, "exp": issued + LIFETIME_S, "nonce": secrets.token_hex(16)})


class TicketRefused(Exception):
    """``reason``: ``malformed``, ``forged``, ``unknown_kind``, ``expired``, ``other_user`` or ``replayed``."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class NonceLedger:
    """The nonces already used, until their tickets expire: a ticket is single use."""

    def __init__(self) -> None:
        self._seen: dict[str, int] = {}

    def consume(self, nonce: str, exp: int, now: float) -> None:
        self._seen = {n: e for n, e in self._seen.items() if e >= now}
        if nonce in self._seen:
            raise TicketRefused("replayed")
        self._seen[nonce] = exp


def verify(ticket: str, public: bytes, *, user: UUID, ledger: NonceLedger, now: float | None = None) -> dict[str, Any]:
    """The payload of a valid ticket for ``user``, consumed; otherwise :class:`TicketRefused`. The checks run in this
    order: shape, signature, kind and lifetime, expiry, user, single use."""
    now = time.time() if now is None else now
    try:
        body_text, signature_text = ticket.split(".")
        body, signature = unb64url(body_text), unb64url(signature_text)
    except (AttributeError, ValueError):
        raise TicketRefused("malformed") from None
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(signature, body)
    except (InvalidSignature, ValueError):
        raise TicketRefused("forged") from None
    try:
        payload = json.loads(body)
        exp, iat = payload["exp"], payload["iat"]
        valid = (payload["v"] == FORMAT and isinstance(exp, int) and isinstance(iat, int)
                 and 0 < exp - iat <= LIFETIME_S and isinstance(payload["nonce"], str))
    except (ValueError, KeyError, TypeError):
        raise TicketRefused("malformed") from None
    if not valid:
        raise TicketRefused("malformed")
    if payload.get("kind") not in KINDS:
        raise TicketRefused("unknown_kind")
    if now >= exp:
        raise TicketRefused("expired")
    if payload.get("user") != str(user):
        raise TicketRefused("other_user")
    ledger.consume(payload["nonce"], exp, now)
    return payload
