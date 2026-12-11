"""Import the characteristics two models agreed on (decision 0031, delivery E2b).

Two models read each product separately and answer every characteristic of its leaf with a closed
value or one of two statuses (`no_aplica`, `desconocido`). This module stores what both agree on
with `source = 'agreed'`, lets a third model settle a disagreement as `tiebreak`, and leaves
everything else pending for that third model: an answer that differs, an answer only one of them
gave, or a value the closed list lacks (`nuevo:…`, which needs a schema fix first). A value a
rule or a person stored is never replaced, because both outrank the models.

`coverage` measures the other half of E2: the applicable (product, characteristic) pairs still
empty, family by family, so the missing schema or extraction is visible where it hurts.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.matching.characteristic_rules import extract_by_rules
from smart_basket.matching.characteristics import schema_from_db

#: Answer that means the characteristic does not apply to the product.
NOT_APPLICABLE = "no_aplica"
#: Answer that means the model could not read the characteristic.
UNKNOWN = "desconocido"
#: Prefix of a value the model read that the characteristic's closed list lacks.
NEW_PREFIX = "nuevo:"
#: The status each answer that is not a value key stores.
_STATUS_BY_ANSWER = {NOT_APPLICABLE: "not_applicable", UNKNOWN: "unknown"}
#: Answers that can be stored: a value key of the closed list or one of the two statuses.
STORABLE_STATUSES = frozenset({"value", "not_applicable", "unknown"})
#: Sources that outrank the models: a rule or a person decided them and the row is kept.
PROTECTED_SOURCES = frozenset({"rule", "author"})
#: Rows buffered before one executemany: one round trip per 5,000 rows, not one per pair.
_UPSERT_BATCH = 5_000

#: One answer file: product id → the model that answered it and its answers by characteristic.
Answers = dict[int, tuple[str, dict[str, str]]]


@dataclass(slots=True)
class ImportReport:
    """What the import stored, what it left pending, and what it found outside the schema."""

    stored: int = 0
    rule: int = 0
    agreed: int = 0
    tiebreak: int = 0
    pending: int = 0
    invalid: int = 0
    skipped_products: int = 0
    #: (family, characteristic, text) of every `nuevo:…` answer: values the closed list lacks.
    new_values: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    #: {"product_id", "characteristic", "answers"} of every pair left for the tiebreak round.
    pending_items: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Answer:
    """One model answer normalised against the characteristic's closed list."""

    model: str | None
    raw: str
    #: `value`, `not_applicable`, `unknown`, or why it cannot be stored: `new` or `invalid`.
    status: str
    value_key: str | None = None

    @property
    def storable(self) -> bool:
        return self.status in STORABLE_STATUSES


@dataclass(frozen=True, slots=True)
class _Location:
    """Where one product's answers go: its leaf, its family and its name."""

    category_id: int
    leaf_key: str
    family_id: int | None
    family_key: str | None
    name: str


@dataclass(frozen=True, slots=True)
class FamilyCharacteristic:
    """One characteristic of a family as stored: its closed list and the leaves it applies to."""

    id: int
    key: str
    family: str
    schema_version: int
    leaf_keys: frozenset[str]
    value_keys: frozenset[str]

    def applies_to(self, leaf_key: str) -> bool:
        return not self.leaf_keys or leaf_key in self.leaf_keys


def load_answers(path: Path) -> Answers:
    """Read a JSON Lines answer file: the model and its answers, one product per line."""
    answers: Answers = {}
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                product_id = int(entry["product_id"])
                model = str(entry["model"])
                values = entry["values"]
            except (TypeError, ValueError, KeyError) as error:
                raise ValueError(f"{path}:{number}: not an answer line: {error}") from error
            if not isinstance(values, dict):
                raise ValueError(f"{path}:{number}: values must be a JSON object")
            # A product repeated in one file keeps its last line: the batch rewrote it.
            answers[product_id] = (model, {str(key): str(raw) for key, raw in values.items()})
    return answers


