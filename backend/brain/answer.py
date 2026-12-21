"""The answer transaction, Stage S only (M2 B7e; docs/architecture/13-evidence-protocol.md section 5).

One ``READ COMMITTED`` transaction as ``carvis_app``, the store's own tenant transaction (``_transaction``, with the turn
written by ``_release_in``, both private to this module and the store), reads the evidence and records the turn:

- A1: the clock starts; ``SET LOCAL`` timeouts of 2 s, 2 s and 4 s; the whole transaction is bounded by :data:`LIFETIME`.
- A2: the newest update must be an ``apply`` or a ``recover`` whose head is the pin (S0).
- A3: the conversation's vehicle and the records with their states, read in this transaction; evaluated and compiled (S1 to
  S10). The question is understood from the snapshot that this transaction reads.
- A4: the turn, its references (record, version, digest) and its event, inserted under the store's locks, which refuse a call
  that is no longer the conversation's active one; **then, as the last statement, A2 again.** If that fails nothing of the
  turn is kept and a ``brain_unavailable`` turn is recorded instead.
- A5: ``COMMIT``. A failure or an unknown result propagates, and the webhook says that it is unavailable.
- A6: :meth:`Clock.fresh` is asked by the webhook when it sends. After :data:`LIFETIME` seconds, by the monotonic or the
  wall clock, it sends ``brain_unavailable`` instead.

Refusals take the same way and are recorded as refused turns. A **repeat** of a tool call (section 5, "Repeats") runs the same
transaction for the stored question, takes the same row locks as a new turn, adds nothing, and keeps the stored text only if
the new evaluation cites the same records, versions and digests and compiles the same text. Otherwise the reply is the new
refusal, or ``unverified`` if it would be another answer.

Only a synthetic workspace is answered here (:func:`respond` returns ``None`` for any other, and version 2 then refuses it
with ``brain_unavailable`` in ``main._snapshot_lookup``; nothing else answers). Every
text is labelled "Simulated data." No follow-up topic and no offer is kept between turns yet: each question stands alone, and
a question back offers nothing that a "yes" would have to confirm.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from sqlalchemy import text as sql

from brain.compile import (UNAVAILABLE, Compiled, Segment, Uncompiled, compiled_answer, compiled_refusal,
                           compiled_unclear)
from brain.evaluate import CLARIFICATION, UNVERIFIED, VERIFIED, evaluate
from brain.questions import Question, Unclear, understand
from brain.scope import TooMany, Vehicle, read
from conversation_store.store import (CAPTURE, LAST_CHECK_FAILED, LOCK_CALL, LOCK_CONVERSATION,
                                      LOCK_VEHICLE, DurableConversationStore, EvidenceReference, Refused)
from db.context import WORKSPACES_KEY, ProvisionedUser

LIFETIME = 5.0  # seconds from A1 to the moment of sending (A6)
TIMEOUTS = ("SET LOCAL statement_timeout = '2s'", "SET LOCAL lock_timeout = '2s'",
            "SET LOCAL idle_in_transaction_session_timeout = '4s'")
NEWEST = "SELECT u.kind, u.head FROM carvis.brain_updates AS u ORDER BY u.number DESC LIMIT 1"
SYNTHETIC = "SELECT w.synthetic FROM carvis.workspaces AS w WHERE w.id = :wsid"
STORED_TURN = "SELECT t.id, t.question_text, t.answer_text FROM carvis.turns AS t WHERE t.call_id = :call AND t.tool_call_id = :key"
REFERENCES = ("SELECT r.evidence_id, r.state_version, r.digest FROM carvis.evidence_references AS r "
              "WHERE r.turn_id = :turn ORDER BY r.ordinal")
IN_FORCE = ("apply", "recover")
# The turn's outcome, by the outcome of the evaluation.
TURNS = {VERIFIED: "answered", CLARIFICATION: "clarification"}


@dataclass(frozen=True)
class Clock:
    """A1's moment, by both clocks."""
    monotonic: float
    wall: float

    @classmethod
    def start(cls) -> Clock:
        return cls(time.monotonic(), time.time())

    def fresh(self) -> bool:
        """A6: whether the reply may still be sent."""
        return time.monotonic() - self.monotonic <= LIFETIME and time.time() - self.wall <= LIFETIME


