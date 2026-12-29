"""Classify chain products into canonical products and keep the review queue.

Decisions 0004, 0007 and 0015: every product goes to the leaf its section and its name allow,
or to the review queue; a human decision closes the review. The rules are pure (`matching.rules`
and `matching.names`); this module loads the taxonomy and the catalog, writes the canonicals and
the matches, and reads and writes the review files.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from smart_basket.config import Settings

from smart_basket.matching.attributes import load_attribute_classes
from smart_basket.matching.comparable import sync_comparable_sizes
from smart_basket.matching.names import canonical_name, name_match, variant_key
from smart_basket.matching.rules import Candidate, Section, decide
from smart_basket.preprocessor import Preprocessor
from smart_basket.vocabulary import build_lexicon, variant_terms

#: Methods a run never overwrites: a human decision, the stronger EAN or embedding matches, a
#: flyer's product and the entry agent's placement (decision 0034).
PROTECTED_METHODS = ("review", "ean", "embedding", "flyer", "entry")


@dataclass(frozen=True, slots=True)
class MatchSummary:
    """What one classifier run did, for the caller to log and for tests to assert."""

    products: int
    assigned: int
    review: int
    unchanged: int

    @property
    def assigned_share(self) -> float:
        return 100.0 * self.assigned / self.products if self.products else 0.0

    def __str__(self) -> str:
        return (
            f"products {self.products}, assigned {self.assigned} "
            f"({self.assigned_share:.1f} %), review {self.review}, unchanged {self.unchanged}"
        )


@dataclass(frozen=True, slots=True)
class LeafReport:
    """The products of one leaf, for a human to spot leaves that mix product types."""

    category_key: str
    name: str
    assigned: int
    products: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "category_key": self.category_key,
            "name": self.name,
            "assigned": self.assigned,
            "products": list(self.products),
        }


@dataclass(frozen=True, slots=True)
class ReviewItem:
    """A product waiting for a human decision, as the review files carry it."""

    product_id: int
    sku: str
    name: str
    section: str | None
    candidates: tuple[Candidate, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "product_id": self.product_id,
            "sku": self.sku,
            "name": self.name,
            "section": self.section,
            "candidates": [
                {"category_key": candidate.category_key, "why": candidate.why}
                for candidate in self.candidates
            ],
        }


@dataclass(frozen=True, slots=True)
class MatchResult:
    """The outcome of a run: counters plus what the report and the review queue show."""

    summary: MatchSummary
    leaves: tuple[LeafReport, ...]
    review: tuple[ReviewItem, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "leaves": [leaf.to_json() for leaf in self.leaves],
            "review": [item.to_json() for item in self.review],
        }

    def write_report(self, path: Path) -> None:
        write_json(path, self.to_json())


class DecisionFileError(ValueError):
    """A decisions file the importer cannot apply; the message names the line."""


@dataclass(frozen=True, slots=True)
class DecisionsSummary:
    """The number of decisions applied, plus how many were skipped when `skip_missing`."""

    applied: int
    skipped: int = 0


@dataclass(frozen=True, slots=True)
class Node:
    """A node of the seeded category tree."""

    id: int
    key: str
    name: str
    parent_id: int | None
    base_unit: str | None
    default_quantity: Decimal | None
    is_leaf: bool


@dataclass(frozen=True, slots=True)
class Product:
    """An active chain product and where its chain section places it in the taxonomy."""

    id: int
    sku: str
    name: str
    canonical_id: int | None
    match_method: str | None
    section_id: int | None
    category_id: int | None
    base_unit: str | None = None


class Taxonomy:
    """The category tree in memory, with the subtree of every node from the closure table."""

    def __init__(self, nodes: Sequence[Node], subtree: dict[int, frozenset[int]]) -> None:
        self.nodes = {node.id: node for node in nodes}
        self.by_key = {node.key: node for node in nodes}
        self.leaves = {node.key: node for node in nodes if node.is_leaf}
        self.leaf_keys = frozenset(self.leaves)
        self._subtree = subtree
        self.top_of = {node.key: self._top(node).key for node in nodes}
        self._sections: dict[int | None, Section] = {}

    def _top(self, node: Node) -> Node:
        """The top-level section above `node` (the node itself when it is at the top)."""
        while node.parent_id is not None and node.parent_id in self.nodes:
            node = self.nodes[node.parent_id]
        return node

    def section(self, node_id: int | None) -> Section:
        """The allowed subtree of the section mapped to `node_id`, cached per node."""
        if node_id not in self._sections:
            self._sections[node_id] = self._section(node_id)
        return self._sections[node_id]

    def _section(self, node_id: int | None) -> Section:
        node = self.nodes.get(node_id) if node_id is not None else None
        if node is None:
            return Section(None, False, frozenset(), frozenset())
        allowed = set(self._subtree.get(node.id, frozenset()))
        if node.is_leaf and node.parent_id is not None:
            allowed |= self._subtree.get(node.parent_id, frozenset())
        ancestors: set[str] = set()
        parent = node.parent_id
        while parent is not None and parent in self.nodes:
            ancestors.add(self.nodes[parent].key)
            parent = self.nodes[parent].parent_id
        return Section(
            key=node.key,
            is_leaf=node.is_leaf,
            ancestors=frozenset(ancestors),
            allowed_leaves=frozenset(
                self.nodes[child].key for child in allowed if self.nodes[child].is_leaf
            ),
            top=self._top(node).key,
        )


def load_taxonomy(session: Session) -> Taxonomy:
    """The categories and their closure, with leaves told apart by having no children."""
    rows = list(
        session.execute(
            text(
                "select id, key, name, parent_id, base_unit, default_quantity "
                "from category order by id"
            )
        ).mappings()
    )
    parents = {row["parent_id"] for row in rows if row["parent_id"] is not None}
    nodes = [
        Node(
            id=row["id"],
            key=row["key"],
            name=row["name"],
            parent_id=row["parent_id"],
            base_unit=row["base_unit"],
            default_quantity=row["default_quantity"],
            is_leaf=row["id"] not in parents,
        )
        for row in rows
    ]
    for node in nodes:
        if node.is_leaf and node.base_unit is None:
            # `canonical_product.base_unit` is not null: a leaf without one cannot hold products.
            raise ValueError(f"leaf category {node.key!r} has no base_unit")

    subtree: dict[int, set[int]] = {node.id: {node.id} for node in nodes}
    for row in session.execute(text("select ancestor_id, descendant_id from category_closure")):
        subtree.setdefault(row.ancestor_id, set()).add(row.descendant_id)
    return Taxonomy(nodes, {key: frozenset(ids) for key, ids in subtree.items()})


def load_products(session: Session) -> list[Product]:
    """Every active chain product, with the taxonomy node of its chain section."""
    return [
        Product(
            id=row["id"],
            sku=row["chain_sku"],
            name=row["name"],
            canonical_id=row["canonical_id"],
            match_method=row["match_method"],
            section_id=row["chain_category_id"],
            category_id=row["category_id"],
            base_unit=row["base_unit"],
        )
        for row in session.execute(
            text(
                "select cp.id, cp.chain_sku, cp.name, cp.canonical_id, cp.match_method, "
                "  cp.chain_category_id, cc.category_id, "
                "  coalesce(cp.stated_unit, cp.base_unit) as base_unit "
                "from chain_product cp "
                "left join chain_category cc on cc.id = cp.chain_category_id "
                "where cp.is_active order by cp.id"
            )
        ).mappings()
    ]


def run(session: Session, *, dry_run: bool = False) -> MatchResult:
    """Classify every active product; with `dry_run`, decide but write nothing."""
    taxonomy = load_taxonomy(session)
    preprocessor = Preprocessor(build_lexicon(session))
    variant_names = {term.key: term.name for _form, term in preprocessor.variant_forms}
    canonical_ids = _load_canonicals(session)
    classes = load_attribute_classes(session)
    pending = set(
        session.execute(
            text("select chain_product_id from match_review where status = 'pending'")
        ).scalars()
    )
    sections = section_paths(session)
    routes = split_routes(session)
    reviews_before = pending_reviews(session, sections) if dry_run else ()

    products = load_products(session)
    by_leaf: dict[str, list[tuple[int, str]]] = defaultdict(list)
    planned: list[ReviewItem] = []
    assigned = review = unchanged = 0

    for product in products:
        if product.match_method in PROTECTED_METHODS:
            unchanged += 1
            continue
        if routes.pinned(product.id, product.canonical_id):
            unchanged += 1
            continue
        # A pending review is decided again: a better rule or seed may now resolve it.
        was_pending = product.id in pending

        match = name_match(preprocessor, product.name)
        decision = decide(
            match, taxonomy.section(product.category_id), taxonomy.leaf_keys, taxonomy.top_of
        )
        if decision.in_review and was_pending:
            unchanged += 1
            continue
        if decision.in_review:
            review += 1
            planned.append(
                ReviewItem(
                    product_id=product.id,
                    sku=product.sku,
                    name=product.name,
                    section=sections.get(product.section_id),
                    candidates=decision.candidates,
                )
            )
            if not dry_run:
                _queue_review(session, product.id, decision.candidates)
                _clear_rule_assignment(session, product.id)
            continue

        assert decision.category_key is not None  # not in review
        leaf = taxonomy.by_key[decision.category_key]
        keys = match.variant_keys
        keys = tuple(classes.split(classes.identity_key(variant_key(keys))))
        name = canonical_name(leaf.name, keys, variant_names)
        key = (leaf.id, name, variant_key(keys))
        canonical_id = routes.known(key, canonical_ids)
        if canonical_id is None:
            changed = True
            if not dry_run:
                canonical_id = _insert_canonical(session, leaf, name, key[2])
                canonical_ids[key] = canonical_id
        else:
            canonical_id = routes.follow(canonical_id, product.id, product.base_unit)
            changed = canonical_id != product.canonical_id
            if changed and canonical_id in routes.regroup_canonicals:
                # A regroup narrowed this canonical below what a rule key can tell apart
                # («chocolate negro» became «chocolate negro 85 %»): the gated catalog agent
                # places the product, not its name.
                unchanged += 1
                continue
        if changed:
            assigned += 1
            if not dry_run:
                _assign(session, product.id, canonical_id, decision.confidence)
                if was_pending:
                    _drop_review(session, product.id)
        else:
            unchanged += 1
        by_leaf[leaf.key].append((product.id, product.name))

    leaves = tuple(
        LeafReport(
            category_key=key,
            name=taxonomy.by_key[key].name,
            assigned=len(by_leaf[key]),
            products=_unique_names(by_leaf[key]),
        )
        for key in sorted(by_leaf)
    )
    review_items = (
        pending_reviews(session, sections) if not dry_run else _merge(reviews_before, planned)
    )
    if not dry_run:
        sync_comparable_sizes(session)
    summary = MatchSummary(
        products=len(products), assigned=assigned, review=review, unchanged=unchanged
    )
    return MatchResult(summary=summary, leaves=leaves, review=review_items)


def _drop_review(session: Session, product_id: int) -> None:
    """Remove a pending review the rules now resolve: no human has decided it."""
    session.execute(
        text("delete from match_review where chain_product_id = :product and status = 'pending'"),
        {"product": product_id},
    )


def pending_reviews(
    session: Session, sections: dict[int, str] | None = None
) -> tuple[ReviewItem, ...]:
    """Return actionable reviews only. Keep dormant records for returning products.

    The first import of a catalog may not have any zone records yet. Once
    availability is tracked, the product must be on sale in at least one zone.
    """
    paths = section_paths(session) if sections is None else sections
    return tuple(
        ReviewItem(
            product_id=row["chain_product_id"],
            sku=row["chain_sku"],
            name=row["name"],
            section=paths.get(row["chain_category_id"]),
            candidates=tuple(
                Candidate(candidate["category_key"], candidate.get("why", ""))
                for candidate in row["candidates"]
            ),
        )
        for row in session.execute(
            text(
                "select mr.chain_product_id, mr.candidates, cp.chain_sku, cp.name, "
                "  cp.chain_category_id "
                "from match_review mr join chain_product cp on cp.id = mr.chain_product_id "
                "where mr.status = 'pending' and cp.is_active and cp.canonical_id is null "
                "and not exists (select 1 from chain_product_zone z "
                "where z.chain_product_id=cp.id group by z.chain_product_id "
                "having not bool_or(z.is_available)) order by mr.chain_product_id"
            )
        ).mappings()
    )


def export_review(session: Session, path: Path) -> int:
    """Write the pending reviews as JSON where the user says, and return how many there are."""
    items = pending_reviews(session)
    write_json(path, [item.to_json() for item in items])
    return len(items)


def import_decisions(
    session: Session, path: Path, *, skip_missing: bool = False
) -> DecisionsSummary:
    """Apply a human's decisions: assign with method `review` and accept the review.

    The file is a JSON array of `{"product_id", "category_key", "variant_key"}` or
    `{"chain", "sku", "category_key", "variant_key"}`. Without a `variant_key`, the human chose
    only the leaf and the variants are read from the product name as the rules do. An unknown
    product is skipped when `skip_missing`; otherwise it is an error that names the line. An
    unknown category key is always an error that names the line.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise DecisionFileError("the decisions file must be a JSON array")
    taxonomy = load_taxonomy(session)
    variant_names = _variant_names(session)
    rows = (
        session.execute(
            text(
                "select cp.id, cp.name, ch.code, cp.chain_sku, "
                "  coalesce(cp.stated_unit, cp.base_unit) as base_unit, cp.canonical_id "
                "from chain_product cp "
                "join chain ch on ch.id = cp.chain_id"
            )
        )
        .mappings()
        .all()
    )
    names_by_id = {row["id"]: row["name"] for row in rows}
    units_by_id = {row["id"]: row["base_unit"] for row in rows}
    current_by_id = {row["id"]: row["canonical_id"] for row in rows}
    routes = split_routes(session)
    products_by_sku = {(row["code"], row["chain_sku"]): (row["id"], row["name"]) for row in rows}
    canonical_ids = _load_canonicals(session)
    classes = load_attribute_classes(session)
    preprocessor: Preprocessor | None = None
    applied = 0
    skipped = 0
    for line, entry in enumerate(data, start=1):
        if not isinstance(entry, dict):
            raise DecisionFileError(f"line {line}: expected an object")
        product_id: int | None = None
        product_name: str | None = None
        if "product_id" in entry:
            pid = entry["product_id"]
            if isinstance(pid, int) and pid in names_by_id:
                product_id = pid
                product_name = names_by_id[pid]
            else:
                if skip_missing:
                    skipped += 1
                    continue
                raise DecisionFileError(f"line {line}: product {pid!r} does not exist")
        elif "chain" in entry and "sku" in entry:
            chain_code = entry["chain"]
            sku = str(entry["sku"])
            key = (chain_code, sku)
            if key in products_by_sku:
                product_id, product_name = products_by_sku[key]
            else:
                if skip_missing:
                    skipped += 1
                    continue
                raise DecisionFileError(
                    f"line {line}: product {chain_code!r} {sku!r} does not exist"
                )
        else:
            raise DecisionFileError(f"line {line}: expected 'product_id' or 'chain' and 'sku'")
        category_key = entry.get("category_key")
        leaf = taxonomy.leaves.get(category_key)
        if leaf is None:
            raise DecisionFileError(f"line {line}: unknown category key {category_key!r}")
        if "variant_key" in entry:
            keys = _variant_keys(entry["variant_key"], line, variant_names)
        else:
            if preprocessor is None:
                preprocessor = Preprocessor(build_lexicon(session))
            keys = name_match(preprocessor, product_name).variant_keys
        keys = tuple(classes.split(classes.identity_key(variant_key(keys))))
        name = canonical_name(leaf.name, keys, variant_names)
        key = (leaf.id, name, variant_key(keys))
        current = current_by_id[product_id]
        if routes.pinned(product_id, current):
            # A decision in the file is older than the regroup that grouped this product.
            canonical_id = current
        else:
            canonical_id = routes.known(key, canonical_ids)
            if canonical_id is None:
                canonical_id = _insert_canonical(session, leaf, name, key[2])
                canonical_ids[key] = canonical_id
            # A split child is the same product the human chose, in another unit or segment.
            canonical_id = routes.follow(canonical_id, product_id, units_by_id[product_id])
        _assign(session, product_id, canonical_id, 1.0, method="review")
        session.execute(
            text(
                "update match_review set status = 'accepted', resolved_at = now() "
                "where chain_product_id = :product and status = 'pending'"
            ),
            {"product": product_id},
        )
        applied += 1
    return DecisionsSummary(applied=applied, skipped=skipped)


