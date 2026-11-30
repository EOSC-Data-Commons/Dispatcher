"""Catalogue of the VRE types this dispatcher can dispatch.

A crate selects its VRE implementation by the programming-language
identifier of its workflow (:meth:`app.vres.base_vre.VREFactory.__call__`),
so this list tells a client what it may legitimately ask for. Dummy
implementations are excluded — see :meth:`VREFactory.supported_types`.

The route carries no authentication: it exposes nothing but which VREs
this deployment implements, and a UI needs it before the user logs in.
"""

from fastapi import APIRouter

from app.vres.base_vre import vre_factory

router = APIRouter(tags=["vres"])


@router.get("/vres")
async def list_vres() -> dict:
    """Identifiers of the supported VREs, sorted."""
    return {"vres": vre_factory.supported_types()}
