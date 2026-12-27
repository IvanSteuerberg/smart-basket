"""Source and refusal rules shared by the worker and its historical audit."""

from smart_basket.ingestion.aldi import OFFERS_CURRENT_URL as ALDI_OFFERS
from smart_basket.ingestion.carrefour_offers import BASE_URL as CARREFOUR_OFFERS

_DENIALS = ("HTTP 401", "HTTP 403", "HTTP 429")


def catalog_source(chain_code: str) -> str:
    """Carrefour and Alcampo share the same catalog host, separate from Carrefour offers."""
    return "radarsuper" if chain_code in ("carrefour", "alcampo") else chain_code


def refused_source(chain: str, url: str | None, reason: str) -> str | None:
    """Identify the host whose remaining reads must stop, if any."""
    if chain == "aldi" and url == ALDI_OFFERS:
        return ALDI_OFFERS if reason in _DENIALS else None
    if chain == "carrefour" and (url or "").startswith(f"{CARREFOUR_OFFERS}/"):
        if "challenge" in reason or any(code in reason for code in _DENIALS):
            return CARREFOUR_OFFERS
        return None
    status = reason.removeprefix("Initial navigation ")
    if chain == "dia" and reason.startswith("could not bind postal code "):
        status = reason.rsplit(": ", 1)[-1]
    return catalog_source(chain) if status in _DENIALS else None


def rejected_zone(chain: str, reason: str) -> bool:
    return chain == "elcorteingles" and reason.startswith(
        ("Delivery postcode ", "Unverified delivery postcode ", "Delivery service HTTP 4")
    )
