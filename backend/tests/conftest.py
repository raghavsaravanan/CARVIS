"""Shared test setup.

``main`` captures ``CARVIS_DEFAULT_SHOP_ID`` at import (M2 A4), and the fixtures' Qdrant data uses
the local default shop. Pin it before any test module imports ``main`` so a developer's shell or
``backend/.env`` cannot change which shop the suite reads. Tests that exercise configuration set
and clear it themselves with monkeypatch or a fresh interpreter.
"""
import os

import pytest

os.environ["CARVIS_DEFAULT_SHOP_ID"] = "shop_demo"
# The legacy routes work only with CARVIS_ENV=local (legacy_containment); tests of other environments set or clear it.
os.environ["CARVIS_ENV"] = "local"
# No test may reach NHTSA vPIC: VIN decoding is off unless a test injects a fake decoder (M2 B3b).
os.environ["CARVIS_VIN_DECODER"] = "none"


@pytest.fixture(autouse=True)
def _no_live_vpic(monkeypatch):
    """Structural guard (M2 B3b): no test may build a vPIC decoder that could reach NHTSA. A decoder pointed at the
    real base URL must use an in-memory fake transport."""
    import httpx

    from garage import vpic

    original = vpic.VpicDecoder.__init__

    def guarded(self, client, base_url=vpic.DEFAULT_BASE_URL, *args, **kwargs):
        transport = getattr(client, "_transport", None)
        if base_url.rstrip("/") == vpic.DEFAULT_BASE_URL and not isinstance(transport, httpx.MockTransport):
            pytest.fail("a test built a vPIC decoder that could reach the live NHTSA service")
        original(self, client, base_url, *args, **kwargs)

    monkeypatch.setattr(vpic.VpicDecoder, "__init__", guarded)


@pytest.fixture(autouse=True)
def _no_live_vapi(monkeypatch):
    """Structural guard (M2 B5c): no test may build a Vapi client that could reach Vapi (D-9)."""
    import httpx

    from vapi import client as vapi

    original = vapi.VapiClient.__init__

    def guarded(self, client, *args, **kwargs):
        if not isinstance(getattr(client, "_transport", None), httpx.MockTransport):
            pytest.fail("a test built a Vapi client that could reach the live service")
        original(self, client, *args, **kwargs)

    monkeypatch.setattr(vapi.VapiClient, "__init__", guarded)
