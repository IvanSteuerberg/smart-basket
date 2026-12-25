"""The two questions to the model: what each line asks for, and which products are that.

The first takes the whole list in one call, because a list explains its own lines; the second
is one call per article, all at once, over the products `Shelves.around` found for it. Both
answers are checked here: a line that does not exist or a product that was not shown is dropped.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from smart_basket.llm.base import LLMError, LLMProvider
from smart_basket.llm.usage import usage_component
from smart_basket.preprocessor.text import fold, words
from smart_basket.reader.shelves import ShelfProduct

#: Raise it when a prompt below changes.
PROMPTS_VERSION = 15

UNITS = ("ud", "kg", "g", "l", "ml")
#: How a line says how much to buy.
SAYS = ("nothing", "packs", "pieces", "measure", "people")
#: Marks of a product for a line: just what was meant, a version of it, what to take where
#: there is nothing else, and another thing.
EXPECTED, VERSION, CLOSE, OTHER = 3, 2, 1, 0
#: The article asked for, of another brand than the one named: what it is worth depends on
#: whether some shop has that brand, which only `settled` knows.
OTHER_BRAND = -1
MARKS = {"A": EXPECTED, "B": VERSION, "C": CLOSE, "M": OTHER_BRAND, "N": OTHER}
_MARK_RE = re.compile(r"(\d+)\s*[:.=-]?\s*([ABCMN])\b")

#: What a line may ask for by health, and how the labels say it.
_WITHOUT = re.compile(r"(?:\bsin |\bs/ ?)(?:frutos |trazas de |nada de )?(\w+)")
_ON_THE_LABEL = {
    "gluten": re.compile(r"gluten|s/? ?gl\b|celiac"),
    "lactosa": re.compile(r"lactosa|s/? ?lac"),
}
_NO_SUGAR = re.compile(r"sin azucar|0 ?%|\bzero\b|\bcero\b|\blight\b|edulcora")
#: And what makes a product no more than the closest thing while the label does not say it.
_BETTER_ON_THE_LABEL = {
    "secos": re.compile(r"sin (frutos secos|trazas|alergenos)"),
    "avellanas": re.compile(r"sin (avellana|frutos secos|alergenos)"),
    "cacahuetes": re.compile(r"sin (cacahuete|frutos secos|alergenos)"),
    "huevo": re.compile(r"sin huevo|vegan"),
    "sal": re.compile(r"(sin|baj[oa] en|reducid[oa] (en|de)|menos( de)?|0 ?%.*) sal\b|sodio"),
    "azucar": _NO_SUGAR,
    "azucares": _NO_SUGAR,
    "0%": re.compile(rf"{_NO_SUGAR.pattern}|desnatad|materia grasa"),
    "perfume": re.compile(r"sin (perfume|fragancia)|neutr"),
}
#: The other ways a line has of leaving something out.
_LOW_IN_SALT = re.compile(r"\b(baj[oa]s?|reducid[oa]s?|poc[oa]) (en |de )?sal\b")
_ZERO = re.compile(r"\b0 ?%")

#: What a drink or a tin comes in, when a shopper would not take one for the other.
_HELD_IN = {
    "lata": re.compile(r"\blatas?\b"),
    "botella": re.compile(r"\b(botell(as?|in|ines)|vidrio|garrafas?)\b"),
    "brik": re.compile(r"\bbri(k|ck)s?\b"),
}

LINES_PROMPT = """\
Lees listas de la compra que la gente escribe en España, con sus abreviaturas y sus faltas. \
Recibes las líneas numeradas. Di qué artículos pide cada una:

Tras «||» va, en algunas, cómo llama el catálogo a una palabra de la línea («petisuis = Petit \
suisse»): sirve para no inventar qué es, pero no manda; si no cuadra con el resto de la línea, no \
hagas caso.

