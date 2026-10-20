"""Domain-specific exceptions for VRE operations"""

import httpx


class TransientHTTPError(httpx.HTTPStatusError):
    """HTTP response status worth retrying (408, 429, 5xx).

    Raised by the shared HTTP helpers in :mod:`app.http`; carries the full
    ``request``/``response`` like any :class:`httpx.HTTPStatusError` so
    callers can uniformly map HTTP failures to domain errors.
    """

    pass


class VREError(Exception):
    """Base exception for all VRE-related errors"""

    pass


class VaultError(Exception):
    """Raised when communication with the EGI Secret Store (HashiCorp Vault) fails."""

    pass


class VREConfigurationError(VREError):
    """Raised when the crate does not contain enough information to resolve a service."""

    pass


class WorkflowConfigurationError(VREError):
    """Raised when workflow configuration is invalid"""

    pass


class WorkflowURLError(WorkflowConfigurationError):
    """Raised when workflow URL is missing or malformed"""

    pass


class FileProcessingError(VREError):
    """Raised when file processing fails"""

    pass


class UnsupportedBinderSource(WorkflowConfigurationError):
    pass


class ExternalServiceError(VREError):
    """Raised when external service (Galaxy, Binder, etc.) fails"""

    pass


class VREUnavailableError(ExternalServiceError):
    """Raised when a pre-dispatch healthcheck finds the VRE provider unavailable."""

    pass


class GalaxyAPIError(ExternalServiceError):
    """Raised when Galaxy API communication fails"""

    pass


class ScienceMeshAPIError(ExternalServiceError):
    pass


class InvalidGalaxyResponseError(ExternalServiceError):
    """Raised when Galaxy API returns unexpected response"""

    pass


class InvalidResponseError(ExternalServiceError):
    """Raised when external service returns unexpected response"""

    pass


class ExternalDataSourceError(VREError):
    """Raised when external source fails"""

    pass


class MissingOCMParameters(VREConfigurationError):
    """Raised when OCM share request misses required entities (receiver, owner, sender, destination)"""

    pass


class OCMSigningKeyError(VREError):
    """Raised when the key that signs OCM requests cannot be loaded."""

    pass


class MissingRRPParameters(VREConfigurationError):
    """Raised when the crate misses information required to launch an RRP project"""

    pass


class RRPAPIError(ExternalServiceError):
    """Raised when RRP API communication fails"""

    pass


class IMError(Exception):
    """Base exception for all IM-related errors"""


class VREAuthenticationError(VREError):
    """Raised when authentication with VRE service fails"""

    pass
