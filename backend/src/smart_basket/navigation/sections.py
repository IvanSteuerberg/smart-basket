"""Navigation sections of a family: rules over its leaves, values and names (decision 0031).

The catalog groups its articles into 13 sections, 58 families and thousands of level-3 leaves.
Navigating by leaf is too fine, so each family declares 5–15 navigation sections. A section is
not a container but a rule over the canonical: the leaf it comes from, the values of its
characteristics and its name, so a canonical can sit in several sections at once. Each family
also declares its facets, the closed values shown as one-tap buttons.

The file looks like this:

    {"version": 1, "families": [{"family": "<key>",
     "sections": [{"key": "<key>", "name": "<name>", "rule": {…}}],
     "rest": {"<section key>": ["<leaf>", …]},
     "facets": [{"characteristic": "<key>", "label": "<label>", "kind": "pick" | "flag",
                 "value": "<value, only for flag>"}]}]}

and a rule is an object with a single key:

* `{"leaves": ["<leaf>", …]}`: the leaf of the canonical is in the list;
* `{"values": {"<characteristic>": ["<value>", …], …}}`: the canonical has one of those values
  for the characteristic, and every named characteristic must be satisfied;
* `{"name": "<regex>"}`: the name of the canonical, lowercase and without accents, matches it;
* `{"all": [rule, …]}`, `{"any": [rule, …]}` and `{"not": rule}` combine rules.

`rest` keeps every article reachable: a canonical of one of those leaves that no section of the
family takes falls in the named section («Refresco sabor chicle», which no flavour section
expects). It is folded into the rule of that section when the file is read, so whoever asks a
rule needs to know nothing about it. A section with `"across": true` gathers a trait and not a
kind of article («Sin lactosa»), so what it takes is still left over.

A characteristic the canonical does not carry has no values, which is what the rules see: the
`silent` value of the schema is the pipeline's business, not the rule's.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple

from smart_basket.matching.characteristics import FamilySchema, Schema

#: How a facet is shown: `pick` lists the values of its characteristic, `flag` is one of them.
FacetKind = Literal["pick", "flag"]

#: The operators of the rule grammar. A rule names exactly one of them.
RuleOp = Literal["leaves", "values", "name", "all", "any", "not"]

#: The packaged file, next to the other seed data files.
SECTIONS_FILE = "sections_es.json"
#: The seed data folder, found the way `seed.DEFAULT_DATA_DIR` finds it.
DATA_DIR = Path(__file__).resolve().parent.parent / "seed" / "data"


class SectionsError(ValueError):
    """The navigation sections file is not valid or does not fit the family schema."""


class UnknownNavSection(ValueError):
    """A navigation view names a family or a section the sections file does not have."""


@dataclass(frozen=True, slots=True)
class Rule:
    """A parsed rule tree: one operator and its operands."""

    op: RuleOp
    #: For `leaves`: the leaf keys that satisfy the rule.
    leaves: frozenset[str] = frozenset()
    #: For `values`: characteristic key → the values any of which satisfies the rule.
    values: tuple[tuple[str, frozenset[str]], ...] = ()
    #: For `name`: the compiled expression.
    pattern: re.Pattern[str] | None = None
    #: For `all`, `any` and `not`: the nested rules (`not` holds exactly one).
    children: tuple[Rule, ...] = ()


@dataclass(frozen=True, slots=True, eq=False)
class NavSection:
    """One navigation section of a family: a name and the rule that fills it.

    An `across` section gathers a trait of the whole family («Sin lactosa»): being in it does not
    say what an article is, so it does not count when the rest of a leaf is worked out.
    Compared by identity, so a section is a cheap key for what each canonical remembers.
    """

    key: str
    name: str
    rule: Rule
    across: bool = False


@dataclass(frozen=True, slots=True)
class FacetSpec:
    """One characteristic shown as buttons; `flag` carries the value that turns it on."""

    characteristic: str
    label: str
    kind: FacetKind
    value: str | None = None


@dataclass(frozen=True, slots=True)
class FamilyNav:
    """The navigation of a level-2 family: its sections and its facets."""

    family: str
    sections: tuple[NavSection, ...]
    facets: tuple[FacetSpec, ...]


@dataclass(frozen=True, slots=True)
class NavCatalog:
    """A parsed navigation file, keyed by family."""

    families: Mapping[str, FamilyNav]


class NavCanonical(NamedTuple):
    """A canonical as the navigation sees it: its leaf, its name and its values."""

    id: int
    leaf: str
    name: str
    facets: Mapping[str, Sequence[str]]


def fold_name(name: str) -> str:
    """The name as the rules see it: lowercase and without accents ("Añejo" → "anejo")."""
    decomposed = unicodedata.normalize("NFKD", name)
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def parse_view_values(raw: Iterable[str]) -> dict[str, set[str]]:
    """Group `characteristic:value` pairs by characteristic, both sides stripped.

    Values within a characteristic are alternatives and characteristics combine with and. A
    pair without its `:` or with either side empty raises ValueError, so every caller names the
    same malformed input the same way.
    """
    values: dict[str, set[str]] = {}
    for item in raw:
        characteristic, separator, value = item.partition(":")
        characteristic = characteristic.strip()
        value = value.strip()
        if not separator or not characteristic or not value:
            raise ValueError(f"invalid view value {item!r}: expected 'characteristic:value'")
        values.setdefault(characteristic, set()).add(value)
    return values


#: The filter over the article type itself («Bombilla» inside «Menaje»). It travels as any other
#: value of a view, `articulo:<type key>`, and no characteristic may be called like it.
ARTICLE = "articulo"


def has_values(
    wanted: Mapping[str, Collection[str]], *, leaf: str, facets: Mapping[str, Sequence[str]]
) -> bool:
    """Whether a canonical has one of the wanted values of every characteristic asked for."""
    return all(
        leaf in values
        if characteristic == ARTICLE
        else any(value in values for value in facets.get(characteristic) or ())
        for characteristic, values in wanted.items()
    )


def matches(
    rule: Rule,
    *,
    leaf: str,
    name: str,
    facets: Mapping[str, Sequence[str]],
    folded_name: str | None = None,
) -> bool:
    """Whether a canonical with this leaf, name and values falls in `rule`.

    `facets` maps each characteristic to the values the canonical has, and a characteristic it
    does not carry has none. `name` is folded before a `name` rule looks at it; callers that
    already hold the folded name pass it in `folded_name` instead of paying for it again.
    """
    if rule.op == "leaves":
        return leaf in rule.leaves
    if rule.op == "values":
        return all(
            not wanted.isdisjoint(facets.get(characteristic) or ())
            for characteristic, wanted in rule.values
        )
    if rule.op == "name":
        folded = folded_name if folded_name is not None else fold_name(name)
        return rule.pattern is not None and rule.pattern.search(folded) is not None
    if rule.op == "all":
        return all(
            matches(child, leaf=leaf, name=name, facets=facets, folded_name=folded_name)
            for child in rule.children
        )
    if rule.op == "any":
        return any(
            matches(child, leaf=leaf, name=name, facets=facets, folded_name=folded_name)
            for child in rule.children
        )
    if rule.op == "not":
        return not matches(
            rule.children[0], leaf=leaf, name=name, facets=facets, folded_name=folded_name
        )
    raise SectionsError(f"unknown rule operator {rule.op!r}")


def section_members(family: FamilyNav, canonicals: Iterable[NavCanonical]) -> dict[str, list[int]]:
    """The ids of each section, in the order of `canonicals`, with every section listed."""
    members: dict[str, list[int]] = {section.key: [] for section in family.sections}
    for canonical in canonicals:
        for section in family.sections:
            if matches(
                section.rule,
                leaf=canonical.leaf,
                name=canonical.name,
                facets=canonical.facets,
            ):
                members[section.key].append(canonical.id)
    return members


def parse_sections(
    data: Mapping[str, Any],
    schema: Schema | None = None,
    leaves: Mapping[str, Collection[str]] | None = None,
) -> NavCatalog:
    """Validate a navigation sections object and turn it into a `NavCatalog`.

    With `schema`, every characteristic and value a rule or a facet names must exist in the
    family's characteristics; with `leaves` (family → leaf keys), every leaf a rule names must
    belong to that family. Every failure raises `SectionsError` naming the family and the
    section involved.
    """
    if not isinstance(data, Mapping):
        raise SectionsError("the navigation sections must be a JSON object")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise SectionsError(f"sections version must be a positive integer, got {version!r}")
    families_data = data.get("families")
    if not isinstance(families_data, list):
        raise SectionsError("sections families must be a list")

    families: dict[str, FamilyNav] = {}
    for family_data in families_data:
        family = _parse_family(family_data, schema, leaves)
        if family.family in families:
            raise SectionsError(f"duplicate family {family.family!r}")
        families[family.family] = family
    return NavCatalog(families=families)


def load_sections(
    path: Path,
    schema: Schema | None = None,
    leaves: Mapping[str, Collection[str]] | None = None,
) -> NavCatalog:
    """Read a UTF-8 JSON navigation sections file and parse it."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise SectionsError(f"{path}: {error}") from error
    return parse_sections(data, schema, leaves)


