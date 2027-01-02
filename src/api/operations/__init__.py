"""AoiTalk application-side operation declarations for the native server."""

from .declarations import (
    Body,
    Depends,
    File,
    Form,
    Header,
    HTTPAuthorizationCredentials,
    HTTPBearer,
    Path,
    Query,
    RequestValidationError,
    Security,
)
from .registry import Application, Operation, Operations
from .serialization import jsonable_encoder

__all__ = [
    "Application",
    "Body",
    "Depends",
    "File",
    "Form",
    "Header",
    "HTTPAuthorizationCredentials",
    "HTTPBearer",
    "Operation",
    "Operations",
    "Path",
    "Query",
    "RequestValidationError",
    "Security",
    "jsonable_encoder",
]