def export_decisions(session: Session, path: Path) -> int:
    """Export all `review` assignments as reproducible decision objects.

    A product in a split child exports the canonical the human chose, the split source: the
    child's key is not a variant the rules know, and the import follows the split again.
    """
    rows = (
        session.execute(
            text(
                # Walk up the active splits (a unit child can be split again by segment) to
                # the first canonical no split created.
                "with recursive parent as ("
                "  select distinct on ((x ->> 'canonical_id')::bigint) "
                "    (x ->> 'canonical_id')::bigint as child, s.source_canonical_id as source "
                "  from canonical_split s "
                "  cross join jsonb_array_elements(s.children) x "
                "  where s.undone_at is null "
                "  order by (x ->> 'canonical_id')::bigint, s.id"
                "), up as ("
                "  select distinct cp.canonical_id as start, cp.canonical_id as node, 0 as depth "
                "  from chain_product cp where cp.match_method = 'review' "
                "  union all "
                "  select up.start, p.source, up.depth + 1 "
                "  from up join parent p on p.child = up.node "
                "  where up.depth < 16"
                "), root as ("
                "  select distinct on (start) start, node from up order by start, depth desc"
                ") "
                "select ch.code as chain, cp.chain_sku as sku, cat.key as category_key, "
                "  c.variant_key "
                "from chain_product cp "
                "join chain ch on ch.id = cp.chain_id "
                "join root r on r.start = cp.canonical_id "
                "join canonical_product c on c.id = r.node "
                "join category cat on cat.id = c.category_id "
                "where cp.match_method = 'review' "
                "order by ch.code, cp.chain_sku"
            )
        )
        .mappings()
        .all()
    )
    entries = [
        {
            "chain": row["chain"],
            "sku": row["sku"],
            "category_key": row["category_key"],
            "variant_key": row["variant_key"],
        }
        for row in rows
    ]
    write_json(path, entries)
    return len(entries)


