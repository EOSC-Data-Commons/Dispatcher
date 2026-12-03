from .base_vre import VRE, vre_factory
import hashlib
import json
import httpx
import logging
import requests
import uuid
from vre_rocrate import SCIENCEMESH_PROGRAMMING_LANGUAGE
from app.constants import (
    SCIENCEMESH_DEFAULT_DOMAIN,
    SCM_SHARE_WITH_INPUT_PARAM,
)
from app.config import settings
from app.exceptions import MissingOCMParameters, ScienceMeshAPIError
from app import http as app_http
from .utils.http_signature import OCMSignatureAuth, load_signing_key
from .utils.token_utils import extract_user_from_token

logger = logging.getLogger(__name__)

SERVICE_DEEP_LINK = "/files/data-repositories"


class VREScienceMesh(VRE):
    async def post(self):
        svc_url = self.svc_url
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        data = await self.create_ocm_share_request()
        auth = OCMSignatureAuth(load_signing_key(settings.ocm_signing_key_file))

        # OCMSignatureAuth implements requests.AuthBase. Sign the exact
        # serialized request offline, then send those bytes through httpx.
        prepared = requests.Request(
            "POST", f"{svc_url}/ocm/shares", headers=headers, json=data
        ).prepare()
        prepared = auth(prepared)

        try:
            logger.info(f"{self.__class__.__name__}: calling {svc_url}")
            response = await app_http.post(
                prepared.url, headers=prepared.headers, content=prepared.body
            )
            logger.info(f"{self.__class__.__name__}: returned {response.text}")
        except httpx.HTTPError as e:
            logger.error(f"{self.__class__.__name__}: API request failed: {e}")
            raise ScienceMeshAPIError("ScienceMesh API call failed") from e
        return svc_url + SERVICE_DEEP_LINK

    async def create_ocm_share_request(self):
        pkg = self.payload
        # Ignore case: the CERNBox tool in custom-tool-list names the input "Shared with"
        inputs = {p.name.lower(): p for p in pkg.workflow_inputs}
        receiver_param = inputs.get(SCM_SHARE_WITH_INPUT_PARAM.lower())
        receiver = receiver_param.default_value if receiver_param else None
        if not isinstance(receiver, str) or not receiver:
            raise MissingOCMParameters(
                f"Missing required parameter '{SCM_SHARE_WITH_INPUT_PARAM}' to dispatch via OCM to a ScienceMesh VRE"
            )

        # Extract sender/owner from access token (verified locally)
        token_user = extract_user_from_token(self.token)
        sender_userid = token_user.sub
        sender_name = token_user.name or token_user.sub
        resource_id = self._resource_id()
        ocm_share_request = {
            "shareWith": f"{receiver}@{SCIENCEMESH_DEFAULT_DOMAIN}",
            "name": pkg.root_name,
            "description": pkg.root_description,
            "providerId": str(uuid.uuid4()),  # must be unique for each share
            "resourceId": resource_id,
            "owner": sender_userid,
            "senderDisplayName": sender_name,
            "sender": self._generate_ocm_address(sender_userid),
            "resourceType": "ro-crate",
            "shareType": "user",
            "protocol": {
                "name": "multi",
                "embedded": {"payload": pkg.raw_crate},
            },
        }
        logger.info(f"OCM share request {ocm_share_request}")
        return ocm_share_request

    def _resource_id(self) -> str:
        """Deterministic share ID: uuid-shaped SHA-256 of the canonicalized raw crate.

        Re-sharing the identical crate yields the identical resourceId, so
        repeated dispatch of the same RO-Crate maps to the same OCM resource.
        """
        canonical = json.dumps(
            self.payload.raw_crate, sort_keys=True, separators=(",", ":")
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).digest()
        return str(uuid.UUID(bytes=digest[:16]))

    def _generate_ocm_address(self, sender_userid: str | None):
        # Generate an OCM address out of the sender user ID, that is ensure the host matches the dispatcher's public FQDN
        # e.g. rasmus.oscar.welander@egi.eu becomes rasmus.oscar.welander@egi.eu@<dispatcher's public FQDN>
        if not sender_userid:
            sender_userid = "eosc-dc-user"
        ocm_sending_server = settings.host
        if ocm_sending_server is None or ocm_sending_server == "":
            # this is only valid for unit testing
            logger.warning(
                "No host configured for OCM sending server, using 'localhost' for testing purposes"
            )
            ocm_sending_server = "localhost"
        logger.info(f"OCM sending server {ocm_sending_server}")
        return sender_userid + "@" + ocm_sending_server


vre_factory.register(
    SCIENCEMESH_PROGRAMMING_LANGUAGE,
    VREScienceMesh,
    f"https://{SCIENCEMESH_DEFAULT_DOMAIN}",
)
