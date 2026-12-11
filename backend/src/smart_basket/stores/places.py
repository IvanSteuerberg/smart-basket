"""Names of towns and streets, compared without accents, case, articles or street types.

A flyer prints «San Andrés de Rabanedo (C/ Colada, 7-9-11)», OpenStreetMap names the town
«San Andrés del Rabanedo» and a store list writes «c/ Colada, 7-9-11»: all three must meet.
"""

import re
import unicodedata

_TOWN_STOPWORDS = frozenset({"de", "del", "la", "las", "los", "el", "y", "d", "l"})
_STREET_WORDS = frozenset(
    {
        "c",
        "cl",
        "calle",
        "av",
        "avd",
        "avda",
        "avenida",
        "pz",
        "pza",
        "plaza",
        "p",
        "po",
        "paseo",
        "ctra",
        "carretera",
        "trav",
        "travesia",
        "glorieta",
        "ronda",
        "camino",
        "no",
        "num",
        "numero",
        "nro",
        "s",
        "n",
        "bajo",
    }
)
#: A corner («Esq C/ Azorín») ends a street's name.
_CORNER_WORDS = frozenset({"esq", "esquina"})


def fold_words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    return [word for word in re.split(r"[^a-z0-9]+", plain) if word]


def town_key(name: str) -> str:
    """A town's name for comparison: no accents, case, parentheses, asterisks or «de/del»."""
    words = fold_words(re.sub(r"\([^)]*\)", " ", name))
    return "".join(word for word in words if word not in _TOWN_STOPWORDS)


def street_key(address: str | None) -> tuple[str, ...]:
    """The words that name a street, without its type, number, postcode or corner: «Calle
    Colada, 7» → ("colada",); «Avenida del Padre Isla 10, 24002 León» → ("padre", "isla");
    «Cl Gran Capitan Esq C/ Azorin, 14» → ("gran", "capitan")."""
    if not address:
        return ()
    head = re.split(r"[,\d]", re.sub(r"\([^)]*\)", " ", address), maxsplit=1)[0]
    words: list[str] = []
    for word in fold_words(head):
        if word in _CORNER_WORDS:
            break
        if word not in _STREET_WORDS and word not in _TOWN_STOPWORDS and len(word) > 1:
            words.append(word)
    return tuple(words)