def sync_decisions(session: Session, settings: Settings | None = None) -> MatchResult | None:
    """Apply reproducible decisions if configured and then run classification."""
    if settings is None:
        from smart_basket.config import get_settings

        settings = get_settings()

    path = settings.resolve_match_decisions_file()
    if path is None or not path.exists():
        print("no decisions file")
        return None

    decisions = import_decisions(session, path, skip_missing=True)
    print(f"decisions applied: {decisions.applied}, skipped: {decisions.skipped}")
    return run(session)


def write_json(path: Path, data: Any) -> None:
    """Write collected-catalog files where the user asked, never inside the repository."""
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def section_paths(session: Session) -> dict[int, str]:
    """The chain section path of every `chain_category` ("Fruta > Plátano y uva")."""
    rows = list(
        session.execute(
            text("select id, chain_id, code, name, parent_code from chain_category")
        ).mappings()
    )
    by_code = {(row["chain_id"], row["code"]): row for row in rows}
    paths: dict[int, str] = {}
    for row in rows:
        names = [row["name"]]
        seen = {row["code"]}
        current = row
        while current["parent_code"] is not None:
            parent = by_code.get((current["chain_id"], current["parent_code"]))
            if parent is None or parent["code"] in seen:
                break
            names.append(parent["name"])
            seen.add(parent["code"])
            current = parent
        paths[row["id"]] = " > ".join(reversed(names))
    return paths


