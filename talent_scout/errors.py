"""Domain error hierarchy for Talent Market Scout Agent."""


class ScoutError(Exception):
    """Base error for all domain errors in Talent Market Scout."""

    def __init__(
        self,
        message: str,
        *,
        run_id: str | None = None,
        node: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.run_id = run_id
        self.node = node


class InvalidRequest(ScoutError):
    """Raised when a hiring request is malformed or unprocessable."""


class ApiExhausted(ScoutError):
    """Raised when the jobs API exhausts retries or rate limits."""


class MalformedOutput(ScoutError):
    """Raised when model output fails schema validation after repair."""


class InsufficientData(ScoutError):
    """Raised when evidence is too thin for normal synthesis."""


class ConfigError(ScoutError):
    """Raised when required configuration or secrets are missing or invalid."""