def default_sections_path() -> Path:
    """The packaged sections file of the seed, `seed/data/sections_es.json`."""
    return DATA_DIR / SECTIONS_FILE


def _parse_family(
    data: Any,
    schema: Schema | None,
    leaves: Mapping[str, Collection[str]] | None,
) -> FamilyNav:
    if not isinstance(data, Mapping):
        raise SectionsError("a family entry must be a JSON object")
    family = data.get("family")
    if not isinstance(family, str) or not family:
        raise SectionsError("a family entry needs its family key")
    schema_family = _schema_family(family, schema)
    family_leaves = _family_leaves(family, leaves)

    sections_data = data.get("sections")
    if not isinstance(sections_data, list):
        raise SectionsError(f"family {family!r} needs a list of sections")
    sections: list[NavSection] = []
    seen: set[str] = set()
    for section_data in sections_data:
        section = _parse_section(section_data, family, schema_family, family_leaves)
        if section.key in seen:
            raise SectionsError(f"family {family!r} repeats the section {section.key!r}")
        seen.add(section.key)
        sections.append(section)

    sections = _with_rest(sections, data.get("rest", {}), family, family_leaves)

    facets_data = data.get("facets", [])
    if not isinstance(facets_data, list):
        raise SectionsError(f"family {family!r} needs a list of facets")
    return FamilyNav(
        family=family,
        sections=tuple(sections),
        facets=tuple(_parse_facet(item, family, schema_family) for item in facets_data),
    )


