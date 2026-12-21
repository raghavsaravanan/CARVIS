"""The ``/v1`` error envelope (M2 B2c, ADR-0004; contract: ``docs/architecture/05-api-v1.md``).

Every error the application produces for a ``/v1`` path is
``{"error": {"code", "message", "request_id", "retryable"}}``. ``request_id`` is the response's ``X-Request-ID``
(B1). Messages are fixed per code: never exception text, token data or caller input. Legacy paths keep FastAPI's
own shapes, byte for byte.

Mechanisms:

- :func:`http_exception_handler` and :func:`validation_exception_handler` are the app-wide handlers for
  Starlette ``HTTPException`` (router 404/405 included) and ``RequestValidationError``; they answer with the
  envelope on ``/v1`` paths and delegate to FastAPI's defaults elsewhere.
- :class:`V1Route` is the ``/v1`` router's route class: body limited (A6) with envelope rejections; it converts
  :class:`ApiError` to the envelope, re-raises ``HTTPException`` and ``RequestValidationError`` to the handlers,
  and turns any other exception into a 500 (logged by type name only). An app-wide ``Exception`` handler is not
  used because Starlette installs it outside ``RequestIdMiddleware``.
- :class:`V1HeadersMiddleware` puts ``Cache-Control: no-store`` on every ``/v1`` response, redirects included, and
  ``Connection: close`` on any ``/v1`` response sent before an announced body was read to the end (A6).

Responses the ASGI server generates before the application runs (for example Uvicorn's plain-text 400 for a
malformed request) cannot carry the envelope, the request ID or ``no-store``.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Coroutine

from fastapi import Request, Response
from fastapi.exception_handlers import http_exception_handler as default_http_exception_handler
from fastapi.exception_handlers import request_validation_exception_handler as default_validation_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from log_config import log_event, register_values
from request_limits import BodyLimit, body_limited_route

logger = logging.getLogger("carvis.v1")

PREFIX = "/v1"
NO_STORE = "no-store"


@dataclass(frozen=True)
class ErrorCode:
    code: str
    status: int
    retryable: bool
    message: str


UNAUTHORIZED = ErrorCode("unauthorized", 401, False, "Authentication is required.")
FORBIDDEN = ErrorCode("forbidden", 403, False, "This action is not allowed.")
NOT_FOUND = ErrorCode("not_found", 404, False, "The requested resource was not found.")
METHOD_NOT_ALLOWED = ErrorCode("method_not_allowed", 405, False, "The method is not allowed for this resource.")
PAYLOAD_TOO_LARGE = ErrorCode("payload_too_large", 413, False, "The request body is too large.")
VALIDATION_FAILED = ErrorCode("validation_failed", 422, False, "The request is not valid.")
UNSUPPORTED_CLIENT = ErrorCode("unsupported_client", 426, False, "This app version is no longer supported.")
RATE_LIMITED = ErrorCode("rate_limited", 429, True, "Too many requests. Try again later.")
SERVER_ERROR = ErrorCode("server_error", 500, False, "An unexpected error occurred.")
SERVICE_UNAVAILABLE = ErrorCode("service_unavailable", 503, True, "The service is temporarily unavailable.")

CODES = (UNAUTHORIZED, FORBIDDEN, NOT_FOUND, METHOD_NOT_ALLOWED, PAYLOAD_TOO_LARGE, VALIDATION_FAILED,
         UNSUPPORTED_CLIENT, RATE_LIMITED, SERVER_ERROR, SERVICE_UNAVAILABLE)

# Domain codes (M2 B3b). Messages are fixed; ``details`` (additive, ADR-0004) never carries caller input.
VIN_INVALID = ErrorCode("vin_invalid", 422, False, "The VIN is not valid.")
VEHICLE_VIN_EXISTS = ErrorCode("vehicle_vin_exists", 409, False, "A vehicle with this VIN already exists.")
VEHICLE_ARCHIVED_VIN = ErrorCode("vehicle_archived_vin", 409, False,
                                 "An archived vehicle has this VIN. Restore it instead.")
VEHICLE_ARCHIVED = ErrorCode("vehicle_archived", 409, False, "The vehicle is archived.")
VEHICLE_NOT_ARCHIVED = ErrorCode("vehicle_not_archived", 409, False, "The vehicle is not archived.")
VEHICLE_VERSION_CONFLICT = ErrorCode("vehicle_version_conflict", 409, False,
                                     "The vehicle has changed. Reload it and try again.")
IDEMPOTENCY_KEY_REUSED = ErrorCode("idempotency_key_reused", 422, False,
                                   "This Idempotency-Key was already used for a different request.")
DECODER_UNAVAILABLE = ErrorCode("decoder_unavailable", 503, True,
                                "VIN decoding is temporarily unavailable. Enter the vehicle manually.")
DECODER_NOT_CONFIGURED = ErrorCode("decoder_unavailable", 503, False,
                                   "VIN decoding is not available. Enter the vehicle manually.")
FEEDBACK_EXISTS = ErrorCode("feedback_exists", 409, False, "Feedback already exists for this answer.")  # M2 B6b
FEEDBACK_COMMENT_DISABLED = ErrorCode("feedback_comment_disabled", 422, False,
                                      "Comments are turned off. Send the feedback without one.")  # M2 B8b
# M2 B5b
SNAPSHOT_STALE = ErrorCode("snapshot_stale", 409, False, "The vehicle has changed. Confirm it again.")
CONVERSATION_CONFLICT = ErrorCode("conversation_conflict", 409, False,
                                  "Another conversation is still open and could not be ended.")
# M2 B5c
CONVERSATION_ENDED = ErrorCode("conversation_ended", 409, False, "The conversation has ended.")
STALE_GENERATION = ErrorCode("stale_generation", 409, False, "This call is over. Start a new one.")
BIND_CONFLICT = ErrorCode("bind_conflict", 409, False, "This call cannot be connected.")
BIND_UNVERIFIED = ErrorCode("bind_unverified", 403, True, "The call could not be confirmed. Try again.")
# M2 B8c
SHOP_NEEDS_OWNER = ErrorCode("shop_needs_owner", 409, False,
                             "You are the only owner of a shop that others use. Make one of them an owner first.")
ACCOUNT_DELETION_STARTED = ErrorCode("account_deletion_started", 409, False,
                                     "The account can no longer be restored.")
# M4-5
CALL_IN_PROGRESS = ErrorCode("call_in_progress", 409, False,
                             "A call is connecting or has stopped answering. End it, then ask again.")
ANSWERS_UNAVAILABLE = ErrorCode("answers_unavailable", 409, False,
                                "Answers are not available in this workspace yet.")
# M4-8a
JOB_VERSION_CONFLICT = ErrorCode("job_version_conflict", 409, False, "The job has changed. Reload it and try again.")
JOB_STATE_CONFLICT = ErrorCode("job_state_conflict", 409, False, "The job's status does not allow this.")
SNAPSHOT_MISMATCH = ErrorCode("snapshot_mismatch", 409, False, "This confirmation is not of the job's vehicle.")
ASSIGNEE_INVALID = ErrorCode("assignee_invalid", 422, False, "The assignee is not an active member of this shop.")
# M4-8b
DEMONSTRATION_LIMIT = ErrorCode("demonstration_limit", 409, False,
                                "You already have three simulated shops. Use one of them.")
INVITATION_UNAVAILABLE = ErrorCode("invitation_unavailable", 409, False,
                                   "This invitation can no longer be used. Ask for a new one.")
ALREADY_MEMBER = ErrorCode("already_member", 409, False, "You are already a member of this shop.")
WARNING_TRANSITION = ErrorCode("warning_transition", 409, False,  # VC-4a
                               "The warning's state cannot change this way.")
DOMAIN_CODES = (VIN_INVALID, VEHICLE_VIN_EXISTS, VEHICLE_ARCHIVED_VIN, VEHICLE_ARCHIVED, VEHICLE_NOT_ARCHIVED,
                VEHICLE_VERSION_CONFLICT, IDEMPOTENCY_KEY_REUSED, DECODER_UNAVAILABLE, FEEDBACK_EXISTS,
                SNAPSHOT_STALE, CONVERSATION_CONFLICT, CONVERSATION_ENDED, STALE_GENERATION, BIND_CONFLICT,
                BIND_UNVERIFIED, FEEDBACK_COMMENT_DISABLED, SHOP_NEEDS_OWNER, ACCOUNT_DELETION_STARTED,
                CALL_IN_PROGRESS, ANSWERS_UNAVAILABLE, JOB_VERSION_CONFLICT, JOB_STATE_CONFLICT, SNAPSHOT_MISMATCH,
                ASSIGNEE_INVALID, DEMONSTRATION_LIMIT, INVITATION_UNAVAILABLE, ALREADY_MEMBER, WARNING_TRANSITION)
_BY_STATUS = {code.status: code for code in CODES}

# Reason codes are for logs only, never for the response body.
REASONS = ("v1_not_started", "auth_unconfigured", "database_unconfigured", "missing_credentials",
           "invalid_credentials", "token_rejected", "auth_unavailable", "login_unsafe", "database_unavailable",
           "request_deadline", "inactive_user", "invalid_parameter", "unhandled_error",
           # M2 B3b
           "workspace_not_member", "vehicle_not_found", "vin_invalid", "vin_conflict", "vehicle_archived",
           "vehicle_not_archived", "version_conflict", "idempotency_key_reused", "invalid_attributes",
           "decoder_unavailable", "decoder_not_configured", "decode_rate_limited",
           # M2 B6a
           "conversation_not_found", "turn_not_found",
           # M2 B6b
           "feedback_exists",
           # M2 B5b
           "snapshot_not_found", "snapshot_stale", "conversation_conflict", "conversation_rate_limited",
           # M2 B5c
           "ingress_not_v2", "conversation_ended", "call_not_found", "stale_generation", "bind_conflict",
           "bind_unverified", "bind_rate_limited",
           # M2 B8b
           "feedback_comment_disabled",
           # M2 B8d
           "export_rate_limited", "export_busy", "export_failed",
           # M2 B8c
           "shop_needs_owner", "account_deletion_started", "account_rate_limited", "workspace_not_found", "not_owner",
           "member_not_found",
           # M4-5
           "question_rate_limited", "call_in_progress", "answers_unavailable", "call_changed", "answer_expired",
           "question_on_ended_call",
           # M4-8a
           "job_not_found", "observation_not_found", "not_manager", "not_assignee", "job_state_conflict",
           "snapshot_mismatch", "assignee_invalid", "job_rate_limited",
           # M4-8b
           "demonstration_limit", "shop_rate_limited", "invitation_not_found", "invitation_unavailable",
           "already_member", "fixture_shop",
           # VC-2
           "voice_sessions_off", "session_not_found", "utterance_rate_limited",
           # VC-3
           "speech_key_missing",
           # VC-4a
           "warning_transition")
register_values("reason", REASONS)


class ApiError(Exception):
    """An error a ``/v1`` route or dependency raises deliberately; ``reason`` is logged, never sent."""

    def __init__(self, error: ErrorCode, reason: str, headers: dict[str, str] | None = None,
                 details: dict[str, str] | None = None) -> None:
        super().__init__(reason)
        self.error = error
        self.reason = reason
        self.headers = headers or {}
        self.details = details  # server-chosen values only (an ID, a reason code), never caller input


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    retryable: bool
    details: dict[str, str] | None = None  # additive (B3b): present only for codes that document it


class ErrorEnvelope(BaseModel):
    error: ErrorBody


def is_v1_path(path: str) -> bool:
    return path == PREFIX or path.startswith(PREFIX + "/")


def request_id_of(request: Request) -> str:
    """The request's B1 ID (set by ``RequestIdMiddleware``); a fresh one only if the middleware did not run."""
    value = request.scope.get("state", {}).get("request_id")
    return value if isinstance(value, str) and value else uuid.uuid4().hex


