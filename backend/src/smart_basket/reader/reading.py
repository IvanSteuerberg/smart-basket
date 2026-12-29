"""The two questions to the model: what each line asks for, and which products are that.

The first takes the whole list in one call, because a list explains its own lines; the second
is one call per article, all at once, over the products `Shelves.around` found for it. Both
answers are checked here: a line that does not exist or a product that was not shown is dropped.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from smart_basket.llm.base import LLMError, LLMProvider
from smart_basket.llm.usage import usage_component
from smart_basket.preprocessor.text import fold, same_word, words
from smart_basket.reader.shelves import ShelfProduct

#: Changing how a list is interpreted also invalidates the dependent product judgments.
LINE_PROMPT_VERSION = 21
#: Changes to product selection, presentation, judgment or review leave the list reusable.
MARKS_VERSION = 1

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
nombra cosas distintas («lechuga y tomates para ensalada», «platos y vasos de usar y tirar», «un \
rodillo quitapelusas y un recambio»; «4 fantas y 2 de ellas de limón» son 2 de naranja y 2 de \
limón), cada una con su propio `text` y su propio `means` («cúrcuma y jengibre en polvo» son \
«cúrcuma en polvo» y «jengibre en polvo»; «queso curado y tierno», «queso curado» y «queso \
tierno»). Lo que va tras una coma suele aclarar el mismo artículo («pasta integral, espaguetis»), \
y «fregona recambio» es solo el recambio. No te saltes ninguna.
- `text`: el artículo con las palabras de la persona, sin la cantidad y con las faltas \
corregidas, de modo que se entienda solo: «coca cola zero», no «2 de ellas zero»; «recambio de \
rodillo», no «un recambio». Conserva todo lo que dice de cómo lo quiere: tipo, marca, formato, \
tamaño, «sin gluten», «con cebolla», «en rodajas», «para la parrilla», «en lata» si cuenta latas.
- `means`: en una frase, qué espera encontrar esa persona en la bolsa y qué no le valdría. Si \
la línea no concreta, di tú cuál es el corriente que compra la mayoría en España (la leche, de \
vaca y entera; el vino, tinto), no «cualquiera». No hables de cuánto compra: solo de qué.
- `names`: de 2 a 5 formas en que los supermercados llaman a ese artículo en la etiqueta. Un \
«chicle de la muela» no lo rotula nadie: piensa en el nombre comercial. Si nombra una marca, \
inclúyela.
- `musts`: lo que la línea pide expresamente y sin lo cual la persona querría que la avisaran: \
una marca, para qué es («para sushi», «posparto», «para los granos»), lo que no lleva («sin \
amoniaco», «sin cuajo animal», «sin trazas de frutos secos»), una variedad u origen («de la \
Vera»), cómo viene hecho («en rodajas», «al natural»). `says`, con las palabras de la línea; \
`labels`, de 1 a 6 trozos de texto cortos, en minúsculas, de los que la etiqueta llevaría al \
menos uno si lo cumple, con sus sinónimos («para los granos»: «acne», «granos», \
«antiimperfecciones»; «cierre fácil»: «cierre facil», «autocierre», «cierrafacil»). No pongas lo \
que es el artículo en sí, lo que casi todos cumplen aunque no lo digan (las nueces de bolsa, \
peladas; los fideos, para sopa; el vino, para cocinar; las mandarinas, fáciles de pelar), lo que \
ninguna etiqueta dice («del bueno», «de oferta», «marca blanca»), que sea congelado, ni el \
tamaño, la cantidad o el envase. En la mayoría de las líneas va vacío.
- `says`: cómo dice cuánto comprar. `nothing`, si no lo dice; `packs`, si cuenta paquetes, botes, \
sacos, briks o barras enteros («2 paquetes de pan» son 2, «folios paquete 500» es 1); `pieces`, \
si cuenta piezas sueltas o envases pequeños que se venden varios juntos: 3 pepinos, 6 huevos, 12 \
latas, 8 yogures («pack 8» son 8), 24 rollos, 50 vasos, 4 panecillos («2 cajas de 24 cervezas» \
son 48; «una caja de leche», 6; «leche, 2 cajas de 6», 12; «agua 1,5, pack de 6», 6 de 1500 ml; \
«tomate frito, el pack de 3», 3, y «4 packs de 3», 12; «atún, pack grande de latas», 6; «nata, 3 \
bricks pequeños», 3); y lo que se vende en envases pequeños o individuales y nadie compra de uno \
en uno, aunque no diga cuántos: los que trae un pack corriente («zumitos para el cole», «batidos \
con pajita» o «tónica, un pack», 6; «cervezas» o «cerveza en lata», 6); `measure`, si da un peso \
o un volumen («1 kg x2» son 2 kg, «garrafa 5 l» son 5 l y «garrafa 5 l x2», 10 l); `people`, si \
dice para cuántas personas es. Una talla, una edad, un porcentaje, un calibre («fideos del 2») o \
la medida o la capacidad de la cosa («60x90», «0-6», «bolsas de basura 30 l») no dicen cuánto \
comprar.
- `amount` y `unit`: el número y, si es `measure`, su unidad (kg, g, l, ml). Si no, `unit` es ud. \
Con `nothing`, `amount` es 1.
- `each_g`: con `pieces` o `people`, los gramos o mililitros normales de una pieza, o de lo que \
come una persona: un pepino 200, un pimiento 200, una pera 170, un calabacín 250, un yogur 125, \
una lata de atún 80 y de cerveza 330, una hamburguesa 100, un panecillo 60, una rodaja o un lomo \
de pescado 150, un brik de tomate 210, un zumo o un batido del cole 200, un brik pequeño de nata \
200; por persona, 130 de uvas o 250 de chuletillas. Toda comida \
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
                    "musts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "says": {"type": "string"},
                                "labels": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["says", "labels"],
                        },
                    },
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
                    "musts",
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
class Must:
    """Something a line asks for that the label of a product has to say («posparto»)."""

    says: str
    labels: tuple[str, ...]

    def met_by(self, name: str) -> bool:
        """Whether the name of a product says it, in any of its ways."""
        label = _spelled(fold(name))
        forms = (_spelled(form) for form in self.labels)
        return any(re.search(rf"(?<![a-z0-9]){re.escape(form)}", label) for form in forms)


def _spelled(text: str) -> str:
    """«Post-parto», «postparto» and «posparto» are one word."""
    return re.sub(r"\bpost ?(?=[b-df-hj-np-tv-z])", "pos", text.replace("-", " "))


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
    #: What the label has to say for the line to be met, and the ways it has of saying it.
    musts: tuple[Must, ...] = ()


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
    return [
        article
        for number in lines
        for article in _less_those(
            _apart([a for a in articles if a.line == number], lines[number]), lines[number]
        )
    ]


#: Between two things of a line: «platos de cartón y vasos», «sal, aceite».
_BETWEEN = re.compile(r"\s*,\s*|\s+(?:y|e|\+)\s+", re.IGNORECASE)


#: «4 botellas y 2 de ellas zero», «6 yogures, 3 de ellos de fresa».
_OF_THEM = re.compile(r"\b(\d+) de ell[oa]s\b")


def names_a_thing(article: Article) -> bool:
    """Whether a line says what it wants, whatever the model says of how open it is.

    «Mi champú» was once too open to buy, although the names the model gave began with «champú».
    «Algo de picar» stays open: none of the snacks it could be is written there. A line that
    begins with the thing says it, whatever comes after: «helado, algo para los críos».
    """
    said = words(article.text)
    names = [name for name in map(words, article.names) if name and name[0] not in _ANYTHING]
    return any(set(name) <= set(said) or name[:1] == said[:1] for name in names)


def _without_the_others(
    article: Article, articles: Sequence[Article], line: str, parts: Sequence[str]
) -> Article:
    """An article that kept the text of the whole line, with only its own part of it.

    «Taco de jamón y algo de picar» came back as that and «algo de picar», and the ham was
    looked for among the crisps.
    """
    others = {words(other.text) for other in articles if other is not article}
    if not others or words(article.text) != words(line):
        return article
    own = [part.strip() for part in parts if words(part) not in others]
    if len(own) != 1 or len(own) == len(parts):
        return article
    said = [word for word in words(own[0]) if len(word) > 2]
    names = [name for name in article.names if any(word in words(name) for word in said)]
    return replace(article, text=own[0], means="", names=tuple(names) or (own[0],))


def _meaning_itself(article: Article, articles: Sequence[Article]) -> Article:
    """An article without what was understood of it when that speaks of another one of the line.

    «Platos y vasos de usar y tirar», said of the plates, bought cups twice.
    """
    own, meant = words(article.text), words(article.means)
    heads = {words(other.text)[:1] for other in articles if other is not article} - {own[:1]}
    speaks = any(same_word(head[0], word) for head in heads if head for word in meant)
    return replace(article, means="") if speaks else article


def _apart(articles: list[Article], line: str) -> list[Article]:
    """The articles of one line, each with its own text.

    The model sometimes answers two articles and writes the same text in both, and then the same
    product would be bought twice. The line itself says what each one is.
    """
    parts = [part for part in _BETWEEN.split(line) if part.strip()]
    if len(articles) < 2 or len({fold(article.text) for article in articles}) > 1:
        return [
            _meaning_itself(_without_the_others(article, articles, line, parts), articles)
            for article in articles
        ]
    if len(parts) != len(articles):
        return articles[:1]
    return [
        replace(article, text=part.strip(), means="", names=(part.strip(),))
        for article, part in zip(articles, parts, strict=True)
    ]


def _less_those(articles: list[Article], line: str) -> list[Article]:
    """The articles of a line that counts some and says what a part of them has to be.

    «4 botellas y 2 de ellas zero» are four in all, and came back as four and two more.
    """
    part = _OF_THEM.search(fold(line))
    if part is None or len(articles) != 2:
        return articles
    some = Decimal(part[1])
    for whole, other in (articles, articles[::-1]):
        total = whole.quantity
        if other.quantity != some or total is None or total <= some:
            continue
        # A total the line does not write is one the model has already taken them from.
        if re.search(rf"\b{total:f}\b", line):
            return [replace(a, quantity=total - some) if a is whole else a for a in articles]
    return articles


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
        musts=_musts(raw.get("musts")),
        quantity=amount,
        unit=unit,
        piece=piece,
        brand=brand.strip() or None if isinstance(brand, str) else None,
        large=raw.get("large") is True or bool(_HALF_A_PIECE.search(fold(lines[raw["line"]]))),
        is_open=raw.get("open") is True,
    )


#: A label lacks a word only when this many shops sell a good product whose label says it.
_SHOPS_THAT_SAY_IT = 2
#: What a product is only when its label says so, however few of them do.
_A_DIET = re.compile(r"\b(vegan|vegetarian|halal|kosher|ecologic)[oa]?s?\b")
#: The words of a line that names nothing.
_ANYTHING = frozenset({"algo", "cosa", "cosas"})
#: «Para la parrilla», «si hay recambio»: how it will be used, and not how it is.
_A_USE = re.compile(r"(para|si)\b")
#: So many shops with the thing expected on a shelf say where it stands.
_SHOPS_THAT_AGREE = 3
#: What a product lacks that makes it another thing, and the shelves where it does: a deodorant
#: without alcohol is a deodorant.
_ANOTHER_WITHOUT = (
    (
        re.compile(r"\bsin alcohol\b|\b0[,.]0\b|\b0 ?% ?alcohol\b"),
        re.compile(
            r"\b(cervezas?|vinos?|sidras?|cavas?|vermuts?|licor(es)?|ginebras?|sangrias?)\b"
        ),
    ),
    (re.compile(r"\bdescafeinad[oa]s?\b|\bsin (cafeina|teina)\b|\bzero zero\b"), re.compile("")),
)
#: What makes it only a version of the usual one.
_A_VERSION_WITHOUT = (
    re.compile(r"\bsin azucar|\b0 ?%|\bzero\b|\blight\b|\bcero\b"),
    re.compile(r"\bsin lactosa\b"),
    re.compile(r"\b(sin|baj[oa] en|reducid[oa] en) sal\b"),
)
#: «2,7 kg», «el más grande», «en brik»: the amount and the pack are chosen elsewhere.
_HOW_MUCH = re.compile(
    r"(?!\d+$)(?:(?:en|de|con|el|la|un|una|media|medio|mas|muy|x|\d+(?:[.,]\d+)?"
    r"|kilos?|kg|g|gr|litros?|l|ml|cl|raci(?:on|ones)|pieza|grandes?|pequen[oa]s?|familiar(?:es)?|barat[oa]s?|packs?|paquetes?"
    r"|bolsas?|sacos?|cajas?|botes?|tarrinas?|bandejas?|mallas?|latas?|botellas?|bric?ks?"
    r"|garrafas?|tarros?|sobres?|suelt[oa]s?|(?:ultra)?congelad[oa]s?|fresc[oa]s?)\b[\s,]*)+$"
)


def _musts(raw: Any) -> tuple[Must, ...]:
    found = []
    for each in raw if isinstance(raw, list) else ():
        says, labels = (
            (each.get("says"), each.get("labels")) if isinstance(each, dict) else ("", ())
        )
        forms = [fold(form).strip() for form in labels or () if isinstance(form, str)]
        if (
            isinstance(says, str)
            and says.strip()
            and any(forms)
            and not _HOW_MUCH.match(fold(says))
        ):
            found.append(Must(says.strip(), tuple(form for form in forms if form)))
    return tuple(found)


#: What a line that gives a weight or a volume has written somewhere: «1.880» is a brand of nougat,
#: and half a cheese is no half kilo.
_AMOUNT_WRITTEN = re.compile(
    r"\d\s*(k|kgs?|kilos?|g|grs?|gramos?|l|lts?|litros?|ml|cl)\b"
    r"|\b(kilos?|litros?|cuartos?|gramos?|kg)\b|\bmedi[oa]\b(?! (pieza|barra|docena))"
)
#: «Media pieza» of cheese: the large ones that are not whole.
_HALF_A_PIECE = re.compile(r"\bmedia pieza\b")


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


CHECK_PROMPT = """\
Otra persona ha hecho la compra por alguien y ha puesto en el carro, en cada supermercado, uno de \
estos productos por una línea de su lista. Repásalos antes de pagar y di cuáles hay que devolver a \
la estantería. Recibes la línea, lo que quiere decir y los productos, numerados. Compáralos unos \
con otros: casi todos serán lo mismo de distintas marcas, y el que no lo sea es seguramente un \
error. Fíjate en las palabras que solo lleva uno (relleno, con almendras, de cola, en polvo, en \
conserva, de cabra, para bebé, adobado) y en los precios que no cuadran con los demás.