- `line`: el número de la línea. Casi siempre es un solo artículo por línea; da varios solo si \
nombra cosas distintas («lechuga y tomates para ensalada», «platos y vasos de usar y tirar»), \
cada una con su propio `text` y su propio `means` («cúrcuma y jengibre en polvo» son «cúrcuma \
en polvo» y «jengibre en polvo»; «queso curado y \
tierno», «queso curado» y «queso tierno»). Lo que va tras una \
coma suele aclarar el mismo artículo («pasta integral, espaguetis»). No te saltes ninguna.
- `text`: el artículo con las palabras de la persona, sin la cantidad y con las faltas \
corregidas. Conserva todo lo que dice de cómo lo quiere: tipo, marca, formato, tamaño, «sin \
gluten», «con cebolla», «en rodajas», «para la parrilla», «en lata» si cuenta latas.
- `means`: en una frase, qué espera encontrar esa persona en la bolsa y qué no le valdría. Si \
la línea no concreta, di tú cuál es el corriente que compra la mayoría en España (la leche, de \
vaca y entera; el vino, tinto), no «cualquiera». No hables de cuánto compra: solo de qué.
- `names`: de 2 a 5 formas en que los supermercados llaman a ese artículo en la etiqueta. Un \
«chicle de la muela» no lo rotula nadie: piensa en el nombre comercial. Si nombra una marca, \
inclúyela.
- `says`: cómo dice cuánto comprar. `nothing`, si no lo dice; `packs`, si cuenta paquetes, botes, \
sacos, briks o barras enteros («2 paquetes de pan» son 2, «folios paquete 500» es 1); `pieces`, si \
cuenta piezas sueltas o envases pequeños que se venden varios juntos: 3 pepinos, 6 huevos, 12 \
latas, 8 yogures («pack 8» son 8), 24 rollos, 50 vasos, 4 panecillos («2 cajas de 24 cervezas» son \
48; «una caja de leche», 6; «tomate frito, el pack de 3», 3); `measure`, si da un peso o un \
volumen («1 kg x2» son 2 kg, \
«garrafa 5 l» son 5 l y «garrafa 5 l x2», 10 l); `people`, si dice para cuántas personas es. Una \
talla, una edad, un porcentaje, un calibre («fideos del 2») o la medida o la capacidad de la cosa \
(«60x90», «0-6», «bolsas de basura 30 l») no dicen cuánto comprar.
- `amount` y `unit`: el número y, si es `measure`, su unidad (kg, g, l, ml). Si no, `unit` es ud. \
Con `nothing`, `amount` es 1.
- `each_g`: con `pieces` o `people`, los gramos o mililitros normales de una pieza, o de lo que \
come una persona: un pepino 200, un pimiento 200, una pera 170, un calabacín 250, un yogur 125, \
una lata de atún 80 y de cerveza 330, una hamburguesa 100, un panecillo 60, una rodaja o un lomo \
de pescado 150, un brik de tomate 210; por persona, 130 de uvas o 250 de chuletillas. Toda comida \
o bebida pesa; si no lo es (vasos, folios, pilas), 0. En los demás casos, 0.
- `large`: true si pide el envase grande o mucha cantidad sin decir cuánta («familiar», «el bote \
más grande», «formato ahorro», «garrafa», «muchas»).
- `brand`: la marca, solo si la línea la nombra; si no, null. Muchos la escriben en minúscula y \
sin decir qué es: «casera» es la gaseosa La Casera, «monster blanco» es Monster Ultra White. Si \
le vale otra («Oatly o la que sea», «tipo Aquarius»), null.
- `open`: true solo si no nombra ningún tipo de producto y habría que preguntar («algo para \
cenar», «cosas para la merienda»). «Sándwiches preparados» o «pizzas para el viernes» ya dicen qué \
comprar: false."""

LINES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "articles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line": {"type": "integer"},
                    "text": {"type": "string"},
                    "means": {"type": "string"},
                    "names": {"type": "array", "items": {"type": "string"}},
                    "says": {"type": "string", "enum": list(SAYS)},
                    "amount": {"type": "number"},
                    "unit": {"type": "string", "enum": list(UNITS)},
                    "each_g": {"type": "number"},
                    "large": {"type": "boolean"},
                    "brand": {"type": ["string", "null"]},
                    "open": {"type": "boolean"},
                },
                "required": [
                    "line",
                    "text",
                    "means",
                    "names",
                    "says",
                    "amount",
                    "unit",
                    "each_g",
                    "large",
                    "brand",
                    "open",
                ],
            },
        }
    },
    "required": ["articles"],
}

JUDGE_PROMPT = """\
Haces la compra por otra persona. Recibes una línea de su lista, lo que quiere decir y productos \
de varios supermercados, numerados, con su nombre, el artículo que es y el tamaño. Da a cada \
producto una nota, todos y en orden, como «1A 2N 3B»:

