"""

Edu-Voice-Ai — Custom Application Exceptions & Standardized Error Responses

"""



from typing import Any, Dict, Optional

from fastapi import Request, status

from fastapi.responses import JSONResponse

from fastapi.exceptions import RequestValidationError

from starlette.exceptions import HTTPException as StarletteHTTPException





class AppException(Exception):

    """Base exception for all application-level errors."""

    def __init__(

        self,

        message: str,

        status_code: int = status.HTTP_400_BAD_REQUEST,

        error_code: str = "BAD_REQUEST",

        details: Optional[Dict[str, Any]] = None,

    ):

        self.message = message

        self.status_code = status_code

        self.error_code = error_code

        self.details = details or {}

        super().__init__(self.message)





class UnauthorizedException(AppException):

    def __init__(self, message: str = "Authentication required or token expired", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_401_UNAUTHORIZED,

            error_code="UNAUTHORIZED",

            details=details,

        )





class ForbiddenException(AppException):

    def __init__(self, message: str = "Insufficient permissions for this operation", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_403_FORBIDDEN,

            error_code="FORBIDDEN",

            details=details,

        )





class TenantAccessDeniedException(AppException):

    def __init__(self, message: str = "Access denied: you do not have access to this organization", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_403_FORBIDDEN,

            error_code="TENANT_ACCESS_DENIED",

            details=details,

        )





class NotFoundException(AppException):

    def __init__(self, resource: str = "Resource", identifier: Optional[str] = None):

        message = f"{resource} not found" if not identifier else f"{resource} '{identifier}' not found"

        super().__init__(

            message=message,

            status_code=status.HTTP_404_NOT_FOUND,

            error_code="NOT_FOUND",

            details={"resource": resource, "identifier": identifier} if identifier else {},

        )





class ConflictException(AppException):

    def __init__(self, message: str = "Resource already exists or constraint violation", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_409_CONFLICT,

            error_code="CONFLICT",

            details=details,

        )





class ValidationException(AppException):

    def __init__(self, message: str = "Validation error", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,

            error_code="VALIDATION_ERROR",

            details=details,

        )





class ConfigurationException(AppException):

    def __init__(self, message: str = "Required service configuration is missing or invalid", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,

            error_code="CONFIGURATION_ERROR",

            details=details,

        )





class VoiceEngineException(AppException):

    def __init__(self, message: str = "Voice Engine communication error", details: Optional[Dict[str, Any]] = None):

        super().__init__(

            message=message,

            status_code=status.HTTP_502_BAD_GATEWAY,

            error_code="VOICE_ENGINE_ERROR",

            details=details,

        )





async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:

    """Standardized handler for application exceptions."""

    return JSONResponse(

        status_code=exc.status_code,

        content={

            "success": False,

            "error": {

                "code": exc.error_code,

                "message": exc.message,

                "details": exc.details,

            },

        },

    )





async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:

    """Standardized handler for Starlette/FastAPI HTTP exceptions."""

    return JSONResponse(

        status_code=exc.status_code,

        content={

            "success": False,

            "detail": str(exc.detail),

            "error": {

                "code": "HTTP_ERROR",

                "message": str(exc.detail),

                "details": {},

            },

        },

    )





async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:

    """Standardized handler for Pydantic request validation errors."""

    errors = []

    for err in exc.errors():

        loc = " -> ".join(str(l) for l in err.get("loc", []))

        errors.append({"field": loc, "issue": err.get("msg", "Invalid value")})

    return JSONResponse(

        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,

        content={

            "success": False,

            "error": {

                "code": "VALIDATION_ERROR",

                "message": "Input validation failed for request payload or query parameters.",

                "details": {"errors": errors},

            },

        },

    )





async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:

    """Fallback handler for unhandled server exceptions (does not leak stack traces in prod).



    The full error is logged server-side with the request id (also returned to the client

    in the X-Request-ID header) so a support report can be matched to the log line. The

    path is logged without its query string, which may carry personal data.

    """

    from app.core.logging import logger

    from app.core.request_context import request_id_for



    request_id = request_id_for(request)



    logger.error(

        "Unhandled error on %s %s (request_id=%s): %s",

        request.method,

        request.url.path,

        request_id,

        type(exc).__name__,

        exc_info=exc,

    )

    return JSONResponse(

        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,

        content={

            "success": False,

            "error": {

                "code": "INTERNAL_SERVER_ERROR",

                "message": "An unexpected error occurred. Please contact system support.",

                "details": {},

            },

        },

        headers={"X-Request-ID": request_id},

    )

