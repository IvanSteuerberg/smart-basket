"""Canonicals listed under a sibling leaf as well as their own (decision 0030).

The leaves of a group cut the same products two ways: by variety («Queso gouda») and by format
or another trait («Queso en lonchas»). A canonical lives in one leaf; a link lists it under a
sibling leaf too when it is also what that leaf names.

The candidates come from a rule: a leaf whose name says two words or more («queso» and
«lonchas») takes as candidates the canonicals of its sibling leaves whose name says every one
of them («Queso gouda en lonchas»). Words are folded, connectors dropped and reduced to a crude
stem, so «congelados» meets «congelada». A leaf that names alternatives («curado y semicurado»)
proposes nothing, and neither does an empty one. Judges then accept or turn down each candidate
(`canonical_category_link.accepted`), and the coverage check counts the candidates still
without a verdict: the products a leaf should list and may not.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from smart_basket.preprocessor.text import fold

#: Words that carry no product meaning in a leaf or canonical name.
_CONNECTORS = frozenset(
    {"de", "del", "en", "con", "para", "el", "la", "los", "las", "al", "a", "tipo", "y", "o", "e"}
)
_WORD = re.compile(r"[a-z0-9ñ%]+")
#: A leaf name that joins alternatives or qualifies itself names more than one product.
_ALTERNATIVES = re.compile(r"\b(y|o)\b|,|/|\(")


def stem(word: str) -> str:
    """A crude stem: the plural and the gender of a folded word go.

    A word ending in a vowel takes -s («filete», «filetes»); one ending in l, n, r, d, j or y
    takes -es («mejillón», «mejillones»), and z becomes -ces («nuez», «nueces»).
    """
    if len(word) > 4 and word.endswith("ces"):
        word = word[:-3] + "z"
    elif len(word) > 4 and word.endswith("es") and word[-3] in "lnrdjy":
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    if len(word) > 4 and word[-1] in "ao":
        word = word[:-1]
    return word


def name_words(name: str) -> frozenset[str]:
    """The stems of the content words of a name."""
    return frozenset(stem(word) for word in _WORD.findall(fold(name)) if word not in _CONNECTORS)


def leaf_words(name: str) -> frozenset[str] | None:
    """What a leaf name asks a canonical to say, or None when the leaf proposes nothing.

    A one-word leaf («Queso») is the group itself, not a trait of some of its products.
    """
    if _ALTERNATIVES.search(fold(name)):
        return None
    words = name_words(name)
    return words if len(words) >= 2 else None


@dataclass(frozen=True, slots=True)
class Leaf:
    id: int
    key: str
    name: str
    parent_id: int | None


@dataclass(frozen=True, slots=True)
class Canonical:
    id: int
    name: str
    leaf_id: int
    products: int


@dataclass(frozen=True, slots=True)
class LinkCandidate:
    canonical_id: int
    canonical_name: str
    products: int
    from_key: str
    to_key: str
    to_id: int


def candidates(leaves: Sequence[Leaf], canonicals: Iterable[Canonical]) -> list[LinkCandidate]:
    """Every canonical whose name says all the words of a sibling leaf that holds canonicals."""
    by_leaf: dict[int, list[Canonical]] = defaultdict(list)
    for canonical in canonicals:
        by_leaf[canonical.leaf_id].append(canonical)
    siblings: dict[int | None, list[Leaf]] = defaultdict(list)
    for leaf in leaves:
        siblings[leaf.parent_id].append(leaf)
    words = {c.id: name_words(c.name) for items in by_leaf.values() for c in items}
    found: list[LinkCandidate] = []
    for leaf in leaves:
        if not by_leaf.get(leaf.id):
            continue
        need = leaf_words(leaf.name)
        if need is None:
            continue
        for sibling in siblings[leaf.parent_id]:
            if sibling.id == leaf.id:
                continue
            for canonical in by_leaf.get(sibling.id, ()):
                if need <= words[canonical.id]:
                    found.append(
                        LinkCandidate(
                            canonical.id,
                            canonical.name,
                            canonical.products,
                            sibling.key,
                            leaf.key,
                            leaf.id,
                        )
                    )
    return found


def load_candidates(session: Session) -> list[LinkCandidate]:
    """The candidates of the live catalog: leaves and canonicals with an active product."""
    leaves = [
        Leaf(row.id, row.key, row.name, row.parent_id)
        for row in session.execute(
            text(
                "select k.id, k.key, k.name, k.parent_id from category k "
                "where not exists (select 1 from category x where x.parent_id = k.id)"
            )
        )
    ]
    canonicals = [
        Canonical(row.id, row.name, row.category_id, row.products)
        for row in session.execute(
            text(
                "select c.id, c.name, c.category_id, count(p.id) as products "
                "from canonical_product c "
                "join chain_product p on p.canonical_id = c.id and p.is_active "
                "where c.merged_into is null group by c.id"
            )
        )
    ]
    return candidates(leaves, canonicals)


@dataclass(frozen=True, slots=True)
class LinkCoverage:
    """How many candidates have a verdict; the unreviewed are what a leaf may miss."""

    candidates: int
    linked: int
    turned_down: int
    unreviewed: tuple[LinkCandidate, ...]

    @property
    def reviewed_share(self) -> float:
        return 1.0 if not self.candidates else 1 - len(self.unreviewed) / self.candidates

    def message(self) -> str:
        products = sum(candidate.products for candidate in self.unreviewed)
        return (
            f"link candidates: {self.candidates}; linked {self.linked}, turned down "
            f"{self.turned_down}, without a verdict {len(self.unreviewed)} ({products} products); "
            f"reviewed {self.reviewed_share:.1%}"
        )


def coverage(session: Session) -> LinkCoverage:
    """The candidates of the rule against the verdicts stored in `canonical_category_link`."""
    found = load_candidates(session)
    verdicts = {
        (row.canonical_id, row.category_id): row.accepted
        for row in session.execute(
            text("select canonical_id, category_id, accepted from canonical_category_link")
        )
    }
    linked = turned_down = 0
    unreviewed = []
    for candidate in found:
        verdict = verdicts.get((candidate.canonical_id, candidate.to_id))
        if verdict is None:
            unreviewed.append(candidate)
        elif verdict:
            linked += 1
        else:
            turned_down += 1
    return LinkCoverage(len(found), linked, turned_down, tuple(unreviewed))


@dataclass(frozen=True, slots=True)
class Verdict:
    canonical_id: int
    category_key: str
    accepted: bool


def store_verdicts(
    session: Session,
    verdicts: Sequence[Verdict],
    *,
    batch: str,
    source: str = "llm",
    model: str | None = None,
) -> int:
    """Store each verdict under `batch`; a pair with a verdict already keeps it. Returns the rows
    written. A canonical is never linked to its own leaf."""
    leaves = dict(session.execute(text("select key, id from category")).all())
    rows = []
    for verdict in verdicts:
        if verdict.category_key not in leaves:
            raise ValueError(f"unknown category {verdict.category_key!r}")
        rows.append(
            {
                "canonical": verdict.canonical_id,
                "category": leaves[verdict.category_key],
                "accepted": verdict.accepted,
                "source": source,
                "model": model,
                "batch": batch,
            }
        )
    written = 0
    for row in rows:
        written += session.execute(
            text(
                "insert into canonical_category_link "
                "  (canonical_id, category_id, accepted, source, model, batch) "
                "select :canonical, :category, :accepted, :source, :model, :batch "
                "from canonical_product c where c.id = :canonical and c.category_id <> :category "
                "on conflict (canonical_id, category_id) do nothing"
            ),
            row,
        ).rowcount
    return written


def undo_batch(session: Session, batch: str) -> int:
    """Remove every verdict a batch stored; returns how many."""
    return session.execute(
        text("delete from canonical_category_link where batch = :batch"), {"batch": batch}
    ).rowcount