@dataclass(frozen=True, slots=True)
class SplitRoutes:
    """Where the active canonical splits send a product the rules place in their source.

    The rules derive a canonical from the product name and know nothing of a later split, so
    without these routes every run would pull the moved products back into the source.
    """

    #: `(source, unit) -> child`: a unit split keeps each other unit in its own child.
    unit_children: dict[tuple[int, str], int]
    #: `(source, product) -> child`: a segment split moved exactly these products.
    moved: dict[tuple[int, int], int]
    #: `canonical -> merged_into`: a canonical merge was applied over this source.
    merged: dict[int, int] = field(default_factory=dict)
    #: `product -> canonical`: the live regroup that last moved this product.
    regrouped: dict[int, int] = field(default_factory=dict)
    #: `natural key -> canonical`: the key a live regroup renamed this canonical away from.
    renamed: dict[tuple[int, str, str], int] = field(default_factory=dict)

    #: Canonicals a live regroup created or renamed: their products were grouped one by one.
    regroup_canonicals: frozenset[int] = frozenset()

    #: A child with the same unit as its source can only keep known members.
    restricted_units: dict[tuple[int, str], set[int]] = field(default_factory=dict)

    def pinned(self, product_id: int, canonical_id: int | None) -> bool:
        """Whether a live regroup decided where this matched product is.

        A regroup applies a grouping verified product by product, so neither the name rules nor
        a decision re-applied from the file may move its products or open a canonical for them:
        the regroup renamed the canonicals, and the rules would rebuild the old ones next to
        them. Undoing the regroup lifts the pin.
        """
        if canonical_id is None or canonical_id in self.merged:
            return False
        return product_id in self.regrouped or canonical_id in self.regroup_canonicals

    def known(
        self, key: tuple[int, str, str], canonical_ids: dict[tuple[int, str, str], int]
    ) -> int | None:
        """The canonical a natural key names, before following the routes; None if it is new.

        A regroup renames the canonicals it keeps, so the key the rules derive for a new product
        no longer finds them and would open a twin with the old name. The key a regroup replaced
        wins over a canonical that carries it today, because the rules still speak the old names.
        """
        canonical_id = self.renamed.get(key)
        if canonical_id is None:
            canonical_id = canonical_ids.get(key)
        return canonical_id

    def follow(
        self, canonical_id: int, product_id: int, base_unit: str | None, *, historical: bool = False
    ) -> int:
        """The canonical the product belongs to after the splits, merges and regroups."""
        seen = {canonical_id}
        regrouped = self.regrouped.get(product_id)
        if regrouped is not None and regrouped != canonical_id and regrouped not in seen:
            seen.add(regrouped)
            canonical_id = regrouped
        while True:
            child = self.moved.get((canonical_id, product_id))
            if child is None and base_unit is not None:
                key = (canonical_id, base_unit)
                members = self.restricted_units.get(key)
                if (
                    historical
                    or members is None
                    or (product_id in members and canonical_id != regrouped)
                ):
                    child = self.unit_children.get(key)
            if child is not None and child not in seen:
                seen.add(child)
                canonical_id = child
                continue
            target = self.merged.get(canonical_id)
            if target is not None and target not in seen:
                seen.add(target)
                canonical_id = target
                continue
            # A unit child merged back into its source ends the walk on the retired child:
            # the live canonical is the one it was merged into.
            return canonical_id if target is None else target


