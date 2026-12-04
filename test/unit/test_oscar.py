"""Test OSCAR VRE"""

import json
import os
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from requests.exceptions import HTTPError

from app.constants import OSCAR_DEFAULT_SERVICE, OSCAR_RUN_TIMEOUT
from app.exceptions import ExternalServiceError, VREConfigurationError
from app.status_store import InMemoryStatusStore
from app.vres.oscar import VREOSCAR, OscarClient
from vre_rocrate import (
    OSCAR_PROGRAMMING_LANGUAGE,
    VREPayload,
    WorkflowDescriptor,
    FileReference,
)

COWSAY_CRATE_URL = "https://github.com/grycap/oscar-hub/tree/main/crates/cowsay"
COWSAY_RAW_BASE = (
    "https://raw.githubusercontent.com/grycap/oscar-hub/main/crates/cowsay/"
)

FDL_YAML = """functions:
  oscar:
    - oscar-replica:
        name: cowsay
        cpu: '1.0'
        memory: 1Gi
        image: ghcr.io/grycap/cowsay
        input:
          - storage_provider: minio
            path: cowsay/input
        output:
          - storage_provider: minio
            path: cowsay/output
        script: script.sh
        isolation_level: SERVICE
        visibility: private
"""


def load_json(file_name):
    """Load a json file from the test directory"""
    abs_file_path = os.path.join(os.path.dirname(__file__), file_name)
    with open(abs_file_path, encoding="utf-8") as f:
        return json.load(f)


def _oscar_client():
    return create_autospec(OscarClient, instance=True)


def create_vre_with_client(payload, client, token="tok"):
    return VREOSCAR(
        token=token,
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url=OSCAR_DEFAULT_SERVICE,
        payload=payload,
        oscar_client_factory=lambda _url, _token: client,
    )


async def test_lifecycle(httpx_mock):
    """Fetch an OSCAR-Hub service, create and feed it, then tear it down
    through the remembered delivered URL."""
    fdl = load_json("../fixtures/cowsay.json")
    httpx_mock.add_response(
        method="GET", url=f"{COWSAY_RAW_BASE}fdl.yml", text=FDL_YAML
    )
    httpx_mock.add_response(
        method="GET", url=f"{COWSAY_RAW_BASE}script.sh", text=fdl["script"]
    )

    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(
            id="#workflow",
            type="SoftwareSourceCode",
            url=COWSAY_CRATE_URL,
            runtime_platform="https://oscar.vre.eosc-data-commons.eu",
        ),
        files=[
            FileReference(
                id="https://example-files.online-convert.com/document/txt/example.txt",
                name="simpletext_input",
                encoding_format="text/txt",
                url="https://example-files.online-convert.com/document/txt/example.txt",
            ),
        ],
        raw_crate={},
    )
    client = _oscar_client()
    vreoscar = create_vre_with_client(payload, client, token="dummy_token")

    with patch("app.vres.oscar.secrets.token_hex", return_value="a1b2c3d4"):
        result = await vreoscar.post()

    service_name = "cowsay-a1b2c3d4"
    assert result == f"{OSCAR_DEFAULT_SERVICE}/system/services/{service_name}"
    created_service = client.create_service.call_args.args[0]
    assert created_service["name"] == service_name
    assert created_service["script"] == fdl["script"]
    client.upload_url.assert_called_once_with(
        service_name,
        "minio.default",
        "https://example-files.online-convert.com/document/txt/example.txt",
        f"{service_name}/input/example.txt",
    )
    requested_urls = [str(r.url) for r in httpx_mock.get_requests()]
    assert any(url.endswith("fdl.yml") for url in requested_urls)
    assert any(url.endswith("script.sh") for url in requested_urls)
    assert not any(url.endswith("ro-crate-metadata.json") for url in requested_urls)

    await vreoscar.delete()
    client.remove_service.assert_called_once_with(service_name)