def code_for_status(status: int) -> ErrorCode:
    if status in _BY_STATUS:
        return _BY_STATUS[status]
    if 400 <= status < 500:
        return ErrorCode(VALIDATION_FAILED.code, status, False, VALIDATION_FAILED.message)
    return ErrorCode(SERVER_ERROR.code, status, False, SERVER_ERROR.message)


def envelope_response(request: Request, error: ErrorCode, headers: dict[str, str] | None = None,
                      details: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": {"code": error.code, "message": error.message, "request_id": request_id_of(request),
                      "retryable": error.retryable}}
    if details:
        body["error"]["details"] = dict(details)
    return JSONResponse(body, status_code=error.status, headers={**(headers or {}), "cache-control": NO_STORE})


async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> Response:
    if not is_v1_path(request.url.path):
        return await default_http_exception_handler(request, exc)
    return envelope_response(request, code_for_status(exc.status_code), dict(exc.headers or {}))


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> Response:
    if not is_v1_path(request.url.path):
        return await default_validation_handler(request, exc)
    return envelope_response(request, VALIDATION_FAILED)  # never echoes the input


def _rejection(status: int, detail: str, request: Request, headers: dict[str, str]) -> Response:
    return envelope_response(request, code_for_status(status), headers)


def v1_route_class(limits: dict[str, BodyLimit], default: BodyLimit):
    """The ``/v1`` route class: A6 body limits with envelope rejections, and the exception precedence above."""
    base = body_limited_route(limits, default, rejection=_rejection)

    class V1Route(base):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def enveloped(request: Request) -> Response:
                try:
                    return await handler(request)
                except ApiError as exc:
                    log_event(logger, logging.INFO, "v1_request_refused", code=exc.error.code, reason=exc.reason)
                    return envelope_response(request, exc.error, exc.headers, exc.details)
                except (StarletteHTTPException, RequestValidationError):
                    raise
                except Exception as exc:  # noqa: BLE001 - any other failure is a generic 500, type name only
                    log_event(logger, logging.ERROR, "v1_unhandled_error", code=SERVER_ERROR.code,
                              reason="unhandled_error", error=type(exc).__name__)
                    return envelope_response(request, SERVER_ERROR)

            return enveloped

    return V1Route


