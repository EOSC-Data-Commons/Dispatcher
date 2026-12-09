"""Provider adapter for the Reproducible Research Platform (RRP).

Mirrors the RRP flow of the reference implementation in req-packager's mocked
dispatcher: create a project (docker image + zenodo data mounts), wait until it
is ready, clone the tool repository, check out the default branch, stage the
data and finally return the project's URL.

Every call goes through the shared HTTP layer (:mod:`app.http`), so transient
RRP failures are retried per request, and every stage boundary is an
``update_task_status`` write — the heartbeat the recovery manager watches.

Everything the flow needs comes off ``VREPayload`` (``workflow.docker_image``,
``workflow_url``, ``input_dataset`` and the file-bound ``workflow_inputs``); the
crate graph is never walked here. That is the ``vre_rocrate`` surface as of the
pinned v0.2.0, whose ``RocrateBuilder`` writes exactly this shape of crate.
"""

import asyncio
import logging
from typing import Any, Callable
from urllib.parse import unquote

import httpx

from .base_vre import VRE, vre_factory
from app import exceptions
from app import http as app_http
from app.config import settings
from vre_rocrate import RRP_PROGRAMMING_LANGUAGE
from app.constants import (
    RRP_CREATE_PROJECT_PATH,
    RRP_DEFAULT_BRANCH,
    RRP_DEFAULT_RESOURCES,
    RRP_DEFAULT_SERVICE,
    RRP_DOI_URL_PREFIX,
    RRP_ROOT_PATH_PREFIX,
)

logger = logging.getLogger(__name__)

RRP_PROJECT_DESCRIPTION = "Created via EOSC Dispatcher"
RRP_INPUT_PARAM_PREFIX = "#input-"
# Where a tool that takes the whole Zenodo record (no file slots) gets it staged.
RRP_WHOLE_DATASET_MOUNT = "data"
RRP_DATA_AVAILABLE = "Available"
RRP_CREATION_READY = "Ready"
RRP_EXECUTION_SUCCESS = "Success"