@pytest.mark.parametrize(
    "expected_endpoint",
    [OSCAR_DEFAULT_SERVICE, "https://oscar.custom.example"],
)
def test_client_is_created_from_service_url_and_token(expected_endpoint):
    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(id="#wf", type="SoftwareSourceCode"),
        raw_crate={},
    )
    client = _oscar_client()
    with patch("app.vres.oscar.OscarClient", return_value=client) as client_factory:
        VREOSCAR(
            token="dummy_token",
            request_id=0,
            status_store=InMemoryStatusStore(),
            svc_url=expected_endpoint,
            payload=payload,
        )
    client_factory.assert_called_once_with(expected_endpoint, "dummy_token")


async def test_delete_uses_delivered_url_without_fdl_fetch():
    """A delivered_url hint requires no FDL download or resolution round-trip."""
    delivered = f"{OSCAR_DEFAULT_SERVICE}/system/services/cowsay-a1b2c3d4"
    client = _oscar_client()
    client_factory = MagicMock(return_value=client)
    vre = VREOSCAR(
        token="dummy_token",
        request_id=0,
        status_store=InMemoryStatusStore(),
        svc_url=OSCAR_DEFAULT_SERVICE,
        payload=VREPayload(
            vre_type=OSCAR_PROGRAMMING_LANGUAGE,
            programming_language=OSCAR_PROGRAMMING_LANGUAGE,
            workflow=WorkflowDescriptor(id="#wf", type="SoftwareSourceCode"),
            raw_crate={},
        ),
        oscar_client_factory=client_factory,
        delivered_url=delivered,
    )

    await vre.delete()

    assert client_factory.call_args.args == (OSCAR_DEFAULT_SERVICE, "dummy_token")
    client.remove_service.assert_called_once_with("cowsay-a1b2c3d4")


async def test_fdl_in_rocrate():
    """A missing OSCAR Hub directory URL is a configuration error."""
    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(id="#wf", type="SoftwareSourceCode"),
        raw_crate={},
    )
    vreoscar = create_vre_with_client(payload, _oscar_client(), token="dummy_token")

    with pytest.raises(VREConfigurationError) as exc:
        await vreoscar._get_fdl_from_crate()
    assert "Missing OSCAR Hub directory URL in workflow entity" == str(exc.value)


async def test_oscar_creation_error(httpx_mock):
    httpx_mock.add_response(method="GET", url="http://some-url/fdl.yml", text=FDL_YAML)
    httpx_mock.add_response(
        method="GET", url="http://some-url/script.sh", text="#!/bin/sh\necho test\n"
    )
    client = _oscar_client()
    client.create_service.side_effect = RuntimeError("Bad Request")

    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(
            id="#workflow", type="SoftwareSourceCode", url="http://some-url"
        ),
        raw_crate={},
    )
    vreoscar = create_vre_with_client(payload, client, token="dummy_token")

    with pytest.raises(ExternalServiceError) as exc:
        await vreoscar.post()
    assert "Error creating OSCAR service: Bad Request" == str(exc.value)


async def test_script_fetch_error():
    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(
            id="#workflow", type="SoftwareSourceCode", url="http://some-url"
        ),
        raw_crate={},
    )
    vreoscar = create_vre_with_client(payload, _oscar_client(), token="dummy_token")
    fdl = "functions:\n  oscar:\n    - cluster:\n" "        name: test-service\n"

    with patch.object(
        vreoscar, "_fetch_file", new=AsyncMock(side_effect=[fdl, RuntimeError()])
    ):
        with pytest.raises(VREConfigurationError) as exc:
            await vreoscar._get_fdl_from_crate()

    assert "Failed to fetch OSCAR script" == str(exc.value)


