"""Error taxonomy (section 7.9). Every API error returns
{"error": {"code": ..., "message": ..., "correlation_id": ...}}."""
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .context import get_correlation_id
from .logging import log
from .telemetry import record_exception


class AppError(Exception):
    status = 500
    code = "INTERNAL_ERROR"

    def __init__(self, message: str = "", code: str = "", status: int = 0):
        super().__init__(message or self.code)
        self.message = message or self.code
        if code:
            self.code = code
        if status:
            self.status = status


class NotFound(AppError):
    status, code = 404, "NOT_FOUND"


class Conflict(AppError):
    status, code = 409, "DB_CONFLICT"


class ValidationFailed(AppError):
    status, code = 422, "VALIDATION_ERROR"


class AuthInvalid(AppError):
    status, code = 401, "AUTH_INVALID"


class Forbidden(AppError):
    status, code = 403, "AUTH_FORBIDDEN"


class DependencyUnavailable(AppError):
    status, code = 503, "DEP_UNAVAILABLE"


class DependencyTimeout(AppError):
    status, code = 504, "DEP_TIMEOUT"


class GuardrailBlocked(AppError):
    status, code = 422, "GUARDRAIL_BLOCKED"


class ConfigError(AppError):
    status, code = 500, "CONFIG_ERROR"


def _body(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message, "correlation_id": get_correlation_id()}}


def install_error_handlers(app) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        record_exception(exc, exc.code)
        if exc.status >= 500:
            log("request.failed", 40, error_code=exc.code, path=request.url.path, status=exc.status)
        return JSONResponse(_body(exc.code, exc.message), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        fields = [".".join(str(p) for p in e.get("loc", [])) for e in exc.errors()]
        return JSONResponse(_body("VALIDATION_ERROR", f"Invalid fields: {', '.join(fields)}"), status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        record_exception(exc, "INTERNAL_ERROR")
        # exception type only - messages may contain data
        log("request.unhandled_exception", 40, error_code="INTERNAL_ERROR", path=request.url.path,
            reason=type(exc).__name__)
        return JSONResponse(_body("INTERNAL_ERROR", "Unexpected error"), status_code=500)