@dataclass(frozen=True)
class Reply:
    """``status``: ``answered`` or the refusal's outcome. ``text``: what is sent; ``None``: nothing, because the call is no
    longer the conversation's active one. ``kept``: the text is the stored turn's, which the webhook reads back.
    ``segments``: the compiler's segment metadata of ``text`` (VC-3; joined by single spaces they are ``text``), empty
    when there is no text."""
    status: str
    text: str | None
    clock: Clock
    kept: bool = False
    segments: tuple[Segment, ...] = ()


class _NotStageS(Exception):
    """Ends the transaction without a write: the workspace is not synthetic."""


async def _reached(step: str) -> None:
    """Where the steps of section 5 meet; the acceptance tests stop an answer here."""


async def respond(store: DurableConversationStore, user: ProvisionedUser, capture: Any, *, pin: str | None,
                  tool_call_id: str, query: str, repeat: bool, deadline: float | None = None) -> Reply | None:
    """The reply to one question of a synthetic workspace, committed; ``None`` for another workspace. A database failure,
    a timeout or a failed ``COMMIT`` propagates: nothing may then be sent."""
    clock = Clock.start()  # A1
    limit = asyncio.get_running_loop().time() + LIFETIME
    try:
        async with store._transaction(user, limit if deadline is None else min(deadline, limit)) as session:
            await _reached("A1")
            for statement in TIMEOUTS:
                await session.execute(sql(statement))
            if (await session.execute(sql(SYNTHETIC), {"wsid": capture.workspace_id})).scalar_one_or_none() is not True:
                raise _NotStageS
            work = _Turn(store, session, user, capture, pin, tool_call_id, clock)
            reply = await (work.repeat() if repeat else work.new(query))
            await _reached("A5")
    except _NotStageS:
        return None
    await _reached("A6")
    return reply


