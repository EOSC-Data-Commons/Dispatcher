import asyncio
import base64
import json
import logging
import os
import re
import secrets
from urllib.parse import urljoin, urlparse

import boto3
import requests
import yaml

from .base_vre import VRE, vre_factory
from app import http as app_http
from app.exceptions import (
    VREConfigurationError,
    ExternalServiceError,
    ExternalDataSourceError,
)
from vre_rocrate import OSCAR_PROGRAMMING_LANGUAGE
from app.constants import (
    OSCAR_DEFAULT_SERVICE,
    OSCAR_RUN_TIMEOUT,
    OSCAR_DEFAULT_TIMEOUT,
)

logger = logging.getLogger(__name__)


class OscarClient:
    """Minimal OSCAR REST API client authenticated with an OIDC token."""

    def __init__(self, endpoint, token, verify=True, timeout=OSCAR_DEFAULT_TIMEOUT):
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.verify = verify
        self.timeout = timeout

    def _request(self, method, path, token=None, timeout=None, **kwargs):
        headers = {"Authorization": f"Bearer {token or self.token}"}
        headers.update(kwargs.pop("headers", {}))
        response = requests.request(
            method,
            f"{self.endpoint}{path}",
            headers=headers,
            verify=self.verify,
            timeout=timeout or self.timeout,
            **kwargs,
        )
        response.raise_for_status()
        return response

    def get_service(self, name):
        return self._request("GET", f"/system/services/{name}")

    def create_service(self, service_definition):
        exists = requests.get(
            f"{self.endpoint}/system/services/{service_definition['name']}",
            headers={"Authorization": f"Bearer {self.token}"},
            verify=self.verify,
            timeout=self.timeout,
        )
        if exists.status_code == 200:
            raise ValueError(
                f"A service with name '{service_definition['name']}' "
                "is already present on the cluster"
            )
        return self._request(
            "POST",
            "/system/services",
            data=json.dumps(service_definition),
            headers={"Content-Type": "application/json"},
        )

    def remove_service(self, name):
        try:
            return self._request("DELETE", f"/system/services/{name}")
        except Exception as ex:
            logger.error(f"Error deleting OSCAR service {name}: {ex}")

    def run_service(self, name, file_content=None, timeout=None):
        """Synchronously invoke a service sending a file as base64 body."""
        data = None
        if file_content:
            data = base64.b64encode(file_content)
        resp = self._request(
            "POST",
            f"/run/{name}",
            timeout=timeout,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        resp.raise_for_status()

    def _get_storage_credentials(self, service_name, provider):
        """Resolve credentials for a '<type>.<name>' storage provider."""
        provider_type, _, provider_name = provider.partition(".")
        if provider_type == "minio" and provider_name == "default":
            # Get default MinIO credentials the cluster config.
            return self._request("GET", "/system/config").json()["minio_provider"]
        service = self.get_service(service_name).json()
        credentials = (
            (service.get("storage_providers") or {})
            .get(provider_type, {})
            .get(provider_name)
        )
        if credentials is None:
            raise ValueError(
                f'Storage provider "{provider}" is not defined in service "{service_name}"'
            )
        return credentials

    def upload_url(self, service_name, provider, url, remote_path):
        """Stream the content of a URL to '<bucket>/<key>' in a service's S3/MinIO provider.

        Returns True on success and False otherwise.
        """
        provider_type = provider.split(".")[0]
        if provider_type not in ("minio", "s3"):
            raise ValueError(f'Unsupported storage provider type "{provider_type}"')
        creds = self._get_storage_credentials(service_name, provider)

        bucket, _, key = remote_path.lstrip("/").partition("/")
        if not bucket or not key:
            raise ValueError(f"Invalid remote path '{remote_path}'")

        endpoint = creds.get("endpoint")
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            region_name=creds.get("region") or None,
            verify=creds.get("verify", True),
            aws_access_key_id=creds.get("access_key"),
            aws_secret_access_key=creds.get("secret_key"),
        )
        logger.debug(f"Uploading from URL '{url}' to bucket '{bucket}' key '{key}'")
        with requests.get(url, stream=True, timeout=(5, 60)) as response:
            response.raise_for_status()
            response.raw.decode_content = True
            content_type = response.headers.get(
                "content-type", "application/octet-stream"
            )
            s3.upload_fileobj(
                response.raw, bucket, key, ExtraArgs={"ContentType": content_type}
            )


