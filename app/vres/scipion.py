from .base_vre import VRE, vre_factory
import logging
from fastapi import HTTPException
from vre_rocrate import SCIPION_PROGRAMMING_LANGUAGE
from app.constants import SCIPION_DEFAULT_SERVICE

logger = logging.getLogger(__name__)


class VREScipion(VRE):
    # Dummy: no Scipion API is driven yet, the request only yields the
    # provider URL, so the VRE is not listed by GET /vres.
    is_dummy = True

    def get_default_service(self):
        return SCIPION_DEFAULT_SERVICE

    def post(self):
        return self.svc_url


vre_factory.register(SCIPION_PROGRAMMING_LANGUAGE, VREScipion)
