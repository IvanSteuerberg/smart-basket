"""Install a reviewed batch of original product photos from a private local folder.

The input is a JSON list of {product, photos}. Product is the exact current shelf
identity (see IDENTITY). Each photo gives file, sha256, original_url and reason.
For a gallery each photo also has a distinct variant. The first is its cover.
An existing gallery may be extended by supplying the unchanged photos followed
by new ones. The reviewed cover and every existing label must be identical.
For an archived flyer page, include offer=[flyer_id, page, position] and
window={width, height, box: [left, top, right, bottom]} in original pixels.
Check these windows visually. Exclude captions, prices and other products.
Preview first, then use --apply with the printed fingerprint on the same batch.
No network reads. The journal alongside the input retains all review evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import text

from smart_basket.config import get_settings
from smart_basket.db import session_scope
from smart_basket.photos import (
    FlyerWindow,
    PhotoStore,
    VariantPhoto,
    local_photo_key,
    placeholder,
    shrink,
    variant_photos,
)

IDENTITY = (
    "id",
    "chain_code",
    "chain_sku",
    "name",
    "packaging",
    "base_unit",
    "base_quantity",
    "pack_count",
)


def _journal(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, default=str)
        file.flush()
        os.fsync(file.fileno())


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _prepare(folder: Path, plan: list[dict]) -> tuple[dict, dict, dict]:
    identities: dict[int, dict] = {}
    galleries: dict[int, list[VariantPhoto]] = {}
    files: dict[str, bytes] = {}
    for entry in plan:
        product, photos = entry["product"], entry["photos"]
        product_id = product["id"]
        if type(product_id) is not int or product_id in identities or not 1 <= len(photos) <= 12:
            raise ValueError(f"Bad or repeated product {product_id}")
        identities[product_id] = product
        options = galleries[product_id] = []
        for record in photos:
            source = (folder / record["file"]).resolve()
            if (
                not source.is_relative_to(folder)
                or not record["original_url"].startswith("https://")
                or not record["reason"].strip()
            ):
                raise ValueError(f"Missing evidence for {product_id}")
            content = source.read_bytes()
            if _digest(content) != record["sha256"]:
                raise ValueError(f"Source changed for {product_id}")
            webp = (
                FlyerWindow.model_validate(record["window"]).thumbnail(content)
                if "window" in record
                else shrink(content)
            )
            key = _digest(webp)[:32]
            url = f"/api/photos/{key[:2]}/{key}.webp"
            label = record["variant"] if len(photos) > 1 else "Cover"
            if any(p.image_url == url or p.label.casefold() == label.casefold() for p in options):
                raise ValueError(f"Duplicate photo or label for {product_id}")
            options.append(VariantPhoto(label=label, image_url=url))
            files[url] = webp
    if not identities:
        raise ValueError("Empty photo batch")
    return identities, galleries, files


def _check_sources(session: Any, plan: list[dict]) -> None:
    """Check page coordinates against the actual offer, not just a plausible URL."""
    pages = {
        row.id: row
        for row in session.execute(
            text("""
                select fp.chain_product_id as id, fp.flyer_id, fp.page, fp.position,
                       pg.image_url, pg.image_sha256
                from flyer_product fp join flyer_page pg using (flyer_id, page)
                where fp.chain_product_id = any(:ids)
            """),
            {"ids": [entry["product"]["id"] for entry in plan]},
        )
    }
    for entry in plan:
        product_id = entry["product"]["id"]
        page = pages.get(product_id)
        for record in entry["photos"]:
            if "window" not in record:
                if page and record["original_url"] == page.image_url:
                    raise ValueError("a flyer page is not a product photo")
                continue
            if (
                page is None
                or record["original_url"] != page.image_url
                or record["sha256"] != page.image_sha256
                or record["offer"] != [page.flyer_id, page.page, page.position]
            ):
                raise ValueError(f"Unverified flyer position for {product_id}")


def _current(session: Any, ids: list[int], lock: bool = False) -> dict[int, dict]:
    rows = session.execute(
        text(
            """
            select p.id, c.code as chain_code, p.chain_sku, p.name, p.packaging,
                   p.base_unit, p.base_quantity, p.pack_count, p.image_url
            from chain_product p join chain c on c.id=p.chain_id
            where p.id=any(:ids) and p.is_active and exists (
                select 1 from chain_product_zone z
                where z.chain_product_id=p.id and z.is_available)
            order by p.id
        """
            + (" for update of p" if lock else "")
        ),
        {"ids": ids},
    ).mappings()
    return {row["id"]: dict(row) for row in rows}


def install(path: Path, approval: str | None) -> None:
    settings = get_settings()
    store = PhotoStore(settings.photos_dir)
    plan = json.loads(path.read_bytes())
    identities, galleries, files = _prepare(path.resolve().parent, plan)
    ids = sorted(identities)
    with session_scope() as session:
        mode = "" if approval else " read only"
        session.execute(text("set transaction isolation level repeatable read" + mode))
        session.execute(text("set local lock_timeout='3s'"))
        _check_sources(session, plan)
        before = _current(session, ids, lock=bool(approval))
        if set(before) != set(ids):
            raise ValueError("Inactive or unavailable products")
        expected = {}
        extensions = {}
        for i, row in before.items():
            current = json.loads(json.dumps({k: row[k] for k in IDENTITY}, default=str))
            if current != identities[i]:
                raise ValueError(f"Listing changed for {i}")
            if row["image_url"] and not placeholder(row["image_url"]):
                previous = variant_photos(settings.data_dir, row)
                if (
                    not previous
                    or galleries[i][: len(previous)] != previous
                    or len(galleries[i]) <= len(previous)
                ):
                    raise ValueError(f"Already has a photo: {i}")
                extensions[i] = [option.model_dump() for option in previous]
            expected[i] = dict(row, image_url=galleries[i][0].image_url)
        changes = {
            "plan": plan,
            "before": before,
            "expected": expected,
            "images": {url: _digest(content) for url, content in files.items()},
            "extended": extensions,
        }
        token = _digest(json.dumps(changes, sort_keys=True, default=str).encode())
        print(
            "products",
            len(ids),
            "photos",
            sum(map(len, galleries.values())),
            "galleries",
            sum(len(g) > 1 for g in galleries.values()),
            "preview",
            token,
            flush=True,
        )
        if not approval:
            return
        if approval != token:
            raise ValueError("Preview changed")
        tag = f"reviewed-photos-{token[:12]}"
        _journal(path.with_name(tag + "-before.json"), changes)
        for url, content in files.items():
            if store.install_reviewed(content) != url or local_photo_key(url) is None:
                raise ValueError("Unexpected photo URL")
        for i in ids:
            group = galleries[i]
            if len(group) > 1:
                store.install_variants(settings.data_dir, expected[i], group)
                if variant_photos(settings.data_dir, expected[i]) != group:
                    raise ValueError(f"Gallery failed verification for {i}")
            session.execute(
                text("update chain_product set image_url=:url where id=:id"),
                {"url": expected[i]["image_url"], "id": i},
            )
        if _current(session, ids) != expected:
            raise ValueError("Photo assignments did not match preview")
        _journal(path.with_name(tag + "-after.json"), expected)
    print("committed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--apply", metavar="PREVIEW_SHA256")
    args = parser.parse_args()
    install(args.plan, args.apply)