class VREOSCAR(VRE):
    def __init__(self, token=None, oscar_client_factory=None, **kwargs):
        super().__init__(token=token, **kwargs)
        self._oscar_client_factory = oscar_client_factory or OscarClient
        self.client = self._oscar_client_factory(self.svc_url, self.token)
        self.fdl_json = None

    async def _get_fdl_from_crate(self):
        if self.fdl_json:
            return self.fdl_json

        crate_url = self.payload.workflow_url
        if not crate_url:
            raise VREConfigurationError(
                "Missing OSCAR Hub directory URL in workflow entity"
            )

        crate_base_url = self._crate_base_url(crate_url)
        fdl_url = urljoin(crate_base_url, "fdl.yml")
        script_url = urljoin(crate_base_url, "script.sh")

        try:
            fdl = yaml.safe_load(await self._fetch_file(fdl_url))
        except yaml.YAMLError as ex:
            raise VREConfigurationError("Invalid FDL YAML in OSCAR Hub crate") from ex
        try:
            script = await self._fetch_file(script_url)
        except Exception as ex:
            raise VREConfigurationError("Failed to fetch OSCAR script") from ex

        fdl_json = self._extract_oscar_service(fdl)
        fdl_json["script"] = script

        service_name = f'{fdl_json["name"]}-{secrets.token_hex(4)}'
        fdl_json["name"] = service_name

        # Check input and output paths to avoid setting the bucket name
        self._enforce_bucket(fdl_json, service_name)

        return fdl_json

    @staticmethod
    def _enforce_bucket(fdl_json, service_name):
        inputs = fdl_json.get("input", [])
        outputs = fdl_json.get("output", [])
        for item in inputs + outputs:
            provider = item.get("storage_provider", item.get("provider", "minio"))
            if provider == "minio":
                provider = "minio.default"
            provider_type = provider.split(".")[0]

            if provider_type not in ("minio", "s3"):
                continue
            folder = os.path.basename(item.get("path", ""))
            item["path"] = f"{service_name}/{folder}"

    @staticmethod
    def _crate_base_url(crate_url):
        """Return a fetchable base URL for an OSCAR Hub service directory."""
        parsed = urlparse(crate_url)
        path_parts = parsed.path.strip("/").split("/")
        if parsed.netloc.lower() == "github.com" and len(path_parts) >= 5:
            owner, repository, view, ref, *directory = path_parts
            if view == "tree" and directory:
                raw_path = "/".join([owner, repository, ref, *directory])
                return f"https://raw.githubusercontent.com/{raw_path}/"

        return crate_url.rstrip("/") + "/"

    @staticmethod
    def _extract_oscar_service(fdl):
        try:
            definitions = fdl["functions"]["oscar"]
        except (KeyError, TypeError) as ex:
            raise VREConfigurationError(
                "FDL does not contain OSCAR service definitions"
            ) from ex

        if not isinstance(definitions, list):
            raise VREConfigurationError("Invalid OSCAR service definitions in FDL")
        services = [
            service
            for definition in definitions
            if isinstance(definition, dict)
            for service in definition.values()
            if isinstance(service, dict)
        ]
        if len(services) != 1:
            raise VREConfigurationError(
                "FDL must contain exactly one OSCAR service definition"
            )

        service = dict(services[0])
        if not service.get("name"):
            raise VREConfigurationError("Missing service name in OSCAR FDL")
        return service

    async def _fetch_file(self, url, as_binary=False):
        try:
            response = await app_http.get(url, timeout=60)
            if as_binary:
                return response.content
            return response.text
        except Exception as ex:
            raise ExternalDataSourceError("Network error while fetching files.") from ex

    def _service_is_async(self, fdl_json):
        return "input" in fdl_json

    async def post(self):
        url = self.svc_url
        fdl_json = await self._get_fdl_from_crate()
        self.fdl_json = fdl_json
        service_name = fdl_json["name"]

        await self.update_task_status(f"Creating OSCAR service {service_name}")
        logger.debug(f"FDL: {json.dumps(fdl_json)}")
        try:
            await asyncio.to_thread(self.client.create_service, fdl_json)
        except Exception as ex:
            raise ExternalServiceError(f"Error creating OSCAR service: {ex}") from ex

        await self.update_task_status(f"Invoking OSCAR service {service_name}")
        try:
            if self._service_is_async(fdl_json):
                await self._upload_input_files(service_name, fdl_json)
            else:
                await self._invoke_service(service_name, self.payload.oscar_input_files)
        except Exception as ex:
            logger.error(
                f"Deleting OSCAR service {service_name} due to invocation errors: {ex}"
            )
            await asyncio.to_thread(self.client.remove_service, service_name)
            raise

        # Persist exactly what teardown must delete: the cluster root alone
        # would lose the generated service name.
        self.delivered_url = f"{url}/system/services/{service_name}"
        return self.delivered_url

    async def _get_file_name(self, file_reference):
        if file_reference.name:
            filename = os.path.basename(file_reference.name)
            if re.match(r"^[^./\\]+(\.[^./\\]+)+$", filename):
                return filename
        return os.path.basename(urlparse(file_reference.url).path)

    async def _upload_input_files(self, service_name, service):
        files = self.payload.oscar_input_files
        inputs = service.get("input")
        if not isinstance(inputs, list) or not inputs:
            raise VREConfigurationError("OSCAR service does not define an input path")
        storage_input = next(
            (
                item
                for item in inputs
                if isinstance(item, dict)
                and item.get("storage_provider", item.get("provider"))
                in {"minio", "minio.default"}
            ),
            None,
        )
        input_path = storage_input.get("path") if storage_input else None
        if not isinstance(input_path, str) or not input_path.strip(" /"):
            raise VREConfigurationError(
                "OSCAR service does not define a MinIO input path"
            )
        provider = storage_input.get(
            "storage_provider", storage_input.get("provider", "minio")
        )
        if provider == "minio":
            provider = "minio.default"

        all_upload_successful = True
        for file_reference in files:
            filename = self._get_file_name(file_reference)
            logger.debug(f"Uploading OSCAR input file {filename}")
            try:
                await asyncio.to_thread(
                    self.client.upload_url,
                    service_name,
                    provider,
                    file_reference.url,
                    os.path.join(input_path, filename),
                )
            except Exception as ex:
                all_upload_successful = False
                logger.error(f"Error uploading OSCAR input file {filename}: {ex}")

        if not all_upload_successful:
            raise ExternalServiceError("One or more OSCAR input files failed to upload")

    async def _get_file_content(self, file_reference):
        content = file_reference.properties.get("content")
        if content is None:
            source = file_reference.url or file_reference.id
            content = await self._fetch_file(source, as_binary=True)
        return content

    async def _invoke_service(self, service_name, files):
        all_invoke_successful = True
        for file_reference in files:
            try:
                content = await self._get_file_content(file_reference)
                await asyncio.to_thread(
                    self.client.run_service,
                    service_name,
                    file_content=content,
                    timeout=OSCAR_RUN_TIMEOUT,
                )
                logger.debug(f"OSCAR service {service_name} invoked successfully")
            except Exception as ex:
                all_invoke_successful = False
                logger.error(f"Error invoking OSCAR service: {ex}")

        if not all_invoke_successful:
            raise ExternalServiceError("One or more OSCAR service invocations failed")

    async def delete(self):
        # Prefer the delivered URL (runner hint, or remembered by post()):
        # the service name is its basename, so teardown needs no FDL
        # re-download and no service-resolution round-trip. The crate
        # fallback exists for direct same-instance use without either.
        delivered = getattr(self, "delivered_url", None)
        if delivered:
            service_name = delivered.rstrip("/").rsplit("/", 1)[-1]
            url = delivered.rsplit("/system/services/", 1)[0]
        else:
            fdl_json = await self._get_fdl_from_crate()
            service_name = fdl_json["name"]
            url = self.svc_url

        logger.info(f"Deleting OSCAR service {service_name}")
        client = self._oscar_client_factory(url, self.token)
        try:
            await asyncio.to_thread(client.remove_service, service_name)
        except Exception as ex:
            raise ExternalServiceError(f"Error deleting OSCAR service: {ex}") from ex


vre_factory.register(OSCAR_PROGRAMMING_LANGUAGE, VREOSCAR, OSCAR_DEFAULT_SERVICE)
