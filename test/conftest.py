# test/conftest.py
import base64
import time
from pathlib import Path
import pytest
from unittest.mock import patch
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fixtures.dummy_crate import (
    DummyEntity,
    DummyCrate,
    WORKFLOW_URL,
    FILE_1,
    FILE_2,
    ONE_DATA_FILE,
)
from app.constants import SCIENCEMESH_DEFAULT_DOMAIN
from app.status_store import InMemoryStatusStore
from app.vres.galaxy import VREGalaxy
from app.vres.binder import VREBinder
from app.vres.sciencemesh import (
    VREScienceMesh,
    SERVICE_DEEP_LINK,
)
from app.config import settings
from app.routers import wellknown
from vre_rocrate import (
    BINDER_PROGRAMMING_LANGUAGE,
    SCIENCEMESH_PROGRAMMING_LANGUAGE,
    GALAXY_PROGRAMMING_LANGUAGE,
    OSCAR_PROGRAMMING_LANGUAGE,
    VREPayload,
    WorkflowDescriptor,
    FileReference,
    FormalParameter,
)

pytest_plugins = ["pytest_asyncio"]


@pytest.fixture(autouse=True)
def _fast_http_retries(monkeypatch):
    """No real sleeps behind the tenacity retry policy in tests."""
    monkeypatch.setattr(settings, "http_retry_attempts", 4)
    monkeypatch.setattr(settings, "http_retry_min_backoff", 0.0)
    monkeypatch.setattr(settings, "http_retry_max_backoff", 0.0)


@pytest.fixture(autouse=True)
async def _reset_shared_http_client():
    """Each test gets its own shared httpx client, created lazily inside the
    test so it binds to the test's pytest-httpx mock transport."""
    from app import http as app_http

    await app_http.close_http_client()
    yield
    await app_http.close_http_client()


def _build_payload(crate: DummyCrate, lang_id: str) -> VREPayload:
    """Build a VREPayload from a DummyCrate for tests."""
    main = crate.main_entity
    workflow = WorkflowDescriptor(
        id=main.id,
        type=main.type,
        url=main.get("url"),
        programming_language_id=lang_id,
        runtime_platform=main.get("runtimePlatform"),
        properties=main.properties,
    )
    files = []
    workflow_inputs = []
    for e in crate.get_entities():
        if e.type == "File":
            files.append(
                FileReference(
                    id=e.id,
                    name=e.get("name", e.id),
                    encoding_format=e.get("encodingFormat"),
                    url=e.get("url") or e.id,
                    onedata_domain=e.get("onedata:onezoneDomain"),
                    onedata_file_id=e.get("onedata:fileId"),
                    properties=e.properties,
                )
            )
        elif e.type == "FormalParameter":
            workflow_inputs.append(
                FormalParameter(
                    id=e.id,
                    name=e.get("name", e.id),
                    additional_type=e.get("additionalType"),
                    encoding_format=e.get("encodingFormat"),
                    default_value=e.get("defaultValue"),
                    properties=e.properties,
                )
            )
    return VREPayload(
        vre_type=lang_id,
        programming_language=lang_id,
        workflow=workflow,
        files=files,
        workflow_inputs=workflow_inputs,
        raw_crate={},
    )


@pytest.fixture
def dummy_galaxy_crate():
    workflow = DummyEntity(
        _type="Dataset",
        **{"@id": WORKFLOW_URL},
        url=WORKFLOW_URL,
        name="myworkflow.ga",
        programmingLanguage={
            "identifier": GALAXY_PROGRAMMING_LANGUAGE,
        },
    )
    file1 = DummyEntity(_type="File", **FILE_1)
    file2 = DummyEntity(_type="File", **FILE_2)
    input1 = DummyEntity(
        _type="FormalParameter",
        **{
            "@id": "#input-sample1",
            "name": "sample1.fastq",
            "defaultValue": {"@id": FILE_1["@id"]},
        },
    )
    input2 = DummyEntity(
        _type="FormalParameter",
        **{
            "@id": "#input-sample2",
            "name": "sample2.fastq",
            "defaultValue": {"@id": FILE_2["@id"]},
        },
    )

    return DummyCrate(
        main_entity=workflow,
        other_entities=[file1, file2, input1, input2],
        root_dataset={},
    )


@pytest.fixture
def dummy_galaxy_crate_onedata():
    workflow = DummyEntity(
        _type="Dataset", **{"@id": WORKFLOW_URL}, url=WORKFLOW_URL, name="myworkflow.ga"
    )
    file1 = DummyEntity(_type="File", **FILE_1)
    file2 = DummyEntity(_type="File", **FILE_2)
    file3 = DummyEntity(_type="File", **ONE_DATA_FILE)
    onedata_input = DummyEntity(
        _type="FormalParameter",
        **{
            "@id": "#input-onedata",
            "name": "onedata_file",
            "defaultValue": {"@id": ONE_DATA_FILE["@id"]},
        },
    )

    return DummyCrate(
        main_entity=workflow,
        other_entities=[file1, file2, file3, onedata_input],
        root_dataset={},
    )


