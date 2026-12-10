"""M2 B3b: NHTSA vPIC decoding (``garage.vpic``) against fakes. No test reaches the network.

The recorded fixture ``fixtures/vpic/decodevinvalues-doc-example.json`` is vPIC's response to the documentation's
own example request (``DecodeVinValues/5UXWX7C5*BA?format=json&modelyear=2011``), captured once on 2026-11-25. It is
public NHTSA reference data, not a customer vehicle.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
from pathlib import Path

import httpx
import pytest

from garage import vpic

SAMPLE = json.loads((Path(__file__).parent / "fixtures" / "vpic" / "decodevinvalues-doc-example.json").read_text())
SAMPLE_VIN = "5UXWX7C5*BA"
VIN = "1M8GDM9AXKP042788"


def body_for(vin: str = VIN, **fields) -> dict:
    result = {k: "" for k in SAMPLE["Results"][0]}
    result.update({"VIN": vin, "ErrorCode": "0", "ErrorText": "0 - VIN decoded clean."}, **fields)
    return {"Count": 1, "Message": "Results returned successfully.", "SearchCriteria": f"VIN(s): {vin}",
            "Results": [result]}


def decoder_for(handler, clock=None) -> vpic.VpicDecoder:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False, follow_redirects=False)
    return vpic.VpicDecoder(client, "https://vpic.example.test/api", **({"clock": clock} if clock else {}))


def decode(decoder, vin=VIN, year=None, user="u1"):
    return asyncio.run(decoder.decode(vin, year, user))


def json_handler(payload, status=200, seen=None):
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload)
    return handler


# --- mapping ---------------------------------------------------------------------------------------

def test_recorded_sample_maps_to_a_provisional_proposal():
    proposal = vpic.parse(json.dumps(SAMPLE).encode(), SAMPLE_VIN)
    assert (proposal.year, proposal.make, proposal.model) == (2011, "BMW", "X3")
    a = proposal.attributes
    assert a["trim"] == {"state": "known", "value": "xDrive35i"}
    assert a["drivetrain"] == {"state": "known", "value": "AWD/All-Wheel Drive"}
    assert a["engine"] == {"state": "known", "value": "3.0 L, 6 cyl"}
    assert a["production_plant"] == {"state": "known", "value": "MUNICH, GERMANY"}
    assert a["transmission"] == {"state": "unknown"}  # empty in the sample
    for name in ("market", "wheel_size", "production_date"):
        assert a[name] == {"state": "unknown"}  # deliberately never taken from vPIC
    assert proposal.warnings == [{"code": "6", "message": "The VIN is incomplete."}]


@pytest.mark.parametrize("placeholder", ["", "Not Applicable", "not applicable", "N/A", "Not Available", "  "])
def test_placeholders_are_unknown_never_known_or_not_applicable(placeholder):
    proposal = vpic.parse(json.dumps(body_for(Trim=placeholder, DriveType=placeholder, Make=placeholder)).encode(), VIN)
    assert proposal.attributes["trim"] == {"state": "unknown"}
    assert proposal.attributes["drivetrain"] == {"state": "unknown"}
    assert proposal.make is None
    assert all(v["state"] != "not_applicable" for v in proposal.attributes.values())


def test_zero_cylinders_and_displacement_are_unknown():
    proposal = vpic.parse(json.dumps(body_for(DisplacementL="0", EngineCylinders="0")).encode(), VIN)
    assert proposal.attributes["engine"] == {"state": "unknown"}


@pytest.mark.parametrize("year,expected", [("2019", 2019), ("", None), ("abc", None), ("1800", None)])
def test_model_year(year, expected):
    assert vpic.parse(json.dumps(body_for(ModelYear=year)).encode(), VIN).year == expected


@pytest.mark.parametrize("document", [
    {"Results": []},
    {"Results": [body_for()["Results"][0], body_for()["Results"][0]]},
    {"Results": ["not an object"]},
    {"Results": [{"VIN": VIN, "Make": 7}]},
    {"Count": 0},
    [],
])
def test_unexpected_result_shapes_are_unavailable(document):
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(json.dumps(document).encode(), VIN)


def test_a_result_missing_the_mapped_fields_is_refused():
    """Codex r1 F2: a bare {"VIN": ...} is not a decode."""
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(json.dumps({"Results": [{"VIN": VIN}]}).encode(), VIN)
    partial = body_for()
    del partial["Results"][0]["Make"]
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(json.dumps(partial).encode(), VIN)


def test_pathological_bodies_fail_closed():
    """Claude r1 N-2: deep nesting and non-ASCII digits never escape as a 500."""
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(b"[" * 100_000 + b"]" * 100_000, VIN)
    assert vpic.parse(json.dumps(body_for(ModelYear="\u00b2\u00b2")).encode(), VIN).year is None
    assert vpic.parse(json.dumps(body_for(ModelYear="\u0662\u0660\u0661\u0669")).encode(), VIN).year is None


@pytest.mark.parametrize("bad", ["BMW\ud800", "X\u0000"])
def test_unstorable_provider_text_is_unavailable(bad):
    """Round 5 (input class): provider text that cannot be stored or rendered is a 503, never a 500."""
    raw = json.dumps(body_for(Make=bad)).encode()  # json.dumps escapes surrogates; json.loads restores them
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(raw, VIN)


def test_warning_codes_are_short_ascii_digits_or_other():
    """Round 6 (C-4): a provider code that is not 1-4 ASCII digits is reported as "other"."""
    result = vpic.parse(json.dumps(body_for(ErrorCode="\u00b2,12345,\u0661,8")).encode(), VIN)
    assert [w["code"] for w in result.warnings] == ["other", "8"]  # de-duplicated (round 9)


@pytest.mark.parametrize("error_code,expected", [
    ("0", []),
    (" 0 ", []),
    ("", ["other"]),
    ("   ", ["other"]),
    ("0,0", ["other"]),
    (",", ["other"]),
    ("0,5", ["5"]),
    ("5,5,14,5", ["5", "14"]),
    ("x,y", ["other"]),
])
def test_only_a_sole_zero_error_code_is_clean(error_code, expected):
    """Round 9 (Codex F1, Claude N-H): anything but a sole "0" warns; codes are de-duplicated."""
    result = vpic.parse(json.dumps(body_for(ErrorCode=error_code)).encode(), VIN)
    assert [w["code"] for w in result.warnings] == expected


def test_a_flood_of_error_codes_is_unavailable_not_amplified():
    """Round 9 (Claude N-H): a malformed response with many codes is refused, never a multi-megabyte answer."""
    many = ",".join(str(n) for n in range(1, 10))
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(json.dumps(body_for(ErrorCode=many)).encode(), VIN)
    flood = ",".join(["5"] * 50_000)  # one distinct code repeated: de-duplicated to one warning
    assert [w["code"] for w in vpic.parse(json.dumps(body_for(ErrorCode=flood)).encode(), VIN).warnings] == ["5"]


def test_a_result_for_another_vin_is_refused():
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(json.dumps(body_for(vin="1HGCM82633A004352", Make="Honda")).encode(), VIN)


def test_malformed_json_is_unavailable():
    with pytest.raises(vpic.DecoderUnavailable):
        vpic.parse(b"<html>maintenance</html>", VIN)


def test_provider_error_text_is_never_passed_on():
    text = f"5 - VIN {VIN} has errors near {VIN[3:12]}"
    proposal = vpic.parse(json.dumps(body_for(ErrorCode="5,14,999", ErrorText=text)).encode(), VIN)
    assert [w["code"] for w in proposal.warnings] == ["5", "14", "999"]
    assert all(w["message"] == vpic.GENERIC_WARNING for w in proposal.warnings)
    rendered = json.dumps(proposal.warnings)
    assert VIN not in rendered and VIN[3:12] not in rendered


# --- transport ------------------------------------------------------------------------------------

def test_request_shape():
    seen = []
    decode(decoder_for(json_handler(body_for(), seen=seen)), year=2019)
    request = seen[0]
    assert request.method == "GET"
    assert str(request.url) == f"https://vpic.example.test/api/vehicles/DecodeVinValues/{VIN}?format=json&modelyear=2019"


@pytest.mark.parametrize("status", [403, 429, 500, 503, 301])
def test_non_200_is_unavailable(status):
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(json_handler(body_for(), status=status)))


def test_transport_error_is_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(handler))


def oversized_valid_body() -> bytes:
    """A well-formed result for VIN, padded past the cap: only the size limit can refuse it."""
    return json.dumps({**body_for(), "Padding": "x" * (vpic.MAX_RESPONSE_BYTES + 10)}).encode()


class Chunks(httpx.AsyncByteStream):
    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        for i in range(0, len(self.data), 8192):
            yield self.data[i:i + 8192]


def test_oversized_valid_body_is_accepted_only_below_the_cap():
    assert vpic.parse(oversized_valid_body(), VIN).make is None  # the padded body itself parses


def test_announced_oversized_body_is_refused():
    small = json.dumps(body_for()).encode()

    def handler(request):  # announces more than the cap; the body itself would decode fine
        return httpx.Response(200, headers={"content-length": str(vpic.MAX_RESPONSE_BYTES + 1)}, stream=Chunks(small))
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(handler))


def test_streamed_body_crossing_the_cap_is_refused():
    def handler(request):  # no length announced, valid JSON past the cap
        return httpx.Response(200, stream=Chunks(oversized_valid_body()))
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(handler))


def test_gzip_body_expanding_past_the_cap_is_refused():
    packed = gzip.compress(oversized_valid_body())

    def handler(request):
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=packed)
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(handler))


def test_slow_provider_times_out(monkeypatch):
    monkeypatch.setattr(vpic, "DEADLINE", 0.2)

    async def handler(request):
        await asyncio.sleep(2)
        return httpx.Response(200, json=body_for())
    with pytest.raises(vpic.DecoderUnavailable):
        decode(decoder_for(handler))


# --- limits ---------------------------------------------------------------------------------------

def test_per_user_and_global_rate_limits():
    now = [1000.0]
    decoder = decoder_for(json_handler(body_for()), clock=lambda: now[0])
    for i in range(vpic.USER_PER_MINUTE):
        now[0] += 0.2  # stay under the global 10/s
        decode(decoder, user="same")
    with pytest.raises(vpic.RateLimited):
        decode(decoder, user="same")
    decode(decoder, user="other")  # another user is not affected
    now[0] += 61
    decode(decoder, user="same")  # the window moved on
    burst = decoder_for(json_handler(body_for()), clock=lambda: 5000.0)
    for i in range(vpic.GLOBAL_PER_SECOND):
        decode(burst, user=f"u{i}")
    with pytest.raises(vpic.RateLimited):
        decode(burst, user="another")


def test_the_slot_wait_counts_against_the_overall_deadline(monkeypatch):
    """Codex r1 F4: waiting for a slot and the request share one deadline."""
    monkeypatch.setattr(vpic, "SLOT_WAIT", 0.2)
    monkeypatch.setattr(vpic, "DEADLINE", 0.3)

    async def scenario():
        gate = asyncio.Event()

        async def handler(request):
            if request.url.path.endswith("HOLD"):
                await gate.wait()
            else:
                await asyncio.sleep(0.25)
            return httpx.Response(200, json=body_for())
        decoder = decoder_for(handler)
        holders = [asyncio.create_task(decoder.decode("HOLD", None, f"h{i}")) for i in range(vpic.MAX_CONCURRENT - 1)]
        blocker = asyncio.create_task(decoder.decode("HOLD", None, "blocker"))
        await asyncio.sleep(0.02)
        loop = asyncio.get_running_loop()
        started = loop.time()
        late = asyncio.create_task(decoder.decode(VIN, None, "late"))
        await asyncio.sleep(0.15)
        blocker.cancel()  # a slot frees 0.15 s into the late request's wait
        try:
            await late
        except vpic.DecoderUnavailable:
            pass
        elapsed = loop.time() - started
        gate.set()
        for task in holders:
            try:
                await task
            except Exception:  # noqa: BLE001 - the holders' outcome does not matter here
                pass
        return elapsed
    assert asyncio.run(scenario()) < 0.3 + 0.05  # the whole decode stayed within DEADLINE


def test_busy_slots_refuse_instead_of_queueing(monkeypatch):
    monkeypatch.setattr(vpic, "SLOT_WAIT", 0.1)
    release = asyncio.Event()

    async def scenario():
        async def handler(request):
            await release.wait()
            return httpx.Response(200, json=body_for())
        decoder = decoder_for(handler)
        holders = [asyncio.create_task(decoder.decode(VIN, None, f"h{i}")) for i in range(vpic.MAX_CONCURRENT)]
        await asyncio.sleep(0.05)
        with pytest.raises(vpic.RateLimited):
            await decoder.decode(VIN, None, "late")
        release.set()
        await asyncio.gather(*holders)
    asyncio.run(scenario())


# --- privacy --------------------------------------------------------------------------------------

@pytest.mark.parametrize("handler_kind", ["ok", "error_status", "transport", "malformed"])
def test_the_vin_never_reaches_any_log_record(caplog, handler_kind):
    def handler(request):
        if handler_kind == "transport":
            raise httpx.ConnectError(f"cannot reach {request.url}", request=request)
        if handler_kind == "error_status":
            return httpx.Response(500, text=f"error for {VIN}")
        if handler_kind == "malformed":
            return httpx.Response(200, text=f"<p>{VIN}</p>")
        return httpx.Response(200, json=body_for())
    with caplog.at_level(logging.DEBUG):
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).addHandler(caplog.handler)  # propagation is off: watch them directly
        try:
            try:
                decode(decoder_for(handler))
            except vpic.DecoderUnavailable:
                pass
        finally:
            for name in ("httpx", "httpcore"):
                logging.getLogger(name).removeHandler(caplog.handler)
    text = "\n".join(r.getMessage() + repr(r.args) for r in caplog.records)
    assert VIN not in text and VIN[3:12] not in text


def test_http_loggers_are_quieted():
    decoder_for(json_handler(body_for()))
    for name in ("httpx", "httpcore"):
        logger = logging.getLogger(name)
        assert logger.level >= logging.WARNING and logger.propagate is False


# --- configuration: the VIN only ever goes to NHTSA (round 3) ---------------------------------------

@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize("url", ["https://unapproved.example/api", "https://vpic.nhtsa.dot.gov/api#tag",
                                 "https://vpic.nhtsa.dot.gov/api?x=1", "https://vpic.nhtsa.dot.gov:8443/api",
                                 "https://user:pw@vpic.nhtsa.dot.gov/api", "http://vpic.nhtsa.dot.gov/api",
                                 "https://vpic.nhtsa.dot.gov/other", "https://vpic.nhtsa.dot.gov.evil.example/api"])
def test_outside_local_only_the_nhtsa_url_is_accepted(environment, url):
    from settings import DecoderConfigurationError, load_decoder_settings

    with pytest.raises(DecoderConfigurationError):
        load_decoder_settings(environment, {"CARVIS_VIN_DECODER": "vpic", "CARVIS_VPIC_BASE_URL": url})


@pytest.mark.parametrize("url", ["https://vpic.nhtsa.dot.gov/api", "https://vpic.nhtsa.dot.gov/api/", None])
def test_the_nhtsa_url_is_accepted_outside_local(url):
    from settings import load_decoder_settings

    environ = {"CARVIS_VIN_DECODER": "vpic", **({"CARVIS_VPIC_BASE_URL": url} if url else {})}
    assert load_decoder_settings("production", environ).base_url.rstrip("/") == vpic.DEFAULT_BASE_URL


@pytest.mark.parametrize("url,accepted", [("http://127.0.0.1/vpic", True), ("https://fake.test/api", True),
                                          ("http://fake.test/api#x", False), ("http://fake.test/api?q=1", False),
                                          ("http://u:p@fake.test/api", False), ("http://fake.test:9000/api", False),
                                          ("ftp://fake.test/api", False)])
def test_local_test_servers_are_bounded_too(url, accepted):
    from settings import load_decoder_settings

    settings = load_decoder_settings("local", {"CARVIS_VIN_DECODER": "vpic", "CARVIS_VPIC_BASE_URL": url})
    assert (settings.kind == "vpic") is accepted  # local refuses by falling back to "none", never by booting wrong


def test_an_unknown_decoder_kind_refuses_boot_outside_local():
    from settings import DecoderConfigurationError, load_decoder_settings

    with pytest.raises(DecoderConfigurationError):
        load_decoder_settings("production", {"CARVIS_VIN_DECODER": "other"})