Devuelve solo lo que esa persona, al sacarlo de la bolsa en casa, vería como un error: es otra \
cosa, es de un sabor o una variedad que no nombró y que casi nadie espera (las patatas al \
vinagre, la crema de cacao negro, los copos con chocolate), no sirve para lo que lo quiere, o \
cuesta varias veces lo que nadie pagaría por esa línea. Lo normal es devolver ninguno o unos \
pocos: si dudas, se queda.

No es motivo para devolverlo: el tamaño o cuántos trae; la marca o la gama, si la línea no las \
nombra; que sea algo más caro o más sencillo; que diga «sin gluten», «sin lactosa», «light», \
«perfumado», «con aceite de oliva» u otro detalle con el que sigue siendo lo mismo; la forma o el \
corte (pluma, rayado, pan brioche); el sabor de lo que siempre lleva alguno (una pizza, una \
lasaña, un helado, un caldo); ni que el nombre no diga algo que se da por hecho o que la línea \
pide, porque de eso ya se avisa a esa persona.

Por cada uno que devuelvas: `number`, su número; `product`, las primeras palabras de su nombre, \
copiadas; y `why`, en menos de diez palabras, qué tiene de distinto."""

CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "returned": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "product": {"type": "string"},
                    "why": {"type": "string"},
                },
                "required": ["number", "product", "why"],
            },
        }
    },
    "required": ["returned"],
}


def check(
    provider: LLMProvider, line: str, means: str, products: Sequence[ShelfProduct]
) -> set[int]:
    """Which of the products about to be bought go back to the shelf, seen together.

    The cheapest of the good ones is what gets bought, so a slip of the first marks ends in the
    basket far more often than its share: the cola among the lemonades is the cheapest lemonade.
    A product is sent back by its number and its name, and only when both say the same one; an
    answer that sends back most of them read the line as another thing and counts for nothing.
    """
    ordered = sorted(products, key=lambda p: (p.name, p.product_id))
    rows = [
        f"{number}. {product.name} | {product.size} | {product.price} €"
        for number, product in enumerate(ordered, 1)
    ]
    asked = "\n".join([f"LÍNEA: {line}", f"QUIERE: {means}", "PRODUCTOS:", *rows])
    with usage_component("reader_check"):
        answer = provider.generate_json(CHECK_PROMPT, asked, CHECK_SCHEMA)
    named = answer.get("returned") if isinstance(answer, dict) else None
    returned = set()
    for each in named if isinstance(named, list) else ():
        number, said = (
            (each.get("number"), each.get("product")) if isinstance(each, dict) else (0, "")
        )
        if not isinstance(number, int) or not 1 <= number <= len(ordered):
            continue
        product = ordered[number - 1]
        if _together(str(said))[:12] and _together(str(said))[:12] in _together(product.name):
            returned.add(product.product_id)
    return returned if 2 * len(returned) <= len(ordered) else set()


def about_to_buy(marks: Mapping[int, int], products: Sequence[ShelfProduct]) -> list[ShelfProduct]:
    """The cheapest by weight and by price of the best marked of each shop.

    Not where the best is only the closest thing: the shopper is told what that one lacks.
    """
    best: dict[int, list[ShelfProduct]] = {}
    for product in {product.product_id: product for product in products}.values():
        if marks.get(product.product_id, OTHER) > CLOSE:
            best.setdefault(product.chain_id, []).append(product)
    chosen: dict[int, ShelfProduct] = {}
    for there in best.values():
        top = max(marks[product.product_id] for product in there)
        good = [product for product in there if marks[product.product_id] == top]
        by_weight = sorted(good, key=lambda p: (p.unit_price, p.product_id))
        by_price = sorted(good, key=lambda p: (p.price, p.product_id))
        for product in (*by_weight[:2], *by_price[:1]):
            chosen[product.product_id] = product
    return list(chosen.values())


def of_the_brand(
    marks: Mapping[int, int], brand: str | None, products: Sequence[ShelfProduct]
) -> dict[int, int]:
    """The marks once what says nothing of the brand a line names is told as another brand."""
    others = {product.product_id for product in products if not may_be_of(brand, product.name)}
    return {
        product_id: OTHER_BRAND if mark > OTHER and product_id in others else mark
        for product_id, mark in marks.items()
    }


def may_be_of(brand: str | None, name: str) -> bool:
    """Whether the name of a product says something of a brand.

    One word of the brand is enough, or the brand written together («Cola Cao», «KH-7»): the
    model has the last word on the products that could be of it.
    """
    together = _together(brand or "")
    if not together or together in _together(name):
        return True
    called = [word for word in words(brand or "") if len(word) > 2]
    return any(same_word(word, said) for word in called for said in words(name))


def _together(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(name))


def without_the_unasked(
    marks: Mapping[int, int], asked: Iterable[str], products: Sequence[ShelfProduct]
) -> dict[int, int]:
    """The marks once nothing is missing from a product that nobody asked to do without.

    `asked` is the line and how it was understood. A beer without alcohol or a coffee without
    caffeine is another thing; what has no sugar, lactose or salt is a version of the usual one.
    """
    said = fold(" ".join(asked))
    kept = dict(marks)
    for product in products:
        mark = marks.get(product.product_id, OTHER)
        name = fold(product.name)
        if mark > OTHER and any(
            lacks.search(name) and not lacks.search(said) and where.search(fold(product.shelf))
            for lacks, where in _ANOTHER_WITHOUT
        ):
            kept[product.product_id] = OTHER
        elif mark == EXPECTED and any(
            lacks.search(name) and not lacks.search(said) for lacks in _A_VERSION_WITHOUT
        ):
            kept[product.product_id] = VERSION
    return kept


def off_the_shelf(marks: Mapping[int, int], products: Sequence[ShelfProduct]) -> dict[int, int]:
    """The marks once what stands where no shop has the thing expected is only the closest one.

    Five shops have «sanjacobos» among the breaded food: the croquettes of the others are no
    version of them.
    """
    chains: dict[int, set[int]] = {}
    for product in products:
        if marks.get(product.product_id) == EXPECTED:
            chains.setdefault(product.category_id, set()).add(product.chain_id)
    if max(map(len, chains.values()), default=0) < _SHOPS_THAT_AGREE:
        return dict(marks)
    elsewhere = {p.product_id for p in products if p.category_id not in chains}
    return {
        product_id: CLOSE if mark == VERSION and product_id in elsewhere else mark
        for product_id, mark in marks.items()
    }


def told_by_labels(
    article: Article, marks: Mapping[int, int], products: Sequence[ShelfProduct]
) -> tuple[Must, ...]:
    """The musts that say something of a product when its label leaves them out.

    Those that the label of a good product says, in two shops at least when they are about its
    use: when nearly no label says «para sopa» of the noodles, none lacks it. What a line wants
    none of and its brand are told all the same: nobody knows whether the cheese has animal
    rennet.
    """
    good = [p for p in products if marks.get(p.product_id, OTHER) in (EXPECTED, VERSION)]

    def counts(must: Must) -> bool:
        says = fold(must.says)
        if (
            _WITHOUT.search(says)
            or _A_DIET.search(says)
            or (article.brand and fold(article.brand) in says)
        ):
            return True
        shops = {p.chain_id for p in good if must.met_by(_label(p))}
        return len(shops) >= (_SHOPS_THAT_SAY_IT if _A_USE.match(says) else 1)

    return tuple(must for must in article.musts if counts(must))


def _label(product: ShelfProduct) -> str:
    return f"{product.name} {product.article} {product.shelf}"


def as_labelled(
    marks: Mapping[int, int], musts: Sequence[Must], products: Sequence[ShelfProduct]
) -> dict[int, int]:
    """The marks once the labels are read: without what the line has to have, the closest thing."""
    names = {product.product_id: _label(product) for product in products}
    return {
        product_id: min(mark, CLOSE)
        if not all(must.met_by(names.get(product_id, "")) for must in musts)
        else mark
        for product_id, mark in marks.items()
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