def _parse_section(
    data: Any,
    family: str,
    schema_family: FamilySchema | None,
    family_leaves: frozenset[str] | None,
) -> NavSection:
    if not isinstance(data, Mapping):
        raise SectionsError(f"family {family!r} has a section that is not a JSON object")
    key = data.get("key")
    if not isinstance(key, str) or not key:
        raise SectionsError(f"family {family!r} has a section without a key")
    where = f"family {family!r}, section {key!r}"
    name = data.get("name")
    if not isinstance(name, str) or not name:
        raise SectionsError(f"{where}: the section needs a name")
    if "rule" not in data:
        raise SectionsError(f"{where}: the section needs a rule")
    rule = _parse_rule(data["rule"], where, schema_family, family_leaves)
    across = data.get("across", False)
    if not isinstance(across, bool):
        raise SectionsError(f"{where}: 'across' is true or false")
    return NavSection(key=key, name=name, rule=rule, across=across)


def _with_rest(
    sections: list[NavSection],
    data: Any,
    family: str,
    family_leaves: frozenset[str] | None,
) -> list[NavSection]:
    """Give the sections named in `rest` what no section takes of its leaves."""
    if not isinstance(data, Mapping):
        raise SectionsError(f"family {family!r} needs its rest as section → leaves")
    if not data:
        return sections
    keys = {section.key for section in sections}
    seen: set[str] = set()
    taken = Rule(op="any", children=tuple(s.rule for s in sections if not s.across))
    rest: dict[str, Rule] = {}
    for key, leaves in data.items():
        where = f"family {family!r}, rest {key!r}"
        if key not in keys:
            raise SectionsError(f"{where}: the family has no such section")
        own = _parse_rule({"leaves": leaves}, where, None, family_leaves)
        if repeated := sorted(own.leaves & seen):
            raise SectionsError(f"{where}: {repeated[0]!r} is already the rest of another section")
        seen |= own.leaves
        rest[key] = Rule(op="all", children=(own, Rule(op="not", children=(taken,))))
    return [
        replace(section, rule=Rule(op="any", children=(section.rule, rest[section.key])))
        if section.key in rest
        else section
        for section in sections
    ]


def _parse_facet(data: Any, family: str, schema_family: FamilySchema | None) -> FacetSpec:
    if not isinstance(data, Mapping):
        raise SectionsError(f"family {family!r} has a facet that is not a JSON object")
    characteristic = data.get("characteristic")
    if not isinstance(characteristic, str) or not characteristic:
        raise SectionsError(f"family {family!r} has a facet without a characteristic")
    where = f"family {family!r}, facet {characteristic!r}"
    label = data.get("label")
    if not isinstance(label, str) or not label:
        raise SectionsError(f"{where}: the facet needs a label")
    kind = data.get("kind")
    if kind not in ("pick", "flag"):
        raise SectionsError(f"{where}: unknown kind {kind!r}")
    value = data.get("value")
    if kind == "flag":
        if not isinstance(value, str) or not value:
            raise SectionsError(f"{where}: a flag facet needs the value that turns it on")
    elif value is not None:
        raise SectionsError(f"{where}: a pick facet takes no value")
    if schema_family is not None:
        _check_values(schema_family, characteristic, (value,) if value is not None else (), where)
    return FacetSpec(characteristic=characteristic, label=label, kind=kind, value=value)