- `A`: justo lo que esa persona esperaba al escribir la línea: el tipo, la marca, el formato, el \
tamaño y cada matiz que nombra. Si no concreta, el artículo corriente que compra la mayoría, de \
cualquier marca.
- `B`: cumple todo lo que dice la línea, pero es una versión que no todos cogerían: otro sabor o \
variedad, ecológico, light, gourmet, un formato raro.
- `C`: es ese artículo y sirve para lo mismo, pero le falta algo que la línea dice: el hummus \
normal si pidió ecológico, la piña en su jugo si la pidió en almíbar, un paquete suelto si pidió \
un pack o el tamaño grande, una lata de 650 g si pidió seis latas, el refrigerado si pidió \
congelado, el light o el que no dice «sin azúcar» si lo pidió sin azúcar. Que el nombre no diga lo \
que la línea pide cuenta como que le falta.
- `M`: la línea nombra una marca y este es ese mismo artículo, pero de otra marca. Si le vale otra \
(«o la que sea», «tipo Aquarius»), no es M: júzgalo como los demás.
- `N`: no lo quiere. Es otra cosa aunque comparta palabras (la bebida de soja no es salsa de soja, \
el caldo de jamón no es jamón, el vinagre de manzana no es manzana), es la pieza entera y pedía \
una parte de ella o lo que se hace con ella, es para otro uso o para otro (de gato si era de \
perro), es de otra clase de las que nadie cambia (ron ya mezclado con cola por ron, fiambre por \
filetes frescos, comida húmeda por pienso, en polvo por ya hecho, botella grande por \
briks para el cole), la línea lo descarta o le falta lo que pide por salud, dieta o religión \
(sin gluten, sin lactosa, vegano, halal).