@pytest.fixture
def dummy_binder_crate():
    main = DummyEntity(
        _type="SoftwareSourceCode",
        **{"@id": "https://github.com/example/notebook-repo"},
        url="https://github.com/example/notebook-repo",
        name="notebook-repo",
        programmingLanguage={
            "identifier": BINDER_PROGRAMMING_LANGUAGE,
        },
    )
    readme = DummyEntity(
        _type="File",
        **{"@id": "README.md", "name": "README.md", "content": b"# Test"},
    )
    input_file = DummyEntity(
        _type="File",
        **{"@id": "input.txt", "name": "input.txt", "content": b"test data"},
    )
    script = DummyEntity(
        _type="File",
        **{"@id": "script.py", "name": "script.py", "content": b"print('hello')"},
    )
    return DummyCrate(main_entity=main, other_entities=[readme, input_file, script])


@pytest.fixture
def dummy_oscar_crate():
    main = DummyEntity(
        _type="SoftwareSourceCode",
        **{"@id": "https://oscar.example.org/workflow.json"},
        programmingLanguage={
            "identifier": OSCAR_PROGRAMMING_LANGUAGE,
        },
    )
    return DummyCrate(main_entity=main)


@pytest.fixture
def dummy_crate_with_unkown_vre_type():
    main = DummyEntity(
        _type="SoftwareSourceCode",
        **{"@id": "https://example.org/unknown-workflow"},
        programmingLanguage={
            "identifier": "random programming language",
        },
    )
    return DummyCrate(main_entity=main)


@pytest.fixture
def dummy_sciencemesh_crate():
    main = DummyEntity(
        _type="Dataset",
        **{"@id": "https://example.org/somefile.txt"},
        url="https://example.org/somefile.txt",
        name="somefile.txt",
        encodingFormat="text/plain",
        programmingLanguage={
            "identifier": SCIENCEMESH_PROGRAMMING_LANGUAGE,
        },
    )
    return DummyCrate(main_entity=main)


@pytest.fixture
def galaxy_vre(dummy_galaxy_crate):
    vre = VREGalaxy(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://usegalaxy.eu/",
        payload=_build_payload(dummy_galaxy_crate, GALAXY_PROGRAMMING_LANGUAGE),
    )
    return vre


@pytest.fixture
def galaxy_vre_onedata(dummy_galaxy_crate_onedata):
    vre = VREGalaxy(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://usegalaxy.eu/",
        payload=_build_payload(dummy_galaxy_crate_onedata, GALAXY_PROGRAMMING_LANGUAGE),
    )
    return vre


@pytest.fixture(autouse=True)
def tmp_dir_setup(tmpdir):
    """Fixture to execute asserts before and after a test is run"""
    settings.git_repos = tmpdir
    settings.host = ""
    yield


@pytest.fixture(autouse=True)
def disable_vre_healthcheck():
    """Disable the VRE provider healthcheck so tests never hit the network.

    Healthcheck-specific tests re-enable it explicitly.
    """
    original = settings.vre_healthcheck_enabled
    settings.vre_healthcheck_enabled = False
    yield
    settings.vre_healthcheck_enabled = original


@pytest.fixture
def binder_vre(dummy_binder_crate):
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=_build_payload(dummy_binder_crate, BINDER_PROGRAMMING_LANGUAGE),
    )
    return vre