def split_routes(session: Session) -> SplitRoutes:
    """The routes of every split that is not undone, and every live canonical merge."""
    unit_children: dict[tuple[int, str], int] = {}
    ambiguous: dict[tuple[int, str], set[int]] = {}
    moved: dict[tuple[int, int], int] = {}
    rows = session.execute(
        text(
            "select s.source_canonical_id as source, s.kind, c.id as child, c.base_unit, "
            "  x -> 'product_ids' as product_ids, parent.base_unit as source_unit "
            "from canonical_split s "
            "cross join jsonb_array_elements(s.children) x "
            "join canonical_product parent on parent.id = s.source_canonical_id "
            "join canonical_product c on c.id = (x ->> 'canonical_id')::bigint "
            "where s.undone_at is null "
            "order by s.id"
        )
    )
    for row in rows:
        if row.kind == "unit":
            key = (row.source, row.base_unit)
            if row.base_unit is not None and key not in unit_children:
                unit_children[key] = row.child
                if row.base_unit == row.source_unit:
                    ambiguous[key] = {int(pid) for pid in row.product_ids or ()}
            continue
        for product_id in row.product_ids or ():
            moved[(row.source, int(product_id))] = row.child
    merged = {
        row.id: row.merged_into
        for row in session.execute(
            text("select id, merged_into from canonical_product where merged_into is not null")
        )
    }
    regrouped = {
        row.chain_product_id: row.to_canonical_id
        for row in session.execute(
            text(
                "select distinct on (m.chain_product_id) m.chain_product_id, m.to_canonical_id "
                "from canonical_regroup_move m "
                "join canonical_regroup r on r.id = m.regroup_id "
                "where r.undone_at is null "
                "order by m.chain_product_id, r.id desc"
            )
        )
    }
    # The oldest live regroup wins: the rules derive the key the canonical had before any of them.
    renamed: dict[tuple[int, str, str], int] = {}
    regroup_canonicals: set[int] = set()
    for row in session.execute(
        text(
            "select c.canonical_id, c.action, c.old_category_id, c.old_name, c.old_variant_key "
            "from canonical_regroup_canonical c "
            "join canonical_regroup r on r.id = c.regroup_id "
            "where r.undone_at is null and c.action in ('created', 'updated') "
            "order by r.id, c.canonical_id"
        )
    ):
        regroup_canonicals.add(row.canonical_id)
        if row.action == "updated":
            renamed.setdefault(
                (row.old_category_id, row.old_name, row.old_variant_key), row.canonical_id
            )
    return SplitRoutes(
        unit_children=unit_children,
        moved=moved,
        merged=merged,
        regrouped=regrouped,
        renamed=renamed,
        regroup_canonicals=frozenset(regroup_canonicals),
        restricted_units=_retained_members(session, ambiguous, unit_children, merged),
    )


