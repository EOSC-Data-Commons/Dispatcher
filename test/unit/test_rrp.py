"""Test RRP VRE (async, bounded poll loops, httpx via the shared client)."""

import asyncio
import json
import logging

import pytest

from app.constants import RRP_DEFAULT_SERVICE
from app.exceptions import (
    ExternalServiceError,
    InvalidResponseError,
    MissingRRPParameters,
)
from app.config import settings
from app.status_store import InMemoryStatusStore
from app.vres.base_vre import vre_factory
from app.vres.rrp import VRERRP
from vre_rocrate import (
    DatasetHandle,
    DatasetReference,
    FileInput,
    FileReference,
    FormalParameter,
    LaunchInput,
    RocrateBuilder,
    RRP_PROGRAMMING_LANGUAGE,
    SlotDefinition,
    ToolMeta,
    VRELaunchRequest,
    VREPayload,
    VREPayloadBuilder,
    WorkflowDescriptor,
)

RRP_BACKEND = "https://rrp-eosc.example.org"
RRP_PROJECT_API_URL = f"{RRP_BACKEND}/external/dispatcher/v1/projects/123"
RRP_PROJECT_UI_URL = f"{RRP_BACKEND}/projects/abc-123"
RRP_EXECUTION_URL = f"{RRP_BACKEND}/external/dispatcher/v1/executions/1"
RRP_DOCKER_IMAGE = "reproducibleresearchplatform/rrp-eosc:cell-doubling-time_1.0.1"
RRP_REPOSITORY_URL = (
    "https://gitlab.ethz.ch/Reproducible-Research-Platform/tools/Cell-Doubling-Time"
)

FILE_0_URL = "https://zenodo.org/records/20507550/files/image_0.tif"
FILE_1_URL = "https://zenodo.org/records/20507550/files/raw%2Fimage_1.tif"

DATASET_URL = "https://doi.org/10.5281/zenodo.20507550"

PROJECTS_URL = f"{RRP_BACKEND}/external/dispatcher/v1/projects"
DATA_READY = {
    "creationStatus": "Ready",
    "dataStatus": {
        "image_0.tif": {"status": "Available"},
        "image_1.tif": {"status": "Available"},
    },
}


class StagedStatusStore(InMemoryStatusStore):
    """In-memory store that remembers every stage the VRE reported."""

    def __init__(self) -> None:
        super().__init__()
        self.stages: list[str] = []

    async def update(self, task_id, **fields):
        stage = fields.get("stage")
        if stage:
            self.stages.append(stage)
        return await super().update(task_id, **fields)


def _rrp_payload(
    with_dataset=True,
    with_files=True,
    docker_image=RRP_DOCKER_IMAGE,
    workflow_url=RRP_REPOSITORY_URL,
    dataset_url=DATASET_URL,
):
    """Crate of an RRP tool: workflow with a docker image, its repository URL
    and two files bound to input slots, all from one zenodo dataset."""
    files: list[FileReference] = []
    inputs: list[FormalParameter] = []
    if with_files:
        files = [
            FileReference(id=FILE_0_URL, name="image_0.tif", url=FILE_0_URL),
            FileReference(
                id=FILE_1_URL, name="__ROOT__/raw/image_1.tif", url=FILE_1_URL
            ),
        ]
        inputs = [
            FormalParameter(
                id="#input-image_0.tif",
                name="Image 0 (TIF)",
                default_value={"@id": FILE_0_URL},
            ),
            FormalParameter(
                id="#input-image_1.tif",
                name="Image 1 (TIF)",
                default_value={"@id": FILE_1_URL},
            ),
        ]
    return VREPayload(
        vre_type=RRP_PROGRAMMING_LANGUAGE,
        programming_language=RRP_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(
            id=workflow_url or "some-tool",
            url=workflow_url,
            type="SoftwareSourceCode",
            docker_image=docker_image,
        ),
        files=files,
        workflow_inputs=inputs,
        raw_crate={},
        input_dataset=DatasetReference(url=dataset_url) if with_dataset else None,
    )


def _make_vre(payload=None, service=RRP_BACKEND):
    return VRERRP(
        token="dummy_token",
        request_id=42,
        status_store=StagedStatusStore(),
        svc_url=service,
        payload=payload or _rrp_payload(),
    )