Lee cada nombre entero antes de decidir: a menudo una sola palabra lo cambia todo (girasol en vez \
de oliva, para lavadora, de bebé, congelado, un calcetín o un juguete con la marca). Piensa para \
qué lo usará: el embutido ya cortado en lonchas no sirve para guisar, ni una pila de garaje para \
el mando de la tele. Si no hay nada que sirva, todo es N: es mejor no comprar que comprar otra \
cosa. Ante la duda entre dos notas, la más baja."""

_COUNTED = (
    "CANTIDAD: del número se encarga otro, que coge los envases que hagan falta. No bajes la nota "
    "porque un envase traiga una sola pieza, sea más pequeño o más grande, o no llegue a lo que "
    "pide."
)

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"marks": {"type": "string"}},
    "required": ["marks"],
}


@dataclass(frozen=True, slots=True)
class Article:
    """One article a line asks for, as the model read it."""

    line: int
    text: str
    means: str
    names: tuple[str, ...]
    quantity: Decimal | None = None
    unit: str = "ud"
    #: The kilos or litres of one of the pieces the line counts, when it counts pieces; zero
    #: when they have no weight worth telling (paper cups).
    piece: Decimal | None = None
    brand: str | None = None
    #: The large pack, or a lot of it without saying how much.
    large: bool = False
    #: Too open for an article: the shopper has to say what they want.
    is_open: bool = False


def read_lines(
    provider: LLMProvider, lines: Mapping[int, str], known: Mapping[int, str] | None = None
) -> list[Article]:
    """What each numbered line asks for; raises `LLMError` when the answer is unusable.

    `known` says what the catalog calls a word of the line («petisuis = Petit suisse»).
    """
    hints = known or {}
    asked = "\n".join(
        f"{number}. {line}" + (f" || {hints[number]}" if hints.get(number) else "")
        for number, line in lines.items()
    )
    with usage_component("reader_lines"):
        answer = provider.generate_json(LINES_PROMPT, asked, LINES_SCHEMA)
    found = answer.get("articles") if isinstance(answer, dict) else None
    if not isinstance(found, list):
        raise LLMError("the reader answered no articles")
    articles = [article for raw in found if (article := _article(raw, lines)) is not None]
    return sorted(articles, key=lambda article: article.line)


def _article(raw: Any, lines: Mapping[int, str]) -> Article | None:
    if not isinstance(raw, dict) or raw.get("line") not in lines:
        return None
    said = str(raw.get("text") or "").strip()
    if not said:
        return None
    amount, unit, piece = _amount(raw, lines[raw["line"]])
    names, brand = raw.get("names"), raw.get("brand")
    return Article(
        line=raw["line"],
        text=said,
        means=str(raw.get("means") or "").strip(),
        names=tuple(name for name in names if isinstance(name, str) and name.strip())
        if isinstance(names, list)
        else (),
        quantity=amount,
        unit=unit,
        piece=piece,
        brand=brand.strip() or None if isinstance(brand, str) else None,
        large=raw.get("large") is True,
        is_open=raw.get("open") is True,
    )


#: What a line that gives a weight or a volume has written somewhere.
_AMOUNT_WRITTEN = re.compile(r"\d|\b(kilos?|litros?|medi[oa]|cuartos?|gramos?|kg)\b")


def _amount(raw: Mapping[str, Any], line: str) -> tuple[Decimal | None, str, Decimal | None]:
    """The quantity of an answer, its unit and what one piece weighs in kilos or litres."""
    says, amount, unit = raw.get("says"), raw.get("amount"), raw.get("unit")
    if says not in SAYS[1:] or not isinstance(amount, int | float) or not 0 < amount <= 1000:
        return None, "ud", None
    quantity = Decimal(str(amount))
    if says == "measure":
        # «Una garrafa de vino» says no litres, whatever a carafe usually holds.
        written = unit in UNITS[1:] and _AMOUNT_WRITTEN.search(fold(line))
        return (quantity, str(unit), None) if written else (None, "ud", None)
    each = raw.get("each_g")
    known = isinstance(each, int | float) and 5 <= each <= 5000
    piece = Decimal(str(each)) / 1000 if known else None
    if says == "packs":
        return quantity, "ud", None
    if says == "people" and piece is None:
        return None, "ud", None
    return quantity, "ud", piece if piece is not None else Decimal(0)


def judge(
    provider: LLMProvider,
    line: str,
    means: str,
    products: Sequence[ShelfProduct],
    *,
    counts: bool = False,
) -> dict[int, int]:
    """The mark of every product shown for a line, by product id.

    A line that `counts` pieces wants so many of them, loose or in packs: saying it next to the
    line is what keeps a loose can from being marked down for not being twenty-four.
    """
    if not products:
        return {}
    ordered = sorted(products, key=lambda p: (p.shelf, p.article, p.name))
    rows = [
        f"{number}. {product.name} | {product.article} | {product.size} | {product.price} €"
        for number, product in enumerate(ordered, 1)
    ]
    note = [_COUNTED] if counts else []
    asked = "\n".join([f"LÍNEA: {line}", f"QUIERE: {means}", *note, "PRODUCTOS:", *rows])
    with usage_component("reader_judge"):
        answer = provider.generate_json(JUDGE_PROMPT, asked, JUDGE_SCHEMA)
    marks = answer.get("marks") if isinstance(answer, dict) else None
    found = {int(n): MARKS[mark] for n, mark in _MARK_RE.findall(str(marks or "").upper())}
    if 2 * len(found) < len(ordered):
        raise LLMError("the reader left most of the products without a mark")
    # Whatever the model says, what somebody cannot eat has to be on the label.
    folded = fold(line)
    without = _left_out(folded)
    return {
        product.product_id: min(
            found[number],
            _allowed(product, without),
            CLOSE if _in_another_container(folded, fold(product.name)) else EXPECTED,
        )
        for number, product in enumerate(ordered, 1)
        if number in found
    }


def settled(marks: Mapping[int, int]) -> dict[int, int]:
    """The marks of a whole article, once all its products have one.

    Another brand is no answer while some shop has the one named; when none does, it is the
    closest there is, and the shopper is told.
    """
    named = any(mark in (EXPECTED, VERSION) for mark in marks.values())
    other = OTHER if named else CLOSE
    return {product: other if mark == OTHER_BRAND else mark for product, mark in marks.items()}


def agreed(marks: Mapping[int, int], line: str, products: Sequence[ShelfProduct]) -> dict[int, int]:
    """The marks once the same thing has the same one in every shop.

    The same article in the same size is one thing, whoever sells it, apart from the brand when
    the line names it. Where most of its products share a mark, the others were a slip.
    """
    said = set(words(line))

    def thing(product: ShelfProduct) -> tuple[int, str, frozenset[str]]:
        return product.canonical_id, product.size, frozenset(said.intersection(words(product.name)))

    votes: dict[tuple[int, str, frozenset[str]], Counter[int]] = {}
    for product in products:
        if product.product_id in marks:
            votes.setdefault(thing(product), Counter())[marks[product.product_id]] += 1
    settled = {}
    for product in products:
        if product.product_id not in marks:
            continue
        (mark, count), *_ = votes[thing(product)].most_common(1)
        most = 5 * count >= 3 * votes[thing(product)].total()
        settled[product.product_id] = mark if most else marks[product.product_id]
    return settled


def _left_out(line: str) -> list[str]:
    """What a line wants none or little of: «sin gluten», «bajo en sal», «0 %»."""
    found = _WITHOUT.findall(line)
    if _LOW_IN_SALT.search(line):
        found.append("sal")
    if _ZERO.search(line):
        found.append("0%")
    return found


def _in_another_container(line: str, name: str) -> bool:
    """Whether the line says cans and the label says bottles, or the other way round."""
    asked = {kind for kind, said in _HELD_IN.items() if said.search(line)}
    comes = {kind for kind, said in _HELD_IN.items() if said.search(name)}
    return bool(asked and comes) and not asked & comes


def _allowed(product: ShelfProduct, without: Iterable[str]) -> int:
    """The best mark a product can have for what its label says of what the line leaves out."""
    label = fold(f"{product.name} {product.article}")
    best = EXPECTED
    for word in without:
        if word in _ON_THE_LABEL and not _ON_THE_LABEL[word].search(label):
            return OTHER
        if word in _BETTER_ON_THE_LABEL and not _BETTER_ON_THE_LABEL[word].search(label):
            best = CLOSE
    return best
