"""``GET /v1/workspaces/{id}/integrations``: what CARVIS is connected to, for a workspace (M4-8c, ADR-0012;
contract: ``docs/architecture/05-api-v1.md``, "Integrations").

A fixed, read-only list. Nothing is contacted to build it and nothing claims a sync: the statuses are what V1 has
(``docs/architecture/15-m4-m5-roadmap.md``, the integrations row). Only two facts are read, both as ``carvis_app`` in the
caller's tenant transaction: the workspace's immutable ``synthetic`` marker (D-20) and whether it has a synthetic Brain
scope of its own.

- ``nhtsa_vpic``: ``available``. VIN decoding uses NHTSA's live public data, with no key.
- ``shop_system`` (Tekmetric): ``not_connected``. In a synthetic workspace its jobs are simulated (``simulated: true``).
- ``motor``: ``licence_required``.
- ``carvis_brain``: ``synthetic`` (Stage S, ``simulated: true``) in a synthetic workspace with a Brain scope, otherwise
  ``unavailable``.

Any member may read it, whatever its role; a workspace that is not the caller's, an unknown or malformed ID are one 404.
"""
from __future__ import annotations

import uuid
from typing import Literal

from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from api_v1.auth import Caller, current_caller, tenant
from api_v1.errors import NOT_FOUND, ApiError, ErrorEnvelope
from api_v1.routes import router
from api_v1.vehicles import UUID_PATTERN

# The caller's own membership (memberships_self), and whether the workspace has a Brain scope of its own
# (brain_scopes_read). A synthetic workspace's scope is synthetic (brain_scopes_workspace_fk).
WORKSPACE = ("SELECT w.synthetic, EXISTS (SELECT 1 FROM carvis.brain_scopes AS s WHERE s.workspace_id = w.id) AS brain "
             "FROM carvis.memberships AS m "
             "JOIN carvis.workspaces AS w ON w.id = m.workspace_id WHERE m.user_id = :u AND m.workspace_id = :ws")

_ERRORS = {401: {"model": ErrorEnvelope, "description": "Missing or unacceptable credentials"},
           404: {"model": ErrorEnvelope, "description": "Not one of the caller's workspaces (one answer)"},
           422: {"model": ErrorEnvelope, "description": "Invalid parameters"},
           500: {"model": ErrorEnvelope, "description": "Unexpected error"},
           503: {"model": ErrorEnvelope, "description": "Temporarily unavailable (retryable)"}}


class Integration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Literal["nhtsa_vpic", "shop_system", "motor", "carvis_brain"]
    status: Literal["available", "not_connected", "licence_required", "synthetic", "unavailable"]
    simulated: bool


class Integrations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Integration]


def integrations(synthetic: bool, brain: bool) -> Integrations:
    """The fixed list for a workspace with this marker and, or not, a synthetic Brain scope of its own."""
    return Integrations(items=[
        Integration(id="nhtsa_vpic", status="available", simulated=False),
        Integration(id="shop_system", status="not_connected", simulated=synthetic),
        Integration(id="motor", status="licence_required", simulated=False),
        Integration(id="carvis_brain", status="synthetic" if synthetic and brain else "unavailable",
                    simulated=synthetic and brain),
    ])


@router.get("/workspaces/{workspace_id}/integrations", response_model=Integrations, responses=_ERRORS,
            operation_id="list_integrations", summary="What CARVIS is connected to, for this workspace",
            description="A fixed, read-only list; no provider is contacted and nothing is synchronized. NHTSA vPIC is "
                        "`available`; the shop system (Tekmetric) is `not_connected` (`simulated` in a synthetic "
                        "workspace); MOTOR is `licence_required`; the CARVIS Brain is `synthetic` (Stage S) in a "
                        "synthetic workspace with its own Brain scope, otherwise `unavailable`. Any member may read it.")
async def list_integrations(workspace_id: str, request: Request,
                            caller: Caller = Depends(current_caller)) -> Integrations:
    if not UUID_PATTERN.fullmatch(workspace_id.lower()):
        raise ApiError(NOT_FOUND, "workspace_not_found")
    async with tenant(request, caller) as session:
        row = (await session.execute(text(WORKSPACE), {"u": caller.user.user_id,
                                                       "ws": uuid.UUID(workspace_id.lower())})).first()
    if row is None:
        raise ApiError(NOT_FOUND, "workspace_not_found")
    return integrations(row.synthetic is True, row.brain is True)