async def test_synchronous_service_uses_run():
    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(
            id="#workflow",
            type="SoftwareSourceCode",
            url=COWSAY_CRATE_URL,
        ),
        files=[
            FileReference(
                id="input.txt",
                name="input.txt",
                encoding_format="text/plain",
                properties={"content": b'{"message": "Hello"}'},
            )
        ],
        raw_crate={},
    )
    client = _oscar_client()
    vreoscar = create_vre_with_client(payload, client, token="dummy_token")
    fdl = {
        "name": "cowsay-a1b2c3d4",
        "image": "ghcr.io/grycap/cowsay",
        "script": "#!/bin/sh\necho test\n",
    }

    with patch.object(vreoscar, "_get_fdl_from_crate", new=AsyncMock(return_value=fdl)):
        await vreoscar.post()

    run_args = client.run_service.call_args
    assert run_args.args == ("cowsay-a1b2c3d4",)
    assert run_args.kwargs["file_content"] == b'{"message": "Hello"}'
    assert run_args.kwargs["timeout"] == OSCAR_RUN_TIMEOUT
    client.upload_url.assert_not_called()


ENDPOINT = "https://oscar.example.org"


def test_client_create_service(requests_mock):
    requests_mock.get(f"{ENDPOINT}/system/services/svc", status_code=404)
    post = requests_mock.post(f"{ENDPOINT}/system/services", status_code=201)
    OscarClient(ENDPOINT, "tok").create_service({"name": "svc"})
    assert post.last_request.headers["Authorization"] == "Bearer tok"
    assert post.last_request.json() == {"name": "svc"}


def test_client_create_existing_service(requests_mock):
    requests_mock.get(f"{ENDPOINT}/system/services/svc", status_code=200)
    with pytest.raises(ValueError):
        OscarClient(ENDPOINT, "tok").create_service({"name": "svc"})


def test_client_remove_and_run_service(requests_mock):
    delete = requests_mock.delete(f"{ENDPOINT}/system/services/svc")
    run = requests_mock.post(f"{ENDPOINT}/run/svc", text="ok")
    client = OscarClient(ENDPOINT, "tok")
    client.remove_service("svc")
    assert delete.called
    client.run_service("svc", file_content=b"hello", timeout=5)
    assert run.last_request.body == b"aGVsbG8="


@patch("app.vres.oscar.boto3.client")
def test_client_upload_url(mock_boto, requests_mock):
    requests_mock.get(f"{ENDPOINT}/system/services/svc", json={"storage_providers": {}})
    requests_mock.get(
        f"{ENDPOINT}/system/config",
        json={
            "minio_provider": {
                "endpoint": "https://minio.example.org",
                "region": "",
                "verify": True,
                "access_key": "ak",
                "secret_key": "sk",
            }
        },
    )
    requests_mock.get(
        "https://files.example.org/a.txt",
        content=b"data",
        headers={"content-type": "text/plain"},
    )
    ok = OscarClient(ENDPOINT, "tok").upload_url(
        "svc", "minio.default", "https://files.example.org/a.txt", "bucket/in/a.txt"
    )
    assert ok is None
    assert mock_boto.call_args.kwargs["endpoint_url"] == "https://minio.example.org"
    assert mock_boto.call_args.kwargs["region_name"] is None
    upload = mock_boto.return_value.upload_fileobj
    assert upload.call_args.args[1:] == ("bucket", "in/a.txt")
    assert upload.call_args.kwargs["ExtraArgs"] == {"ContentType": "text/plain"}


def test_client_upload_url_download_error(requests_mock):
    requests_mock.get(f"{ENDPOINT}/system/services/svc", json={"storage_providers": {}})
    requests_mock.get(
        f"{ENDPOINT}/system/config", json={"minio_provider": {"endpoint": ""}}
    )
    requests_mock.get("https://files.example.org/a.txt", status_code=404)
    with patch("app.vres.oscar.boto3.client"):
        with pytest.raises(HTTPError):
            OscarClient(ENDPOINT, "tok").upload_url(
                "svc", "minio.default", "https://files.example.org/a.txt", "b/a.txt"
            )