@pytest.fixture
def binder_vre_with_doi():
    """Binder VRE with a Zenodo DOI as the workflow @id (repository-only mode)."""
    workflow = WorkflowDescriptor(
        id="https://doi.org/10.5281/zenodo.12345678",
        type="SoftwareSourceCode",
        url="https://doi.org/10.5281/zenodo.12345678",  # Added for repository-only mode
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],  # No local files for repository-only mode
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_github_only():
    """Binder VRE with GitHub URL only (no local files) - repository-only mode."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://github.com/example/notebook-repo",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],  # No local files
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_github_with_branch():
    """Binder VRE with GitHub URL including branch specification."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://github.com/example/notebook-repo/tree/main",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],  # No local files
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_not_repo_only():
    """Binder VRE with a local file so _build_local_git_repo path is taken."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://github.com/example/repo",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    local_file = FileReference(
        id="notebook.ipynb",
        name="notebook.ipynb",
        properties={"content": b"print('hello')"},
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[local_file],
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_not_repo_only_with_remote():
    """Binder VRE with a local file and a remote file (is_repository_only=False)."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://github.com/example/repo",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    local_file = FileReference(
        id="notebook.ipynb",
        name="notebook.ipynb",
        properties={"content": b"print('hello')"},
    )
    remote_file = FileReference(
        id="https://example.org/data/file.csv",
        name="file.csv",
        url="https://example.org/data/file.csv",
        properties={},
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[local_file, remote_file],
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_no_url():
    """Binder VRE with url=None (is_repository_only=False)."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url=None,
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_gitlab_only():
    """Binder VRE with a GitLab URL (non-GitHub, non-Zenodo)."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://gitlab.com/example/repo",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


@pytest.fixture
def binder_vre_zenodo_url():
    """Binder VRE with Zenodo DOI URL (repository-only mode)."""
    workflow = WorkflowDescriptor(
        id="notebook.ipynb",
        type="SoftwareSourceCode",
        url="https://doi.org/10.5281/zenodo.12345678",
        programming_language_id=BINDER_PROGRAMMING_LANGUAGE,
    )
    package = VREPayload(
        vre_type=BINDER_PROGRAMMING_LANGUAGE,
        programming_language=BINDER_PROGRAMMING_LANGUAGE,
        workflow=workflow,
        files=[],  # No local files
        raw_crate={},
    )
    vre = VREBinder(
        token="test-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://mybinder.org",
        payload=package,
    )
    return vre


SCIENCEMESH_SENDER_EMAIL = "user@egi.eu"
SCIENCEMESH_SENDER_NAME = "ScienceMesh User"


@pytest.fixture
def ocm_signing_key(tmp_path, monkeypatch):
    """The Ed25519 key of RFC 8037, Appendix A, configured as the OCM signing key."""
    seed = base64.urlsafe_b64decode("nWGxne_9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A=")
    key = Ed25519PrivateKey.from_private_bytes(seed)
    path = tmp_path / "signing_key.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(settings, "ocm_signing_key_file", str(path))
    return key


@pytest.fixture
def appendix_b_clock(monkeypatch):
    """Sets the clock to the created parameter of Appendix B of the OCM spec."""
    monkeypatch.setattr(time, "time", lambda: 1785060500)


@pytest.fixture
def wellknown_client():
    app = FastAPI()
    app.include_router(wellknown.router)
    return TestClient(app)


@pytest.fixture
def sciencemesh_vre(ocm_signing_key):
    from vre_rocrate import FormalParameter

    package = VREPayload(
        vre_type="https://eosc.cernbox.cern.ch",
        programming_language="https://eosc.cernbox.cern.ch",
        workflow=WorkflowDescriptor(
            id="#workflow",
            type="ComputationalWorkflow",
            programming_language_id="https://eosc.cernbox.cern.ch",
        ),
        workflow_inputs=[
            FormalParameter(
                id="#input-Shared With",
                name="Shared With",
                default_value="username",
            ),
        ],
        raw_crate={
            "@graph": [
                {
                    "@id": "./",
                    "@type": "Dataset",
                    "name": "ScienceMesh Research Data Package",
                    "description": "A research data package for sharing through ScienceMesh",
                }
            ]
        },
    )
    vre = VREScienceMesh(
        token="test-access-token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url="https://sciencemesh.example.org",
        payload=package,
    )
    vre.SERVICE_DEEP_LINK = SERVICE_DEEP_LINK
    return vre


@pytest.fixture
def ocm_share_request(sciencemesh_vre):
    pkg = sciencemesh_vre.payload
    receiver_input = pkg.input_by_name("Shared With")
    root = pkg.get_entity("./")
    ocm_share_request = {
        "shareWith": f"{receiver_input.default_value}@{SCIENCEMESH_DEFAULT_DOMAIN}",
        "name": root.get("name", ""),
        "description": root.get("description", ""),
        "providerId": "n/a",
        "resourceId": "n/a",
        "owner": SCIENCEMESH_SENDER_EMAIL,
        "senderDisplayName": SCIENCEMESH_SENDER_NAME,
        "sender": SCIENCEMESH_SENDER_EMAIL + "@localhost",
        "resourceType": "ro-crate",
        "shareType": "user",
        "protocol": {
            "name": "multi",
            "embedded": {"payload": pkg.raw_crate},
        },
    }
    return ocm_share_request


@pytest.fixture
def mock_token_user():
    """Mock extract_user_from_token to return a fixed TokenUser.

    Patches the imported reference in sciencemesh.py because the function
    is imported directly via ``from app.services.token_utils import ...``.
    """
    from app.vres.utils.token_utils import TokenUser

    with patch(
        "app.vres.sciencemesh.extract_user_from_token",
        return_value=TokenUser(
            sub=SCIENCEMESH_SENDER_EMAIL,
            name=SCIENCEMESH_SENDER_NAME,
        ),
    ) as mock:
        yield mock


@pytest.fixture
def mock_settings(monkeypatch):
    """IM-related settings used by the async IM wrapper tests."""
    monkeypatch.setattr(settings, "im_endpoint", "http://test.endpoint")
    monkeypatch.setattr(
        settings,
        "im_cloud_provider",
        {
            "type": "openstack",
            "host": "test.host",
            "username": "test_user",
            "auth_version": "3.x_oidc_access_token",
            "tenant": "test_tenant",
        },
    )
    monkeypatch.setattr(settings, "im_max_time", 600)
    monkeypatch.setattr(settings, "im_max_retries", 5)
    monkeypatch.setattr(settings, "im_sleep", 1)
    yield settings