def _retained_members(
    session: Session,
    ambiguous: dict[tuple[int, str], set[int]],
    children: dict[tuple[int, str], int],
    merged: dict[int, int],
) -> dict[tuple[int, str], set[int]]:
    """A regroup can erase the distinction that originally justified a unit split.

    Keep the child's current members, including those added after the split or merged
    onwards. Only fall back to the original move list for products still unassigned.
    """
    if not ambiguous:
        return {}
    targets: dict[tuple[int, str], int] = {}
    for key in ambiguous:
        target = children[key]
        seen: set[int] = set()
        while target in merged and target not in seen:
            seen.add(target)
            target = merged[target]
        targets[key] = target
    members: dict[int | None, set[int]] = {}
    for row in session.execute(
        text(
            "select id, canonical_id from chain_product where canonical_id = any(:targets) "
            "or (canonical_id is null and id = any(:listed))"
        ),
        {
            "targets": list(set(targets.values())),
            "listed": list(set().union(*ambiguous.values())),
        },
    ):
        members.setdefault(row.canonical_id, set()).add(row.id)
    return {
        key: members.get(targets[key], set()) | (listed & members.get(None, set()))
        for key, listed in ambiguous.items()
    }


def _load_canonicals(session: Session) -> dict[tuple[int, str, str], int]:
    """The canonicals by natural key, so a run knows what already exists."""
    return {
        (row.category_id, row.name, row.variant_key): row.id
        for row in session.execute(
            text("select id, category_id, name, variant_key from canonical_product")
        )
    }


