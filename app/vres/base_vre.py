import sys
from app.services.im import IM
from vre_rocrate import RuntimePlatform, VREPayload
from abc import ABC, abstractmethod
from typing import Any, Callable, ClassVar, Mapping, Protocol, runtime_checkable
from app.exceptions import VREConfigurationError
from .utils.health import check_service_alive
import logging

logger = logging.getLogger(__name__)


class ROCrateValidationError(Exception):
    pass


@runtime_checkable
class IMClientProtocol(Protocol):
    """Minimal contract of the external IM client used by VRE.setup_service."""

    def run_service(self, rp: RuntimePlatform) -> Mapping[str, Any] | None: ...


class VRE(ABC):
    is_dummy: ClassVar[bool] = False

    def __init__(
        self,
        token: str,
        request_id: int,
        update_state: Callable,
        im_factory: Callable[[str | None], IMClientProtocol] | None = None,
        payload: VREPayload | None = None,
        **kwargs,
    ) -> None:
        self.payload = payload
        self.token = token
        self._update_state = update_state
        self._request_id = request_id
        self._im_factory = im_factory or self._default_im_factory
        self._deployed_via_im = False
        self.svc_url = self.setup_service().rstrip("/")
        self.check_health()
        for key, value in kwargs.items():
            setattr(self, key, value)

    @abstractmethod
    def get_default_service(self) -> str:
        pass

    def get_healthcheck_url(self) -> str:
        """URL probed by check_health() to verify provider availability.

        Override in subclasses to point to a lightweight provider-specific
        endpoint. The default probes the service root URL.
        """
        return self.svc_url

    def check_health(self) -> None:
        """Fail fast if the VRE provider for the resolved service is unavailable.

        Skipped for services deployed via the Infrastructure Manager — their
        URL does not exist before deployment.
        """
        if self._deployed_via_im:
            return
        check_service_alive(self.get_healthcheck_url())

    def setup_service(self) -> str:
        rp = self._get_runtime_platform()
        return self._resolve_service_url(rp)

    def _get_runtime_platform(self) -> str | RuntimePlatform | None:
        """Read runtimePlatform from the VRE payload workflow descriptor."""
        if self.payload is not None:
            return self.payload.workflow.runtime_platform
        return None

    def _resolve_service_url(self, dest: str | RuntimePlatform | None) -> str:
        if dest is None:
            return self.get_default_service()

        # Plain string: direct URL (e.g. runtimePlatform: "https://usegalaxy.eu/")
        if isinstance(dest, str):
            return dest

        # RuntimePlatform with installUrl – delegate to Infrastructure Manager.
        if dest.install_url is not None:
            logger.error(f"IM dest {dest}")
            im_client = self._im_factory(self.token, self.update_task_status)  # type: ignore[arg-type]
            if not isinstance(im_client, IMClientProtocol):
                raise TypeError(
                    "Injected IM factory must return an object implementing IMClientProtocol"
                )
            outputs = im_client.run_service(dest)
            if outputs is None:
                raise VREConfigurationError("Failed to deploy service via IM")
            self._deployed_via_im = True
            return outputs.get("url", self.get_default_service())

        raise VREConfigurationError(f"Invalid runtimePlatform: {dest!r}")

    def update_task_status(self, stage):
        self._update_state(state="PROGRESS", meta={"stage": stage})

    @staticmethod
    def _default_im_factory(
        token: str | None, update_task_status: Callable[[str], None]
    ) -> IMClientProtocol:
        return IM(token, update_task_status)

    @abstractmethod
    def post(self):
        pass


class VREFactory:
    instance: "VREFactory | None" = None
    table: dict[str, type] = {}

    def __new__(cls, *args, **kwargs):
        if not cls.instance:
            cls.instance = super(VREFactory, cls).__new__(cls, *args, **kwargs)
        return cls.instance

    def is_registered(self, vre_type):
        return vre_type in self.table

    def register(self, vre_type, cls):
        if self.is_registered(vre_type):
            raise ValueError(f"{vre_type} already registered")
        self.table[vre_type] = cls

    def supported_types(self) -> list[str]:
        """Programming-language identifiers clients may put in a crate.

        Dummy implementations are left out: they exist for development
        convenience and are nothing to offer a user.
        """
        return sorted(lang for lang, cls in self.table.items() if not cls.is_dummy)

    def __call__(
        self,
        token: str,
        request_id: int,
        update_state: Callable,
        payload: VREPayload | None = None,
        **kwargs,
    ):
        if payload is None:
            raise ValueError("payload is required")
        elang = payload.programming_language
        if not self.is_registered(elang):
            raise ValueError(f"Unsupported workflow language {elang}")
        logger.debug(f"elang {elang}")
        logger.debug(self.table[elang])
        return self.table[elang](
            token=token,
            request_id=request_id,
            update_state=update_state,
            payload=payload,
            **kwargs,
        )


vre_factory = VREFactory()

if __name__ == "__main__":
    with open(sys.argv[1]) as j:
        vre_factory(j.read())