def _parse_rule(
    data: Any,
    where: str,
    schema_family: FamilySchema | None,
    family_leaves: frozenset[str] | None,
) -> Rule:
    if not isinstance(data, Mapping):
        raise SectionsError(f"{where}: a rule must be a JSON object")
    if len(data) != 1:
        raise SectionsError(f"{where}: a rule must have exactly one operator, got {sorted(data)}")
    op, operand = next(iter(data.items()))

    if op == "leaves":
        keys = _string_list(operand, f"{where}: the leaves rule needs a list of leaf keys")
        if family_leaves is not None:
            unknown = [key for key in keys if key not in family_leaves]
            if unknown:
                raise SectionsError(f"{where}: {unknown[0]!r} is not a leaf of the family")
        return Rule(op="leaves", leaves=frozenset(keys))

    if op == "values":
        if not isinstance(operand, Mapping) or not operand:
            raise SectionsError(f"{where}: the values rule needs characteristic → values pairs")
        wanted: list[tuple[str, frozenset[str]]] = []
        for characteristic, values in operand.items():
            if not isinstance(characteristic, str) or not characteristic:
                raise SectionsError(f"{where}: the values rule needs characteristic keys")
            keys = frozenset(
                _string_list(
                    values,
                    f"{where}: characteristic {characteristic!r} needs a list of values",
                )
            )
            if schema_family is not None:
                _check_values(schema_family, characteristic, keys, where)
            wanted.append((characteristic, keys))
        return Rule(op="values", values=tuple(wanted))

    if op == "name":
        if not isinstance(operand, str) or not operand:
            raise SectionsError(f"{where}: the name rule needs a non-empty expression")
        try:
            pattern = re.compile(operand)
        except re.error as error:
            raise SectionsError(
                f"{where}: the expression {operand!r} does not compile: {error}"
            ) from error
        return Rule(op="name", pattern=pattern)

    if op in ("all", "any"):
        if not isinstance(operand, list) or not operand:
            raise SectionsError(f"{where}: the {op} rule needs a non-empty list of rules")
        children = tuple(
            _parse_rule(child, where, schema_family, family_leaves) for child in operand
        )
        return Rule(op=op, children=children)

    if op == "not":
        child = _parse_rule(operand, where, schema_family, family_leaves)
        return Rule(op="not", children=(child,))

    raise SectionsError(f"{where}: unknown rule {op!r}")


def _string_list(operand: Any, where: str) -> list[str]:
    if (
        not isinstance(operand, list)
        or not operand
        or any(not isinstance(item, str) or not item for item in operand)
    ):
        raise SectionsError(f"{where}, found {operand!r}")
    return operand


def _schema_family(family: str, schema: Schema | None) -> FamilySchema | None:
    if schema is None:
        return None
    found = schema.families.get(family)
    if found is None:
        raise SectionsError(f"family {family!r} is not in the characteristics schema")
    return found


def _family_leaves(
    family: str, leaves: Mapping[str, Collection[str]] | None
) -> frozenset[str] | None:
    if leaves is None:
        return None
    keys = leaves.get(family)
    if keys is None:
        raise SectionsError(f"family {family!r} is not in the given leaves")
    return frozenset(keys)


def _check_values(
    schema_family: FamilySchema,
    characteristic: str,
    values: Collection[str],
    where: str,
) -> None:
    found = schema_family.characteristic(characteristic)
    if found is None:
        raise SectionsError(
            f"{where}: family {schema_family.family!r} has no characteristic {characteristic!r}"
        )
    unknown = [value for value in values if found.value(value) is None]
    if unknown:
        raise SectionsError(
            f"{where}: characteristic {characteristic!r} has no value {unknown[0]!r}"
        )


__all__ = [
    "DATA_DIR",
    "SECTIONS_FILE",
    "FacetKind",
    "FacetSpec",
    "FamilyNav",
    "NavCanonical",
    "NavCatalog",
    "NavSection",
    "Rule",
    "RuleOp",
    "SectionsError",
    "UnknownNavSection",
    "default_sections_path",
    "fold_name",
    "load_sections",
    "matches",
    "parse_sections",
    "parse_view_values",
    "section_members",
]