@pytest.fixture
def rrp_vre():
    return _make_vre()


@pytest.fixture
def sleeps(monkeypatch):
    """Poll-loop waits are recorded instead of actually slept."""
    calls = []

    async def _record(seconds):
        calls.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", _record)
    return calls


def _register_create(httpx_mock, location=RRP_PROJECT_UI_URL):
    """Project-creation response: the API id in the body, the UI URL in Location."""
    httpx_mock.add_response(
        method="POST",
        url=PROJECTS_URL,
        json={"id": RRP_PROJECT_API_URL},
        headers={"Location": location} if location else None,
    )


def _register_ready_flow(httpx_mock, ready=DATA_READY):
    """The responses after project creation: creation ready, clone succeeds,
    checkout, data retrieval, data staged."""
    httpx_mock.add_response(
        method="GET", url=RRP_PROJECT_API_URL, json={"creationStatus": "Ready"}
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{RRP_PROJECT_API_URL}/clone",
        json={"execution": RRP_EXECUTION_URL},
    )
    httpx_mock.add_response(
        method="GET", url=RRP_EXECUTION_URL, json={"status": "Success"}
    )
    httpx_mock.add_response(
        method="POST", url=f"{RRP_PROJECT_API_URL}/checkout", json={}
    )
    httpx_mock.add_response(method="POST", url=f"{RRP_PROJECT_API_URL}/data", json={})
    httpx_mock.add_response(method="GET", url=RRP_PROJECT_API_URL, json=ready)


async def test_post_success(httpx_mock, rrp_vre, sleeps):
    _register_create(httpx_mock)
    _register_ready_flow(httpx_mock)

    result = await rrp_vre.post()

    assert result == RRP_PROJECT_UI_URL
    requests = httpx_mock.get_requests()
    assert [r.method for r in requests] == [
        "POST",
        "GET",
        "POST",
        "GET",
        "POST",
        "POST",
        "GET",
    ]
    assert sleeps == []

    create = requests[0]
    assert str(create.url) == PROJECTS_URL
    assert create.headers["Authorization"] == "Bearer dummy_token"

    body = json.loads(create.content)
    assert body["image"] == RRP_DOCKER_IMAGE
    assert body["name"] == "eosc-42"
    assert body["resources"] == {"cpu": 1.0, "memMb": 2048}
    assert body["dataMounts"] == [
        {
            "mountPath": "image_0.tif",
            "source": {"type": "zenodo", "doi": "10.5281/zenodo.20507550"},
            "path": "image_0.tif",
        },
        {
            "mountPath": "image_1.tif",
            "source": {"type": "zenodo", "doi": "10.5281/zenodo.20507550"},
            "path": "raw/image_1.tif",
        },
    ]

    clone = requests[2]
    assert str(clone.url) == f"{RRP_PROJECT_API_URL}/clone"
    assert json.loads(clone.content) == {"repositoryUrl": RRP_REPOSITORY_URL}

    checkout = requests[4]
    assert str(checkout.url) == f"{RRP_PROJECT_API_URL}/checkout"
    assert json.loads(checkout.content) == {"ref": "main"}

    assert str(requests[5].url) == f"{RRP_PROJECT_API_URL}/data"

    assert rrp_vre._status_store.stages == [
        "Waiting for RRP project creation",
        "Cloning tool repository",
        "Checking out branch",
        "Staging data",
    ]


