"""The app's small copies of the product photos.

In the containers Caddy serves the copies that exist straight from the shared volume; this route
answers the ones still to be made, and all of them in development.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Path
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.config import get_settings
from smart_basket.db.engine import get_session
from smart_basket.photos import PhotoStore, copied

SessionDep = Annotated[Session, Depends(get_session)]

router = APIRouter(tags=["photos"])

FOREVER = "public, max-age=31536000, immutable"


@lru_cache
def get_photo_store() -> PhotoStore:
    return PhotoStore(get_settings().photos_dir)


@router.get("/photos/{shard}/{key}.webp", response_class=Response)
def photo(
    shard: str,
    key: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")],
    session: SessionDep,
    store: Annotated[PhotoStore, Depends(get_photo_store)],
) -> Response:
    """The copy of a photo, or the way to the original while it is being made."""
    if shard != key[:2]:
        raise HTTPException(status_code=404)
    file = store.file(key)
    if file.exists():
        return FileResponse(file, media_type="image/webp", headers={"Cache-Control": FOREVER})
    if store.missing(key):
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    # Only an address of the catalog is ever fetched, never one the request brings.
    url = session.execute(
        text("select image_url from chain_product where md5(image_url) = :key limit 1"),
        {"key": key},
    ).scalar()
    if url is None or not copied(url):
        raise HTTPException(status_code=404)
    if store.refused(urlsplit(url).hostname or ""):
        # A redirect here would immediately repeat a refused automatic request.
        return Response(status_code=503, headers={"Cache-Control": "no-store"})
    store.ask(url)
    return RedirectResponse(url, status_code=302, headers={"Cache-Control": "no-store"})