def _insert_canonical(session: Session, leaf: Node, name: str, variants: str) -> int:
    return session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit, "
            "  default_quantity) values (:category, :name, :variant, :unit, :quantity) "
            "returning id"
        ),
        {
            "category": leaf.id,
            "name": name,
            "variant": variants,
            "unit": leaf.base_unit,
            "quantity": leaf.default_quantity,
        },
    ).scalar_one()


def _assign(
    session: Session,
    product_id: int,
    canonical_id: int | None,
    confidence: float | None,
    method: str = "rule",
) -> None:
    """Point the product at the canonical and record the match, only when it changed."""
    updated = session.execute(
        text(
            "update chain_product set canonical_id = :canonical, match_method = :method, "
            "  match_confidence = :confidence "
            "where id = :product "
            "  and (canonical_id is distinct from :canonical "
            "       or match_method is distinct from :method) returning id"
        ),
        {
            "product": product_id,
            "canonical": canonical_id,
            "method": method,
            "confidence": confidence,
        },
    ).scalar_one_or_none()
    if updated is None:
        return
    session.execute(
        text(
            "insert into product_match (chain_product_id, canonical_id, method, score) "
            "values (:product, :canonical, :method, :score)"
        ),
        {
            "product": product_id,
            "canonical": canonical_id,
            "method": method,
            "score": confidence,
        },
    )


