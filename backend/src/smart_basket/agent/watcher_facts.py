"""What the figures of an anomaly say, worked out in code (ADR 0041).

The model judges, but it does not calculate: given «6,00 €, 500 g, 12,00 €/kg» it took a correct
price for a wrong one. These sentences do the arithmetic the evidence needs (contents, tenfold
prices, the usual price, the member price of a flyer) and nothing else: each one states a check
and its result, never the action to take.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from smart_basket.agent.watcher_agent import WatcherObservation, WatcherObservationKind

#: Two amounts closer than this are the same price for a shopper.
_SAME = Decimal("0.05")
#: A price this near another one (as a ratio) is ordinary next to it.
_ORDINARY = (Decimal("0.6"), Decimal("1.6"))
_FACTORS = (Decimal(10), Decimal(100))
_FACTOR_SLACK = Decimal("0.05")
_CENT = Decimal("0.01")
#: With fewer similar products than this, their median says little.
_FEW_PEERS = 4

_AMOUNT = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:€|euros?)")
_CARD = re.compile(r"\b(?:tarjeta|app|club|socios?|plus|carne|fidelidad)\b")
_PERCENT = re.compile(r"(\d{1,3})\s*%")
_FULL_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_MONTHS = {
    name: number
    for number, name in enumerate(
        (
            "enero",
            "febrero",
            "marzo",
            "abril",
            "mayo",
            "junio",
            "julio",
            "agosto",
            "septiembre",
            "octubre",
            "noviembre",
            "diciembre",
        ),
        start=1,
    )
}
_UNTIL = re.compile(
    r"\b(?:al|hasta(?:\s+el)?)\s+(?:dia\s+)?(\d{1,2})"
    rf"(?:/(\d{{1,2}})|\s+de\s+({'|'.join(_MONTHS)}))(?:(?:/|\s+de\s+|\s+)(\d{{4}}|\d{{2}})\b)?"
)
_WITHOUT_CARD = re.compile(
    r"\b(?:sin|no)\s+(?:la\s+|el\s+|ser\s+)?(?:tarjeta|app|club|socios?|plus|carne|ella|el)\b"
    r"|\b(?:resto|publico|todos los clientes|precio normal|precio habitual|pvp|antes)\b"
)

_BACKING_ES = {
    "peer_moved": "otras cadenas se movieron en el mismo sentido",
    "flyer": "hay un folleto en vigor que habla del producto, su marca o su categoría",
    "web_offer": "hay una oferta registrada en la web de la cadena",
    "announced_previous": "la propia cadena enseña el precio anterior tachado: anuncia la rebaja",
}


def watcher_facts_es(observation: WatcherObservation) -> tuple[str, ...]:
    """The checks that apply to this anomaly, in Spanish."""
    details = observation.details
    facts: list[str] = []
    match observation.kind:
        case WatcherObservationKind.PRICE_SPIKE | WatcherObservationKind.PRICE_DROP:
            facts += _jump(observation)
            facts += _contents(details, observation)
            facts += _flyer(observation)
        case WatcherObservationKind.UNIT_PRICE_OUTLIER:
            facts += _contents(details, observation)
            facts += _segment(details, observation.observed_value)
            facts += _few_peers(details)
        case WatcherObservationKind.PROMO_ANOMALY:
            facts += _promotion(details)
            facts += _flyer(observation)
        case WatcherObservationKind.SHRINKFLATION:
            facts += _shrinkage(details)
        case _:
            pass
    return tuple(facts)


def _jump(observation: WatcherObservation) -> list[str]:
    details = observation.details
    new, old = observation.observed_value, observation.baseline_value
    if not new or not old:
        return []
    facts: list[str] = []
    median = _number(details.get("peer_median_price"))
    factor = next(
        (
            f
            for f in _FACTORS
            if abs(new / old / f - 1) <= _FACTOR_SLACK or abs(old / new / f - 1) <= _FACTOR_SLACK
        ),
        None,
    )
    if factor is not None:
        moved = "multiplicado por" if new > old else "dividido entre"
        facts.append(
            f"El precio nuevo es el anterior {moved} {factor}: la forma de una coma mal leída."
        )
    if median:
        facts.append(
            f"Entre los productos parecidos la mediana es {_eur(median)}: el precio nuevo es "
            f"{_times(new / median)} y el anterior era {_times(old / median)}."
        )
    regular = _number(details.get("regular_price_before_promo"))
    if details.get("previous_was_promo") and regular:
        if _near(new, regular):
            facts.append(
                f"El precio anterior era una promoción y el nuevo ({_eur(new)}) es el habitual de "
                f"antes ({_eur(regular)}) o casi: la promoción ha terminado."
            )
        else:
            facts.append(
                f"El precio anterior era una promoción, pero el nuevo ({_eur(new)}) no es el "
                f"habitual de antes ({_eur(regular)})."
            )
    earlier, days = _number(details.get("own_earlier_price")), details.get("own_earlier_days")
    if earlier and isinstance(days, int):
        facts.append(
            f"Este mismo producto ya costó {_eur(earlier)} durante {days} días antes del precio "
            f"anterior: el nuevo es el que tenía, o casi."
        )
    checked, moved_count = details.get("peer_chains_checked"), details.get("peer_chains_moved")
    if isinstance(checked, int) and isinstance(moved_count, int):
        if checked == 0:
            facts.append("Ninguna otra cadena vende algo comparable: no hay con quién contrastar.")
        elif moved_count == 0:
            facts.append(f"Ninguna de las {checked} cadenas comparadas ha movido su precio.")
        else:
            facts.append(
                f"{moved_count} de las {checked} cadenas comparadas se han movido en el mismo "
                "sentido."
            )
    backing = details.get("backing")
    if isinstance(backing, list):
        proofs = [_BACKING_ES[code] for code in backing if code in _BACKING_ES]
        facts.append("Pruebas del cambio: " + ("; ".join(proofs) if proofs else "ninguna") + ".")
        if (
            observation.kind is WatcherObservationKind.PRICE_DROP
            and "web_offer" in backing
            and details.get("web_offer_prices_match") is True
        ):
            facts.append(
                "La oferta web vigente de ese producto en esa zona confirma los dos precios. "
                f"El habitual es {_eur(old)} y el rebajado es {_eur(new)}."
            )
        if (
            observation.kind is WatcherObservationKind.PRICE_SPIKE
            and "web_offer" in backing
            and not details.get("previous_was_promo")
        ):
            facts.append("Una oferta registrada no explica por sí sola una subida.")
    return facts


def _measurement_facts(details: Mapping[str, Any]) -> list[str]:
    reasons = {
        "archived_inputs": "La revisión de los originales detectó dos bases de cálculo distintas.",
        "whole_item": "La tarifa anterior coincide con el importe del envase completo.",
        "counter_portion": (
            "Se vende al peso y la tarifa anterior coincide con el importe de una porción."
        ),
        "secondary_count": "La tarifa anterior encaja con el número de piezas del envase.",
        "reviewed_input": "La tarifa anterior encaja con una lectura de cantidad ya corregida.",
    }
    reason = reasons.get(str(details.get("measurement_basis")))
    if not reason:
        return []
    return [
        reason,
        "El histórico no indica la unidad anterior. Estas tarifas no demuestran una reducción "
        "del envase.",
    ]


def _contents(details: Mapping[str, Any], observation: WatcherObservation) -> list[str]:
    """Whether the stored content is the one in the title, whatever unit each one is in."""
    if basis := _measurement_facts(details):
        return basis
    stored, title = (
        _number(details.get("current_net_content")),
        _number(details.get("title_net_content")),
    )
    facts: list[str] = []
    before = _number(details.get("previous_net_content"))
    if before and stored and abs(before / stored - 1) > _FACTOR_SLACK:
        facts.append(
            f"El contenido guardado ha pasado de {_plain(before)} a {_plain(stored)}: el precio "
            "anterior y el nuevo pueden ser de envases distintos."
        )
        new, old = observation.observed_value, observation.baseline_value
        if new and old:
            change = (new / stored) / (old / before) - 1
            moved = "sube" if change > 0 else "baja"
            explained = abs(change) <= Decimal("0.1")
            facts.append(
                f"Por cantidad, el precio {moved} un {abs(change) * 100:.0f} %: el cambio de "
                f"envase {'explica' if explained else 'no basta para explicar'} el cambio."
            )
    if not stored or not title:
        return facts
    ratio = title / stored
    if abs(ratio - 1) <= _FACTOR_SLACK:
        facts.append("El contenido guardado coincide con el del título: está bien leído.")
        return facts
    said = (
        f"El título dice {_plain(title)} y el contenido guardado es {_plain(stored)}: no coinciden"
    )
    if observation.kind is WatcherObservationKind.UNIT_PRICE_OUTLIER:
        per_unit, median = observation.observed_value, observation.baseline_value
        if per_unit and median:
            fixed = per_unit / ratio
            verdict = "lo normal" if _ordinary(fixed / median) else "tampoco lo normal"
            facts.append(
                f"{said}. Con el del título saldría a {_eur(fixed)} por unidad de medida, "
                f"{_times(fixed / median)}: {verdict} entre los parecidos."
            )
            return facts
    return [*facts, f"{said}."]


def _segment(details: Mapping[str, Any], per_unit: Decimal | None) -> list[str]:
    marker, median = details.get("segment_marker"), _number(details.get("segment_median"))
    if not marker:
        return ["No pertenece a ningún segmento conocido que explique el precio."]
    count = details.get("segment_peer_count")
    if not median or not per_unit:
        return ["Es de un segmento propio, pero no hay otros de él con que compararlo."]
    ratio = per_unit / median
    verdict = "un precio normal en él" if _ordinary(ratio) else "fuera de lo normal también en él"
    return [
        f"Frente a los {count} productos de su mismo segmento cuesta {_times(ratio)} "
        f"({_eur(median)}): {verdict}."
    ]


def _few_peers(details: Mapping[str, Any]) -> list[str]:
    count = details.get("peer_count")
    if isinstance(count, int) and count < _FEW_PEERS:
        return [f"Solo hay {count} productos con que compararlo: su mediana dice poco."]
    return []


def _promotion(details: Mapping[str, Any]) -> list[str]:
    promo, regular = _number(details.get("promo_price")), _number(details.get("regular_price"))
    if promo is None or not regular:
        return []
    if promo >= regular:
        return ["El precio de oferta no es más bajo que el habitual: es una oferta imposible."]
    facts = [f"La oferta deja el precio en {_times(promo / regular, 'su precio habitual')}."]
    cheapest = _number(details.get("min_peer_price"))
    if cheapest:
        facts.append(
            f"El parecido más barato cuesta {_eur(cheapest)}: la oferta es "
            f"{_times(promo / cheapest, 'ese precio')}."
        )
    return facts


def _shrinkage(details: Mapping[str, Any]) -> list[str]:
    if basis := _measurement_facts(details):
        return basis
    old, new = (
        _number(details.get("previous_net_content")),
        _number(details.get("current_net_content")),
    )
    title = _number(details.get("title_net_content"))
    before, now = _number(details.get("previous_price")), _number(details.get("current_price"))
    facts: list[str] = []
    if title and new and old:
        if abs(title / new - 1) <= _FACTOR_SLACK:
            facts.append("El título ya lleva el contenido nuevo.")
        elif abs(title / old - 1) <= _FACTOR_SLACK:
            facts.append("El título sigue diciendo el contenido de antes, no el nuevo.")
        else:
            facts.append("El título no dice ni el contenido de antes ni el nuevo.")
    elif new and old:
        facts.append(
            "El título no dice cuánto trae: nada confirma cuál de los dos contenidos es el bueno."
        )
    if (
        title
        and old
        and new
        and before
        and before == now
        and new < old
        and abs(title / old - 1) <= _FACTOR_SLACK
    ):
        facts.append(
            "Ni el título ni el precio han cambiado: lo que no cuadra es el contenido leído."
        )
    if old and new and new <= old / 2:
        facts.append(
            "El contenido se queda en la mitad o menos: un envase no encoge tanto; será otro "
            "formato u otra lectura."
        )
    if old and new and before and now:
        change = (now / new) / (before / old) - 1
        if abs(change) <= Decimal("0.02"):
            facts.append(
                "El precio por cantidad es el mismo: baja lo mismo que el contenido, como en lo "
                "que se vende al peso. No se paga más por menos."
            )
        else:
            moved = "sube" if change > 0 else "baja"
            facts.append(f"El precio por cantidad {moved} un {abs(change) * 100:.0f} %.")
        if any(abs(old / new / f - 1) <= _FACTOR_SLACK for f in _FACTORS):
            facts.append("El contenido nuevo es el de antes dividido entre 10 o 100.")
    return facts


def _flyer(observation: WatcherObservation) -> list[str]:
    """What a flyer's text proves about the observed price: only its figures are read."""
    evidence, observed = observation.details.get("flyer_evidence"), observation.observed_value
    if not isinstance(evidence, str) or not evidence.strip() or observed is None:
        return []
    said = _folded(evidence)
    facts = [*_prices_of_flyer(said, observed, observation.baseline_value)]
    discount = _number(observation.details.get("discount_pct"))
    if discount and any(
        abs(Decimal(found.group(1)) - discount) <= 1 for found in _PERCENT.finditer(said)
    ):
        facts.append(f"El folleto anuncia el mismo descuento que se observa ({discount:.0f} %).")
    return [*facts, *_dates_of_flyer(said, observation)]


