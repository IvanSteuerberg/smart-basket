"""Characteristics that define a canonical, per family (decision 0031).

A characteristic is an attribute of the articles of a level-2 category («family») with a closed
list of values: flavour, variety, filling, diet, species, preparation, shade, fragrance, brand
line, calibre, size… Every canonical of a leaf in the family is its separating values, so a
characteristic has one of three roles:

* `separates`: two canonicals differ if their value differs (flavour, variety, diet, shade).
* `filter`: a shopper filter that never separates canonicals (brand line, calibre).
* `price`: compared by price per unit instead of separating (size, count, packs of equal units).

`plain` says what a list line without a variant accepts: `listed` means only the values marked
`ordinary` (natural, with gluten, whole…), while `any` means every value, because the leaf already
names the species or the kind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

#: Shape of every key of the schema, the same one as `category.key`.
KEY_PATTERN = r"^[a-z0-9_]+$"
_KEY_RE = re.compile(KEY_PATTERN)


class Role(StrEnum):
    """How a characteristic takes part in the identity of a canonical."""

    SEPARATES = "separates"
    FILTER = "filter"
    PRICE = "price"


class Plain(StrEnum):
    """What a list line without a variant accepts from a characteristic."""

    LISTED = "listed"
    ANY = "any"


class SchemaError(ValueError):
    """The characteristics file is not valid or does not fit the loaded taxonomy."""


@dataclass(frozen=True, slots=True)
class Value:
    """One closed value of a characteristic."""

    key: str
    name: str
    forms: tuple[str, ...]
    ordinary: bool = False


@dataclass(frozen=True, slots=True)
class Characteristic:
    """One characteristic of a family, with its values and the leaves it applies to."""

    key: str
    name: str
    role: Role
    values: tuple[Value, ...]
    plain: Plain = Plain.LISTED
    #: Leaf category keys it applies to; empty means every leaf of the family.
    leaves: tuple[str, ...] = ()
    #: The leaves above that it reached only because others joined them in a consolidation
    #: (decision 0036): what those leaves already held is not judged by it.
    widened: tuple[str, ...] = ()
    #: The value a name that does not mention the characteristic gets; `None` means silence is
    #: unknown (a shade or a fragrance, where the chain may have cut the name).
    silent: str | None = None

    def value(self, key: str) -> Value | None:
        return next((value for value in self.values if value.key == key), None)

    @property
    def ordinary_keys(self) -> frozenset[str]:
        """The keys a plain list line accepts: all when `plain` is `any`."""
        if self.plain is Plain.ANY:
            return frozenset(value.key for value in self.values)
        return frozenset(value.key for value in self.values if value.ordinary)


@dataclass(frozen=True, slots=True)
class FamilySchema:
    """The characteristics of one level-2 family."""

    family: str
    characteristics: tuple[Characteristic, ...]

    def characteristic(self, key: str) -> Characteristic | None:
        return next(
            (
                characteristic
                for characteristic in self.characteristics
                if characteristic.key == key
            ),
            None,
        )

    def for_leaf(self, leaf_key: str) -> tuple[Characteristic, ...]:
        """The characteristics that apply to `leaf_key`: those without leaves or listing it."""
        return tuple(
            characteristic
            for characteristic in self.characteristics
            if not characteristic.leaves or leaf_key in characteristic.leaves
        )


@dataclass(frozen=True, slots=True)
class Schema:
    """A parsed characteristics file, keyed by family."""

    version: int
    families: Mapping[str, FamilySchema]


@dataclass(frozen=True, slots=True)
class SchemaSeedReport:
    """How many rows `seed_schema` inserted, updated or removed, and how many it kept although
    the file no longer has them, because products still hold them."""

    characteristics_inserted: int = 0
    characteristics_updated: int = 0
    characteristics_removed: int = 0
    values_inserted: int = 0
    values_updated: int = 0
    values_removed: int = 0
    characteristics_kept: int = 0
    values_kept: int = 0


def parse_schema(data: Mapping[str, Any]) -> Schema:
    """Validate a characteristics object and turn it into a `Schema`.

    Every failure raises `SchemaError` naming the family, characteristic or value involved.
    """
    if not isinstance(data, Mapping):
        raise SchemaError("the characteristics schema must be a JSON object")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise SchemaError(f"schema version must be a positive integer, got {version!r}")
    families_data = data.get("families")
    if not isinstance(families_data, list):
        raise SchemaError("schema families must be a list")

    families: dict[str, FamilySchema] = {}
    for family_data in families_data:
        family = _parse_family(family_data)
        if family.family in families:
            raise SchemaError(f"duplicate family {family.family!r}")
        families[family.family] = family
    return Schema(version=version, families=families)


def load_schema(path: Path) -> Schema:
    """Read a UTF-8 JSON characteristics file and parse it."""
    return parse_schema(json.loads(path.read_text(encoding="utf-8")))


def seed_schema(session: Session, schema: Schema) -> SchemaSeedReport:
    """Insert or update the schema by key, keeping the product values already stored.

    Characteristics and values missing from the file are removed for the families it covers,
    unless a product still holds them: those are kept and counted, because removing them would
    delete the product values with them (the foreign keys cascade). A seed run from an older file
    must never erase what was stored since; to remove a value on purpose, move its products to
    another value first. Families absent from the file are left alone.
    """
    characteristics_inserted = 0
    characteristics_updated = 0
    characteristics_removed = 0
    values_inserted = 0
    values_updated = 0
    values_removed = 0
    characteristics_kept = 0
    values_kept = 0

    for family_key, family in schema.families.items():
        family_id = session.execute(
            text("select id from category where key = :key and level = 2"),
            {"key": family_key},
        ).scalar()
        if family_id is None:
            raise SchemaError(f"family {family_key!r} is not an existing level-2 category")

        existing_characteristics = set(
            session.execute(
                text("select key from characteristic where family_category_id = :family_id"),
                {"family_id": family_id},
            ).scalars()
        )
        wanted_characteristics = {characteristic.key for characteristic in family.characteristics}
        removed = sorted(existing_characteristics - wanted_characteristics)
        if removed:
            result = session.execute(
                text(
                    "delete from characteristic c "
                    "where c.family_category_id = :family_id and c.key = any(:keys) "
                    "and not exists (select 1 from product_characteristic pc "
                    "where pc.characteristic_id = c.id)"
                ),
                {"family_id": family_id, "keys": removed},
            )
            characteristics_removed += result.rowcount or 0
            characteristics_kept += len(removed) - (result.rowcount or 0)

        for position, characteristic in enumerate(family.characteristics):
            row = session.execute(
                _UPSERT_CHARACTERISTIC,
                {
                    "family_category_id": family_id,
                    "key": characteristic.key,
                    "name": characteristic.name,
                    "role": characteristic.role.value,
                    "plain": characteristic.plain.value,
                    "leaf_keys": list(characteristic.leaves),
                    "widened_keys": list(characteristic.widened),
                    "silent": characteristic.silent,
                    "position": position,
                    "schema_version": schema.version,
                },
            ).one()
            characteristic_id = row.id
            if row.inserted:
                characteristics_inserted += 1
            else:
                characteristics_updated += 1

            existing_values = set(
                session.execute(
                    text(
                        "select key from characteristic_value "
                        "where characteristic_id = :characteristic_id"
                    ),
                    {"characteristic_id": characteristic_id},
                ).scalars()
            )
            wanted_values = {value.key for value in characteristic.values}
            removed_values = sorted(existing_values - wanted_values)
            if removed_values:
                result = session.execute(
                    text(
                        "delete from characteristic_value v "
                        "where v.characteristic_id = :characteristic_id and v.key = any(:keys) "
                        "and not exists (select 1 from product_characteristic pc "
                        "where pc.characteristic_id = v.characteristic_id "
                        "and pc.value_key = v.key)"
                    ),
                    {"characteristic_id": characteristic_id, "keys": removed_values},
                )
                values_removed += result.rowcount or 0
                values_kept += len(removed_values) - (result.rowcount or 0)

            for value_position, value in enumerate(characteristic.values):
                value_row = session.execute(
                    _UPSERT_VALUE,
                    {
                        "characteristic_id": characteristic_id,
                        "key": value.key,
                        "name": value.name,
                        "forms": list(value.forms),
                        "ordinary": value.ordinary,
                        "position": value_position,
                    },
                ).one()
                if value_row.inserted:
                    values_inserted += 1
                else:
                    values_updated += 1

    return SchemaSeedReport(
        characteristics_inserted=characteristics_inserted,
        characteristics_updated=characteristics_updated,
        characteristics_removed=characteristics_removed,
        values_inserted=values_inserted,
        values_updated=values_updated,
        values_removed=values_removed,
        characteristics_kept=characteristics_kept,
        values_kept=values_kept,
    )


def schema_from_db(session: Session, family_keys: Sequence[str] | None = None) -> Schema:
    """Rebuild the dataclasses from the `characteristic` and `characteristic_value` tables.

    The rules and the importer read the schema the database stores, so a seeded or hand-edited
    row reaches both without a second path. `family_keys` keeps only those level-2 families; the
    schema version is the newest one found, which is what a new extracted value records.
    """
    params: dict[str, Any] = {}
    sql = _SCHEMA_CHARACTERISTICS
    if family_keys is not None:
        sql += " and c.key = any(:family_keys)"
        params["family_keys"] = list(family_keys)
    rows = session.execute(text(sql + " order by c.key, ch.position, ch.key"), params).all()
    if not rows:
        return Schema(version=1, families={})

    values: dict[int, list[Value]] = {}
    value_rows = session.execute(
        _SCHEMA_VALUES, {"characteristic_ids": [row.id for row in rows]}
    ).all()
    for row in value_rows:
        values.setdefault(row.characteristic_id, []).append(
            Value(
                key=row.key,
                name=row.name,
                forms=tuple(row.forms),
                ordinary=row.ordinary,
            )
        )

    characteristics: dict[int, list[Characteristic]] = {}
    family_key_of: dict[int, str] = {}
    for row in rows:
        characteristics.setdefault(row.family_id, []).append(
            Characteristic(
                key=row.key,
                name=row.name,
                role=Role(row.role),
                values=tuple(values.get(row.id, [])),
                plain=Plain(row.plain),
                leaves=tuple(row.leaf_keys),
                widened=tuple(row.widened_keys),
                silent=row.silent,
            )
        )
        family_key_of[row.family_id] = row.family_key

    families = {
        family_key_of[family_id]: FamilySchema(
            family=family_key_of[family_id], characteristics=tuple(family_characteristics)
        )
        for family_id, family_characteristics in characteristics.items()
    }
    return Schema(
        version=max(row.schema_version for row in rows),
        families=families,
    )


def family_category_id(session: Session, category_id: int) -> int | None:
    """The id of the level-2 ancestor of `category_id`, or `None` if it has none."""
    return session.execute(
        text(
            "with recursive up as ("
            "  select id, parent_id, level from category where id = :category_id"
            "  union all"
            "  select parent.id, parent.parent_id, parent.level"
            "  from category parent join up on parent.id = up.parent_id"
            ") select id from up where level = 2 limit 1"
        ),
        {"category_id": category_id},
    ).scalar()


_SCHEMA_CHARACTERISTICS = (
    "select c.id as family_id, c.key as family_key, ch.id, ch.key, ch.name, ch.role, "
    "ch.plain, ch.leaf_keys, ch.widened_keys, ch.silent, ch.schema_version "
    "from category c "
    "join characteristic ch on ch.family_category_id = c.id "
    "where c.level = 2"
)

_SCHEMA_VALUES = text(
    "select cv.characteristic_id, cv.key, cv.name, cv.forms, cv.ordinary "
    "from characteristic_value cv "
    "where cv.characteristic_id = any(:characteristic_ids) "
    "order by cv.characteristic_id, cv.position, cv.key"
)

_UPSERT_CHARACTERISTIC = text(
    "insert into characteristic "
    "(family_category_id, key, name, role, plain, leaf_keys, widened_keys, silent, position, "
    "schema_version) "
    "values (:family_category_id, :key, :name, :role, :plain, :leaf_keys, :widened_keys, "
    ":silent, :position, :schema_version) "
    "on conflict (family_category_id, key) do update set "
    "name = excluded.name, role = excluded.role, plain = excluded.plain, "
    "leaf_keys = excluded.leaf_keys, widened_keys = excluded.widened_keys, "
    "silent = excluded.silent, position = excluded.position, "
    "schema_version = excluded.schema_version "
    "returning id, (xmax = 0) as inserted"
)

_UPSERT_VALUE = text(
    "insert into characteristic_value "
    "(characteristic_id, key, name, forms, ordinary, position) "
    "values (:characteristic_id, :key, :name, :forms, :ordinary, :position) "
    "on conflict (characteristic_id, key) do update set "
    "name = excluded.name, forms = excluded.forms, ordinary = excluded.ordinary, "
    "position = excluded.position "
    "returning id, (xmax = 0) as inserted"
)


def _parse_family(data: Any) -> FamilySchema:
    if not isinstance(data, Mapping):
        raise SchemaError(f"family entry must be an object, got {data!r}")
    family = data.get("family")
    if not isinstance(family, str) or not family:
        raise SchemaError(f"family key must be a non-empty string, got {family!r}")
    _check_key(family, "family")

    characteristics_data = data.get("characteristics")
    if not isinstance(characteristics_data, list):
        raise SchemaError(f"family {family!r}: characteristics must be a list")

    characteristics: list[Characteristic] = []
    seen: set[str] = set()
    for characteristic_data in characteristics_data:
        characteristic = _parse_characteristic(family, characteristic_data)
        if characteristic.key in seen:
            raise SchemaError(f"family {family!r}: duplicate characteristic {characteristic.key!r}")
        seen.add(characteristic.key)
        characteristics.append(characteristic)
    return FamilySchema(family=family, characteristics=tuple(characteristics))


def _parse_characteristic(family: str, data: Any) -> Characteristic:
    if not isinstance(data, Mapping):
        raise SchemaError(f"family {family!r}: characteristic entry must be an object")
    key = data.get("key")
    if not isinstance(key, str) or not key:
        raise SchemaError(f"family {family!r}: characteristic key must be a non-empty string")
    _check_key(key, f"family {family!r}: characteristic")
    where = f"family {family!r}: characteristic {key!r}"

    name = data.get("name")
    if name is None:
        name = key.replace("_", " ")
    elif not isinstance(name, str) or not name:
        raise SchemaError(f"{where}: name must be a non-empty string, got {name!r}")

    role_value = data.get("role")
    # A list or an object is unhashable: checked first so it fails as a SchemaError.
    if not isinstance(role_value, str) or role_value not in {role.value for role in Role}:
        raise SchemaError(f"{where}: unknown role {role_value!r}")
    role = Role(role_value)

    plain_value = data.get("plain", Plain.LISTED.value)
    if not isinstance(plain_value, str) or plain_value not in {plain.value for plain in Plain}:
        raise SchemaError(f"{where}: unknown plain {plain_value!r}")
    plain = Plain(plain_value)

    leaves_data = data.get("leaves", [])
    if not isinstance(leaves_data, list):
        raise SchemaError(f"{where}: leaves must be a list")
    leaves: list[str] = []
    for leaf in leaves_data:
        if not isinstance(leaf, str) or not leaf:
            raise SchemaError(f"{where}: leaf must be a non-empty string, got {leaf!r}")
        _check_key(leaf, f"{where}: leaf")
        if leaf in leaves:
            raise SchemaError(f"{where}: duplicate leaf {leaf!r}")
        leaves.append(leaf)
    widened = data.get("widened", [])
    if not isinstance(widened, list) or len(set(map(str, widened))) != len(widened):
        raise SchemaError(f"{where}: widened must be a list without repeats")
    if missing := [leaf for leaf in widened if leaf not in leaves]:
        raise SchemaError(f"{where}: widened leaves not in leaves: {missing}")

    values_data = data.get("values")
    if not isinstance(values_data, list) or not values_data:
        raise SchemaError(f"{where}: at least one value is required")

    values: list[Value] = []
    seen_values: set[str] = set()
    form_owners: dict[str, str] = {}
    for value_data in values_data:
        value = _parse_value(where, value_data)
        if value.key in seen_values:
            raise SchemaError(f"{where}: duplicate value {value.key!r}")
        seen_values.add(value.key)
        for form in value.forms:
            owner = form_owners.get(form)
            if owner is not None:
                raise SchemaError(
                    f"{where}: values {owner!r} and {value.key!r} share the form {form!r}"
                )
            form_owners[form] = value.key
        values.append(value)

    silent = data.get("silent")
    if silent is not None:
        if not isinstance(silent, str) or not silent:
            raise SchemaError(f"{where}: silent must be a non-empty string, got {silent!r}")
        if silent not in seen_values:
            raise SchemaError(f"{where}: silent {silent!r} is not a value of the characteristic")

    characteristic = Characteristic(
        key=key,
        name=name,
        role=role,
        values=tuple(values),
        plain=plain,
        leaves=tuple(leaves),
        widened=tuple(widened),
        silent=silent,
    )
    if role is Role.SEPARATES and plain is Plain.LISTED and not characteristic.ordinary_keys:
        raise SchemaError(
            f"{where}: a separating characteristic with plain 'listed' needs at least one "
            "ordinary value"
        )
    return characteristic


def _parse_value(where: str, data: Any) -> Value:
    if not isinstance(data, Mapping):
        raise SchemaError(f"{where}: value entry must be an object")
    key = data.get("key")
    if not isinstance(key, str) or not key:
        raise SchemaError(f"{where}: value key must be a non-empty string")
    _check_key(key, f"{where}: value")

    name = data.get("name")
    if name is None:
        name = key.replace("_", " ")
    elif not isinstance(name, str) or not name:
        raise SchemaError(f"{where}: value {key!r} name must be a non-empty string, got {name!r}")

    forms_data = data.get("forms", [])
    if not isinstance(forms_data, list):
        raise SchemaError(f"{where}: value {key!r} forms must be a list")
    forms: list[str] = []
    for form in forms_data:
        if not isinstance(form, str):
            raise SchemaError(f"{where}: value {key!r} form must be a string, got {form!r}")
        normalized = form.strip().lower()
        if normalized and normalized not in forms:
            forms.append(normalized)
    if not forms:
        forms = [name.lower()]

    ordinary = data.get("ordinary", False)
    if not isinstance(ordinary, bool):
        raise SchemaError(f"{where}: value {key!r} ordinary must be a boolean, got {ordinary!r}")

    return Value(key=key, name=name, forms=tuple(forms), ordinary=ordinary)


def _check_key(key: str, where: str) -> None:
    if not _KEY_RE.fullmatch(key):
        raise SchemaError(f"{where} key {key!r} does not match {KEY_PATTERN}")