async def test_post_polls_until_ready(httpx_mock, rrp_vre, sleeps):
    """Slow stages are polled until done; each wait is one recorded sleep."""
    _register_create(httpx_mock)
    # project creation needs three polls before it is Ready ...
    httpx_mock.add_response(
        method="GET", url=RRP_PROJECT_API_URL, json={"creationStatus": "Pending"}
    )
    httpx_mock.add_response(
        method="GET", url=RRP_PROJECT_API_URL, json={"creationStatus": "Pending"}
    )
    httpx_mock.add_response(
        method="GET", url=RRP_PROJECT_API_URL, json={"creationStatus": "Ready"}
    )
    # ... clone, checkout and data retrieval are plain success ...
    httpx_mock.add_response(
        method="POST",
        url=f"{RRP_PROJECT_API_URL}/clone",
        json={"execution": RRP_EXECUTION_URL},
    )
    httpx_mock.add_response(
        method="GET", url=RRP_EXECUTION_URL, json={"status": "Success"}
    )
    httpx_mock.add_response(
        method="POST", url=f"{RRP_PROJECT_API_URL}/checkout", json={}
    )
    httpx_mock.add_response(method="POST", url=f"{RRP_PROJECT_API_URL}/data", json={})
    # ... and data staging needs a second poll
    httpx_mock.add_response(
        method="GET",
        url=RRP_PROJECT_API_URL,
        json={
            "creationStatus": "Ready",
            "dataStatus": {
                "image_0.tif": {"status": "Available"},
                "image_1.tif": {"status": "Pending"},
            },
        },
    )
    httpx_mock.add_response(method="GET", url=RRP_PROJECT_API_URL, json=DATA_READY)

    assert await rrp_vre.post() == RRP_PROJECT_UI_URL
    assert len(httpx_mock.get_requests()) == 10
    assert sleeps == [2, 2, 2]


async def test_post_dataset_only_crate_mounts_the_whole_record(httpx_mock, sleeps):
    """A tool whose input is the record itself gets it mounted under ``data``
    and the staging wait watches that same mount path."""
    vre = _make_vre(_rrp_payload(with_files=False))
    _register_create(httpx_mock)
    _register_ready_flow(
        httpx_mock,
        ready={
            "creationStatus": "Ready",
            "dataStatus": {"data": {"status": "Available"}},
        },
    )

    assert await vre.post() == RRP_PROJECT_UI_URL

    body = json.loads(httpx_mock.get_requests()[0].content)
    assert body["dataMounts"] == [
        {
            "mountPath": "data",
            "source": {"type": "zenodo", "doi": "10.5281/zenodo.20507550"},
        }
    ]


async def test_post_reads_a_crate_built_by_the_lib(httpx_mock, sleeps):
    """Contract guard: every payload member the provider reads is one that
    vre_rocrate's own builder really writes, checked without a fake payload."""
    crate = RocrateBuilder.build_from_launch_request(
        VRELaunchRequest(
            tool=ToolMeta(
                id="::st:002",
                version="v0",
                name="Reproducible Research Platform (RRP)",
                uri=RRP_REPOSITORY_URL,
                types=["general", "rrp"],
                description="Cell doubling time",
                docker_image=RRP_DOCKER_IMAGE,
                slots=[
                    SlotDefinition(
                        id="image_0.tif", name="Image 0 (TIF)", slot_type="file"
                    )
                ],
            ),
            input=LaunchInput(
                dataset=DatasetHandle(
                    url=DATASET_URL,
                    title="Cell doubling time dataset",
                    description="Microscopy images",
                ),
                slots={
                    "Image 0 (TIF)": FileInput(
                        name="image_0.tif",
                        path="__ROOT__/image_0.tif",
                        url=FILE_0_URL,
                        mime_type="image/tiff",
                    )
                },
                files={},
            ),
        )
    )
    vre = _make_vre(VREPayloadBuilder.build(crate))
    _register_create(httpx_mock)
    _register_ready_flow(httpx_mock)

    assert await vre.post() == RRP_PROJECT_UI_URL

    requests = httpx_mock.get_requests()
    body = json.loads(requests[0].content)
    assert body["image"] == RRP_DOCKER_IMAGE
    assert body["dataMounts"] == [
        {
            "mountPath": "image_0.tif",
            "source": {"type": "zenodo", "doi": "10.5281/zenodo.20507550"},
            "path": "image_0.tif",
        }
    ]
    assert json.loads(requests[2].content) == {"repositoryUrl": RRP_REPOSITORY_URL}


async def test_post_create_project_fails(httpx_mock, rrp_vre):
    httpx_mock.add_response(method="POST", url=PROJECTS_URL, status_code=401)

    with pytest.raises(ExternalServiceError):
        await rrp_vre.post()