def _prices_of_flyer(said: str, observed: Decimal, previous: Decimal | None) -> list[str]:
    amounts = [
        (Decimal(found.group(1).replace(",", ".")), found.start(), found.end())
        for found in _AMOUNT.finditer(said)
    ]
    card = _CARD.search(said) is not None
    if not amounts:
        facts = ["El folleto no dice ningún precio en euros."]
        if card:
            facts.append("Habla de tarjeta, club o app, sin decir si el precio observado lo es.")
        return facts
    kinds = {(start, end): _price_kind(said, start, end) for _, start, end in amounts}
    if card and "card" not in kinds.values():
        kinds = dict.fromkeys(kinds, "card")  # the whole flyer is for members
    matching = [
        kinds[start, end] for amount, start, end in amounts if abs(amount - observed) <= _CENT
    ]
    if not matching:
        facts = [f"El folleto no anuncia el precio observado ({_eur(observed)}), sino otros."]
        if card:
            facts.append("Además habla de tarjeta, club o app.")
        return facts
    if not card:
        return [f"El folleto anuncia justo el precio observado ({_eur(observed)})."]
    if matching[0] == "card":
        return [
            f"El precio observado ({_eur(observed)}) es el que el folleto da solo CON tarjeta, "
            "club o app: no es el de la estantería, así que se guardó un precio que no es."
        ]
    facts = [
        f"El precio observado ({_eur(observed)}) es el que el folleto da a cualquiera, SIN "
        "tarjeta ni app: el de la estantería."
    ]
    if previous is not None and any(
        abs(amount - previous) <= _CENT and kinds[start, end] == "card"
        for amount, start, end in amounts
    ):
        facts.append(
            f"El precio anterior guardado ({_eur(previous)}) era el de tarjeta: el de la "
            "estantería no ha cambiado."
        )
    return facts