class _Turn:
    def __init__(self, store, session, user, capture, pin, tool_call_id, clock):
        self.store, self.session, self.user, self.capture = store, session, user, capture
        self.pin, self.key, self.clock = pin, tool_call_id, clock
        self.workspaces = sorted(session.info.get(WORKSPACES_KEY, frozenset()))

    async def pinned(self, *_: Any) -> bool:
        """A2: the newest update is in force and its head is the pin."""
        row = (await self.session.execute(sql(NEWEST))).first()
        return self.pin is not None and row is not None and row[0] in IN_FORCE and row[1] == self.pin

    async def config(self) -> dict | None:
        """A3: the snapshot's configuration, read here, only while the call is current."""
        row = (await self.session.execute(sql(CAPTURE), {
            "call": self.capture.call_id, "u": self.user.user_id, "ws": self.workspaces})).first()
        return row[7] if row is not None and row[4] == self.capture.snapshot_id else None

    def reply(self, status: str, said: Compiled | None, kept: bool = False) -> Reply:
        return Reply(status, None if said is None else said.text, self.clock, kept, () if said is None else said.segments)

    async def new(self, query: str) -> Reply:
        await _reached("A2")
        pinned = await self.pinned()
        if pinned:
            await _reached("A3")
            config = await self.config()
            if config is None:
                return self.reply(UNAVAILABLE, None)
            await _reached("A3 records")
            outcome, said, cited, _ = await _evaluated(self.session, self.capture.workspace_id, config, query)
        else:
            outcome, said, cited = UNAVAILABLE, compiled_refusal(UNAVAILABLE, True), ()
        await _reached("A4")
        done = await self.record(query, outcome, said.text, cited, self.pinned if pinned else None)
        if isinstance(done, Refused) and done.code == LAST_CHECK_FAILED:
            outcome, said = UNAVAILABLE, compiled_refusal(UNAVAILABLE, True)
            done = await self.record(query, outcome, said.text, (), None)
        if isinstance(done, Refused):
            return self.reply(outcome, None)
        if done.replayed:  # the same tool call, recorded at this moment by another request: not this evaluation
            return self.reply(UNAVAILABLE, compiled_refusal(UNAVAILABLE, True))
        return self.reply(_status(outcome), said, kept=True)

    async def record(self, query, outcome, said, cited, last):
        return await self.store._release_in(
            self.session, self.user, self.capture, tool_call_id=self.key, outcome=TURNS.get(outcome, "refused"),
            response={"tool": "lookup_spec", "status": _status(outcome), "source_grounded": outcome == VERIFIED,
                      "simulated": True},
            question_text=query, answer_text=said, refusal_reason=None if outcome == VERIFIED else outcome,
            latency_ms=round((time.monotonic() - self.clock.monotonic) * 1000), evidence=cited, last=last)

    async def repeat(self) -> Reply:
        """The same transaction for the stored question, under the locks of a new turn; it writes nothing."""
        c, params = self.capture, {"u": self.user.user_id, "ws": self.workspaces}
        # The locks of a new turn, in the global order, so that no switch or edit comes in between; whether the call is still
        # current is then read with the snapshot (``config``).
        await self.session.execute(sql(LOCK_VEHICLE), {"vehicle": c.vehicle_id, "wsid": c.workspace_id})
        await self.session.execute(sql(LOCK_CONVERSATION), {**params, "conversation": c.conversation_id})
        await self.session.execute(sql(LOCK_CALL), {"call": c.call_id, "conversation": c.conversation_id})
        stored = (await self.session.execute(sql(STORED_TURN), {"call": c.call_id, "key": self.key})).first()
        await _reached("A2")
        if stored is None or not await self.pinned():
            return self.reply(UNAVAILABLE, compiled_refusal(UNAVAILABLE, True))
        before = tuple(EvidenceReference(*row) for row in await self.session.execute(sql(REFERENCES), {"turn": stored[0]}))
        await _reached("A3")
        config = await self.config()
        if config is None:
            return self.reply(UNAVAILABLE, None)
        outcome, said, cited, question = await _evaluated(self.session, c.workspace_id, config, stored[1] or "")
        await _reached("A4")
        if not await self.pinned():
            return self.reply(UNAVAILABLE, compiled_refusal(UNAVAILABLE, True))
        if (cited, said.text) == (before, stored[2]):  # the same text: the stored one, with this compile's segments
            return self.reply(_status(outcome), said, kept=True)
        if outcome == VERIFIED:  # it would be another answer
            return self.reply(UNVERIFIED, compiled_refusal(UNVERIFIED, True, question))
        return self.reply(outcome, said)


def _status(outcome: str) -> str:
    return "answered" if outcome == VERIFIED else outcome


def car(config: dict) -> str:
    """The confirmed vehicle as the user knows it."""
    return " ".join(str(config[name]).strip() for name in ("year", "make", "model"))


async def _evaluated(session, workspace: UUID, config: dict, query: str
                     ) -> tuple[str, Compiled, tuple[EvidenceReference, ...], Question | None]:
    """S1 to S10: the outcome, its text (with its segments), the references of an answer, and the question as it was
    understood."""
    found = understand(query, config)
    if isinstance(found, Unclear):  # S1
        return CLARIFICATION, compiled_unclear(replace(found, offer=None), True), (), None
    try:
        scope = await read(session, workspace, found, Vehicle.of(config))
    except TooMany:  # S2
        return CLARIFICATION, compiled_refusal(CLARIFICATION, True, found, "narrow"), (), found
    verdict = evaluate(scope)
    question = scope.question
    if verdict.outcome != VERIFIED:
        return (verdict.outcome, compiled_refusal(verdict.outcome, True, question, verdict.detail, scope.operations), (),
                question)
    try:
        said = compiled_answer(scope, verdict, car(config), True)
    except Uncompiled:
        return UNVERIFIED, compiled_refusal(UNVERIFIED, True, question), (), question
    records = scope.records
    return VERIFIED, said, tuple(EvidenceReference(i, records[i].version, records[i].digest) for i in verdict.cited), question