def import_answers(
    session: Session,
    a: Path,
    b: Path,
    tiebreak: Path | None,
    *,
    dry_run: bool,
) -> ImportReport:
    """Store the answers A and B agree on and report the pairs the tiebreak has to settle.

    A dry run writes exactly the same rows inside a savepoint and rolls them back, so the report
    counts what a real run would store without leaving anything behind.
    """
    answers_a = load_answers(a)
    answers_b = load_answers(b)
    answers_t: Answers = {} if tiebreak is None else load_answers(tiebreak)
    report = ImportReport()
    product_ids = sorted(set(answers_a) | set(answers_b))
    locations = _locations(session, product_ids)
    family_keys = {
        location.family_key for location in locations.values() if location.family_key is not None
    }
    schema = schema_from_db(session, sorted(family_keys))
    decided = _stored_sources(session, product_ids)
    schemas: dict[int, list[FamilyCharacteristic]] = {}
    rows: list[dict[str, Any]] = []
    stale: list[dict[str, int]] = []

    savepoint = session.begin_nested()
    try:
        for product_id in product_ids:
            location = locations.get(product_id)
            if location is None or location.family_id is None or location.family_key is None:
                report.skipped_products += 1
                continue
            applicable = _applicable(
                session, schemas, location.family_id, location.family_key, location.leaf_key
            )
            if not applicable:
                report.skipped_products += 1
                continue
            family_schema = schema.families.get(location.family_key)
            read_by_rules = (
                {}
                if family_schema is None
                else extract_by_rules(location.name, location.leaf_key, family_schema)
            )
            kept = decided.get(product_id, {})
            a_model, a_values = _answers_of(answers_a, product_id)
            b_model, b_values = _answers_of(answers_b, product_id)
            t_model, t_values = _answers_of(answers_t, product_id)
            for characteristic in applicable:
                existing = kept.get(characteristic.id)
                # A person's value is never replaced, by a rule or by a model.
                if existing == "author":
                    continue
                rule_value = read_by_rules.get(characteristic.key)
                if rule_value is not None:
                    # A rule wins over the models: their answers are not even counted.
                    rows.append(
                        _row(
                            product_id,
                            characteristic,
                            rule_value.value,
                            "value",
                            "rule",
                            [],
                        )
                    )
                    report.stored += 1
                    report.rule += 1
                    continue
                if existing == "rule":
                    continue
                _import_one(
                    report,
                    rows,
                    stale,
                    product_id,
                    characteristic,
                    (
                        (a_model, a_values.get(characteristic.key)),
                        (b_model, b_values.get(characteristic.key)),
                        (t_model, t_values.get(characteristic.key)),
                    ),
                )
            if len(rows) >= _UPSERT_BATCH or len(stale) >= _UPSERT_BATCH:
                _flush(session, rows, stale)
        _flush(session, rows, stale)
    except BaseException:
        savepoint.rollback()
        raise
    if dry_run:
        savepoint.rollback()
    else:
        savepoint.commit()
    return report


def coverage(session: Session, family_key: str | None = None) -> list[dict]:
    """The applicable pairs per family, how many are filled, and the separating gaps left.

    Products without a canonical and characteristics restricted to another leaf are left out,
    the same way the import leaves them out. Only families with a schema are reported: a family
    without characteristics has no pair to measure.
    """
    families = _families(session, family_key)
    measured = {
        row.family_category_id: row
        for row in session.execute(_COVERAGE, {"family_ids": list(families)})
    }
    report: list[dict] = []
    for family_id, key in sorted(families.items(), key=lambda item: item[1]):
        row = measured.get(family_id)
        pairs = row.pairs if row is not None else 0
        filled = row.filled if row is not None else 0
        report.append(
            {
                "family": key,
                "products": row.products if row is not None else 0,
                "pairs": pairs,
                "filled": filled,
                "missing": pairs - filled,
                "by_status": {
                    "value": row.filled_value if row is not None else 0,
                    "not_applicable": row.filled_not_applicable if row is not None else 0,
                    "unknown": row.filled_unknown if row is not None else 0,
                },
                "by_source": {
                    "rule": row.by_rule if row is not None else 0,
                    "agreed": row.by_agreed if row is not None else 0,
                    "tiebreak": row.by_tiebreak if row is not None else 0,
                    "author": row.by_author if row is not None else 0,
                },
                "missing_separating": sorted(row.missing_separating) if row is not None else [],
            }
        )
    return report