def _announces_body(scope: dict) -> bool:
    """A6's rule on the raw headers: a non-zero (or malformed) ``Content-Length``, or chunked encoding."""
    for name, value in scope.get("headers", []):
        name = name.lower()
        if name == b"content-length" and value.strip() not in (b"0",):
            return True
        if name == b"transfer-encoding" and b"chunked" in value.lower():
            return True
    return False


class V1HeadersMiddleware:
    """Pure ASGI, on every response to a ``/v1`` path (redirects, 404/405 and every error included):

    - ``Cache-Control: no-store``;
    - ``Connection: close`` when the request announced a body that was not read to the end before the response
      started (A6: the server must not drain an unread body on keep-alive). This one layer covers every way a
      ``/v1`` response can be produced, so no route class or handler has to repeat it.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not is_v1_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        unread = _announces_body(scope)

        async def tracked_receive() -> dict:
            nonlocal unread
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body", False):
                unread = False
            return message

        async def send_v1_headers(message: dict) -> None:
            if message["type"] == "http.response.start":
                drop = {b"cache-control", b"connection"} if unread else {b"cache-control"}
                headers = [(name, value) for name, value in message.get("headers", []) if name.lower() not in drop]
                headers.append((b"cache-control", NO_STORE.encode("ascii")))
                if unread:
                    headers.append((b"connection", b"close"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, tracked_receive, send_v1_headers)


def install(app) -> None:
    """Install the ``/v1``-scoped handlers and the header middleware on ``app``."""
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_middleware(V1HeadersMiddleware)
