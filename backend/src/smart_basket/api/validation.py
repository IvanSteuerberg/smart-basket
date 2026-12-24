"""What a request may bring before it reaches the database.

PostgreSQL holds neither the NUL character nor half of a surrogate pair in a text, nor an id
past its `bigint`. Sent on, one of them is a server error instead of a 422 for whoever wrote it.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, Field

TEXT_ERROR = "El texto contiene caracteres que no son válidos."


def _storable(value: str) -> str:
    if any(char == "\0" or "\ud800" <= char <= "\udfff" for char in value):
        raise ValueError(TEXT_ERROR)
    return value


#: The id of a row, within a `bigint`.
RowId = Annotated[int, Field(gt=0, le=2**63 - 1)]

#: A text of a request body that is looked up or stored.
StorableText = Annotated[str, AfterValidator(_storable)]


async def check_address(request: Request) -> None:
    """The same for the path and the parameters of every route."""
    parts = [request.scope["path"]]
    for name, value in request.query_params.multi_items():
        parts += (name, value)
    if any("\0" in part for part in parts):
        raise HTTPException(status_code=422, detail=TEXT_ERROR)


async def invalid_request(_request: Request, error: Exception) -> JSONResponse:
    """FastAPI's own answer without what was sent, which JSON may not be able to say back."""
    assert isinstance(error, RequestValidationError)
    detail = [{k: v for k, v in found.items() if k != "input"} for found in error.errors()]
    return JSONResponse({"detail": jsonable_encoder(detail)}, status_code=422)
