"""Concrete executors for the nineteen agent actions (ADR 0022).

Two backends share the same action logic:

* `build_simulated_executors()` is pure and in-memory. It updates the agent state realistically
  and is used by unit tests and by the offline scenario evaluation (E7).
* `build_recommender_executors(...)` talks to the canonical catalog and the real recommendation
  pipeline: every mutation rebuilds the query and re-runs `recommend_with_basket`, so the plan,
  the lines and the buyer summary always reflect the new request.

Each executor implements the harness contract `propose → validate → apply`: `propose` resolves
the action arguments into a concrete payload, `validate` returns a human-readable problem or
`None`, and `apply` mutates the state only when validation passed. Dietary safety (FR-42) is
enforced in both backends: a substitute that does not declare the required dietary tag is never
proposed.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from smart_basket.agent.actions import ActionKind, CandidateAction
from smart_basket.agent.core import ActionExecutor, AlreadySo, Proposal
from smart_basket.agent.detector import (
    KnownChains,
    alternative_reason,
    build_known_chains,
    detect_observations,
    load_known_chains,
    plan_snapshot_from_result,
    same_chains,
)
from smart_basket.agent.observations import ObservationKind
from smart_basket.agent.requests import NO_CHANGE_ES
from smart_basket.agent.state import (
    AgentState,
    AlternativePlanSummary,
    LineHabit,
    LineState,
    PendingQuestion,
    RunStatus,
)
from smart_basket.config import Settings, get_settings
from smart_basket.optimizer import BasketResult, PriorityMode, Unit
from smart_basket.preprocessor.text import same_word, words
from smart_basket.recommender.candidates import candidate_stores
from smart_basket.recommender.catalog import Item
from smart_basket.recommender.service import (
    BasketCalculationError,
    ChoiceRequired,
    MissingResponse,
    NoCandidateStores,
    RecommendationQuery,
    RecommendationResponse,
    line_prices,
    recommend_with_basket,
)
from smart_basket.routing import RoutingError
from smart_basket.routing.base import RoutingEngine, TravelMode

#: Dietary rule → (token expected in `variant_key`, phrase a label must declare instead).
#: The token is matched exactly against the `|`-separated variant keys; the phrase is only a
#: fallback for simulated substitutes that carry no `variant_key` at all (frozen scenarios).
_DIETARY_TAGS: dict[str, tuple[str, str]] = {
    "sin_gluten": ("sin_gluten", "sin gluten"),
    "sin_lactosa": ("sin_lactosa", "sin lactosa"),
}

#: Words that turn a declarative label into a warning or a negation: never a safe substitute.
_DIETARY_NEGATIONS = ("con gluten", "con lactosa", "puede contener", "trazas", "no sin")

_MODES = frozenset({"walk", "car"})


@dataclass(frozen=True, slots=True)
class ReadLine:
    """A product the shopper named, read as a line of the list.

    `name` is the text without its quantity, and `quantity_stated` tells whether it had one.
    """

    item: Item
    name: str
    quantity_stated: bool


LineReader = Callable[[str], ReadLine | None]


def item_to_dict(item: Item) -> dict[str, Any]:
    """JSON form of a list line, with everything that decides what it buys."""
    return {
        "text": item.text,
        "category_key": item.category_key,
        "product_id": item.product_id,
        **({"variety_key": item.variety_key} if item.variety_key is not None else {}),
        "canonical_id": item.canonical_id,
        "accept": item.accept,
        "variants": list(item.variants) if item.variants is not None else None,
        "family": item.family,
        "nav": item.nav,
        "values": list(item.values) if item.values is not None else None,
        "quantity": str(item.quantity),
        "unit": item.unit.value,
        "brand": item.brand,
        "private_label_ok": item.private_label_ok,
    }


def item_from_dict(entry: Mapping[str, Any]) -> Item:
    def words(key: str) -> tuple[str, ...] | None:
        return tuple(entry[key]) if entry.get(key) is not None else None

    return Item(
        text=entry["text"],
        category_key=entry.get("category_key"),
        product_id=entry.get("product_id"),
        variety_key=entry.get("variety_key"),
        canonical_id=entry.get("canonical_id"),
        accept=entry.get("accept", "equivalent"),
        variants=words("variants"),
        family=entry.get("family"),
        nav=entry.get("nav"),
        values=words("values"),
        quantity=Decimal(str(entry["quantity"])),
        unit=Unit(entry["unit"]),
        brand=entry.get("brand"),
        private_label_ok=bool(entry.get("private_label_ok", True)),
    )


class _Engine(Protocol):
    """What the shared executors need from a backend: state transitions, not presentation."""

    def reoptimize(self, state: AgentState) -> AgentState: ...

    def remove_line(self, state: AgentState, index: int) -> AgentState: ...

    def skip_line(self, state: AgentState, index: int) -> AgentState: ...

    def add_line(
        self, state: AgentState, text: str, quantity: Decimal | None, unit: str | None
    ) -> AgentState: ...

    def set_quantity(
        self, state: AgentState, index: int, quantity: Decimal, unit: str | None = None
    ) -> AgentState: ...

    def set_brand(self, state: AgentState, index: int, brand: str | None) -> AgentState: ...

    def set_mode(self, state: AgentState, mode: str) -> AgentState: ...

    def exclude_chain(self, state: AgentState, chain: str) -> AgentState: ...

    def use_product(
        self,
        state: AgentState,
        index: int,
        product_id: int | None,
        *,
        label: str | None = None,
        canonical_id: int | None = None,
    ) -> AgentState: ...

    def apply_habit(self, state: AgentState, index: int, habit: LineHabit) -> AgentState | None: ...

    def habit_problem(self, state: AgentState, habit: LineHabit) -> str | None: ...

    def allow_chains(self, state: AgentState, chains: Sequence[str]) -> AgentState: ...

    def compare(
        self, state: AgentState, mode: str, what_if: Mapping[str, Any] | None = None
    ) -> tuple[AgentState, dict[str, Any]]: ...

    def prices(self, state: AgentState, index: int | None, text: str) -> list[dict[str, Any]]: ...

    def snapshot(self, state: AgentState) -> dict[str, Any]: ...

    def restore(self, state: AgentState, snapshot: Mapping[str, Any]) -> AgentState: ...

    def find_substitute(self, state: AgentState, index: int) -> dict[str, Any] | None: ...

    def active_chains(self) -> tuple[str, ...]: ...

    def line_options(
        self, state: AgentState, line: LineState, kind: str, limit: int
    ) -> list[dict[str, Any]]: ...

    def product_for_canonical(
        self, canonical_id: int | None, state: AgentState
    ) -> dict[str, Any] | None: ...

    def restrict_chains(self, state: AgentState, keep: Sequence[str]) -> AgentState: ...

    def set_category(self, state: AgentState, index: int, category_key: str) -> AgentState: ...

    def category_for_text(self, value: str) -> str | None: ...

    def canonical_for_text(self, value: str) -> dict[str, Any] | None: ...

    def filter_chains(
        self, state: AgentState, chains: Sequence[str], *, require_all: bool = False
    ) -> AgentState: ...

    def set_max_stores(self, state: AgentState, max_stores: int) -> AgentState: ...

    def set_priority(self, state: AgentState, priority: str) -> AgentState: ...

    def replacement_problem(self, state: AgentState, index: int, text: str) -> str | None: ...

    def replace_product(
        self,
        state: AgentState,
        index: int,
        text: str,
        quantity: Decimal | None = None,
        unit: str | None = None,
    ) -> AgentState: ...

    def known_chains(self) -> KnownChains: ...

    def chain_label(self, code: str) -> str: ...


class _ExecutorBase:
    """Template for `propose → validate → apply`; subclasses fill the three hooks."""

    def __init__(self, engine: _Engine) -> None:
        self.engine = engine

    def propose(self, state: AgentState, action: CandidateAction) -> Proposal:
        payload, error = self._prepare(state, action)
        if error is not None:
            payload = {**payload, "error": error}
        return Proposal(action=action, summary=action.label, payload=payload)

    def validate(self, state: AgentState, proposal: Proposal) -> str | None:
        error = proposal.payload.get("error")
        return error or None

    def apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        return self._apply(state, proposal)

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        return {}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        return state


class _BuscarSustituto(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        line = _line_at(state, index)
        if line is None:
            return {}, "buscar_sustituto needs an existing line"
        option = self.engine.find_substitute(state, line.index)
        if option is None:
            return {"line_index": line.index}, "no safe substitute for this line"
        return {"line_index": line.index, "option": option}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        option = proposal.payload["option"]
        return self.engine.use_product(
            state,
            int(proposal.payload["line_index"]),
            option.get("product_id"),
            label=option.get("canonical_name") or option.get("name") or option.get("label"),
            canonical_id=option.get("canonical_id"),
        )


class _CambiarModo(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        mode = action.args.get("mode")
        if mode not in _MODES:
            return {"mode": mode}, "mode must be 'walk' or 'car'"
        return {"mode": mode}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        mode = str(proposal.payload["mode"])
        updated = self.engine.set_mode(state, mode)
        where = "coche" if mode == "car" else "pie"
        return _confirmed(updated, f"He cambiado el desplazamiento a {where}.")


class _CompararEscenarios(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        mode = action.args.get("mode")
        what_if = {
            key: action.args[key]
            for key in ("max_stores", "priority", "allowed", "excluded", "without_lines")
            if action.args.get(key)
        }
        if what_if:
            return {"mode": mode or state.mode, "what_if": what_if}, None
        if mode is None and "line_index" not in action.args and _real_alternatives(state):
            # A near tie: show the real plans on the table instead of repeating the mode.
            return {"plans": True}, None
        if mode is None:
            mode = "car" if state.mode == "walk" else "walk"
        if mode not in _MODES:
            return {}, "mode must be 'walk' or 'car'"
        return {"mode": mode}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        if proposal.payload.get("plans"):
            shown = tuple(
                {
                    "mode": state.mode,
                    "store_names": list(alt.store_names),
                    "chain_codes": list(alt.chain_codes),
                    "total_cost": str(alt.total_cost),
                    "travel_minutes": str(alt.travel_minutes),
                    "cost_delta": str(alt.cost_delta if alt.cost_delta is not None else 0),
                    "minutes_delta": str(alt.minutes_delta if alt.minutes_delta is not None else 0),
                    "reason": alt.reason,
                }
                for alt in _real_alternatives(state)
            )
            return replace(state, alternatives_shown=(*state.alternatives_shown, *shown))
        mode = str(proposal.payload["mode"])
        what_if = proposal.payload.get("what_if") or {}
        updated, shown = self.engine.compare(state, mode, what_if)
        answered = _what_if_sentence(state, mode, what_if, shown, self.engine.chain_label)
        return replace(
            updated,
            alternatives_shown=(*updated.alternatives_shown, shown),
            done=(*updated.done, answered),
        )


class _QuitarLinea(_ExecutorBase):
    """Removes one line (`line_index`) or several at once (`line_indices`)."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        raw = action.args.get("line_indices")
        if isinstance(raw, Sequence) and not isinstance(raw, str) and raw:
            indices = [_as_int(value) for value in raw]
        else:
            indices = [_int_arg(action, "line_index")]
        wanted = list(dict.fromkeys(indices))
        lines = [_line_at(state, index) for index in wanted]
        if any(line is None for line in lines):
            return {}, "quitar_linea needs an existing line"
        return {
            "line_indices": wanted,
            "line_index": wanted[0],
            "names": [line.raw_text for line in lines if line is not None],
        }, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        for index in proposal.payload["line_indices"]:
            state = self.engine.remove_line(state, int(index))
        names = _joined([f"«{name}»" for name in proposal.payload["names"]])
        return _confirmed(state, f"He quitado {names} de la lista.")