def _import_one(
    report: ImportReport,
    rows: list[dict[str, Any]],
    stale: list[dict[str, int]],
    product_id: int,
    characteristic: FamilyCharacteristic,
    given: tuple[tuple[str | None, str | None], ...],
) -> None:
    """Decide one (product, characteristic) pair from what A, B and the tiebreak answered."""
    answers: dict[str, Answer | None] = {
        slot: None if raw is None else _answer(model, raw, characteristic.value_keys)
        for slot, (model, raw) in zip(("a", "b", "t"), given, strict=True)
    }
    a, b, t = answers["a"], answers["b"], answers["t"]
    _count_answer(report, characteristic, a)
    _count_answer(report, characteristic, b)
    if a is None and b is None and t is None:
        # Nobody answered: coverage counts the pair as missing, and a tiebreak cannot invent it.
        return
    if (a is not None and not a.storable) or (b is not None and not b.storable):
        _add_pending(report, stale, product_id, characteristic, answers)
        return
    if a is not None and b is not None and a.raw == b.raw:
        _store(rows, product_id, characteristic, a, "agreed", [a.model, b.model])
        report.stored += 1
        report.agreed += 1
        return
    # The pair reaches the tiebreak stage: only now does the third answer count.
    _count_answer(report, characteristic, t)
    if t is not None and t.storable:
        for answer in (a, b):
            if answer is not None and answer.raw == t.raw:
                models = [answer.model, t.model]
                _store(rows, product_id, characteristic, answer, "tiebreak", models)
                report.stored += 1
                report.tiebreak += 1
                return
    _add_pending(report, stale, product_id, characteristic, answers)


def _count_answer(
    report: ImportReport,
    characteristic: FamilyCharacteristic,
    answer: Answer | None,
) -> None:
    """Count a `nuevo:…` or an unknown key, once the answer that carries it is considered."""
    if answer is None:
        return
    if answer.status == "new":
        text_of_new = answer.raw[len(NEW_PREFIX) :]
        report.new_values[(characteristic.family, characteristic.key, text_of_new)] += 1
    elif answer.status == "invalid":
        report.invalid += 1


def _answer(model: str | None, raw: str, value_keys: frozenset[str]) -> Answer:
    normalized = raw.strip().lower()
    status = _STATUS_BY_ANSWER.get(normalized)
    if status is not None:
        return Answer(model, normalized, status)
    if normalized.startswith(NEW_PREFIX):
        return Answer(model, normalized, "new")
    if normalized in value_keys:
        return Answer(model, normalized, "value", value_key=normalized)
    return Answer(model, normalized, "invalid")


def _add_pending(
    report: ImportReport,
    stale: list[dict[str, int]],
    product_id: int,
    characteristic: FamilyCharacteristic,
    answers: dict[str, Answer | None],
) -> None:
    report.pending += 1
    report.pending_items.append(
        {
            "product_id": product_id,
            "characteristic": characteristic.key,
            "answers": {
                slot: None if answer is None else answer.raw for slot, answer in answers.items()
            },
        }
    )
    # A pending pair keeps no stale value: its old agreed or tiebreak row goes (never a rule's
    # or a person's, which the delete leaves alone).
    stale.append({"product_id": product_id, "characteristic_id": characteristic.id})


def _store(
    rows: list[dict[str, Any]],
    product_id: int,
    characteristic: FamilyCharacteristic,
    answer: Answer,
    source: str,
    models: Sequence[str | None],
) -> None:
    rows.append(_row(product_id, characteristic, answer.value_key, answer.status, source, models))