def _price_kind(said: str, start: int, end: int) -> str:
    """`card` or `shelf`: whether the amount at `start:end` needs a card.

    The words that govern an amount share its clause: «1,79 € con tarjeta; sin tarjeta, 2,99 €».
    """
    marks = (";", "(", ")", ". ", "/", "|")
    left = max(said.rfind(mark, 0, start) for mark in marks)
    ends = [place for mark in marks if (place := said.find(mark, end)) != -1]
    clause = said[left + 1 : min(ends, default=len(said))]
    others = list(_AMOUNT.finditer(clause))
    if len(others) > 1:  # «0,95 € con la app, 1,39 € sin ella»: the nearest words decide
        here = start - left - 1
        after = [found.start() for found in others if found.start() > here]
        before = [found.end() for found in others if found.end() <= here]
        tail = clause[here : min(after, default=len(clause))]
        lead = clause[max(before, default=0) : here]
        for words in (tail, lead):
            if _WITHOUT_CARD.search(words):
                return "shelf"
            if _CARD.search(words):
                return "card"
    if _WITHOUT_CARD.search(clause) is None and _CARD.search(clause) is not None:
        return "card"
    return "shelf"


def _dates_of_flyer(said: str, observation: WatcherObservation) -> list[str]:
    """Whether the flyer was still valid the day the price was observed."""
    observed_on = _observed_on(observation)
    until = _last_day(said, observed_on)
    if until is None:
        return []
    if observed_on is None:
        return [f"El folleto dice que vale hasta el {until:%d/%m/%Y}."]
    if until < observed_on:
        return [
            f"El folleto acabó el {until:%d/%m/%Y}, antes de observar este precio "
            f"({observed_on:%d/%m/%Y}): ya no lo respalda."
        ]
    return [f"El folleto sigue en vigor: vale hasta el {until:%d/%m/%Y}."]