def _queue_review(session: Session, product_id: int, candidates: Sequence[Candidate]) -> None:
    """Open a pending review, at most one per product."""
    session.execute(
        text(
            "insert into match_review (chain_product_id, candidates) "
            "values (:product, cast(:candidates as jsonb)) "
            "on conflict (chain_product_id) where status = 'pending' do nothing"
        ),
        {
            "product": product_id,
            "candidates": json.dumps(
                [
                    {"category_key": candidate.category_key, "why": candidate.why}
                    for candidate in candidates
                ],
                ensure_ascii=False,
            ),
        },
    )


def _clear_rule_assignment(session: Session, product_id: int) -> None:
    """A doubt takes the product out of the canonical a rule gave it; humans and EAN stay."""
    session.execute(
        text(
            "update chain_product set canonical_id = null, match_method = null, "
            "  match_confidence = null where id = :product and match_method = 'rule'"
        ),
        {"product": product_id},
    )


def _variant_names(session: Session) -> dict[str, str]:
    return {term.key: term.name for term in variant_terms()}


def _variant_keys(raw: Any, line: int, names: dict[str, str]) -> tuple[str, ...]:
    if not isinstance(raw, str):
        raise DecisionFileError(f"line {line}: variant_key must be a string")
    keys = [key for key in raw.split("|") if key]
    for key in keys:
        flavour = key.startswith("sabor:") and len(key) > len("sabor:")
        if key not in names and not flavour:
            raise DecisionFileError(f"line {line}: unknown variant key {key!r}")
    return tuple(sorted(set(keys)))


def _unique_names(products: Sequence[tuple[int, str]]) -> tuple[str, ...]:
    names: dict[str, None] = {}
    for _product_id, name in products:
        names.setdefault(name, None)
    return tuple(names)


def _merge(before: Sequence[ReviewItem], planned: Sequence[ReviewItem]) -> tuple[ReviewItem, ...]:
    """The reviews already pending plus the ones this run would open, without duplicates."""
    items = {item.product_id: item for item in before}
    for item in planned:
        items.setdefault(item.product_id, item)
    return tuple(items[key] for key in sorted(items))