def _row(
    product_id: int,
    characteristic: FamilyCharacteristic,
    value_key: str | None,
    status: str,
    source: str,
    models: Sequence[str | None],
) -> dict[str, Any]:
    return {
        "product_id": product_id,
        "characteristic_id": characteristic.id,
        "value_key": value_key,
        "status": status,
        "source": source,
        "models": list(models),
        "schema_version": characteristic.schema_version,
    }


def _flush(
    session: Session,
    rows: list[dict[str, Any]],
    stale: list[dict[str, int]],
) -> None:
    """Write the buffered rows in one executemany each, inside the caller's savepoint."""
    if rows:
        session.execute(_UPSERT, rows)
        rows.clear()
    if stale:
        session.execute(_DELETE_STALE, stale)
        stale.clear()


def _locations(session: Session, product_ids: Sequence[int]) -> dict[int, _Location]:
    """Leaf and family of each product's canonical, with its name; a loose product is absent.

    One query serves every answered product id, so the import never asks per product.
    """
    if not product_ids:
        return {}
    rows = session.execute(
        text(
            "with recursive up as ("
            "  select id as category_id, id as ancestor_id, parent_id, level from category"
            "  union all"
            "  select up.category_id, parent.id, parent.parent_id, parent.level"
            "  from category parent join up on parent.id = up.parent_id"
            "), family_of as ("
            "  select category_id, ancestor_id as family_id from up where level = 2"
            ") "
            "select cp.id as product_id, cp.name as name, leaf.id as category_id, "
            "       leaf.key as leaf_key, family_of.family_id as family_id, "
            "       family.key as family_key "
            "from chain_product cp "
            "join canonical_product c on c.id = cp.canonical_id "
            "join category leaf on leaf.id = c.category_id "
            "left join family_of on family_of.category_id = leaf.id "
            "left join category family on family.id = family_of.family_id "
            "where cp.id = any(:ids)"
        ),
        {"ids": list(product_ids)},
    ).all()
    return {
        row.product_id: _Location(
            category_id=row.category_id,
            leaf_key=row.leaf_key,
            family_id=row.family_id,
            family_key=row.family_key,
            name=row.name,
        )
        for row in rows
    }


def _stored_sources(session: Session, product_ids: Sequence[int]) -> dict[int, dict[int, str]]:
    """The source of every protected stored pair, so a rule or an author keeps its row."""
    if not product_ids:
        return {}
    kept: dict[int, dict[int, str]] = {}
    rows = session.execute(
        text(
            "select chain_product_id, characteristic_id, source from product_characteristic "
            "where chain_product_id = any(:ids) and source = any(:sources)"
        ),
        {"ids": list(product_ids), "sources": sorted(PROTECTED_SOURCES)},
    ).all()
    for row in rows:
        kept.setdefault(row.chain_product_id, {})[row.characteristic_id] = row.source
    return kept


def _applicable(
    session: Session,
    cache: dict[int, list[FamilyCharacteristic]],
    family_id: int,
    family_key: str,
    leaf_key: str,
) -> list[FamilyCharacteristic]:
    if family_id not in cache:
        cache[family_id] = _family_characteristics(session, family_id, family_key)
    return [
        characteristic for characteristic in cache[family_id] if characteristic.applies_to(leaf_key)
    ]


def _family_characteristics(
    session: Session, family_id: int, family_key: str
) -> list[FamilyCharacteristic]:
    rows = session.execute(
        text(
            "select ch.id, ch.key, ch.schema_version, ch.leaf_keys, "
            "  array(select cv.key from characteristic_value cv "
            "        where cv.characteristic_id = ch.id) as value_keys "
            "from characteristic ch "
            "where ch.family_category_id = :family_id "
            "order by ch.position, ch.key"
        ),
        {"family_id": family_id},
    ).all()
    return [
        FamilyCharacteristic(
            id=row.id,
            key=row.key,
            family=family_key,
            schema_version=row.schema_version,
            leaf_keys=frozenset(row.leaf_keys),
            value_keys=frozenset(row.value_keys),
        )
        for row in rows
    ]