def _two_file_payload():
    return VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(id="#wf", type="SoftwareSourceCode"),
        files=[
            FileReference(
                id="https://files.example.org/one.txt",
                name="one.txt",
                encoding_format="text/plain",
                url="https://files.example.org/one.txt",
            ),
            FileReference(
                id="https://files.example.org/two.txt",
                name="two.txt",
                encoding_format="text/plain",
                url="https://files.example.org/two.txt",
            ),
        ],
        raw_crate={},
    )


async def test_async_uploads_attempt_all_files_and_raise_when_one_fails():
    client = _oscar_client()
    client.upload_url.side_effect = [RuntimeError("upload failed"), None]
    vre = create_vre_with_client(_two_file_payload(), client)

    with pytest.raises(
        ExternalServiceError, match="One or more OSCAR input files failed to upload"
    ):
        await vre._upload_input_files(
            "svc", {"input": [{"provider": "minio", "path": "bucket/in"}]}
        )

    assert client.upload_url.call_count == 2


async def test_async_upload_exception_does_not_skip_later_files():
    client = _oscar_client()
    client.upload_url.side_effect = [RuntimeError("upload failed"), True]
    vre = create_vre_with_client(_two_file_payload(), client)

    with pytest.raises(ExternalServiceError):
        await vre._upload_input_files(
            "svc", {"input": [{"provider": "minio", "path": "bucket/in"}]}
        )

    assert client.upload_url.call_count == 2


def test_enforce_bucket_overrides_user_supplied_bucket():
    """An FDL cannot point to an arbitrary bucket; it must use the service name."""
    fdl_json = {
        "name": "svc-a1b2c3d4",
        "input": [
            {"storage_provider": "minio", "path": "attacker-bucket/in"},
            {"provider": "s3.mybucket", "path": "other-bucket/nested/in"},
            {"provider": "minio", "path": "no-key-bucket"},
            {"provider": "webdav", "path": "unchanged/in"},
        ],
        "output": [
            {"storage_provider": "minio", "path": "attacker-bucket/out"},
            {"provider": "s3.mybucket", "path": "other-bucket/nested/out"},
            {"provider": "minio", "path": "no-key-bucket"},
            {"provider": "webdav", "path": "unchanged/out"},
        ],
    }

    VREOSCAR._enforce_bucket(fdl_json, "svc-a1b2c3d4")

    assert fdl_json["input"][0]["path"] == "svc-a1b2c3d4/in"
    assert fdl_json["input"][1]["path"] == "svc-a1b2c3d4/in"
    assert fdl_json["input"][2]["path"] == "svc-a1b2c3d4/no-key-bucket"
    assert fdl_json["input"][3]["path"] == "unchanged/in"

    assert fdl_json["output"][0]["path"] == "svc-a1b2c3d4/out"
    assert fdl_json["output"][1]["path"] == "svc-a1b2c3d4/out"
    assert fdl_json["output"][2]["path"] == "svc-a1b2c3d4/no-key-bucket"
    assert fdl_json["output"][3]["path"] == "unchanged/out"


async def test_post_removes_created_service_after_invocation_failure():
    payload = VREPayload(
        vre_type=OSCAR_PROGRAMMING_LANGUAGE,
        programming_language=OSCAR_PROGRAMMING_LANGUAGE,
        workflow=WorkflowDescriptor(id="#wf", type="SoftwareSourceCode"),
        raw_crate={},
    )
    client = _oscar_client()
    vre = create_vre_with_client(payload, client)
    fdl = {
        "name": "svc-deadbeef",
        "input": [{"provider": "minio", "path": "svc-deadbeef/in"}],
    }
    with (
        patch.object(vre, "_get_fdl_from_crate", new=AsyncMock(return_value=fdl)),
        patch.object(
            vre,
            "_upload_input_files",
            new=AsyncMock(side_effect=ExternalServiceError("upload failed")),
        ),
    ):
        with pytest.raises(ExternalServiceError, match="upload failed"):
            await vre.post()

    client.remove_service.assert_called_once_with("svc-deadbeef")
