"""GET /vres: the catalogue of VRE types a client may dispatch."""

import httpx
import pytest
from fastapi import FastAPI

from app.vres.base_vre import VRE, vre_factory
from app.routers.vres import router as vres_router
from vre_rocrate import (
    BINDER_PROGRAMMING_LANGUAGE,
    GALAXY_PROGRAMMING_LANGUAGE,
    JUPYTER_PROGRAMMING_LANGUAGE,
    MDDASH_PROGRAMMING_LANGUAGE,
    OSCAR_PROGRAMMING_LANGUAGE,
    RRP_PROGRAMMING_LANGUAGE,
    SCIENCEMESH_PROGRAMMING_LANGUAGE,
    SCIPION_PROGRAMMING_LANGUAGE,
    VIP_PROGRAMMING_LANGUAGE,
)

#: Every VRE this dispatcher really implements (a new one belongs here too).
SUPPORTED_VRES = {
    BINDER_PROGRAMMING_LANGUAGE,
    GALAXY_PROGRAMMING_LANGUAGE,
    JUPYTER_PROGRAMMING_LANGUAGE,
    MDDASH_PROGRAMMING_LANGUAGE,
    OSCAR_PROGRAMMING_LANGUAGE,
    RRP_PROGRAMMING_LANGUAGE,
    SCIENCEMESH_PROGRAMMING_LANGUAGE,
    VIP_PROGRAMMING_LANGUAGE,
}


@pytest.fixture
def app():
    app = FastAPI()
    app.include_router(vres_router)
    return app


async def _get(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.get("/vres")


@pytest.mark.asyncio
async def test_catalogue_needs_no_auth(app):
    """The catalogue answers without authentication — a UI reads it before
    the user logs in."""
    response = await _get(app)

    assert response.status_code == 200


@pytest.mark.asyncio
async def test_catalogue_is_sorted(app):
    """Stable order so a client can render the list without sorting."""
    vres = (await _get(app)).json()["vres"]

    assert vres == sorted(vres)


@pytest.mark.asyncio
async def test_catalogue_lists_all_supported_vres(app):
    """Exactly the implemented VREs, nothing more, nothing less."""
    vres = (await _get(app)).json()["vres"]

    assert set(vres) == SUPPORTED_VRES


@pytest.mark.asyncio
async def test_dummy_vres_are_hidden(app):
    """Scipion is a placeholder, so it is registered but not offered."""
    assert VRE.is_dummy is False
    assert SCIPION_PROGRAMMING_LANGUAGE in vre_factory.cls_table

    vres = (await _get(app)).json()["vres"]

    assert SCIPION_PROGRAMMING_LANGUAGE not in vres


@pytest.mark.asyncio
async def test_only_non_dummy_registrations_are_listed(app):
    """A class flags itself dummy; the endpoint reflects it immediately."""

    class DummyVRE(VRE):
        is_dummy = True

        def get_default_service(self):
            return "https://dummy.invalid"

        def post(self):
            return self.svc_url

    class RealVRE(VRE):
        def get_default_service(self):
            return "https://real.invalid"

        def post(self):
            return self.svc_url

    for lang, cls in (("dummy-lang", DummyVRE), ("real-lang", RealVRE)):
        vre_factory.register(lang, cls, "default-service")
    try:
        vres = (await _get(app)).json()["vres"]
    finally:
        for lang in ("dummy-lang", "real-lang"):
            vre_factory.cls_table.pop(lang, None)
            vre_factory.service_table.pop(lang, None)

    assert "real-lang" in vres
    assert "dummy-lang" not in vres