class _AnadirLinea(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        text_value = str(action.args.get("text") or "").strip()
        if not text_value:
            return {}, "anadir_linea needs the text of the new item"
        payload = {
            "text": text_value,
            "quantity": _positive(action.args.get("quantity")),
            "unit": action.args.get("unit"),
        }
        return payload, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        updated = self.engine.add_line(
            state,
            str(proposal.payload["text"]),
            proposal.payload["quantity"],
            proposal.payload["unit"],
        )
        return _confirmed(updated, f"He añadido «{proposal.payload['text']}» a la lista.")


class _ModificarCantidad(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        if _line_at(state, index) is None:
            return {}, "modificar_cantidad needs an existing line"
        quantity = _positive(action.args.get("quantity"))
        if quantity is None:
            return {"line_index": index}, "quantity must be a positive number"
        return {"line_index": index, "quantity": quantity, "unit": action.args.get("unit")}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        index = int(proposal.payload["line_index"])
        quantity = Decimal(proposal.payload["quantity"])
        name = _line_name(state, index)
        updated = self.engine.set_quantity(state, index, quantity, proposal.payload.get("unit"))
        line = _line_at(updated, index)
        measure = f" {line.unit}" if line is not None and line.unit != "ud" else ""
        shown = f"{quantity.normalize():f}".replace(".", ",")
        return _confirmed(updated, f"He cambiado la cantidad de «{name}» a {shown}{measure}.")


class _CambiarMarca(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        if _line_at(state, index) is None:
            return {}, "cambiar_marca needs an existing line"
        brand = action.args.get("brand")
        if brand is not None:
            brand = str(brand).strip() or None
        return {"line_index": index, "brand": brand}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        index = int(proposal.payload["line_index"])
        brand = proposal.payload.get("brand")
        name = _line_name(state, index)
        updated = self.engine.set_brand(state, index, brand)
        sentence = (
            f"He fijado la marca «{brand}» para «{name}»."
            if brand
            else f"He dejado «{name}» sin marca fija."
        )
        return _confirmed(updated, sentence)


class _ExcluirCadena(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        chains = _chains_of(action)
        if not chains:
            return {}, "excluir_cadena needs a chain"
        payload: dict[str, Any] = {"chain": chains[0], "chains": chains}
        active = self.engine.active_chains()
        unknown = [code for code in chains if code not in {code.lower() for code in active}]
        if unknown:
            return payload, f"unknown chain {unknown[0]!r}"
        already = {code.lower() for code in state.excluded_chains}
        if already.issuperset(chains):
            shown = _joined([self.engine.chain_label(code) for code in chains])
            one = len(chains) == 1
            return payload, AlreadySo(f"{shown} ya {'está excluida' if one else 'están excluidas'}")
        allowed = {code.lower() for code in state.allowed_chains}
        remaining = [
            code
            for code in active
            if code.lower() not in already.union(chains)
            and (not allowed or code.lower() in allowed)
        ]
        if not remaining:
            return payload, "no quedaría ninguna cadena activa si se excluye esa cadena"
        return payload, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        chains = [str(code) for code in proposal.payload["chains"]]
        for chain in chains:
            state = self.engine.exclude_chain(state, chain)
        shown = _joined([self.engine.chain_label(code) for code in chains])
        return _confirmed(state, f"He excluido {shown} del plan.")


class _PermitirCadena(_ExecutorBase):
    """Takes chains back: out of the avoided ones and, if only some counted, into those."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        chains = _chains_of(action)
        active = {code.lower() for code in self.engine.active_chains()}
        unknown = [code for code in chains if code not in active]
        if not chains or unknown:
            return {"chains": chains}, "permitir_cadena needs known chains"
        return {"chains": chains}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        chains = [str(code) for code in proposal.payload["chains"]]
        shown = _joined([self.engine.chain_label(code) for code in chains])
        avoided = {code.lower() for code in state.excluded_chains}.intersection(chains)
        narrowed = state.allowed_chains and not {
            code.lower() for code in state.allowed_chains
        }.issuperset(chains)
        if not avoided and not narrowed:
            return _confirmed(state, f"{shown} ya entraba en el plan.")
        updated = self.engine.allow_chains(state, chains)
        return _confirmed(updated, f"He vuelto a contar con {shown}.")


class _Deshacer(_ExecutorBase):
    """Leaves the plan as it was just before one turn of the conversation."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        turn = _as_int(action.args.get("turn"))
        entry = next(
            (
                e
                for e in state.history
                if turn is not None and e["turn"] >= turn and e.get("before")
            ),
            None,
        )
        if entry is None:
            return {}, "no hay ningún cambio que deshacer desde ese turno"
        names = [str(name) for name in action.args.get("only") or () if str(name).strip()]
        if not names:
            return {"before": entry["before"]}, None
        merged, told = _partly_restored(self.engine.snapshot(state), entry["before"], names)
        if merged is None:
            return {}, f"no sé qué era «{told}» antes de ese turno"
        return {"before": merged, "told": told}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        updated = self.engine.restore(state, proposal.payload["before"])
        told = proposal.payload.get("told")
        sentence = f"He dejado {told} como estaba antes." if told else _UNDONE_ES
        return _confirmed(updated, sentence)


_UNDONE_ES = "He dejado el plan como estaba antes."

#: What a partial undo may name besides the products, with the settings it brings back.
UNDO_SETTINGS: dict[str, tuple[str, tuple[str, ...]]] = {
    "modo": ("el desplazamiento", ("mode",)),
    "tiendas": ("el máximo de tiendas", ("max_stores",)),
    "prioridad": ("la prioridad", ("priority",)),
    "cadenas": ("los supermercados", ("excluded_chains", "allowed_chains")),
}


def _partly_restored(
    now: Mapping[str, Any], before: Mapping[str, Any], names: Sequence[str]
) -> tuple[dict[str, Any] | None, str]:
    """`now` with only what `names` say as it was in `before`, and how to tell it.

    A name is a setting (`UNDO_SETTINGS`) or a product, found by its words in either list: a
    line that was not there goes, one that was removed comes back with its quantity. The first
    name that is neither returns `(None, name)`.
    """
    merged = dict(now)
    lines = {int(line["index"]): dict(line) for line in now["lines"]}
    items = dict(now.get("items") or {})
    old_lines = {int(line["index"]): dict(line) for line in before["lines"]}
    old_items = before.get("items") or {}
    told: list[str] = []
    for name in names:
        setting = UNDO_SETTINGS.get(_fold(name).strip())
        if setting is not None:
            label, fields = setting
            merged |= {field: before[field] for field in fields}
            told.append(label)
            continue
        wanted = set(words(name))
        touched = {
            index
            for index, line in (*lines.items(), *old_lines.items())
            if wanted and _all_said(wanted, words(str(line["raw_text"])))
        }
        # A line that changed product is the same line: its old name is in `before`.
        if not touched:
            return None, name
        for index in touched:
            lines.pop(index, None)
            items.pop(str(index), None)
            if index in old_lines:
                lines[index] = old_lines[index]
                if str(index) in old_items:
                    items[str(index)] = old_items[str(index)]
        told.append(f"«{name}»")
    merged["lines"] = [lines[index] for index in sorted(lines)]
    if "items" in now:
        merged["items"] = items
    return merged, _joined(list(dict.fromkeys(told)))


def _all_said(wanted: Iterable[str], said: Sequence[str]) -> bool:
    return all(any(same_word(word, other) for other in said) for word in wanted)


class _CompararPrecios(_ExecutorBase):
    """Where a line of the list, or a product that is not in it, costs less."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        line = _line_at(state, _int_arg(action, "line_index"))
        text_value = str(action.args.get("text") or "").strip()
        if line is None and not text_value:
            return {}, "no dice de qué producto"
        index = line.index if line is not None else None
        return {"line_index": index, "text": line.raw_text if line else text_value}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        name = str(proposal.payload["text"])
        prices = self.engine.prices(state, proposal.payload["line_index"], name)
        return replace(state, done=(*state.done, _prices_sentence(state, name, prices)))


class _FiltrarCadena(_ExecutorBase):
    """Restricts the plan to the chains the shopper names ("solo en Dia")."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        raw = action.args.get("chains")
        if raw is None and action.args.get("chain"):
            raw = [action.args["chain"]]
        wanted = [str(code).strip().lower() for code in raw or () if str(code).strip()]
        if not wanted and raw is not None:
            if not state.allowed_chains and not state.excluded_chains:
                return {}, AlreadySo("Ya valen todas las cadenas")
            return {"chains": [], "require_all": False}, None
        if not wanted:
            return {}, "filtrar_cadena needs at least one chain"
        active = {code.lower(): code for code in self.engine.active_chains()}
        unknown = [code for code in wanted if code not in active]
        if unknown:
            return {"chains": wanted}, f"unknown chain {unknown[0]!r}"
        chains = list(dict.fromkeys(wanted))
        require_all = bool(action.args.get("require_all"))
        if not require_all and tuple(chains) == tuple(
            code.lower() for code in state.allowed_chains
        ):
            return {"chains": chains}, AlreadySo("El plan ya está limitado a esas cadenas")
        return {"chains": chains, "require_all": require_all}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        chains = [str(code) for code in proposal.payload["chains"]]
        require_all = bool(proposal.payload.get("require_all"))
        updated = self.engine.filter_chains(state, chains, require_all=require_all)
        if not chains:
            return _confirmed(updated, "Vuelven a valer todas las cadenas.")
        shown = _joined([self.engine.chain_label(code) for code in chains])
        return _confirmed(updated, f"El plan compra solo en {shown}.")


class _CambiarMaxTiendas(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        value = _as_int(action.args.get("max_stores"))
        if value is None or not 1 <= value <= 3:
            return {"max_stores": value}, "max_stores must be an integer between 1 and 3"
        if value == state.max_stores:
            shown = "1 tienda" if value == 1 else f"{value} tiendas"
            return {"max_stores": value}, AlreadySo(f"El plan ya admite como máximo {shown}")
        return {"max_stores": value}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        value = int(proposal.payload["max_stores"])
        updated = self.engine.set_max_stores(state, value)
        shown = "1 tienda" if value == 1 else f"{value} tiendas"
        return _confirmed(updated, f"He limitado la compra a {shown}.")


_PRIORITY_SENTENCE = {
    "savings": "ahorrar",
    "balanced": "un plan equilibrado",
    "time": "ahorrar tiempo",
}


class _CambiarPrioridad(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        priority = str(action.args.get("priority") or "").strip().lower()
        if priority not in _PRIORITY_SENTENCE:
            return {"priority": priority}, "priority must be 'savings', 'balanced' or 'time'"
        if priority == state.priority:
            return {"priority": priority}, AlreadySo(
                f"El plan ya busca {_PRIORITY_SENTENCE[priority]}"
            )
        return {"priority": priority}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        priority = str(proposal.payload["priority"])
        updated = self.engine.set_priority(state, priority)
        return _confirmed(updated, f"He cambiado la prioridad a {_PRIORITY_SENTENCE[priority]}.")


class _CambiarProducto(_ExecutorBase):
    """Replaces what a line asks for by another product, never against dietary rules (FR-42)."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        line = _line_at(state, index)
        if line is None:
            return {}, "cambiar_producto needs an existing line"
        new_text = " ".join(str(action.args.get("text") or "").split())
        if not new_text:
            return {"line_index": index}, "cambiar_producto needs the text of the new product"
        payload = {
            "line_index": line.index,
            "text": new_text,
            "previous": line.raw_text,
            "quantity": _positive(action.args.get("quantity")),
            "unit": action.args.get("unit"),
        }
        problem = self.engine.replacement_problem(state, line.index, new_text)
        return payload, problem

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        index = int(proposal.payload["line_index"])
        new_text = str(proposal.payload["text"])
        updated = self.engine.replace_product(
            state, index, new_text, proposal.payload.get("quantity"), proposal.payload.get("unit")
        )
        return _confirmed(
            updated, f"He cambiado «{proposal.payload['previous']}» por «{new_text}»."
        )


class _AplicarHabitual(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        line = _line_at(state, index)
        if line is None:
            return {}, "aplicar_habitual needs an existing line"
        if line.habit is None:
            return {"line_index": line.index}, "the line has no known habit"
        payload = {"line_index": line.index, "habit": line.habit}
        problem = self.engine.habit_problem(state, line.habit)
        if problem is not None:
            return payload, problem
        return payload, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        habit: LineHabit = proposal.payload["habit"]
        updated = self.engine.apply_habit(state, int(proposal.payload["line_index"]), habit)
        # Validation already proved the canonical product is on offer; keep the state intact
        # instead of raising if the catalog changed under us.
        return state if updated is None else updated


_SKIP_OPTION: dict[str, Any] = {"label": "Dejar sin comprar", "action": "skip"}


class _Preguntar(_ExecutorBase):
    """Leaves the shopper a concrete question: what is wrong and which options solve it."""

    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        line = _line_at(state, index)
        given = action.args.get("options")
        options = [dict(option) for option in given or ()]
        prompt: str | None = None
        if line is not None and line.status == "vague":
            options = options or [dict(o) for o in line.candidate_options]
            options = options or self.engine.line_options(state, line, "vague", 6)
            prompt = f"¿Qué tipo de «{line.raw_text}» prefieres?"
            options = _with_skip(options)
        elif line is not None and line.status == "missing":
            options = options or [dict(o) for o in line.substitute_options]
            options = options or self.engine.line_options(state, line, "missing", 4)
            prompt = (
                f"«{line.raw_text}» no está disponible en tiendas cercanas. ¿Qué prefieres hacer?"
            )
            options = _with_skip(options)
        elif line is not None:
            options = options or [dict(o) for o in line.candidate_options]
            prompt = f"¿Cuál prefieres para «{line.raw_text}»?" if options else None
        else:
            tie = _tie_question(state)
            if tie is not None:
                prompt, options = tie
            elif state.shopper_message and state.shopper_message.strip():
                prompt = (
                    f"No estoy seguro de cómo aplicar «{state.shopper_message.strip()}». "
                    "¿Puedes concretarlo?"
                )
        return {
            "line_index": line.index if line is not None else None,
            "options": tuple(options),
            "prompt": prompt,
        }, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        # A paused run always carries a question: without a specific prompt, a generic one.
        prompt = proposal.payload.get("prompt") or _FALLBACK_PROMPT
        question = PendingQuestion(
            line_index=proposal.payload["line_index"],
            prompt=str(prompt),
            options=tuple(proposal.payload.get("options") or ()),
        )
        return replace(state, pending_question=question, status=RunStatus.WAITING_SHOPPER)


_FALLBACK_PROMPT = (
    "Necesito que me concretes qué quieres hacer. ¿Puedes explicarlo con otras palabras?"
)


def _with_skip(options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if any(option.get("action") == "skip" for option in options):
        return options
    return [*options, dict(_SKIP_OPTION)]


def _real_alternatives(state: AgentState) -> tuple[AlternativePlanSummary, ...]:
    """Alternatives that visit other chains than the current plan (the only real choices)."""
    return tuple(
        alt
        for alt in state.plan.alternatives
        if not same_chains(state.plan.chain_codes, state.plan.store_names, alt)
    )


def _tie_question(state: AgentState) -> tuple[str, list[dict[str, Any]]] | None:
    alternatives = _real_alternatives(state)
    if not alternatives:
        return None
    plan = state.plan
    current = " + ".join(plan.store_names) if plan.store_names else "el plan actual"
    prompt = (
        f"Hay opciones muy parecidas a {current} "
        f"({plan.total_cost} €, {plan.travel_minutes} min). ¿Cuál prefieres?"
    )
    options: list[dict[str, Any]] = [
        {"label": f"Mantener {current} ({plan.total_cost} €)", "action": "keep_plan"}
    ]
    for alt in alternatives:
        names = " + ".join(alt.store_names)
        label = f"{names} ({alt.total_cost} €, {alt.travel_minutes} min)"
        if alt.reason:
            label += f" · {alt.reason}"
        options.append(
            {
                "label": label,
                "action": "select_alternative",
                "chain_codes": list(alt.chain_codes),
                "store_names": list(alt.store_names),
            }
        )
    return prompt, options


class _DejarSinComprar(_ExecutorBase):
    def _prepare(
        self, state: AgentState, action: CandidateAction
    ) -> tuple[dict[str, Any], str | None]:
        index = _int_arg(action, "line_index")
        if _line_at(state, index) is None:
            return {}, "dejar_sin_comprar needs an existing line"
        return {"line_index": index}, None

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        index = int(proposal.payload["line_index"])
        line = _line_at(state, index)
        updated = self.engine.skip_line(state, index)
        if line is None:
            return updated
        notice = (
            f"No he encontrado «{line.raw_text}» en las tiendas cercanas, "
            "así que queda fuera del plan."
        )
        return _confirmed(updated, notice)


class _Explicar(_ExecutorBase):
    """Writes a grounded Spanish explanation of the current plan into `buyer_summary`."""

    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        explained = explain_plan(state, self.engine.chain_label)
        return replace(state, buyer_summary=explained, done=(*state.done, explained))


def _money(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",")


def _count(value: Decimal) -> str:
    return f"{value.to_integral_value(rounding=ROUND_HALF_UP)}"


_UNVERIFIED_ZONE = (
    "No puedo comparar los importes porque falta confirmar la zona de precios de El Corte Inglés."
)


def explain_plan(state: AgentState, chain_label: Callable[[str], str] = str.title) -> str:
    """Spanish explanation built only from `state.plan` and `state.lines` (no model, no I/O)."""
    plan = state.plan
    way = "en coche" if state.mode == "car" else "andando"
    sentences: list[str] = []
    if plan.store_names:
        stores = " + ".join(dict.fromkeys(plan.store_names))
        sentences.append(
            f"El plan actual compra en {stores} por {_money(plan.total_cost)} € "
            f"con {_count(plan.travel_minutes)} min de desplazamiento {way}."
        )
    else:
        sentences.append("Ahora mismo no hay ninguna tienda en el plan.")
    bought = [line for line in state.lines if line.status == "ok"]
    pending = [line for line in state.lines if line.status != "ok"]
    sentences.append(f"Cubre {len(bought)} de {len(state.lines)} líneas de tu lista.")
    if pending:
        names = ", ".join(f"«{line.raw_text}»" for line in pending)
        sentences.append(f"Quedan sin comprar: {names}.")
    constraints: list[str] = []
    if state.excluded_chains:
        constraints.append("sin " + ", ".join(chain_label(code) for code in state.excluded_chains))
    if state.allowed_chains:
        constraints.append("solo en " + " y ".join(chain_label(c) for c in state.allowed_chains))
    stores_word = "tienda" if state.max_stores == 1 else "tiendas"
    constraints.append(f"máximo {state.max_stores} {stores_word}")
    sentences.append("Restricciones activas: " + "; ".join(constraints) + ".")
    alternative = next(iter(_real_alternatives(state)), None)
    if alternative is not None:
        sentences.append(
            f"La alternativa principal es {' + '.join(alternative.store_names)} "
            f"({_money(alternative.total_cost)} €, {_count(alternative.travel_minutes)} min)"
            + (f": {alternative.reason.rstrip('.')}." if alternative.reason else ".")
        )
    previous = next((turn for turn in reversed(state.history) if turn.get("paid")), None)
    if not plan.price_zones_verified or (
        previous and previous.get("price_zones_verified") is False
    ):
        sentences.append(_UNVERIFIED_ZONE)
    elif previous and previous.get("price_zones_verified") is True and plan.store_names:
        cost, minutes = Decimal(previous["paid"][0]), Decimal(previous["paid"][1])
        more = plan.total_cost - cost
        change = f"{_money(abs(more))} € {'más' if more > 0 else 'menos'}" if more else "lo mismo"
        sentences.append(
            f"Antes del último cambio eran {_money(cost)} € y {_count(minutes)} min: "
            f"ahora pagas {change}."
        )
    return " ".join(sentences)


def _confirmed(state: AgentState, sentence: str) -> AgentState:
    """Put the confirmation of what just changed before the summary of the new plan."""
    summary = (state.buyer_summary or "").strip()
    return replace(
        state, buyer_summary=f"{sentence} {summary}".strip(), done=(*state.done, sentence)
    )


def _joined(names: Sequence[str]) -> str:
    """«Dia, Lidl y Aldi»."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} y {names[-1]}"


def _chains_of(action: CandidateAction) -> list[str]:
    """The chain codes of an action, whether it names one (`chain`) or several (`chains`)."""
    raw = action.args.get("chains")
    if raw is None:
        raw = [action.args.get("chain")]
    return list(dict.fromkeys(str(code).strip().lower() for code in raw if code))


def _what_if_sentence(
    state: AgentState,
    mode: str,
    what_if: Mapping[str, Any],
    shown: Mapping[str, Any],
    chain_label: Callable[[str], str],
) -> str:
    """The answer to «¿y si…?»: the supposition, its plan and the difference with this one."""
    supposed: list[str] = []
    if mode != state.mode:
        supposed.append("en coche" if mode == "car" else "a pie")
    if what_if.get("max_stores"):
        count = int(what_if["max_stores"])
        supposed.append("en una sola tienda" if count == 1 else f"en {count} tiendas como máximo")
    if what_if.get("priority"):
        supposed.append(f"buscando {_PRIORITY_SENTENCE[str(what_if['priority'])]}")
    if what_if.get("allowed"):
        supposed.append("solo en " + _joined([chain_label(c) for c in what_if["allowed"]]))
    if what_if.get("excluded"):
        supposed.append("sin ir a " + _joined([chain_label(c) for c in what_if["excluded"]]))
    if what_if.get("without_lines"):
        names = [f"«{_line_name(state, int(index))}»" for index in what_if["without_lines"]]
        supposed.append("sin comprar " + _joined(names))
    head = " y ".join(supposed) or ("en coche" if mode == "car" else "a pie")
    head = head[0].upper() + head[1:]
    stores = " + ".join(dict.fromkeys(shown.get("store_names") or ()))
    if not stores:
        return f"{head} no saldría ningún plan. No he cambiado nada."
    if shown.get("price_zones_verified") is False:
        duration = _count(Decimal(shown["travel_minutes"]))
        return (
            f"{head} comprarías en {stores} y tardarías {duration} min. "
            f"{_UNVERIFIED_ZONE} No he cambiado nada."
        )
    cost, minutes = Decimal(shown["cost_delta"]), Decimal(shown["minutes_delta"])

    def delta(value: Decimal, text_value: str) -> str:
        return f"{text_value} {'más' if value > 0 else 'menos'}"

    changes = [delta(cost, f"{_money(abs(cost))} €")] if abs(cost) >= Decimal("0.01") else []
    if abs(minutes) >= 1:
        changes.append(delta(minutes, f"{_count(abs(minutes))} min"))
    versus = _joined(changes) if changes else "lo mismo que ahora"
    return (
        f"{head} comprarías en {stores} por {_money(Decimal(shown['total_cost']))} € y "
        f"{_count(Decimal(shown['travel_minutes']))} min: {versus}. No he cambiado nada."
    )


#: Chains named after the cheapest one: more is a table, not an answer.
_PRICES_TOLD = 4


def _prices_sentence(state: AgentState, name: str, prices: Sequence[Mapping[str, Any]]) -> str:
    """The answer to «where is it cheaper?», from the prices the plan itself would pay."""
    if not prices:
        return f"No encuentro «{name}» en las tiendas cercanas. No he cambiado nada."

    def told(price: Mapping[str, Any]) -> str:
        return f"{price['store']} ({_money(Decimal(price['cost']))} €, {price['product']})"

    first, *others = prices[: _PRICES_TOLD + 1]
    planned = ", que ya está en tu plan" if first["store"] in state.plan.store_names else ""
    if not others:
        return f"«{name}» solo lo encuentro en {told(first)}{planned}. No he cambiado nada."
    return (
        f"«{name}» sale más barato en {told(first)}{planned}. Después, "
        f"{_joined([told(price) for price in others])}. No he cambiado nada."
    )


def _line_name(state: AgentState, index: int) -> str:
    line = _line_at(state, index)
    return line.raw_text if line is not None else str(index)


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class _NoHacerNada(_ExecutorBase):
    def _apply(self, state: AgentState, proposal: Proposal) -> AgentState:
        sentence = NO_CHANGE_ES.get(str(proposal.action.args.get("reason") or ""))
        return replace(state, done=(*state.done, sentence)) if sentence else state


_EXECUTOR_TYPES: dict[ActionKind, type[_ExecutorBase]] = {
    ActionKind.BUSCAR_SUSTITUTO: _BuscarSustituto,
    ActionKind.CAMBIAR_MODO: _CambiarModo,
    ActionKind.COMPARAR_ESCENARIOS: _CompararEscenarios,
    ActionKind.QUITAR_LINEA: _QuitarLinea,
    ActionKind.ANADIR_LINEA: _AnadirLinea,
    ActionKind.MODIFICAR_CANTIDAD: _ModificarCantidad,
    ActionKind.CAMBIAR_MARCA: _CambiarMarca,
    ActionKind.EXCLUIR_CADENA: _ExcluirCadena,
    ActionKind.APLICAR_HABITUAL: _AplicarHabitual,
    ActionKind.PREGUNTAR: _Preguntar,
    ActionKind.DEJAR_SIN_COMPRAR: _DejarSinComprar,
    ActionKind.EXPLICAR: _Explicar,
    ActionKind.NO_HACER_NADA: _NoHacerNada,
    ActionKind.FILTRAR_CADENA: _FiltrarCadena,
    ActionKind.CAMBIAR_MAX_TIENDAS: _CambiarMaxTiendas,
    ActionKind.CAMBIAR_PRIORIDAD: _CambiarPrioridad,
    ActionKind.CAMBIAR_PRODUCTO: _CambiarProducto,
    ActionKind.PERMITIR_CADENA: _PermitirCadena,
    ActionKind.DESHACER: _Deshacer,
    ActionKind.COMPARAR_PRECIOS: _CompararPrecios,
}


def build_simulated_executors(
    *, chains: Sequence[str] = ("mercadona", "carrefour", "dia", "lidl")
) -> dict[ActionKind, ActionExecutor]:
    """Pure in-memory executors: no database, no network, used by tests and offline evaluation."""
    engine = _SimulatedEngine(chains=chains)
    return {kind: executor_type(engine) for kind, executor_type in _EXECUTOR_TYPES.items()}


def build_recommender_executors(
    session: Session,
    routing: RoutingEngine,
    base_query: RecommendationQuery,
    *,
    today: date,
    settings: Settings | None = None,
    items: Mapping[int, Item] | None = None,
    next_index: int | None = None,
    read_line: LineReader | None = None,
) -> dict[ActionKind, ActionExecutor]:
    """DB-backed executors that re-run the real pipeline after every mutation.

    `items` and `next_index` continue a conversation: the catalog lines keep the indexes the
    agent state uses (a removed line leaves a gap) instead of being numbered from zero.
    `read_line` reads the products the shopper names exactly as the shopping list does.
    """
    engine = _RecommenderEngine(
        session,
        routing,
        base_query,
        today=today,
        settings=settings or get_settings(),
        items=items,
        next_index=next_index,
        read_line=read_line,
    )
    return {kind: executor_type(engine) for kind, executor_type in _EXECUTOR_TYPES.items()}


def _recommender_engine(
    executors: Mapping[ActionKind, ActionExecutor],
) -> _RecommenderEngine | None:
    for executor in executors.values():
        engine = getattr(executor, "engine", None)
        if isinstance(engine, _RecommenderEngine):
            return engine
    return None


def plan_items(executors: Mapping[ActionKind, ActionExecutor]) -> dict[int, Item]:
    """The catalog lines of the plan as they stand now, by line index (empty if simulated)."""
    engine = _recommender_engine(executors)
    return dict(engine._items) if engine is not None else {}


def refresh_recommendation(
    executors: Mapping[ActionKind, ActionExecutor], state: AgentState
) -> RecommendationResponse | None:
    """Recompute the plan of `state` without touching it, to serve it live with its route."""
    engine = _recommender_engine(executors)
    if engine is None:
        return None
    before = engine.last_recommendation
    try:
        engine.reoptimize(state)
    except ValueError, ChoiceRequired, NoCandidateStores, BasketCalculationError, RoutingError:
        engine.last_recommendation = before
        return None
    return engine.last_recommendation


# -- simulated backend ----------------------------------------------------


class _SimulatedEngine:
    """In-memory transitions: lines and mode change, figures stay as the scenario wrote them."""

    def __init__(self, *, chains: Sequence[str]) -> None:
        self._chains = tuple(chains)

    def reoptimize(self, state: AgentState) -> AgentState:
        # The figures stay as written, but a summary of the plan before the change is stale.
        return replace(state, status=RunStatus.RUNNING, buyer_summary=None)

    def remove_line(self, state: AgentState, index: int) -> AgentState:
        return self.reoptimize(_drop(state, index))

    def skip_line(self, state: AgentState, index: int) -> AgentState:
        return self.reoptimize(_update(state, index, status="skipped"))

    def add_line(
        self, state: AgentState, text_value: str, quantity: Decimal | None, unit: str | None
    ) -> AgentState:
        index = _next_index(state)
        line = LineState(
            index=index, raw_text=text_value, quantity=quantity or Decimal(1), unit=unit or "ud"
        )
        return self.reoptimize(replace(state, lines=(*state.lines, line)))

    def set_quantity(
        self, state: AgentState, index: int, quantity: Decimal, unit: str | None = None
    ) -> AgentState:
        changes = {"quantity": quantity, **({"unit": unit} if unit else {})}
        return self.reoptimize(_update(state, index, **changes))

    def allow_chains(self, state: AgentState, chains: Sequence[str]) -> AgentState:
        return self.reoptimize(_with_chains(state, chains))

    def prices(self, state: AgentState, index: int | None, text: str) -> list[dict[str, Any]]:
        return [{"store": "Simulada", "cost": "1.00", "product": text}]

    def snapshot(self, state: AgentState) -> dict[str, Any]:
        return _snapshot(state)

    def restore(self, state: AgentState, snapshot: Mapping[str, Any]) -> AgentState:
        return self.reoptimize(_restored(state, snapshot))

    def set_brand(self, state: AgentState, index: int, brand: str | None) -> AgentState:
        # A released brand must also disappear from the next turn's label, as in the real engine.
        line = _line_at(state, index)
        if line is not None and line.brand:
            state = _update(state, index, raw_text=_without_words(line.raw_text, line.brand))
        return self.reoptimize(_update(state, index, brand=brand, brand_pinned=brand is not None))

    def set_mode(self, state: AgentState, mode: str) -> AgentState:
        return self.reoptimize(replace(state, mode=mode))

    def exclude_chain(self, state: AgentState, chain: str) -> AgentState:
        code = chain.lower()
        chains = state.excluded_chains
        if code not in chains:
            chains = (*chains, code)
        return self.reoptimize(replace(state, excluded_chains=chains))

    def use_product(
        self,
        state: AgentState,
        index: int,
        product_id: int | None,
        *,
        label: str | None = None,
        canonical_id: int | None = None,
    ) -> AgentState:
        return self.reoptimize(
            _update(
                state,
                index,
                status="ok",
                canonical_id=canonical_id,
                canonical_name=label,
            )
        )

    def apply_habit(self, state: AgentState, index: int, habit: LineHabit) -> AgentState:
        return self.reoptimize(
            _update(
                state,
                index,
                status="ok",
                canonical_id=habit.canonical_id,
                canonical_name=habit.canonical_name,
            )
        )

    def habit_problem(self, state: AgentState, habit: LineHabit) -> str | None:
        # The simulated catalog is not consulted: a habit without a canonical product cannot be
        # bought, and its label is the only dietary evidence the scenario data can express.
        if habit.canonical_id is None:
            return "la elección habitual no tiene ningún producto disponible"
        if not _dietary_ok(None, habit.canonical_name, state.dietary_rules, strict_variant=False):
            return "la elección habitual no cumple las reglas dietéticas"
        return None

    def compare(
        self, state: AgentState, mode: str, what_if: Mapping[str, Any] | None = None
    ) -> tuple[AgentState, dict[str, Any]]:
        shown = {
            "mode": mode,
            "store_names": list(state.plan.store_names),
            "total_cost": str(state.plan.total_cost),
            "travel_minutes": str(state.plan.travel_minutes),
            "cost_delta": "0",
            "minutes_delta": "0",
            "reason": _mode_reason(mode, len(state.plan.store_names), Decimal(0), Decimal(0)),
        }
        return state, shown

    def line_options(
        self, state: AgentState, line: LineState, kind: str, limit: int
    ) -> list[dict[str, Any]]:
        source = line.candidate_options if kind == "vague" else line.substitute_options
        return [dict(option) for option in source[:limit]]

    def product_for_canonical(
        self, canonical_id: int | None, state: AgentState
    ) -> dict[str, Any] | None:
        if canonical_id is None:
            return None
        return {"product_id": None, "canonical_id": canonical_id}

    def restrict_chains(self, state: AgentState, keep: Sequence[str]) -> AgentState:
        wanted = {code.lower() for code in keep}
        excluded = tuple(code for code in self._chains if code.lower() not in wanted)
        merged = (*state.excluded_chains, *(c for c in excluded if c not in state.excluded_chains))
        return self.reoptimize(replace(state, excluded_chains=merged))

    def set_category(self, state: AgentState, index: int, category_key: str) -> AgentState:
        return self.reoptimize(_update(state, index, status="ok"))

    def category_for_text(self, value: str) -> str | None:
        return None

    def canonical_for_text(self, value: str) -> dict[str, Any] | None:
        return None

    def filter_chains(
        self, state: AgentState, chains: Sequence[str], *, require_all: bool = False
    ) -> AgentState:
        allowed = tuple(dict.fromkeys(code.lower() for code in chains))
        excluded = tuple(code for code in state.excluded_chains if code.lower() not in allowed)
        return self.reoptimize(replace(state, allowed_chains=allowed, excluded_chains=excluded))

    def set_max_stores(self, state: AgentState, max_stores: int) -> AgentState:
        return self.reoptimize(replace(state, max_stores=max_stores))

    def set_priority(self, state: AgentState, priority: str) -> AgentState:
        return self.reoptimize(replace(state, priority=priority))

    def replacement_problem(self, state: AgentState, index: int, text_value: str) -> str | None:
        # The only evidence a simulated product has is its label.
        if not _dietary_ok(None, text_value, state.dietary_rules, strict_variant=False):
            return f"«{text_value}» no cumple las reglas dietéticas"
        return None

    def replace_product(
        self,
        state: AgentState,
        index: int,
        text_value: str,
        quantity: Decimal | None = None,
        unit: str | None = None,
    ) -> AgentState:
        problem = self.replacement_problem(state, index, text_value)
        if problem is not None:
            raise ValueError(problem)
        replaced = _replaced_line(state, index, text_value)
        if quantity is not None:
            replaced = _update(
                replaced, index, quantity=quantity, **({"unit": unit} if unit else {})
            )
        return self.reoptimize(replaced)

    def known_chains(self) -> KnownChains:
        return build_known_chains((code, None) for code in self._chains)

    def chain_label(self, code: str) -> str:
        return code.replace("_", " ").title()

    def find_substitute(self, state: AgentState, index: int) -> dict[str, Any] | None:
        line = _line_at(state, index)
        if line is None:
            return None
        for option in line.substitute_options:
            if _option_is_safe(option, state.dietary_rules):
                return dict(option)
        return None

    def active_chains(self) -> tuple[str, ...]:
        return self._chains


# -- recommender backend --------------------------------------------------


class _RecommenderEngine:
    """Catalog + optimizer backend: every mutation rebuilds the query and re-optimizes."""

    def __init__(
        self,
        session: Session,
        routing: RoutingEngine,
        base_query: RecommendationQuery,
        *,
        today: date,
        settings: Settings,
        items: Mapping[int, Item] | None = None,
        next_index: int | None = None,
        read_line: LineReader | None = None,
    ) -> None:
        self._read_line = read_line
        #: While several orders are applied together, the plan waits for `flush`.
        self._waiting = False
        self._required: tuple[str, ...] = ()
        self._checks: list[Callable[[AgentState], None]] = []
        self.session = session
        self.routing = routing
        self.base_query = base_query
        self.today = today
        self.settings = settings
        self._items: dict[int, Item] = (
            dict(items) if items is not None else dict(enumerate(base_query.items))
        )
        default_next = (max(self._items) + 1) if self._items else 0
        self._next = max(default_next, next_index or 0)
        self._excluded: list[str] = []
        self._known: KnownChains | None = None
        self.last_recommendation: RecommendationResponse | None = None

    def reoptimize(self, state: AgentState) -> AgentState:
        return self._reoptimize(state)

    def remove_line(self, state: AgentState, index: int) -> AgentState:
        items = dict(self._items)
        items.pop(index, None)
        return self._commit(_drop(state, index), items=items)

    def skip_line(self, state: AgentState, index: int) -> AgentState:
        items = dict(self._items)
        items.pop(index, None)
        return self._commit(_update(state, index, status="skipped"), items=items)

    @contextmanager
    def together(self) -> Iterator[Callable[[AgentState], AgentState]]:
        """Apply several changes with a single re-optimization, the one `flush` runs.

        A change that only the new plan can judge (a product that is not on sale nearby) leaves
        its check for the end; whatever fails raises, and the caller goes back to `checkpoint`.
        """
        self._waiting, self._required, self._checks = True, (), []

        def flush(state: AgentState) -> AgentState:
            self._waiting = False
            checks, self._checks = self._checks, []
            updated = self._reoptimize(state, required_chains=self._required)
            for check in checks:
                check(updated)
            return replace(updated, done=state.done)

        try:
            yield flush
        finally:
            self._waiting, self._required, self._checks = False, (), []

    def checkpoint(self) -> tuple[Any, ...]:
        return (
            dict(self._items),
            list(self._excluded),
            self._next,
            self.base_query,
            self.last_recommendation,
        )

    def rollback(self, checkpoint: tuple[Any, ...]) -> None:
        items, excluded, following, query, recommendation = checkpoint
        self._items, self._excluded, self._next = dict(items), list(excluded), following
        self.base_query, self.last_recommendation = query, recommendation

    def prices(self, state: AgentState, index: int | None, text: str) -> list[dict[str, Any]]:
        if index is not None and index in self._items:
            line = _line_at(state, index)
            assert line is not None
            item = replace(self._items[index], quantity=line.quantity, unit=_unit(line.unit))
        else:
            reading = self._reading(text)
            if reading is None:
                return []
            item = reading.item
        query, _ = self._query_for(replace(state, lines=()), max_alternatives=0)
        try:
            found = line_prices(
                self.session, replace(query, items=(item,)), self.today, self.settings
            )
        except ChoiceRequired:
            return []
        return [
            {
                "store": price.store_name,
                "cost": str(price.cost),
                "product": " + ".join(price.product_names),
            }
            for price in found
        ]

    def snapshot(self, state: AgentState) -> dict[str, Any]:
        items = {str(index): item_to_dict(item) for index, item in self._items.items()}
        return {**_snapshot(state), "items": items}

    def restore(self, state: AgentState, snapshot: Mapping[str, Any]) -> AgentState:
        restored = _restored(state, snapshot)
        items = {int(k): item_from_dict(v) for k, v in (snapshot.get("items") or {}).items()}
        self._next = max(self._next, max(items, default=-1) + 1)
        return self._commit(restored, items=items, excluded=[])

    def unavailable(
        self, state: AgentState, before: Mapping[str, Any] | None
    ) -> list[tuple[str, str]]:
        """What the shopper should know of the lines this turn touched and nothing sells."""
        kept = {
            (int(line["index"]), str(line["raw_text"])): line.get("status")
            for line in (before or {}).get("lines") or ()
        }
        told: list[tuple[str, str]] = []
        for line in state.lines:
            if line.status not in {"missing", "vague"}:
                continue
            if kept.get((line.index, line.raw_text)) == line.status:
                continue
            sentence = (
                f"No he encontrado «{line.raw_text}» en las tiendas cercanas: queda sin comprar."
                if line.status == "missing"
                else f"Falta concretar qué «{line.raw_text}» quieres."
            )
            told.append((line.raw_text, sentence))
        return told

    def bigger_packs(
        self, state: AgentState, before: Mapping[str, Any] | None
    ) -> list[tuple[str, str]]:
        """The lines nobody touched that now cost more because more of them is bought.

        Asked to save, the plan may take a sack of 18 kg that is cheaper by the kilo, and a
        total that goes up needs its reason.
        """
        old = {int(line["index"]): line for line in (before or {}).get("lines") or ()}
        told: list[tuple[str, str]] = []
        for line in state.lines:
            was = old.get(line.index)
            if was is None or not line.buys or not was.get("buys"):
                continue
            if (str(was["raw_text"]), Decimal(str(was["quantity"])), was["unit"]) != (
                line.raw_text,
                line.quantity,
                line.unit,
            ):
                continue
            amount, cost = (Decimal(line.buys[key]) for key in ("amount", "cost"))
            then, paid = (Decimal(was["buys"][key]) for key in ("amount", "cost"))
            if amount <= then or cost - paid < 1 or cost / amount >= paid / then:
                continue
            times = (amount / then).quantize(Decimal("0.1")).normalize()
            told.append(
                (
                    line.raw_text,
                    f"De «{line.raw_text}» sale mejor un envase mayor: {_money(cost)} € en vez de "
                    f"{_money(paid)} €, con {f'{times:f}'.replace('.', ',')} veces la cantidad.",
                )
            )
        return told

    def prepare_lines(self, values: Sequence[str]) -> None:
        """The products several orders of a message will add, read at the same time."""
        if (prepare := getattr(self._read_line, "prepare", None)) is not None:
            prepare(values)

    def _reading(self, value: str) -> ReadLine | None:
        """`value` read as a line of the list; without a reader, only its category."""
        if self._read_line is not None:
            return self._read_line(value)
        key = self._category_for_text(value)
        return ReadLine(Item(text=value, category_key=key), value, False) if key else None

    def add_line(
        self, state: AgentState, text_value: str, quantity: Decimal | None, unit: str | None
    ) -> AgentState:
        read = self._reading(text_value)
        if read is None:
            raise ValueError(f"no reconozco «{text_value}» en el catálogo")
        index = self._next
        if quantity is None:
            quantity, unit = read.item.quantity, read.item.unit.value
        item = replace(read.item, quantity=quantity, unit=_unit(unit or "ud"))
        line = LineState(
            index=index,
            raw_text=text_value,
            quantity=quantity,
            unit=item.unit.value,
            brand=item.brand,
            brand_pinned=item.brand is not None,
        )
        return self._commit(
            replace(state, lines=(*state.lines, line)),
            items={**self._items, index: item},
            next_index=index + 1,
        )

    def set_quantity(
        self, state: AgentState, index: int, quantity: Decimal, unit: str | None = None
    ) -> AgentState:
        items = dict(self._items)
        item, line = items.get(index), _line_at(state, index)
        changes: dict[str, Any] = {"quantity": quantity, **({"unit": unit} if unit else {})}
        # «2 l de leche» must not keep saying two litres once it asks for three.
        if line is not None and any(char.isdigit() for char in line.raw_text):
            read = self._reading(line.raw_text)
            if read is not None and read.quantity_stated:
                changes["raw_text"] = read.name
        if item is not None:
            named = {"text": changes["raw_text"]} if "raw_text" in changes else {}
            asked = _unit(unit) if unit else item.unit
            items[index] = replace(item, quantity=quantity, unit=asked, **named)
        return self._commit(_update(state, index, **changes), items=items)

    def set_brand(self, state: AgentState, index: int, brand: str | None) -> AgentState:
        items = dict(self._items)
        item, line = items.get(index), _line_at(state, index)
        if item is None or line is None:
            return self._commit(
                _update(state, index, brand=brand, brand_pinned=brand is not None), items=items
            )
        name = line.raw_text
        for old in filter(None, (item.brand, line.brand)):
            name = _without_words(name, old)
        if brand is None:
            accept = "equivalent" if item.product_id is not None else item.accept
            items[index] = replace(
                item, text=name, brand=None, accept=accept, private_label_ok=True
            )
        else:
            read = self._reading(f"{name} {brand}")
            brand = (read.item.brand if read is not None else None) or brand
            if item.product_id is not None:
                # A concrete product cannot have another brand: the line goes back to its type.
                if read is None:
                    raise ValueError(f"no reconozco «{name}» de la marca {brand}")
                item = replace(read.item, quantity=item.quantity, unit=item.unit)
            items[index] = replace(item, text=name, brand=brand)

        def check(updated: AgentState) -> None:
            now = _line_at(updated, index)
            if brand is not None and now is not None and now.status == "missing":
                raise ValueError(
                    f"no encuentro «{name}» de la marca {brand} en las tiendas cercanas"
                )

        wanted = _update(state, index, raw_text=name, brand=brand, brand_pinned=brand is not None)
        return self._commit(wanted, items=items, check=check)

    def allow_chains(self, state: AgentState, chains: Sequence[str]) -> AgentState:
        taken = {code.lower() for code in chains}
        excluded = [code for code in self._excluded if code.lower() not in taken]
        return self._commit(_with_chains(state, chains), excluded=excluded)

    def set_mode(self, state: AgentState, mode: str) -> AgentState:
        return self._reoptimize(state, mode=mode)

    def exclude_chain(self, state: AgentState, chain: str) -> AgentState:
        code = chain.lower()
        excluded = list(self._excluded)
        if code not in excluded:
            excluded.append(code)
        chains = state.excluded_chains
        if code not in {value.lower() for value in chains}:
            chains = (*chains, code)
        return self._commit(replace(state, excluded_chains=chains), excluded=excluded)

    def use_product(
        self,
        state: AgentState,
        index: int,
        product_id: int | None,
        *,
        label: str | None = None,
        canonical_id: int | None = None,
    ) -> AgentState:
        items = dict(self._items)
        if product_id is not None:
            item = items.get(index)
            if item is not None:
                line = _line_at(state, index)
                quantity = _pack_count(line.quantity if line is not None else item.quantity)
                items[index] = replace(
                    item,
                    category_key=None,
                    product_id=product_id,
                    variety_key=item.variety_key if item.product_id == product_id else None,
                    accept="equivalent",
                    quantity=quantity,
                    unit=Unit.UD,
                )
                state = _update(state, index, status="ok", quantity=quantity, unit=Unit.UD.value)
            else:
                state = _update(state, index, status="ok")
        return self._commit(state, items=items)

    def apply_habit(self, state: AgentState, index: int, habit: LineHabit) -> AgentState | None:
        product = self._product_for_canonical(habit.canonical_id, state)
        if product is None:
            return None
        return self.use_product(
            state,
            index,
            product["product_id"],
            label=habit.canonical_name,
            canonical_id=habit.canonical_id,
        )

    def habit_problem(self, state: AgentState, habit: LineHabit) -> str | None:
        product = self._product_for_canonical(habit.canonical_id, state)
        if product is None:
            return "la elección habitual no tiene ningún producto disponible"
        if not _dietary_ok(
            product.get("variant_key"),
            product.get("name"),
            state.dietary_rules,
            strict_variant=True,
        ):
            return "la elección habitual no cumple las reglas dietéticas"
        return None

    def compare(
        self, state: AgentState, mode: str, what_if: Mapping[str, Any] | None = None
    ) -> tuple[AgentState, dict[str, Any]]:
        supposed = what_if or {}
        excluded = (*state.excluded_chains, *(supposed.get("excluded") or ()))
        allowed = tuple(supposed.get("allowed") or state.allowed_chains)
        if supposed.get("allowed"):
            excluded = tuple(code for code in excluded if code not in allowed)
        other = replace(
            state,
            max_stores=int(supposed.get("max_stores") or state.max_stores),
            priority=str(supposed.get("priority") or state.priority),
            allowed_chains=allowed,
            excluded_chains=tuple(dict.fromkeys(excluded)),
            lines=tuple(
                line
                for line in state.lines
                if line.index not in (supposed.get("without_lines") or ())
            ),
        )
        query, _ = self._query_for(other, mode=mode, max_alternatives=0)
        response, basket = recommend_with_basket(
            self.session, query, self.routing, self.today, self.settings, persist=False
        )
        if not (state.plan.price_zones_verified and response.price_zones_verified):
            return state, {
                "mode": mode,
                "store_names": [store.name for store in response.stores],
                "travel_minutes": str(basket.minutes),
                "minutes_delta": str(basket.minutes - state.plan.travel_minutes),
                "price_zones_verified": False,
                "reason": _UNVERIFIED_ZONE,
            }
        shown = {
            "mode": mode,
            "store_names": [store.name for store in response.stores],
            "total_cost": str(basket.total_cost),
            "travel_minutes": str(basket.minutes),
            "cost_delta": str(basket.total_cost - state.plan.total_cost),
            "minutes_delta": str(basket.minutes - state.plan.travel_minutes),
            "reason": _mode_reason(
                mode,
                len(response.stores),
                basket.total_cost - state.plan.total_cost,
                basket.minutes - state.plan.travel_minutes,
                current_stores=len(state.plan.store_names),
            ),
        }
        return state, shown

    def line_options(
        self, state: AgentState, line: LineState, kind: str, limit: int
    ) -> list[dict[str, Any]]:
        if kind == "vague":
            item = self._items.get(line.index)
            key = item.category_key if item is not None else None
            if key is None:
                key = self.category_for_text(line.raw_text)
            return self.category_options(key, self._planned_zones(state), limit) if key else []
        return self._substitutes(state, line.index, limit)

    def category_options(
        self, category_key: str, zones: Sequence[int], limit: int = 6
    ) -> list[dict[str, Any]]:
        return category_candidate_options(self.session, category_key, zones, limit)

    def product_for_canonical(
        self, canonical_id: int | None, state: AgentState
    ) -> dict[str, Any] | None:
        return self._product_for_canonical(canonical_id, state)

    def restrict_chains(self, state: AgentState, keep: Sequence[str]) -> AgentState:
        active = {code.lower() for code in self.active_chains()}
        allowed = tuple(dict.fromkeys(c.lower() for c in keep if c.lower() in active))
        if not allowed:
            return state
        excluded = [code for code in self._excluded if code.lower() not in allowed]
        kept = tuple(code for code in state.excluded_chains if code.lower() not in allowed)
        max_stores = max(state.max_stores, min(3, len(allowed)))
        return self._commit(
            replace(state, allowed_chains=allowed, excluded_chains=kept, max_stores=max_stores),
            excluded=excluded,
            required_chains=allowed if len(allowed) >= 2 else (),
        )

    def set_category(self, state: AgentState, index: int, category_key: str) -> AgentState:
        items = dict(self._items)
        item = items.get(index)
        if item is not None:
            items[index] = replace(
                item,
                category_key=category_key,
                product_id=None,
                canonical_id=None,
                variety_key=None,
            )
        cleared = _update(state, index, status="ok", candidate_options=(), substitute_options=())
        return self._commit(cleared, items=items)

    def category_for_text(self, value: str) -> str | None:
        return self._category_for_text(value)

    def canonical_for_text(self, value: str) -> dict[str, Any] | None:
        wanted = value.strip()
        if not wanted:
            return None
        row = (
            self.session.execute(
                text(
                    "select id, name from canonical_product "
                    "where lower(name) = lower(:text) "
                    "or lower(name) like '%' || lower(:text) || '%' "
                    "order by (lower(name) = lower(:text)) desc, length(name), id limit 1"
                ),
                {"text": wanted},
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return {"label": row["name"], "canonical_id": row["id"], "canonical_name": row["name"]}

    def filter_chains(
        self, state: AgentState, chains: Sequence[str], *, require_all: bool = False
    ) -> AgentState:
        active = {code.lower() for code in self.active_chains()}
        allowed = tuple(dict.fromkeys(c.lower() for c in chains if c.lower() in active))
        excluded = [code for code in self._excluded if code.lower() not in allowed]
        kept = tuple(code for code in state.excluded_chains if code.lower() not in allowed)
        if not allowed:
            # «Me vale cualquiera»: neither the restriction nor the avoided chains stay.
            excluded, kept = [], ()
            self.base_query = replace(self.base_query, chains=())
        max_stores = (
            max(state.max_stores, min(3, len(allowed))) if require_all else state.max_stores
        )
        return self._commit(
            replace(state, allowed_chains=allowed, excluded_chains=kept, max_stores=max_stores),
            excluded=excluded,
            required_chains=allowed if (require_all and len(allowed) >= 2) else (),
        )

    def set_max_stores(self, state: AgentState, max_stores: int) -> AgentState:
        return self._reoptimize(replace(state, max_stores=max_stores))

    def set_priority(self, state: AgentState, priority: str) -> AgentState:
        return self._reoptimize(replace(state, priority=priority))

    def replacement_problem(self, state: AgentState, index: int, text_value: str) -> str | None:
        item = self._items.get(index)
        if self._reading(text_value) is None and (item is None or not item.category_key):
            return f"no reconozco «{text_value}» en el catálogo"
        return None

    def replace_product(
        self,
        state: AgentState,
        index: int,
        text_value: str,
        quantity: Decimal | None = None,
        unit: str | None = None,
    ) -> AgentState:
        previous = self._items.get(index)
        read = self._reading(text_value)
        line = _line_at(state, index)
        # A bare variety ("basmati") has no category of its own: it stays in the line's.
        category = previous.category_key if previous is not None else None
        if line is None or (read is None and category is None):
            raise ValueError(f"no reconozco «{text_value}» en el catálogo")
        item = read.item if read is not None else Item(text=text_value, category_key=category)
        if quantity is not None:
            size, measure = quantity, _unit(unit or "ud")
        else:
            size, measure = line.quantity, _unit(line.unit)
            base = self._base_unit(item.category_key) if item.category_key else None
            if (
                measure is not Unit.UD
                and base is not None
                and _dimension(base) != _dimension(measure.value)
            ):
                size, measure = Decimal(1), Unit.UD
        item = replace(
            item,
            quantity=size,
            unit=measure,
            private_label_ok=previous.private_label_ok if previous is not None else True,
        )
        replaced = _update(
            _replaced_line(state, index, text_value, size, measure),
            index,
            brand=item.brand,
            brand_pinned=item.brand is not None,
        )
        return self._commit(
            replaced,
            items={**self._items, index: item},
            check=lambda now: self._check_replacement(now, index, text_value, read is None),
        )

    def _base_unit(self, category_key: str) -> str | None:
        value = self.session.execute(
            text("select base_unit from category where key = :key"), {"key": category_key}
        ).scalar_one_or_none()
        return str(value) if value else None

    def _check_replacement(
        self, state: AgentState, index: int, text_value: str, kept_category: bool
    ) -> None:
        line = _line_at(state, index)
        if line is None or line.status != "ok" or line.canonical_name is None:
            raise ValueError(f"«{text_value}» no está disponible en las tiendas cercanas")
        if kept_category:
            # The words were not a category: the product bought must carry them, or the
            # replacement would silently turn into something else ("xyzzy" into cheese).
            bought = _fold(line.canonical_name)
            words = [w for w in _fold(text_value).split() if len(w) >= 3]
            if not all(word in bought for word in words):
                raise ValueError(f"no encuentro «{text_value}» entre los productos de esa línea")
        if not state.dietary_rules:
            return
        variant = None
        if line.canonical_id is not None:
            variant = self.session.execute(
                text("select variant_key from canonical_product where id = :id"),
                {"id": line.canonical_id},
            ).scalar_one_or_none()
        if variant is None or not _dietary_ok(
            variant, line.canonical_name, state.dietary_rules, strict_variant=True
        ):
            raise ValueError(f"«{text_value}» no cumple las reglas dietéticas")

    def known_chains(self) -> KnownChains:
        if self._known is None:
            self._known = load_known_chains(self.session)
        return self._known

    def chain_label(self, code: str) -> str:
        return self.known_chains().names.get(code) or code.replace("_", " ").title()

    def find_substitute(self, state: AgentState, index: int) -> dict[str, Any] | None:
        found = self._substitutes(state, index, 1)
        return found[0] if found else None

    def _substitutes(self, state: AgentState, index: int, limit: int) -> list[dict[str, Any]]:
        category = self._line_category(index)
        if category is None:
            return []
        category_id, parent_id = category
        ancestor = parent_id if parent_id is not None else category_id
        own = self._own_canonical(index)
        siblings = self.session.execute(
            text(
                "select cp.id as canonical_id, cp.name, cp.variant_key "
                "from canonical_product cp "
                "join category_closure cc on cc.descendant_id = cp.category_id "
                "where cc.ancestor_id = :ancestor and cp.id <> :own "
                "order by cp.id"
            ),
            {"ancestor": ancestor, "own": own if own is not None else -1},
        ).mappings()
        canonical_ids = [row["canonical_id"] for row in siblings]
        if not canonical_ids:
            return []
        zones = self._planned_zones(state)
        if not zones:
            return []
        products = self.session.execute(
            text(
                "select p.id as product_id, p.name, canon.id as canonical_id, "
                "canon.name as canonical_name, canon.variant_key, pc.price "
                "from chain_product p "
                "join canonical_product canon on canon.id = p.canonical_id "
                "join chain_product_zone pz "
                "  on pz.chain_product_id = p.id and pz.is_available "
                "join price_current pc "
                "  on pc.chain_product_id = p.id and pc.zone_id = pz.zone_id "
                "where p.canonical_id in :canonicals and p.is_active "
                "  and pz.zone_id in :zones "
                "order by canon.id, pc.price, p.id"
            ).bindparams(
                bindparam("canonicals", expanding=True), bindparam("zones", expanding=True)
            ),
            {"canonicals": sorted(canonical_ids), "zones": sorted(zones)},
        ).mappings()
        found: list[dict[str, Any]] = []
        seen: set[int] = set()
        for row in products:
            if row["canonical_id"] in seen:
                continue
            if _dietary_ok(
                row["variant_key"], row["name"], state.dietary_rules, strict_variant=True
            ):
                seen.add(row["canonical_id"])
                found.append(
                    {
                        "label": row["canonical_name"],
                        "product_id": row["product_id"],
                        "canonical_id": row["canonical_id"],
                        "canonical_name": row["canonical_name"],
                        "name": row["name"],
                        "variant_key": row["variant_key"],
                        "price": str(row["price"]),
                    }
                )
                if len(found) >= limit:
                    break
        return found

    def active_chains(self) -> tuple[str, ...]:
        rows = self.session.execute(text("select code from chain order by code")).scalars()
        return tuple(rows)

    # -- pipeline -------------------------------------------------------

    def _commit(
        self,
        state: AgentState,
        *,
        items: dict[int, Item] | None = None,
        excluded: list[str] | None = None,
        next_index: int | None = None,
        required_chains: Sequence[str] = (),
        check: Callable[[AgentState], None] | None = None,
    ) -> AgentState:
        """Re-optimize against the candidate catalog, then publish it only if that succeeded.

        The engine never keeps a half-applied mutation: if the pipeline or `check`, which judges
        the new plan, raises, `self._items`, `self._excluded` and `self._next` stay exactly as
        they were and the rejected plan is not served.
        """
        before = self.last_recommendation
        try:
            updated = self._reoptimize(
                state, items=items, excluded=excluded, required_chains=required_chains
            )
            if check is not None and not self._waiting:
                check(updated)
        except Exception:
            self.last_recommendation = before
            raise
        if check is not None and self._waiting:
            self._checks.append(check)
        if items is not None:
            self._items = items
        if excluded is not None:
            self._excluded = excluded
        if next_index is not None:
            self._next = next_index
        return updated

    def _reoptimize(
        self,
        state: AgentState,
        *,
        mode: str | None = None,
        items: dict[int, Item] | None = None,
        excluded: list[str] | None = None,
        required_chains: Sequence[str] = (),
    ) -> AgentState:
        if self._waiting:
            self._required = tuple(required_chains) or self._required
            return replace(state, mode=mode or state.mode, shopper_message=None)
        query, positions = self._query_for(
            state,
            mode=mode,
            items=items,
            excluded=excluded,
            required_chains=required_chains,
        )
        try:
            response, basket = recommend_with_basket(
                self.session, query, self.routing, self.today, self.settings, persist=False
            )
        except ChoiceRequired as exc:
            index = positions.get(exc.line_id)
            if index is None:
                raise
            line = _line_at(state, index)
            options = (
                tuple(self.category_options(exc.category_key, self._planned_zones(state)))
                if line is not None and not line.candidate_options
                else ()
            )
            vague = _update(
                state,
                index,
                status="vague",
                **({"candidate_options": options} if options else {}),
            )
            return self._reoptimize(
                vague,
                mode=mode,
                items=items,
                excluded=excluded,
                required_chains=required_chains,
            )
        if required_chains and not basket.stores:
            # If the exact chain combination cannot cover anything, fall back to any subset.
            return self._reoptimize(state, mode=mode, items=items, excluded=excluded)
        skipped_missing = [
            MissingResponse(
                line_id=line.index,
                text=line.raw_text,
                reason="not_available",
                stop=None,
            )
            for line in state.lines
            if line.status == "skipped"
        ]
        if skipped_missing:
            existing_ids = {item.line_id for item in response.missing}
            extra = [item for item in skipped_missing if item.line_id not in existing_ids]
            if extra:
                response = response.model_copy(update={"missing": [*response.missing, *extra]})
        self.last_recommendation = response
        return self._state_from_result(state, query, response, basket, positions)

    def _query_for(
        self,
        state: AgentState,
        *,
        mode: str | None = None,
        max_alternatives: int = 3,
        items: dict[int, Item] | None = None,
        excluded: list[str] | None = None,
        required_chains: Sequence[str] = (),
    ) -> tuple[RecommendationQuery, dict[int, int]]:
        catalog = self._items if items is None else items
        excluded_codes = self._excluded if excluded is None else excluded
        items_list: list[Item] = []
        positions: dict[int, int] = {}
        for line in state.lines:
            if line.status in {"vague", "skipped"} or line.index not in catalog:
                continue
            base = catalog[line.index]
            items_list.append(replace(base, quantity=line.quantity, unit=_unit(line.unit)))
            positions[len(items_list) - 1] = line.index
        active = self.active_chains()
        excluded_set = {code.lower() for code in excluded_codes} | {
            code.lower() for code in state.excluded_chains
        }
        allowed_set = {code.lower() for code in (state.allowed_chains or self.base_query.chains)}
        remaining = tuple(
            code
            for code in active
            if code.lower() not in excluded_set and (not allowed_set or code.lower() in allowed_set)
        )
        restricted = bool(excluded_set or allowed_set)
        if restricted and not remaining:
            # `chains=()` means "every chain" downstream, so an empty remainder must never
            # reach the query: that would silently undo the restriction.
            raise ValueError("no quedaría ninguna cadena activa tras las restricciones")
        chains = remaining if restricted else ()
        query = RecommendationQuery(
            items=tuple(items_list),
            origin=self.base_query.origin,
            mode=TravelMode(mode or state.mode),
            max_stores=state.max_stores,
            priority_mode=PriorityMode(state.priority),
            return_to_origin=self.base_query.return_to_origin,
            degraded=self.base_query.degraded,
            payload=dict(self.base_query.payload),
            chains=chains,
            required_chains=tuple(required_chains),
            loyalty_chains=self.base_query.loyalty_chains,
            shopping_date=self.base_query.shopping_date,
            excluded_products=self.base_query.excluded_products,
            dietary_rules=self.base_query.dietary_rules,
            max_alternatives=max_alternatives,
        )
        return query, positions

    def _asked_brand(self, line: LineState) -> str | None:
        """The brand the shopper fixed: the catalogue may not know the one of what is bought."""
        item = self._items.get(line.index)
        return item.brand if line.brand_pinned and item is not None else None

    def _state_from_result(
        self,
        state: AgentState,
        query: RecommendationQuery,
        response: RecommendationResponse,
        basket: BasketResult,
        positions: Mapping[int, int],
    ) -> AgentState:
        by_index = {line_index: position for position, line_index in positions.items()}
        bought = {line.line_id: line for store in response.stores for line in store.lines}
        reasons = {line.line_id: line.reason for line in response.missing}
        lines: list[LineState] = []
        for line in state.lines:
            position = by_index.get(line.index)
            if position is None:
                lines.append(line)
                continue
            product = bought.get(position)
            if product is not None:
                lines.append(
                    replace(
                        line,
                        status="ok",
                        canonical_id=product.canonical_id,
                        canonical_name=product.product_name,
                        brand=self._asked_brand(line) or product.brand,
                        exact_only=product.exact_only,
                        buys={"amount": product.quantity_bought, "cost": product.cost},
                    )
                )
                continue
            if reasons.get(position) == "not_available":
                lines.append(replace(line, status="missing", buys=None))
            else:
                lines.append(replace(line, status=line.status))
        plan = plan_snapshot_from_result(self.session, response, basket)
        return replace(
            state,
            lines=tuple(lines),
            mode=query.mode.value,
            priority=query.priority_mode.value,
            max_stores=query.max_stores,
            plan=plan,
            buyer_summary=response.explanation,
            status=RunStatus.RUNNING,
            # A re-optimization means the shopper's request was handled: it must not fire again.
            shopper_message=None,
        )

    # -- catalog helpers -------------------------------------------------

    def _category_for_text(self, value: str) -> str | None:
        row = (
            self.session.execute(
                text(
                    "select key from category "
                    "where lower(name) = lower(:text) or lower(key) = lower(:text) "
                    "order by level desc, id limit 1"
                ),
                {"text": value.strip()},
            )
            .scalars()
            .first()
        )
        if row is not None:
            return str(row)
        row = (
            self.session.execute(
                text(
                    "select key from category where lower(:text) like '%' || lower(name) || '%' "
                    "order by level desc, length(name) desc, id limit 1"
                ),
                {"text": value.strip()},
            )
            .scalars()
            .first()
        )
        return str(row) if row is not None else None

    def _line_category(self, index: int) -> tuple[int, int | None] | None:
        item = self._items.get(index)
        if item is not None and item.category_key:
            row = (
                self.session.execute(
                    text("select id, parent_id from category where key = :key"),
                    {"key": item.category_key},
                )
                .mappings()
                .first()
            )
            if row is not None:
                return int(row["id"]), row["parent_id"]
        canonical = self._own_canonical(index)
        if canonical is None:
            return None
        row = (
            self.session.execute(
                text(
                    "select c.id, c.parent_id from canonical_product cp "
                    "join category c on c.id = cp.category_id where cp.id = :id"
                ),
                {"id": canonical},
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        return int(row["id"]), row["parent_id"]

    def _own_canonical(self, index: int) -> int | None:
        item = self._items.get(index)
        if item is not None and item.product_id is not None:
            value = self.session.execute(
                text("select canonical_id from chain_product where id = :id"),
                {"id": item.product_id},
            ).scalar_one_or_none()
            if value is not None:
                return int(value)
        return None

    def _planned_zones(self, state: AgentState) -> tuple[int, ...]:
        names = [name for name in state.plan.store_names if name]
        if names:
            rows = self.session.execute(
                text(
                    "select distinct zone_id from store "
                    "where name in :names and zone_id is not null"
                ).bindparams(bindparam("names", expanding=True)),
                {"names": sorted(set(names))},
            ).scalars()
            zones = tuple(sorted({int(zone) for zone in rows}))
            if zones:
                return zones
        stores = candidate_stores(
            self.session,
            self.base_query.origin,
            TravelMode(state.mode),
            self.settings,
            frozenset(self.base_query.chains),
            shopping_date=self.base_query.shopping_date or self.today,
            excluded_products=self.base_query.excluded_products,
        )
        return tuple(sorted({store.zone_id for store in stores}))

    def _product_for_canonical(
        self, canonical_id: int | None, state: AgentState
    ) -> dict[str, Any] | None:
        if canonical_id is None:
            return None
        zones = self._planned_zones(state)
        if not zones:
            return None
        row = (
            self.session.execute(
                text(
                    "select p.id as product_id, p.name, canon.name as canonical_name, "
                    "canon.variant_key "
                    "from chain_product p "
                    "join canonical_product canon on canon.id = p.canonical_id "
                    "join chain_product_zone pz "
                    "  on pz.chain_product_id = p.id and pz.is_available "
                    "join price_current pc "
                    "  on pc.chain_product_id = p.id and pc.zone_id = pz.zone_id "
                    "where p.canonical_id = :canonical and p.is_active "
                    "  and pz.zone_id in :zones "
                    "order by pc.price, p.id limit 1"
                ).bindparams(bindparam("zones", expanding=True)),
                {"canonical": canonical_id, "zones": sorted(zones)},
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else None


# -- shared helpers -------------------------------------------------------


def category_candidate_options(
    session: Session, category_key: str, zones: Sequence[int], limit: int = 6
) -> list[dict[str, Any]]:
    """Cheapest available canonical products under a category, as clickable options."""
    if not zones:
        return []
    rows = session.execute(
        text(
            "select cp.id as canonical_id, cp.name, min(pc.price) as price "
            "from canonical_product cp "
            "join category_closure cc on cc.descendant_id = cp.category_id "
            "join category c on c.id = cc.ancestor_id and c.key = :key "
            "join chain_product p on p.canonical_id = cp.id and p.is_active "
            "join chain_product_zone pz on pz.chain_product_id = p.id and pz.is_available "
            "join price_current pc on pc.chain_product_id = p.id and pc.zone_id = pz.zone_id "
            "where pz.zone_id in :zones "
            "group by cp.id, cp.name order by min(pc.price), cp.id limit :limit"
        ).bindparams(bindparam("zones", expanding=True)),
        {"key": category_key, "zones": sorted(zones), "limit": limit},
    ).mappings()
    return [
        {
            "label": row["name"],
            "canonical_id": row["canonical_id"],
            "category_key": category_key,
            "price": str(row["price"]),
        }
        for row in rows
    ]


def _mode_reason(
    mode: str,
    stores: int,
    cost_delta: Decimal,
    minutes_delta: Decimal,
    *,
    current_stores: int | None = None,
) -> str:
    label = "En coche" if mode == "car" else "Andando"
    reason = alternative_reason(
        stores=stores,
        current_stores=current_stores if current_stores is not None else stores,
        cost_delta=cost_delta,
        minutes_delta=minutes_delta,
    )
    return f"{label}: {reason[0].lower()}{reason[1:]}"


def _fold(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char)).strip()


def _chosen_option(
    question: PendingQuestion | None, answer: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The option an answer picks: by index, by canonical id or by label (accent-insensitive)."""
    options = question.options if question is not None else ()
    index = answer.get("option_index")
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(options):
        return dict(options[index])
    if answer.get("product_id") is not None:
        return {"product_id": answer["product_id"], "canonical_id": answer.get("canonical_id")}
    canonical_id = answer.get("canonical_id")
    if canonical_id is not None:
        match = next((o for o in options if o.get("canonical_id") == canonical_id), None)
        return dict(match) if match is not None else {"canonical_id": canonical_id}
    for key in ("choice_label", "message"):
        value = answer.get(key)
        if isinstance(value, str) and value.strip():
            wanted = _fold(value)
            match = next((o for o in options if _fold(str(o.get("label") or "")) == wanted), None)
            if match is not None:
                return dict(match)
    return None


def apply_shopper_answer(
    engine: _Engine,
    state: AgentState,
    answer: Mapping[str, Any],
    *,
    reads_requests: bool = False,
) -> AgentState:
    """Turn the shopper's answer to the pending question into a real change of the plan.

    The chosen option (by index, canonical id or label) is applied through the engine: skip the
    line, keep or switch the plan, use a product or narrow a vague category. A free text that
    matches nothing is looked up in the catalog for the pending line and otherwise queued as a
    `shopper_request`. Observations are then recomputed, so what was solved is not asked again.

    With `reads_requests` the policy reads messages whole: a free text always goes to it, with
    the question it answers in the conversation, instead of being looked up in the catalog.
    """
    question = state.pending_question
    line_index = question.line_index if question is not None else None
    line = _line_at(state, line_index)
    option = _chosen_option(question, answer)
    message = answer.get("message")
    message = message.strip() if isinstance(message, str) and message.strip() else None
    if option is not None and not _OPTION_EFFECTS.intersection(option):
        # An option of a question the model wrote is only its words: they are the answer.
        message, option = str(option.get("label") or message or ""), None
    if (
        reads_requests
        and question is not None
        and (not state.history or state.history[-1].get("question") != question.prompt)
    ):
        turn = int(state.history[-1]["turn"]) + 1 if state.history else 1
        asked = {"turn": turn, "message": None, "done": [], "question": question.prompt}
        state = replace(state, history=(*state.history, asked))
    state = replace(state, shopper_message=None, pending_question=None)
    decided_plan = False
    request: str | None = None

    if option is not None:
        action = option.get("action")
        if action == "skip":
            if line is not None:
                state = engine.skip_line(state, line.index)
        elif action in {"keep_plan", "select_alternative"}:
            decided_plan = True
            codes = [str(code) for code in option.get("chain_codes") or ()]
            if action == "select_alternative" and codes:
                state = engine.restrict_chains(state, codes)
        elif line is not None:
            state = _apply_product_choice(engine, state, line, option)
    elif message is not None and reads_requests:
        request = message
    elif message is not None:
        category = (
            engine.category_for_text(message)
            if line is not None and line.status in {"vague", "missing"}
            else None
        )
        canonical = (
            engine.canonical_for_text(message)
            if category is None and line is not None and line.status in {"vague", "missing"}
            else None
        )
        if category is not None and line is not None:
            state = engine.set_category(state, line.index, category)
        else:
            chosen = (
                _apply_product_choice(engine, state, line, canonical)
                if canonical is not None and line is not None
                else state
            )
            if chosen is state:  # nothing in the catalog settled it: the shopper is asking
                request = message
            else:
                state = chosen

    state = replace(state, shopper_message=request)
    observations = detect_observations(state, known_chains=engine.known_chains())
    if decided_plan:
        observations = tuple(o for o in observations if o.kind is not ObservationKind.NEAR_TIE)
    return replace(state, observations=observations)


def _apply_product_choice(
    engine: _Engine, state: AgentState, line: LineState, option: Mapping[str, Any]
) -> AgentState:
    label = option.get("canonical_name") or option.get("name") or option.get("label")
    canonical_id = option.get("canonical_id")
    product_id = option.get("product_id")
    if product_id is None and canonical_id is not None:
        product = engine.product_for_canonical(canonical_id, state)
        if product is None or not _dietary_ok(
            product.get("variant_key"),
            product.get("name"),
            state.dietary_rules,
            strict_variant="variant_key" in product,
        ):
            return state
        product_id = product.get("product_id")
        label = label or product.get("canonical_name")
    if product_id is not None or canonical_id is not None:
        return engine.use_product(
            state, line.index, product_id, label=label, canonical_id=canonical_id
        )
    category_key = option.get("category_key")
    if category_key:
        return engine.set_category(state, line.index, str(category_key))
    return state


#: Keys of an option that do something by themselves; without them it is only a text.
_OPTION_EFFECTS = frozenset({"action", "category_key", "canonical_id", "product_id"})


def answer_applier(
    executors: Mapping[ActionKind, ActionExecutor], *, reads_requests: bool = False
) -> Callable[[AgentState, Mapping[str, Any]], AgentState]:
    """`apply_answer` for `AgentHarness.resume`, bound to the engine behind `executors`."""
    engine = next(
        (e for e in (getattr(ex, "engine", None) for ex in executors.values()) if e is not None),
        None,
    )
    if engine is None:
        raise ValueError("the executors have no engine to apply an answer with")
    return lambda state, answer: apply_shopper_answer(
        engine, state, answer, reads_requests=reads_requests
    )


def last_recommendation(
    executors: Mapping[ActionKind, ActionExecutor],
) -> RecommendationResponse | None:
    """Return the latest `RecommendationResponse` produced by any re-optimization, if any."""
    for executor in executors.values():
        engine = getattr(executor, "engine", None)
        response = getattr(engine, "last_recommendation", None)
        if isinstance(response, RecommendationResponse):
            return response
    return None


def _line_at(state: AgentState, index: int | None) -> LineState | None:
    if index is None:
        return None
    return next((line for line in state.lines if line.index == index), None)


def _int_arg(action: CandidateAction, key: str) -> int | None:
    value = action.args.get(key)
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _positive(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        quantity = Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    if not quantity.is_finite() or quantity <= 0:
        return None
    return quantity


def _unit(value: Any) -> Unit:
    try:
        return Unit(str(value))
    except ValueError:
        return Unit.UD


def _pack_count(value: Any) -> Decimal:
    """A concrete product is bought in whole packs: round up and never go below one."""
    quantity = _positive(value)
    if quantity is None:
        return Decimal(1)
    return quantity.to_integral_value(rounding=ROUND_CEILING)


def _next_index(state: AgentState) -> int:
    return max((line.index for line in state.lines), default=-1) + 1


def _update(state: AgentState, index: int, **changes: Any) -> AgentState:
    lines = tuple(replace(line, **changes) if line.index == index else line for line in state.lines)
    return replace(state, lines=lines)


_DIMENSIONS = {"kg": "mass", "g": "mass", "l": "volume", "ml": "volume", "ud": "count"}


def _dimension(unit: str) -> str:
    return _DIMENSIONS.get(unit, unit)


def _replaced_line(
    state: AgentState,
    index: int,
    text_value: str,
    quantity: Decimal | None = None,
    unit: Unit | None = None,
) -> AgentState:
    """The line `index` asking for `text_value`, with nothing left of the previous product."""
    keep: dict[str, Any] = {}
    if quantity is not None and unit is not None:
        keep = {"quantity": quantity, "unit": unit.value}
    return _update(
        state,
        index,
        **keep,
        raw_text=text_value,
        status="ok",
        canonical_id=None,
        canonical_name=None,
        brand=None,
        brand_pinned=False,
        exact_only=False,
        habit=None,
        candidate_options=(),
        substitute_options=(),
    )


def _with_chains(state: AgentState, chains: Sequence[str]) -> AgentState:
    """The state that accepts `chains` again."""
    taken = [code.lower() for code in chains]
    allowed = state.allowed_chains
    if allowed:
        allowed = tuple(dict.fromkeys((*allowed, *taken)))
    return replace(
        state,
        excluded_chains=tuple(c for c in state.excluded_chains if c.lower() not in taken),
        allowed_chains=allowed,
    )


def _snapshot(state: AgentState) -> dict[str, Any]:
    """The plan's inputs, to come back to them: lines and settings, never the origin."""
    lines = [
        replace(line, candidate_options=(), substitute_options=()).to_dict() for line in state.lines
    ]
    return {
        "lines": lines,
        "mode": state.mode,
        "priority": state.priority,
        "max_stores": state.max_stores,
        "excluded_chains": list(state.excluded_chains),
        "allowed_chains": list(state.allowed_chains),
    }


def _restored(state: AgentState, snapshot: Mapping[str, Any]) -> AgentState:
    return replace(
        state,
        lines=tuple(LineState.from_dict(line) for line in snapshot.get("lines") or ()),
        mode=str(snapshot["mode"]),
        priority=str(snapshot["priority"]),
        max_stores=int(snapshot["max_stores"]),
        excluded_chains=tuple(str(code) for code in snapshot.get("excluded_chains") or ()),
        allowed_chains=tuple(str(code) for code in snapshot.get("allowed_chains") or ()),
    )


def _without_words(value: str, words: str) -> str:
    """`value` without the words of a brand; the whole text when nothing else is left."""
    dropped = set(_fold(words).split())
    kept = [word for word in value.split() if _fold(word).strip(".,") not in dropped]
    return " ".join(kept) or value


def _drop(state: AgentState, index: int) -> AgentState:
    lines = tuple(line for line in state.lines if line.index != index)
    return replace(state, lines=lines)


def _option_is_safe(option: Mapping[str, Any], dietary_rules: Sequence[str]) -> bool:
    return _dietary_ok(
        option.get("variant_key"),
        option.get("name") or option.get("label"),
        dietary_rules,
        strict_variant="variant_key" in option,
    )


def _dietary_ok(
    variant_key: str | None,
    name: str | None,
    dietary_rules: Sequence[str],
    *,
    strict_variant: bool,
) -> bool:
    """Whether a product declares every dietary rule (FR-42).

    The real catalog is strict: a rule is satisfied only by its exact token inside
    `variant_key`, so a product name that merely mentions the phrase (often to warn about
    traces) can never pass. Simulated substitutes without a `variant_key` fall back to their
    label, and that label must carry the required phrase and no negation or warning. Unknown
    rules fail closed: buying blindly is worse than leaving the line unbought.
    """
    if not dietary_rules:
        return True
    tokens = _variant_tokens(variant_key)
    for rule in dietary_rules:
        tags = _DIETARY_TAGS.get(str(rule).strip().lower())
        if tags is None:
            return False
        tag, phrase = tags
        if tag in tokens:
            continue
        if strict_variant:
            return False
        label = (name or "").lower()
        if phrase not in label or any(negation in label for negation in _DIETARY_NEGATIONS):
            return False
    return True


def _variant_tokens(variant_key: str | None) -> frozenset[str]:
    tokens = (token.strip().lower() for token in str(variant_key or "").split("|"))
    return frozenset(token for token in tokens if token)