class VRERRP(VRE):
    """Launch a project on the Reproducible Research Platform (RRP).

    Teardown gap: an RRP project is remote state on shared infrastructure, but
    the provider's project-delete endpoint is not implemented here, so
    :meth:`delete` only warns — projects have to be removed in the RRP UI.
    """

    async def post(self) -> str:
        image = self._get_docker_image()
        repository_url = self._get_repository_url()
        data_mounts = self._build_data_mounts()

        project_url, project_code = await self._create_project(image, data_mounts)

        await self.update_task_status("Waiting for RRP project creation")
        await self._poll_until(
            project_url,
            lambda project: project.get("creationStatus") == RRP_CREATION_READY,
            "project creation",
        )

        await self.update_task_status("Cloning tool repository")
        execution_url = await self._clone_repository(project_url, repository_url)
        await self._poll_until(
            execution_url,
            lambda execution: execution.get("status") == RRP_EXECUTION_SUCCESS,
            "repository clone",
        )

        await self.update_task_status("Checking out branch")
        await self._checkout_branch(project_url)

        await self.update_task_status("Staging data")
        await self._retrieve_data(project_url)
        await self._poll_until(
            project_url,
            lambda project: self._is_all_data_available(project, data_mounts),
            "data staging",
        )

        return f"{self.svc_url}/projects/{project_code}"

    async def delete(self) -> None:
        """Warn instead of tearing down — see the class docstring teardown gap."""
        logger.warning(
            "%s: RRP project teardown is not implemented, %s stays allocated",
            type(self).__name__,
            getattr(self, "delivered_url", self.svc_url),
        )

    # ------------------------------------------------------------------
    # Project creation
    # ------------------------------------------------------------------

    async def _create_project(
        self, image: str, data_mounts: list[dict]
    ) -> tuple[str, str]:
        """Create an RRP project; return its API URL and its UI project code."""
        payload = {
            "image": image,
            "name": f"eosc-{self._request_id}",
            "description": RRP_PROJECT_DESCRIPTION,
            "resources": RRP_DEFAULT_RESOURCES,
            "dataMounts": data_mounts,
        }
        response = await self._request(
            "POST",
            f"{self.svc_url}{RRP_CREATE_PROJECT_PATH}",
            json=payload,
        )
        body = self._json_object(response, "project creation")
        project_url = body.get("id")
        if not project_url:
            raise exceptions.InvalidResponseError(
                "RRP project creation response misses the project 'id'"
            )
        # Resolved here rather than at the end of post(): a project that
        # cannot be named to the user is a failure worth failing fast on.
        return project_url, self._project_code(response.headers.get("Location", ""))

    async def _clone_repository(self, project_url: str, repository_url: str) -> str:
        response = await self._request(
            "POST", f"{project_url}/clone", json={"repositoryUrl": repository_url}
        )
        body = self._json_object(response, "repository clone")
        execution_url = body.get("execution")
        if not execution_url:
            raise exceptions.InvalidResponseError(
                "RRP clone response misses the 'execution' URL"
            )
        return execution_url

    async def _checkout_branch(self, project_url: str) -> None:
        await self._request(
            "POST", f"{project_url}/checkout", json={"ref": RRP_DEFAULT_BRANCH}
        )

    async def _retrieve_data(self, project_url: str) -> None:
        await self._request("POST", f"{project_url}/data")

    # ------------------------------------------------------------------
    # Payload assembly
    # ------------------------------------------------------------------

    def _get_docker_image(self) -> str:
        """Docker image of the tool, carried on the crate's workflow entity."""
        image = self.payload.workflow.docker_image
        if not isinstance(image, str) or not image:
            raise exceptions.MissingRRPParameters(
                "Missing 'dockerImage' on the workflow to dispatch to RRP"
            )
        return image

    def _get_repository_url(self) -> str:
        """Tool repository URL: the crate's workflow URL."""
        url = self.payload.workflow_url
        if not url:
            raise exceptions.MissingRRPParameters(
                "Missing tool repository URL (workflow URL) to dispatch to RRP"
            )
        return url

    def _build_data_mounts(self) -> list[dict]:
        """Build dataMounts from the crate's file-bound input slots.

        mountPath is the tool-declared slot id (FormalParameter id minus
        the ``#input-`` prefix), path is the file's dataset-relative path
        (see ``_file_dataset_path``). A tool without file-bound slots takes
        the whole record, so it gets mounted once under ``data``.
        """
        doi = self._get_dataset_doi()
        mounts = []
        for param in self.payload.workflow_inputs:
            file_ref = self.payload.file_for_input(param)
            if file_ref is None:
                continue
            mounts.append(
                {
                    "mountPath": param.id.removeprefix(RRP_INPUT_PARAM_PREFIX),
                    "source": {"type": "zenodo", "doi": doi},
                    "path": self._file_dataset_path(file_ref),
                }
            )
        if not mounts:
            mounts.append(
                {
                    "mountPath": RRP_WHOLE_DATASET_MOUNT,
                    "source": {"type": "zenodo", "doi": doi},
                }
            )
        return mounts

    def _get_dataset_doi(self) -> str:
        """DOI of the crate's input dataset, taken from ``input_dataset``
        (never by walking the crate graph)."""
        dataset = self.payload.input_dataset
        if dataset is None:
            raise exceptions.MissingRRPParameters(
                "Missing dataset in the crate to dispatch to RRP"
            )
        url = dataset.url
        if not url.startswith(RRP_DOI_URL_PREFIX):
            raise exceptions.MissingRRPParameters(
                f"RRP dispatch requires a doi.org dataset URL, got: {url!r}"
            )
        doi = url.removeprefix(RRP_DOI_URL_PREFIX)
        if not doi:
            raise exceptions.MissingRRPParameters(
                "Empty DOI in the crate's dataset URL"
            )
        return doi

    def _file_dataset_path(self, file_ref) -> str:
        """Dataset-relative path of a file: the URL-decoded segment after the
        first '/files/' in its URL (zenodo layout), falling back to its name."""
        url = file_ref.url or ""
        marker = "/files/"
        idx = url.find(marker)
        if idx != -1:
            path = url[idx + len(marker) :].split("?", 1)[0].split("#", 1)[0]
            return unquote(path).removeprefix(RRP_ROOT_PATH_PREFIX)
        return (file_ref.name or file_ref.id).removeprefix(RRP_ROOT_PATH_PREFIX)

    @staticmethod
    def _is_all_data_available(project: dict, data_mounts: list[dict]) -> bool:
        data_status = project.get("dataStatus", {})
        return all(
            data_status.get(mount.get("mountPath", ""), {}).get("status", "")
            == RRP_DATA_AVAILABLE
            for mount in data_mounts
        )

    @staticmethod
    def _project_code(location: str) -> str:
        if not location:
            raise exceptions.InvalidResponseError(
                "RRP project creation response misses the 'Location' header"
            )
        return location.rstrip("/").rsplit("/", maxsplit=1)[-1]

    # ------------------------------------------------------------------
    # Transport helpers
    # ------------------------------------------------------------------

    async def _request(
        self, method: str, url: str, json: dict | None = None
    ) -> httpx.Response:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        try:
            return await app_http.request(method, url, headers=headers, json=json)
        except httpx.HTTPError as e:
            logger.error(f"{self.__class__.__name__}: RRP API request failed: {e}")
            raise exceptions.RRPAPIError("RRP API call failed") from e

    @staticmethod
    def _json_object(response: httpx.Response, stage: str) -> dict[str, Any]:
        try:
            return response.json()
        except ValueError as e:
            raise exceptions.InvalidResponseError(
                f"RRP {stage} returned a non-JSON body"
            ) from e

    async def _poll_until(
        self, url: str, is_done: Callable[[dict], bool], stage: str
    ) -> dict:
        """Bounded readiness wait; the last attempt does not sleep needlessly."""
        max_attempts = settings.rrp_poll_max_attempts
        for attempt in range(1, max_attempts + 1):
            body = self._json_object(await self._request("GET", url), f"{stage} poll")
            if is_done(body):
                return body
            if attempt == max_attempts:
                break
            logger.info(
                f"{self.__class__.__name__}: waiting for {stage} "
                f"(attempt {attempt}/{max_attempts})"
            )
            await asyncio.sleep(settings.rrp_poll_interval_seconds)
        raise exceptions.RRPAPIError(
            f"RRP {stage} did not complete after {max_attempts} attempts"
        )


vre_factory.register(RRP_PROGRAMMING_LANGUAGE, VRERRP, RRP_DEFAULT_SERVICE)
