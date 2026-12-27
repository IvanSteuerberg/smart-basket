"""Spanish explanation of a recommendation: one sentence per store list and per missing line."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal

from smart_basket.optimizer.models import BasketResult, MissingLine, MissingReason

CENT = Decimal("0.01")
ONE = Decimal("1")
#: First sentence when no store has anything of the list.
NOTHING_FOUND = "No hemos encontrado nada de tu lista en las tiendas cercanas."


def explain(
    result: BasketResult,
    names_by_id: Mapping[int, str],
    line_texts: Mapping[str, str],
    extra_missing: Sequence[MissingLine] = (),
    addresses_by_id: Mapping[int, str | None] | None = None,
    incompatible_sizes: frozenset[str] = frozenset(),
) -> str:
    """The user-visible summary, with comma decimals and whole minutes."""
    addresses = addresses_by_id or {}
    if result.stores:
        stores = _join([names_by_id[s.store_id] for s in result.stores])
        vuelta = " (ida y vuelta)" if result.return_to_origin else ""
        sentences = [
            f"Compra en {stores}. Total: {money(result.total_cost)} € y "
            f"{minutes(result.minutes)} min de trayecto{vuelta}."
        ]
    elif incompatible_sizes:
        sentences = ["No hemos podido completar la compra con estas opciones."]
    else:
        sentences = [NOTHING_FOUND]
    for missing in (*result.missing, *extra_missing):
        text = line_texts.get(missing.line_id, "")
        match missing.reason:
            case MissingReason.NOT_AVAILABLE if missing.line_id in incompatible_sizes:
                sentences.append(
                    f"No hemos sustituido «{text}» porque no podemos comparar "
                    "las cantidades de los envases."
                )
            case MissingReason.NOT_AVAILABLE:
                sentences.append(f"No hemos encontrado «{text}» en las tiendas cercanas.")
            case MissingReason.SEPARATE_STOP if missing.stop is not None:
                stop = missing.stop
                place = _place(names_by_id[stop.store_id], addresses.get(stop.store_id))
                if stop.extra_minutes <= 0:
                    sentences.append(
                        f"«{text}» está en {place}. Añadir esta parada no aumenta "
                        "el tiempo estimado de trayecto."
                    )
                    continue
                extra = "menos de 1" if stop.extra_minutes < 1 else minutes(stop.extra_minutes)
                sentences.append(
                    f"«{text}» está en {place}: añadirlo hoy supone "
                    f"{extra} min más; puedes comprarlo otro día."
                )
            case _:
                sentences.append(f"No hay forma de llegar a la tienda que tiene «{text}».")
    return " ".join(sentences)


def cents(value: Decimal) -> Decimal:
    """Money rounded to cents, half up."""
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def money(value: Decimal) -> str:
    """Two decimals with a comma, as written in Spanish ("11,70")."""
    return f"{cents(value):.2f}".replace(".", ",")


def minutes(value: Decimal) -> str:
    """Travel minutes rounded to a whole number."""
    return f"{value.quantize(ONE, rounding=ROUND_HALF_UP):.0f}"


def decimal_text(value: Decimal) -> str:
    """Decimal without trailing zeros as plain text ("2.0000" -> "2")."""
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered or "0"


def _place(name: str, address: str | None) -> str:
    """Store name with its address in brackets when the catalog has one."""
    return f"{name} ({address})" if address else name


def _join(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return names[0] if names else ""
    return ", ".join(names[:-1]) + " y " + names[-1]