def _observed_on(observation: WatcherObservation) -> date | None:
    stated = observation.details.get("observed_on")
    if isinstance(stated, str):
        try:
            return date.fromisoformat(stated)
        except ValueError:
            return None
    days = [_day(*found.groups()) for found in _FULL_DATE.finditer(observation.summary)]
    return max((day for day in days if day is not None), default=None)


def _last_day(said: str, near: date | None) -> date | None:
    """The end of the validity a flyer states: «del 7/12 al 13/12», «hasta el 9 de diciembre»."""
    found = None
    for found in _UNTIL.finditer(said):  # noqa: B007 - the last one is the end
        pass
    if found is None:
        return None
    day, month, name, year = found.groups()
    number = int(month) if month else _MONTHS.get(name or "", 0)
    if year is None and near is None:
        return None
    stated = int(year) if year else near.year if near else 0
    until = _day(day, str(number), str(stated + 2000 if stated < 100 else stated))
    if until is not None and year is None and near is not None and (near - until).days > 200:
        return _day(day, str(number), str(stated + 1))  # «al 5 de enero», read in December
    return until


def _day(day: str, month: str, year: str) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


# -- figures ---------------------------------------------------------------


def _number(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _near(one: Decimal, other: Decimal) -> bool:
    return abs(one - other) <= _SAME * other


def _ordinary(ratio: Decimal) -> bool:
    return _ORDINARY[0] <= ratio <= _ORDINARY[1]


def _times(ratio: Decimal, what: str = "esa mediana") -> str:
    return f"{ratio:.2f} veces {what}".replace(".", ",")


def _eur(value: Decimal) -> str:
    return f"{value:.2f} €".replace(".", ",")


def _plain(value: Decimal) -> str:
    return f"{value.normalize():f}".replace(".", ",")


def _folded(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value.casefold())
    return "".join(char for char in plain if not unicodedata.combining(char))