async def test_transient_create_failure_is_retried(httpx_mock, rrp_vre):
    """5xx is retried per request by the shared HTTP layer, not per flow:
    the project is created on the second attempt and the flow continues."""
    httpx_mock.add_response(method="POST", url=PROJECTS_URL, status_code=503)
    _register_create(httpx_mock)
    _register_ready_flow(httpx_mock)

    assert await rrp_vre.post() == RRP_PROJECT_UI_URL
    assert len(httpx_mock.get_requests()) == 8


async def test_post_poll_timeout(httpx_mock, rrp_vre, sleeps):
    """The readiness wait is bounded and does not sleep after its last attempt."""
    _register_create(httpx_mock)
    for _ in range(3):
        httpx_mock.add_response(
            method="GET", url=RRP_PROJECT_API_URL, json={"creationStatus": "Pending"}
        )
    settings.rrp_poll_max_attempts = 3

    with pytest.raises(ExternalServiceError) as exc:
        await rrp_vre.post()
    assert "did not complete" in str(exc.value)
    assert len(httpx_mock.get_requests()) == 4
    assert sleeps == [2, 2]


async def test_post_without_location_header_fails_fast(httpx_mock, rrp_vre):
    """An unnamed project cannot be handed to the user, so creation validates
    the Location header instead of failing after the whole flow."""
    _register_create(httpx_mock, location="")

    with pytest.raises(InvalidResponseError) as exc:
        await rrp_vre.post()
    assert "Location" in str(exc.value)
    assert len(httpx_mock.get_requests()) == 1


async def test_post_non_json_body(httpx_mock, rrp_vre):
    httpx_mock.add_response(method="POST", url=PROJECTS_URL, text="<html>nope</html>")

    with pytest.raises(InvalidResponseError) as exc:
        await rrp_vre.post()
    assert "non-JSON body" in str(exc.value)


@pytest.mark.parametrize(
    "payload_kwargs, expected_message",
    [
        ({"docker_image": None}, "dockerImage"),
        ({"workflow_url": None}, "repository URL"),
        ({"with_dataset": False}, "dataset"),
        ({"dataset_url": "https://example.com/not-a-doi"}, "doi.org"),
    ],
)
async def test_incomplete_crate_fails_before_any_request(
    httpx_mock, payload_kwargs, expected_message
):
    vre = _make_vre(_rrp_payload(**payload_kwargs))

    with pytest.raises(MissingRRPParameters) as exc:
        await vre.post()
    assert expected_message in str(exc.value)
    assert httpx_mock.get_requests() == []


def test_file_dataset_path_decodes_zenodo_url(rrp_vre):
    file_ref = FileReference(
        id="https://zenodo.org/records/20507550/files/raw%2Fimage_1.tif?download=1",
        name="image_1.tif",
        url="https://zenodo.org/records/20507550/files/raw%2Fimage_1.tif?download=1",
    )
    assert rrp_vre._file_dataset_path(file_ref) == "raw/image_1.tif"


def test_file_dataset_path_falls_back_to_name(rrp_vre):
    file_ref = FileReference(
        id="https://example.org/data/foo.csv",
        name="__ROOT__/bar/foo.csv",
        url="https://example.org/data/foo.csv",
    )
    assert rrp_vre._file_dataset_path(file_ref) == "bar/foo.csv"


def test_registered_with_default_service():
    """The factory owns the URL fallback: RRP resolves its default service."""
    assert vre_factory.is_registered(RRP_PROGRAMMING_LANGUAGE)

    vre = vre_factory(
        token="dummy_token",
        request_id="42",
        status_store=InMemoryStatusStore(),
        programming_language=RRP_PROGRAMMING_LANGUAGE,
    )

    assert isinstance(vre, VRERRP)
    assert vre.svc_url == RRP_DEFAULT_SERVICE


async def test_delete_only_warns(caplog):
    """Teardown gap: RRP projects are not destroyed, but the operator is told."""
    vre = _make_vre()
    vre.delivered_url = RRP_PROJECT_UI_URL

    with caplog.at_level(logging.WARNING, logger="app.vres.rrp"):
        await vre.delete()

    assert RRP_PROJECT_UI_URL in caplog.text
    assert "teardown is not implemented" in caplog.text
