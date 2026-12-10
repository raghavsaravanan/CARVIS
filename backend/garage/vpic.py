"""NHTSA vPIC VIN decoding (M2 B3b; owner-approved API-first integration, 2026-11-25).

A decode is a **provisional proposal**: nothing here is persisted or cached. The client shows it, the technician
edits and confirms in-app, and only ``POST /v1/vehicles`` with the confirmed values persists anything.

Request: ``GET {base}/vehicles/DecodeVinValues/{vin}?format=json[&modelyear=]`` (vPIC "Decode VIN (flat format)").
Only full VINs that pass the North American rule (``garage.vin``) are sent.

Response handling, fail-closed (anything unexpected is ``DecoderUnavailable``, a 503 for the route):

- streamed, with an over-limit ``Content-Length`` refused and decoded bytes capped at 256 KiB before parsing;
- ``Results`` must be a list of exactly one object whose values are strings, and its ``VIN`` must equal the
  requested VIN (case-insensitively after trimming), so another vehicle's data is never proposed;
- empty fields and placeholder values (``Not Applicable``, ``N/A``, ``Not Available``; ``0`` cylinders or
  displacement) are **unknown**, never *not applicable*: NHTSA states that a missing value means it has no data;
- ``ErrorCode`` (comma-separated) becomes warnings with fixed messages; NHTSA's ``ErrorText`` is never passed on.
- market, wheel size and production date are always unknown: vPIC's ``DestinationMarket`` and per-axle wheel sizes
  do not match the garage's attributes, so the technician enters them (design decision, recorded).

Limits: 3 s connect and read timeouts within a 5 s overall deadline; at most 4 concurrent decodes (1 s to acquire a
slot); 10 decodes per second process-wide and 30 per minute per user (``RateLimited``, a 429).

Privacy: the VIN is sent only to NHTSA. It is never logged: the ``httpx`` and ``httpcore`` loggers are kept at
WARNING without propagation (httpx logs request URLs at INFO, and the VIN is in the path), and exceptions are
classified by type only, never by message.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import re
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Any

DEFAULT_BASE_URL = "https://vpic.nhtsa.dot.gov/api"
MAX_RESPONSE_BYTES = 256 * 1024
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 3.0
DEADLINE = 5.0
MAX_CONCURRENT = 4
SLOT_WAIT = 1.0
GLOBAL_PER_SECOND = 10
USER_PER_MINUTE = 30
ATTRIBUTES = ("trim", "engine", "transmission", "drivetrain", "wheel_size", "market", "production_date",
              "production_plant")
PLACEHOLDERS = {"", "not applicable", "n/a", "na", "not available", "unknown", "null", "none"}
ZERO_IS_UNKNOWN = {"DisplacementL", "EngineCylinders", "TransmissionSpeeds"}
# vPIC error codes with fixed, input-free messages. Only codes observed in a recorded vPIC response are named
# (6: "Incomplete VIN"); every other code gets the generic message rather than a guessed meaning.
WARNINGS = {"6": "The VIN is incomplete."}
# Every field the mapping reads must be present in the result; a result without them is not a decode.
REQUIRED_FIELDS = ("VIN", "ErrorCode", "Make", "Model", "ModelYear", "Trim", "DriveType", "DisplacementL",
                   "EngineCylinders", "EngineModel", "TransmissionStyle", "TransmissionSpeeds", "PlantCity",
                   "PlantCountry")
GENERIC_WARNING = "Some values could not be decoded."
MAX_WARNINGS = 8  # distinct codes passed on; vPIC reports a handful, so more means a malformed response


class DecoderUnavailable(Exception):
    """The provider could not produce a trustworthy result (timeout, error status, malformed or mismatched body)."""


class DecoderNotConfigured(Exception):
    """VIN decoding is turned off (``CARVIS_VIN_DECODER=none``)."""


class RateLimited(Exception):
    """A local limit refused the decode before any request was sent."""


@dataclass(frozen=True)
class Proposal:
    vin: str
    year: int | None
    make: str | None
    model: str | None
    attributes: dict[str, dict[str, str]]
    warnings: list[dict[str, str]]


def quiet_http_loggers() -> None:
    """httpx logs each request URL at INFO; the decode URL contains the VIN."""
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        logger.propagate = False


def _value(result: dict[str, str], name: str) -> str | None:
    raw = result.get(name, "")
    value = " ".join(raw.split())
    if value.lower() in PLACEHOLDERS:
        return None
    if name in ZERO_IS_UNKNOWN and value in ("0", "0.0"):
        return None
    return value[:100]


def _join(*parts: str | None) -> str | None:
    present = [p for p in parts if p]
    return ", ".join(present)[:100] if present else None


def _unknown() -> dict[str, str]:
    return {"state": "unknown"}


def _known(value: str | None) -> dict[str, str]:
    return {"state": "known", "value": value} if value else _unknown()


def _warnings(error_code: str) -> list[dict[str, str]]:
    """Only a sole "0" is clean (design section 5). Any other value warns: blank, repeated zeros and unknown codes
    included. A code is passed on only as 1-4 ASCII digits, otherwise "other" (str.isdigit admits other scripts);
    codes are de-duplicated in order and capped, never multiplied by a malformed response."""
    if error_code.strip() == "0":
        return []
    codes: list[str] = []
    for raw in error_code.split(","):
        code = raw.strip()
        if code == "0":
            continue
        code = code if re.fullmatch(r"[0-9]{1,4}", code) else "other"
        if code not in codes:
            codes.append(code)
    if not codes:
        codes = ["other"]  # blank, whitespace or only zeros: not the provider's clean signal
    if len(codes) > MAX_WARNINGS:
        raise DecoderUnavailable("unexpected_warnings")
    return [{"code": c, "message": WARNINGS.get(c, GENERIC_WARNING)} for c in codes]


def parse(body: bytes, requested_vin: str) -> Proposal:
    """Validate the vPIC body and map it to a proposal. Raises DecoderUnavailable on anything unexpected."""
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise DecoderUnavailable("malformed") from None
    results = document.get("Results") if isinstance(document, dict) else None
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        raise DecoderUnavailable("unexpected_results")
    result = results[0]
    if not all(isinstance(v, str) for v in result.values()):
        raise DecoderUnavailable("unexpected_types")
    try:  # every value must be storable and renderable text (no lone surrogate, no NUL)
        if any("\x00" in v for v in result.values()):
            raise DecoderUnavailable("unexpected_text")
        "".join(result.values()).encode("utf-8")
    except UnicodeEncodeError:
        raise DecoderUnavailable("unexpected_text") from None
    if any(name not in result for name in REQUIRED_FIELDS):
        raise DecoderUnavailable("missing_fields")
    if result.get("VIN", "").strip().upper() != requested_vin:
        raise DecoderUnavailable("vin_mismatch")
    displacement = _value(result, "DisplacementL")
    cylinders = _value(result, "EngineCylinders")
    speeds = _value(result, "TransmissionSpeeds")
    attributes = {name: _unknown() for name in ATTRIBUTES}
    attributes["trim"] = _known(_value(result, "Trim"))
    attributes["drivetrain"] = _known(_value(result, "DriveType"))
    attributes["engine"] = _known(_join(f"{displacement} L" if displacement else None,
                                        f"{cylinders} cyl" if cylinders else None, _value(result, "EngineModel")))
    attributes["transmission"] = _known(_join(_value(result, "TransmissionStyle"),
                                              f"{speeds}-speed" if speeds else None))
    attributes["production_plant"] = _known(_join(_value(result, "PlantCity"), _value(result, "PlantCountry")))
    year_text = _value(result, "ModelYear")
    year = int(year_text) if year_text and re.fullmatch(r"[0-9]{4}", year_text) and 1900 <= int(year_text) <= 2100 \
        else None
    warnings = _warnings(result.get("ErrorCode", ""))
    return Proposal(requested_vin, year, _value(result, "Make"), _value(result, "Model"), attributes, warnings)


@dataclass
class _Limits:
    global_times: deque = field(default_factory=deque)
    user_times: dict[Any, deque] = field(default_factory=dict)

    def admit(self, user: Any, now: float) -> bool:
        while self.global_times and now - self.global_times[0] >= 1.0:
            self.global_times.popleft()
        times = self.user_times.setdefault(user, deque())
        while times and now - times[0] >= 60.0:
            times.popleft()
        if len(self.global_times) >= GLOBAL_PER_SECOND or len(times) >= USER_PER_MINUTE:
            return False
        self.global_times.append(now)
        times.append(now)
        if len(self.user_times) > 10_000:  # bound memory: forget users idle for a minute
            for key in [k for k, v in self.user_times.items() if not v or now - v[-1] >= 60.0]:
                del self.user_times[key]
        return True


class VpicDecoder:
    """One per process (the ``/v1`` runtime). ``client`` is an ``httpx.AsyncClient`` the runtime owns."""

    def __init__(self, client, base_url: str = DEFAULT_BASE_URL, clock=time.monotonic):
        quiet_http_loggers()
        self.client = client
        self.base_url = base_url.rstrip("/")
        self.clock = clock
        self.slots = asyncio.Semaphore(MAX_CONCURRENT)
        self.limits = _Limits()

    async def decode(self, vin: str, model_year: int | None, user: Any) -> Proposal:
        if not self.limits.admit(user, self.clock()):
            raise RateLimited()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + DEADLINE  # one overall deadline: the slot wait counts against it
        try:
            await asyncio.wait_for(self.slots.acquire(), min(SLOT_WAIT, DEADLINE))
        except TimeoutError:
            raise RateLimited() from None
        try:
            async with asyncio.timeout_at(deadline):
                body = await self._fetch(vin, model_year)
        except TimeoutError:
            raise DecoderUnavailable("timeout") from None
        finally:
            self.slots.release()
        return parse(body, vin)

    async def _fetch(self, vin: str, model_year: int | None) -> bytes:
        import httpx

        params = {"format": "json"}
        if model_year is not None:
            params["modelyear"] = str(model_year)
        url = f"{self.base_url}/vehicles/DecodeVinValues/{vin}"
        timeout = httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)
        try:
            async with self.client.stream("GET", url, params=params, timeout=timeout,
                                          headers={"Accept": "application/json", "Accept-Encoding": "identity"}) \
                    as response:
                if response.status_code != 200:
                    raise DecoderUnavailable("status")
                announced = response.headers.get("content-length")
                if announced is not None and (not announced.isdigit() or int(announced) > MAX_RESPONSE_BYTES):
                    raise DecoderUnavailable("too_large")
                chunks, total = [], 0
                async for chunk in response.aiter_bytes():  # decoded (decompressed) bytes
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise DecoderUnavailable("too_large")
                    chunks.append(chunk)
                return b"".join(chunks)
        except DecoderUnavailable:
            raise
        except (httpx.HTTPError, OSError, zlib.error, gzip.BadGzipFile):
            raise DecoderUnavailable("transport") from None