def _answers_of(answers: Answers, product_id: int) -> tuple[str | None, dict[str, str]]:
    entry = answers.get(product_id)
    return (None, {}) if entry is None else entry


def _families(session: Session, family_key: str | None) -> dict[int, str]:
    """The level-2 categories with a schema; a named family must exist, even if it has none."""
    if family_key is None:
        rows = session.execute(
            text(
                "select c.id, c.key from category c where c.level = 2 "
                "and exists (select 1 from characteristic ch where ch.family_category_id = c.id)"
            )
        ).all()
        return {row.id: row.key for row in rows}
    family_id = session.execute(
        text("select id from category where key = :key and level = 2"), {"key": family_key}
    ).scalar()
    if family_id is None:
        raise ValueError(f"unknown family {family_key!r}")
    has_characteristics = session.execute(
        text("select 1 from characteristic where family_category_id = :id limit 1"),
        {"id": family_id},
    ).scalar()
    return {} if has_characteristics is None else {family_id: family_key}


_UPSERT = text(
    "insert into product_characteristic "
    "(chain_product_id, characteristic_id, value_key, status, source, models, schema_version) "
    "values (:product_id, :characteristic_id, :value_key, :status, :source, :models, "
    ":schema_version) "
    "on conflict (chain_product_id, characteristic_id) do update set "
    "value_key = excluded.value_key, status = excluded.status, source = excluded.source, "
    "models = excluded.models, schema_version = excluded.schema_version"
)

_DELETE_STALE = text(
    "delete from product_characteristic "
    "where chain_product_id = :product_id and characteristic_id = :characteristic_id "
    "and source in ('agreed', 'tiebreak')"
)

_COVERAGE = text(
    "with recursive up as ("
    "  select id as category_id, id as ancestor_id, parent_id, level from category"
    "  union all"
    "  select up.category_id, parent.id, parent.parent_id, parent.level"
    "  from category parent join up on parent.id = up.parent_id"
    "), family_of as ("
    "  select category_id, ancestor_id as family_category_id from up where level = 2"
    "), applicable as ("
    "  select cp.id as product_id, ch.id as characteristic_id, "
    "         ch.family_category_id as family_category_id, ch.key as characteristic_key, "
    "         ch.role as role "
    "  from chain_product cp "
    "  join canonical_product c on c.id = cp.canonical_id "
    "  join category leaf on leaf.id = c.category_id "
    "  join family_of on family_of.category_id = leaf.id "
    "  join characteristic ch on ch.family_category_id = family_of.family_category_id "
    "    and (cardinality(ch.leaf_keys) = 0 or leaf.key = any(ch.leaf_keys)) "
    "  where ch.family_category_id = any(:family_ids)"
    ") select a.family_category_id, "
    "  count(distinct a.product_id) as products, "
    "  count(*) as pairs, "
    "  count(pc.chain_product_id) as filled, "
    "  count(*) filter (where pc.status = 'value') as filled_value, "
    "  count(*) filter (where pc.status = 'not_applicable') as filled_not_applicable, "
    "  count(*) filter (where pc.status = 'unknown') as filled_unknown, "
    "  count(*) filter (where pc.source = 'rule') as by_rule, "
    "  count(*) filter (where pc.source = 'agreed') as by_agreed, "
    "  count(*) filter (where pc.source = 'tiebreak') as by_tiebreak, "
    "  count(*) filter (where pc.source = 'author') as by_author, "
    "  coalesce(array_agg(distinct a.characteristic_key) filter ("
    "    where a.role = 'separates' and pc.chain_product_id is null), '{}') as missing_separating "
    "from applicable a "
    "left join product_characteristic pc "
    "  on pc.chain_product_id = a.product_id "
    " and pc.characteristic_id = a.characteristic_id "
    "group by a.family_category_id"
)
