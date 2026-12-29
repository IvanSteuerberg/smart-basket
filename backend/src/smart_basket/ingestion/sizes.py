"""Shared parser for the Spanish size expressions of every chain catalog (task I20 E1).

Sizes are normalized to `(base_quantity, base_unit, pack_count)` with `base_unit` in `kg`, `l`
or `ud`: `"4 x 100 g"` keeps the per-unit size and the pack count, `"1,5 l"` is one unit, and a
count-only pack (`"pack 6"`) is six units of one. `parse_size` first runs the parser the
adapters have always shared (`_legacy_parse`): when that parser recognizes a size it is returned
untouched, so no catalog result already interpreted changes. Only names the legacy parser
leaves empty go through the extra rules below: the units `grs`, `unds`, `comprimidos`, `sobres`,
`cápsulas`, `lavados` and `dosis`, the multipack forms `"4 x 125 grs"` and `"2 unds x 125 grs"`
(per-unit size), the form `"N uds Q g"` (Q is the total of the package) and the bulk words
`kilo`, `al peso` and `granel` without a number (one kilogram, unless the name says a fraction).
A weight range (`"pañales T4 (9-14 kg) 60 ud."`, `"perros de 10 a 25 kg"`, `"pulpo (1-2 kg) kilo"`)
says who the product is for or how big a piece is, never how much the package holds, so it is
removed before anything else is read. A count with a weight or a volume elsewhere in the name
(`"6 uds, 370 g"`, `"pack 6 uds lata 33 cl"`) is read by the weight or the volume.
A name with no recognizable size stays `(None, None, 1)`: no size is ever invented.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

SIZE_STEP = Decimal("0.0001")
#: Chains whose adapters read the size from the name followed by the packaging text.
NAME_AND_PACKAGING = ("elcorteingles",)
#: The packaging of a product the chain prices per kilogram (`"2,29 € / Kg"`): whatever weight
#: its name gives (`"Calabacín (peso aproximado de la unidad 250 g)"`) is the one of a piece.
LOOSE_PACKAGING = "al peso"

# Divisor to reach the base unit of each Spanish size expression. Unknown units stay empty.
_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    "kg": (Decimal(1), "kg"),
    "kilo": (Decimal(1), "kg"),
    "kilos": (Decimal(1), "kg"),
    "g": (Decimal(1000), "kg"),
    "gr": (Decimal(1000), "kg"),
    "gramo": (Decimal(1000), "kg"),
    "gramos": (Decimal(1000), "kg"),
    "l": (Decimal(1), "l"),
    "litro": (Decimal(1), "l"),
    "litros": (Decimal(1), "l"),
    "ml": (Decimal(1000), "l"),
    "cl": (Decimal(100), "l"),
    "ud": (Decimal(1), "ud"),
    "uds": (Decimal(1), "ud"),
    "unidad": (Decimal(1), "ud"),
    "unidades": (Decimal(1), "ud"),
}
_UNIT_PATTERN = r"(?:kg|kilos?|gramos?|gr|g|litros?|l|ml|cl|unidades?|uds?|ud)"
_MULTIPACK = re.compile(
    rf"(?P<pack>\d+)\s*[x×]\s*(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
_SINGLE_SIZE = re.compile(
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# A pack declared only by its count (`"Actimel pack 6"`), with no weight or volume.
_COUNT_ONLY_PACK = re.compile(r"\bpack\s+(?:de\s+)?(?P<pack>\d+)\b", re.IGNORECASE)

# Units only understood by the extra rules, never by the legacy parser.
_NEW_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    "grs": (Decimal(1000), "kg"),
    "unds": (Decimal(1), "ud"),
    "comprimidos": (Decimal(1), "ud"),
    "sobres": (Decimal(1), "ud"),
    "cápsulas": (Decimal(1), "ud"),
    "capsulas": (Decimal(1), "ud"),
    "lavados": (Decimal(1), "ud"),
    "dosis": (Decimal(1), "ud"),
    "monodosis": (Decimal(1), "ud"),
    "unidad": (Decimal(1), "ud"),
    "bolsitas": (Decimal(1), "ud"),
    "bolsas": (Decimal(1), "ud"),
    "rollos": (Decimal(1), "ud"),
    "recambios": (Decimal(1), "ud"),
    "filtros": (Decimal(1), "ud"),
    "piezas": (Decimal(1), "ud"),
    "pastillas": (Decimal(1), "ud"),
    "toallitas": (Decimal(1), "ud"),
    "pañales": (Decimal(1), "ud"),
    "u": (Decimal(1), "ud"),
}
# The extra rules read every legacy unit too (`"4 unds 300 g"`, `"3 uds x 52 g"`).
_ALL_UNIT_FACTORS: dict[str, tuple[Decimal, str]] = {
    **_UNIT_FACTORS,
    "lt": (Decimal(1), "l"),
    "lts": (Decimal(1), "l"),
    "mililitros": (Decimal(1000), "l"),
    "centilitros": (Decimal(100), "l"),
    "kilogramos": (Decimal(1), "kg"),
    "kilogramo": (Decimal(1), "kg"),
    "kgs": (Decimal(1), "kg"),
    "litr0": (Decimal(1), "l"),
    "mg": (Decimal(1_000_000), "kg"),
    **_NEW_UNIT_FACTORS,
}
# Longest words first; the bare `u` ("6u", "6 u") must come last.
_NEW_UNIT_PATTERN = (
    r"(?:grs|unds|comprimidos|sobres|c[áa]psulas|lavados|monodosis|dosis|unidad|bolsitas|bolsas"
    r"|rollos|recambios|filtros|piezas|pastillas|toallitas|pañales|u)"
)
# `"4 x 125 grs"`, `"2 unds x 125 grs"`: the weight or volume is per unit and the pack count is
# kept, unlike the legacy multipack that only knows the old units.
_NEW_MULTIPACK = re.compile(
    rf"(?P<pack>\d+)\s*(?:unds?|uds?|unidades?)?\s*[x×]\s*"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_NEW_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# `"4 unds 300 grs"`: the weight or volume is the total of the package, not per unit. An `x`
# after the count (`"2 unds x 125 grs"`) switches to the per-unit multipack convention, which
# `_NEW_MULTIPACK` handles first.
_COUNT_THEN_SIZE = re.compile(
    rf"(?P<pack>\d+)\s*(?:unds?|uds?|unidades?)\s+(?:[x×]\s*)?"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_UNIT_PATTERN}|grs)\b",
    re.IGNORECASE,
)
# `"3 uds x 52 g"`, `"pack de 4 unidades de 85 g"`, `"28 uds x 330 ml"`: a unit count followed by
# a weight or volume. With `x` or `de` the weight is per unit (pack count kept); without it
# (`"pack 3 unidades 129 g"`, `"5 ud.124 g"`) it is the package total.
_COUNT_THEN_WEIGHT = re.compile(
    r"(?P<pack>\d+)\s*(?:unidades|unidad|unds|und|uds|ud|u)\.?\s*(?P<sep>[x×]|de)?\.?\s*"
    r"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|kilos?|gramos?|grs|gr|g|litros?|lts?|l|ml|cl)\b",
    re.IGNORECASE,
)
# Any weight or volume in the name, for a pack declared only by its count
# (`"Arroz 125 grs. pack 2"`, `"Refresco pack 2 x 1,5 Lt."`): the weight is per unit.
_ANY_WEIGHT_UNIT = (
    r"(?:kilogramos|kg|kilos?|gramos?|grs|gr|g|mililitros|centilitros|litros?|lts?|l|ml|cl)"
)
_WEIGHT_ANYWHERE = re.compile(
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b",
    re.IGNORECASE,
)
# `"9-14 kg"`, `"de 10 a 25 kg"`, `"7kg.-18kg."`, `"6,8 - 7,2 kilos"`: a weight range.
_WEIGHT_RANGE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:kg\.?|kilos)?\s*(?:-|–|\ba\b)\s*\d+(?:[.,]\d+)?\s*(?:kg|kilos)\b\.?",
    re.IGNORECASE,
)
# An open bound (`"T7 (+15 kg)"`, `"hasta 3 kg"`, `"14kg+"`): whom the product is for, not its
# size. It only gives way when the rest of the name has a size of its own.
_WEIGHT_BOUND = re.compile(
    r"(?:\+|>|<|\bm[aá]s\s+de|\bhasta|\bmenos\s+de|\bdesde)\s*\d+(?:[.,]\d+)?\s*(?:kg|kilos)\b\.?"
    r"|\b\d+(?:[.,]\d+)?\s*kg\s*\+(?!\s*\d)",
    re.IGNORECASE,
)
# A whole piece sold with its approximate weight (`"jamón pieza (7-8 kilos)"`) keeps the range.
_WHOLE_PIECE = re.compile(r"\bpiezas?\b", re.IGNORECASE)
# `"lata 33 cl"`, `"botellas de 25 cl"`: the weight or volume of each container of a pack.
_CONTAINER_SIZE = re.compile(
    r"\b(?:latas?|botellas?|botellines|botell[ií]n|briks?|botes?|tarros?|tarrinas?)\s+(?:de\s+)?"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b",
    re.IGNORECASE,
)
_NEW_UNIT_SIZE = re.compile(
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_NEW_UNIT_PATTERN})\b",
    re.IGNORECASE,
)
# `"kilo"`, `"al peso"` and `"granel"` name a product sold by weight with no number.
_BULK_WORDS = re.compile(r"\b(?:kilos?|al peso|granel)\b", re.IGNORECASE)
# A fraction next to a bulk word (`"kilo y medio"`, `"1/2 kilo"`) is not one kilogram.
_BULK_FRACTIONS = re.compile(r"\b(?:medio|cuarto)\b|1\s*/\s*[24]", re.IGNORECASE)
# Whatever other number the name has (`"filete 1ª de ternera el kilo"`, `"jamón 96% carne el
# kilo Campofrío"`), its price is the one of a kilogram.
_PRICED_BY_KILO = re.compile(r"\bel kilo\b", re.IGNORECASE)
# Every weight or volume of a name, with the count in front when it is per unit
# (`"16 unidades de 11,5 g"`, `"6 x 60 g"`); a bare number before `de` is not a count.
_COUNT_WORDS = (
    r"(?:unidades|unidad|unids|unid|unds|und|uds|ud|u|c[áa]psulas|caps|cap|cacitos|lavados|monodosis"
    r"|dosis|sobres|bolsitas|copitas|rollos|recambios|filtros|piezas|pastillas|toallitas|pañales"
    r"|comprimidos)"
)
_MEASURED = re.compile(
    rf"(?:(?<![\d.,])(?P<pack>\d{{1,3}})\s*(?:{_COUNT_WORDS}\.?\s*(?:x|de)|x)\s*\.?\s*)?"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b",
    re.IGNORECASE,
)
# A count of units; `"16+16 u"` or `"40 + 14 lavados"` is a promotion whose total nobody wrote.
_COUNTED = re.compile(
    rf"(?<![\d.,+])(?<!\+\s)(?P<count>\d{{1,4}})\s*{_COUNT_WORDS}\b(?!\s*\+)",
    re.IGNORECASE,
)
# «3 x 16 ud 297 g» states a total weight and two levels of pieces. Keep the
# multiplier when the canonical or the shopper asks for the number of pieces.
_COUNT_MULTIPLIER = re.compile(r"(?<![\d.,])([1-9]\d?)\s*x\s*$", re.IGNORECASE)
# A count inside another count describes the arrangement of an already weighed package.
_PACK_OF_COUNTS = re.compile(
    r"\bpack\s+(?:de\s+)?\d{1,2}\s*x\s*\d{1,3}\s*(?:uds?|unds?|unidades)\b", re.I
)
_WRAPPED_IN_GROUPS = re.compile(r"\b\d+\s+unidades\s+envasad[ao]s\s+en\s+pack\s+de\s+\d+\b", re.I)
# The last spellings tried, only on names nothing else reads: `"1,5 Lt."`, `"1.Lt"`,
# `"Lata 33.Cl."`, `"70 centilitros"`, `"1,5 Kgs Aprox"`, `"400 mg."`.
_LATE_SIZE = re.compile(
    r"(?<![\d.,/x])(?<!x\s)(?P<qty>\d+(?:[.,]\d+)?)\s*\.?\s*"
    r"(?P<unit>litr0|lts?|cl|ml|mililitros|centilitros|kilogramos?|kgs|mg)\b",
    re.IGNORECASE,
)
_LATE_COUNT = re.compile(
    r"(?<![\d.,/+-])(?<!\+\s)(?:(?P<packs>\d{1,2})\s*x\s*)?(?P<count>\d{1,3})\s*"
    r"(?:und|unids?|uns?|pzs?|cacitos|sticks|tabletas|tabs?|c[áa]psulas|caps?|cps|ampollas"
    r"|viales|gummies|grageas|perlas|barritas|globos|vasos|bayetas|estropajos|gamuzas"
    r"|esponjas|colgadores|tealights|velas|rollos?|recambios?|aparatos?|sobres?"
    r"|discos|filtros?|botellas?|tarros?)\b(?!\s*\+)",
    re.IGNORECASE,
)
# Spellings put right before any rule reads the name. A decimal comma with a space beside it
# (`"1 ,25 l."`, `"123, 5g."`), a thousands dot or comma (`"1.700 grs"`, `"1,300 ml"`), litres
# written as centilitres (`"botella 1,75 cl"`), what a promotion adds (`"+ 50 ml gratis"`),
# the calibre of a tin (`"espárragos 8/12 uds."`) and a few abbreviations and typos.
_SPACED_DECIMAL = re.compile(
    rf"(?<![\w.,/-])(\d{{1,3}})(?: ,(\d{{1,2}})(?=\s*{_ANY_WEIGHT_UNIT}\b)"
    r"|, (\d)(?=\s*(?:g|gr|grs)\b)|, (\d{1,2})(?=\s*(?:l|litros?|kg|kilos?)\b))",
    re.IGNORECASE,
)
_THOUSANDS = re.compile(
    r"(?<![\w.,/-])([1-9]\d?)[.,](\d{3})(?=\s*(?:ml|mililitros|g|gr|grs|gramos)\b)", re.IGNORECASE
)
# `"choco coco P-5,285 Grs."`: five bars, 285 g.
_PACK_COMMA = re.compile(r"(?<=\bp-)(\d),(?=\d{3}\b)", re.IGNORECASE)
_TINY_CENTILITRES = re.compile(r"(?<![\d.,])([01][.,]\d{1,2})\s*cl\b", re.IGNORECASE)
_FREE_EXTRA = re.compile(
    rf"(?<!\d)(?<!\d\s)\+\s*\d+\s*{_ANY_WEIGHT_UNIT}\s+(?:gratis|de regalo)\b", re.IGNORECASE
)
_PIECES_CALIBRE = re.compile(
    r"(?<![\d/.,])(\d+)(?:\s*[/–—-]\s*|\s+a\s+)(\d+)\s*"
    r"(?:uds?|unds?|unidades|piezas|pzas|pzs|frutos|sobres)\b(?!\s*/\s*(?:kg|kilos?)\b)\.?",
    re.IGNORECASE,
)
_WASHES_SUM = re.compile(r"(?<!\d)(\d{1,3})\s*\+\s*(\d{1,3})\s*(?:lav|lv|ds)\b", re.I)
_WASHES = re.compile(r"(?<=\d)\s*(?:lav|lv|ds)\b\.?", re.IGNORECASE)
_CAPSULES_OF = re.compile(r"(?<=\d)\s*(?:c[áa]psulas|caps)\b\.?\s*x\s*(?=\d)", re.IGNORECASE)
# The grams after `"Pack-6"` are those of the whole pack, which the rules read as they are.
_GLUED_PACK = re.compile(
    r"\.?\bpack\s*[-.]\s*(?=\d)(?=\d+\s*und\s*x|(?!.*\d\s*(?:g|gr|grs)\b))", re.IGNORECASE
)
# `"repollo (peso min 1.100 g) kilo"` is priced per kilo, whatever a piece weighs.
_PIECE_WEIGHT_OF_KILO = re.compile(r"\(\s*peso\b[^)]*\)(?=\s*kilo\s*\.?\s*$)", re.IGNORECASE)
_UNITS_TYPO = re.compile(r"\b(?:usds|unidides)\b", re.IGNORECASE)
# `"18 uds x 200 g"` of lasagne sheets, `"30 uds x 67 g"` of chewing gum: no piece of these
# weighs that, so the weight is the one of the package.
_LIGHT_PIECES = re.compile(
    r"\b(?:chicles?|caramelos?|piruletas?|l[áa]minas|placas)\b", re.IGNORECASE
)
_BAKED_PIECES = re.compile(r"\b(?:tortillas?|tortitas?|napolitanas?|barritas?|tortas?)\b", re.I)
_UNITS_BY_WEIGHT = re.compile(
    r"(?<=\d)(\s*(?:uds?|unidades)\b\.?)\s*x\s*(\d+)(?=\s*(?:g|gr|grs|gramos)\b)", re.IGNORECASE
)
# `"caja de 6 botellas de vino tinto 75 cl"`: the bottles are counted away from their size.
_BOTTLES_APART = re.compile(
    r"\b(?:caja|pack|estuche|lote)\s+(?:de\s+)?(\d{1,2})\s+(?:botell(?:as|ines)|latas|cervezas)\b",
    re.IGNORECASE,
)
_DOZEN = re.compile(
    r"(?:(?P<half>1\s*/\s*2|media)\s+|(?<![\d/+.,-])(?P<count>[1-9])\s+)?\b(?P<word>docena|decena)s?\b",
    re.IGNORECASE,
)
# A litre named without its number: `"Leche Desnatada Litro"`, `"Bot.litro"`, `"Oro Lt."`.
_BARE_LITRE = re.compile(r"(?<!\d)(?<![\d.,/]\s)\b(?:litro|lt)\b", re.IGNORECASE)
_HALF_LITRE = re.compile(r"\bmedio\s+litro\b", re.IGNORECASE)
# The litres of a bin bag are the size of the bin, and `"nº 515 L'OREAL"` holds no litres.
_BIN_BAG = re.compile(r"\bbasura\b", re.IGNORECASE)
_BIN_VOLUME = re.compile(r"\d+(?:[.,]\d+)?(?:\s*[-/]\s*\d+)?\s*(?:litros?|lts?|l)\b\.?", re.I)
_ELISION = re.compile(r"(?<=\d)\s+(?=l['’´`]\w)", re.IGNORECASE)
# A product sold by the piece that says so without a count: `"lechuga iceberg unidad"`, `"hoja
# de roble la ud"`, `"fregona microfibra und."`. An ordinal before it (`"la 2ª unidad"`) is a
# promotion, and `"300 g/ud"` is the weight of each piece of a pack whose count nobody wrote.
_SINGLE_UNIT = re.compile(r"(?<![0-9ªº/])(?<![0-9ªº]\s)\b(?:unidad|und|ud)\b", re.IGNORECASE)
# The packaging of a product sold as one whole piece (`"Pieza"`, `"pieza | 500 g"`).
_PIECE_PACKAGING = re.compile(r"^\s*pieza\b", re.IGNORECASE)
# A number that grades the product and is neither a size nor a count: pieces per kilo or a
# size class before the selling unit (`"cordero 6/7 kilo"`, `"langostino 30/40 kilo"`,
# `"merluza 1-2 kilo"`, `"almendra calibre 14/16 kilo"`) and the strength of a coffee
# (`"intensidad 7 cápsulas"`). A fraction of a kilo (`"1/2 kilo"`) is a weight and stays.
_GRADE = re.compile(
    r"\bcalibre\s+\d+(?:\s*/\s*\d+)*"
    r"|\bintensidad\s+\d{1,2}\b"
    r"|(?<![\d/.,])(?![13]\s*/\s*[24]\b)\d+\s*/\s*\d+(?=\s*(?:kg|kilos?)\b)"
    r"|(?<![\d.,-])\d+\s*-\s*\d+(?=\s*kilo\b)"
    # `"langostino cocido, 40 a 50 piezas el kilo"`.
    r"|(?<![\d.,-])\d+\s+a\s+\d+\s+piezas\s+(?=el\s+kilo\b)"
    # `"langostino cocido 40-60 piezas/kg"`, `"carabinero 6-7 pzas/kg"`: pieces per kilo.
    r"|(?<![\d.,-])\d+(?:\s*-\s*\d+)?\s*(?:piezas|pzas|pzs)\s*/\s*(?=kg\b|kilos?\b)",
    re.IGNORECASE,
)
# Half, a quarter or three quarters of a kilo or a litre (`"mantequilla rulo 1/2 kilo"`), which
# the legacy parser read as its denominator.
_FRACTION = re.compile(
    r"(?<![\d/.,])(?P<num>[13])\s*/\s*(?P<den>[24])\s*(?P<unit>kg|kilos?|l|litros?)\b",
    re.IGNORECASE,
)
_FRACTIONS = {("1", "2"): "0,5", ("1", "4"): "0,25", ("3", "4"): "0,75"}
# A pack whose units carry their own weight or volume, which the legacy parser read as one
# unit. `"pack 12 latas de 33 cl"`, `"12 sobres x 100 g"`, `"24 unds de 330 ml"`: a count and
# the size of each one. The size is per unit when `x` or `de` joins it to the count, and for
# drinks when `pack` introduces a count of containers (`"pack 9 latas 33 cl"`); a weight with
# neither (`"pack 3 bolsas 360 g"`, `"pack 8 uds. 125 g"`) stays the package total.
_PACK_CONTAINERS = (
    r"(?:latas?|botellas?|botellines|botell[ií]n|bot|minibriks?|briks?|sobres?|bolsas?"
    r"|bolsitas?|barritas?|sticks?|tarrinas?|tarros?|botes?|cajas?|c[áa]psulas|caps)"
)
# Bars and tablets after a bare count are given with the weight of them all (`"4 barritas x
# 56 g"` of chewing gum), so only `pack` in front makes their size per unit.
_PACK_PIECES = ("barrita", "barritas")
# No pack of a supermarket holds more than this (kg or l): a larger total is a misprint.
_PACK_TOTAL_LIMIT = Decimal(18)
_PACK_UNITS = r"(?:unidades|unidad|unids|unid|unds|und|uds|ud)"
_PACK_THEN_SIZE = re.compile(
    rf"(?:\b(?P<lead>pack)\s+(?:de\s+)?)?(?:(?<![\d.,/-])|(?<=\bp-))(?P<pack>\d{{1,2}})\s+"
    rf"(?:mini\s+)?"
    rf"(?:(?P<container>{_PACK_CONTAINERS})|{_PACK_UNITS})\b\.?"
    rf"(?:\s+(?:pet|de\s+vidrio|de\s+cristal)\b)?\s*(?:(?P<sep>x|de)\s*)?"
    rf"(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b",
    re.IGNORECASE,
)
# `"batido pack 6 200 ml"`: a volume right after the count of a pack is the one of each unit,
# since no pack of six holds 200 ml together.
_PACK_THEN_VOLUME = re.compile(
    r"\bpack\s+(?:de\s+)?(?P<pack>\d{1,2})\s+(?P<qty>\d+(?:[.,]\d+)?)\s*"
    r"(?P<unit>ml|cl|l|litros?)\b",
    re.IGNORECASE,
)
# The size of each unit and then the pack: `"lata 33 cl. pack 12 unds"`, `"brik 18,7 cl pack
# 3 unidades"`. The container before the size says the size is of one unit. Without it
# (`"croissant 240 g. pack 6"`) the weight may be of the whole pack, and it is read per unit
# only on request (`unit_then_pack`): `"yogur 125 g. pack 4"`, `"tomate 140 g. x 2"`.
_CAPSULES_THEN_PACK = re.compile(
    r"(?<![\w.,/+-])(?P<count>\d{1,3})\s*c[áa]psulas[.,]?\s+pack\s+(?:de\s+)?"
    r"(?P<boxes>\d{1,2})\b(?![.,]\d|\s*(?:x|\+|\d))",
    re.IGNORECASE,
)
_SIZE_THEN_PACK = re.compile(
    rf"(?:\b(?P<container>{_PACK_CONTAINERS})\s+(?:de\s+)?)?"
    rf"(?<![\d.,])(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b[.,]?\s*"
    rf"(?:pack\s+(?:de\s+)?(?P<pack>\d{{1,2}})\b(?![.,]\d)(?P<counted>\s*{_PACK_UNITS}\b)?"
    rf"|x\s*(?P<times>\d{{1,2}})\b(?!\s*[.,]?\d*\s*(?:{_ANY_WEIGHT_UNIT}|{_COUNT_WORDS}|%)\b))",
    re.IGNORECASE,
)
_LOT_TAIL = re.compile(r"[+].*[0-9]")
# El Corte Inglés writes the count of a pack in the name (`"Refresco pack 9 SPRITE"`) and the
# size of each container in its packaging (`"latas | 33 cl"`). Compared with the other chains'
# prices, the per-unit reading is the right one for 607 of 631 such packs (2026-12-09). It is not
# taken when the packaging is the outer box (`"estuche | 120 g"`, `"caja | 140 g"`), when the
# count is followed by more than a count of units or containers (`"pack 2 de 2 barritas"`,
# `"pack 4x2"`, `"pack 2 medallones"`), or when the name gives a size of its own.
_PACKAGING_SIZE = re.compile(
    rf"^\s*(?P<container>[^|\d]+?)\s*\|\s*(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>{_ANY_WEIGHT_UNIT})\b",
    re.IGNORECASE,
)
_NAMED_PACK = re.compile(
    rf"\b(?i:pack)\s+(?:(?i:de)\s+)?(?P<pack>\d{{1,2}})\b(?:\s+(?i:{_PACK_UNITS})\b\.?)?"
    r"(?!\s*(?:[x×]|(?i:de)\b|[.,]?\d))(?:\s+(?P<noun>[a-záéíóúñ]+s)\b)?"
)
_CONTAINER_WORD = re.compile(rf"^(?:{_PACK_CONTAINERS}|envases|frascos|tarritos|vasos)$")
_OUTER_PACKAGING = frozenset(
    {"estuche", "estuches", "caja", "cajas", "paquete", "bandeja", "bolsa", "blister", "lote"}
)
_VOLUME_UNITS = ("l", "ml", "cl", "lt", "lts", "litro", "litros", "mililitros", "centilitros")
_DIGIT = re.compile(r"\d")
_INTEGER = re.compile(r"\d+")
# A name that ends in its selling unit (`"rodaballo 1-2 el kilo"`, `"nuez calibre 32mm+ kilo"`,
# `"tomate al peso."`, `"pimiento rojo kg"`) is priced per kilogram even when it carries other
# numbers. A `kg` right after a number (`"naranja 3 kg"`) is the size of the package instead,
# and one after a comma (`"pescadilla 700-900,kg."`) is the selling unit.
_BULK_TAIL = re.compile(
    r"(?:\bkilos?|\bal peso|(?<![\d./])(?<![\d.]\s)\bkg)\s*\.?\s*$", re.IGNORECASE
)


def parse_size(
    name: str, *, unit_then_pack: bool = False
) -> tuple[Decimal | None, str | None, int]:
    """Parse a Spanish size expression into (`base_quantity`, `base_unit`, `pack_count`).

    `"6 x 33 cl"`, `"4x100g"` and `"pack 4 x 125 g"` keep the per-unit size and the pack count;
    `"1,5 l"`, `"750 ml"`, `"200 g"` and `"1 kg"` are single units. A pack declared only by its
    count (`"Actimel pack 6"`) becomes one unit per pack. The extra rules then cover
    `"4 unds 300 grs"` (no `x`: 300 g is the package total, one unit), `"2 unds x 125 grs"`
    (with `x`: 125 g is per unit, two units), count units (`"20 sobres"`, `"40 lavados"`) and
    products sold in bulk (`"plátano kilo"`, `"tomate al peso"`, `"almendra granel"`).
    A name with no other size that says it is sold by the piece (`"lechuga iceberg unidad"`) is
    one unit.
    A pack of units with their own size (`"pack 12 latas de 33 cl"`) keeps the per-unit size
    and the count; `unit_then_pack` also reads `"yogur 125 g. pack 4"` that way, for a chain
    that writes the size of one unit before the pack (the Alimerka adapter decides it with the
    unit price the chain prints). Sizes are normalized to kg, l or ud; a name without a
    recognizable size leaves the quantity and the unit empty.
    """
    if not isinstance(name, str) or not name.strip():
        return (None, None, 1)
    name = _without_misread(_GRADE.sub(" ", _tidied(name)))
    fraction = _FRACTION.search(name)
    if fraction is not None:
        # A nominal format next to the real weight (`"lata 1/2 kg 355 g"`) gives way to it.
        rest = parse_size(
            f"{name[: fraction.start()]} {name[fraction.end() :]}", unit_then_pack=unit_then_pack
        )
        if rest[0] is not None and rest[1] != "ud":
            return rest
        name = _FRACTION.sub(_fraction_as_decimal, name)
    if not _WHOLE_PIECE.search(name):
        name = _WEIGHT_RANGE.sub(" ", name)
        unbounded = _WEIGHT_BOUND.sub(" ", name)
        if unbounded != name:
            reading = parse_size(unbounded, unit_then_pack=unit_then_pack)
            if reading[0] is not None:
                return reading
    quantity, unit, pack_count = _legacy_parse(name)
    text = unicodedata.normalize("NFC", name).replace("×", "x")
    if quantity is not None and unit != "ud":
        packed = (
            _pack_of_sized_units(text, unit_then_pack=unit_then_pack) if pack_count == 1 else None
        )
        if packed is None and pack_count == 1 and unit == "l":
            packed = _bottles_apart(text, quantity)
        return packed if packed is not None else (quantity, unit, pack_count)
    weighed = _count_then_weight(text)
    if weighed is not None:
        return weighed
    if quantity == 1 and unit == "ud" and pack_count > 1:
        match = _WEIGHT_ANYWHERE.search(text)
        if match is not None:
            per_unit, weight_unit = _normalized_new_size(match.group("qty"), match.group("unit"))
            if per_unit is not None:
                return (per_unit, weight_unit, 1 if _PACK_OF_COUNTS.search(text) else pack_count)
        if unit_then_pack and "+" not in text:
            capsules = _CAPSULES_THEN_PACK.search(text)
            if capsules and int(capsules["boxes"]) == pack_count:
                count = int(capsules["count"])
                if count > 1 and count * pack_count <= 999:
                    return (Decimal(count), "ud", pack_count)
    if quantity is not None:
        apart = _count_and_size_apart(text, quantity, pack_count)
        return apart if apart is not None else (quantity, unit, pack_count)
    match = _NEW_MULTIPACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count > 0:
            quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
            if quantity is not None:
                return (quantity, unit, pack_count)
    match = _COUNT_THEN_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    match = _NEW_UNIT_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    bulk = _BULK_TAIL.search(text) or (not _DIGIT.search(text) and _BULK_WORDS.search(text))
    if (bulk and not _BULK_FRACTIONS.search(text)) or _PRICED_BY_KILO.search(text):
        return (Decimal(1).quantize(SIZE_STEP), "kg", 1)
    late = _late_size(text)
    if late is not None:
        return late
    if _SINGLE_UNIT.search(text):
        return (Decimal(1).quantize(SIZE_STEP), "ud", 1)
    return (None, None, 1)


#: `"lata | 250 cl"` is a can of 250 ml, `"botella | 500 cl"` one of half a litre, `"vino …
#: botella | 75 ml"` a bottle of 75 cl and `"azafrán 4x40 g"` four sachets of 0.40 g.
_CAN_CENTILITRES = re.compile(
    r"(\blata\W+[1-9]\d\d|\bbotella\W+(?:[27]50|330|500|700))\s*cl\b", re.IGNORECASE
)
#: ECI lists several 950 ml stock bottles as 950 cl. Keep larger water bottles intact.
_STOCK_CENTILITRES = re.compile(r"(\bcaldo\b.*\bbotella\W+950)\s*cl\b", re.IGNORECASE)
_SAFFRON_GRAMS = re.compile(r"(\bazafr[aá]n\b.*\d\s*x\s*)(\d\d)\s*g\b", re.IGNORECASE)
_BOTTLE_MILLILITRES = re.compile(r"(\bvino\b.*\bbotella\W+75)\s*ml\b", re.IGNORECASE)


#: `"huevos L (63-73 g) 12 unidades"`: the class of an egg, not what the carton weighs.
_EGG = re.compile(r"\bhuevos?\b", re.IGNORECASE)
_EGG_CLASS = re.compile(r"\(?\b\d{2}\s*(?:-|/|a)\s*\d{2}\s*(?:grs?|g)\b\.?\)?", re.IGNORECASE)
# Lupa's long egg labels can end one letter short of "docena".
_CLIPPED_DOZEN = re.compile(r"\bdocen\.?\s*$", re.IGNORECASE)


#: `"Kiwi Hayward (52-95 g) cesta 1 kg"`, `"Lubina kg (300-600 g)"`: what a piece weighs, when
#: the name also says the size of the pack or that it is sold by the kilo.
_PIECE_RANGE = re.compile(r"\(\s*\d+\s*-\s*\d+\s*(?:grs?|g)\s*\)", re.IGNORECASE)
_OTHER_SIZE = re.compile(
    r"\b\d+\s*(?:grs?|g|uds?|unidades)\b|(?:\b|\d)(?:kg|kilo)\b", re.IGNORECASE
)


# The outer count in "5 x 2x23 g) 230 g" survives a missing opening parenthesis
# because the printed total confirms it. Without a total require "pack 3 x (2x25 g)".
_NESTED_GRAMS = re.compile(
    r"(?<![\w.,])(?P<label>pack\s+)?(?P<outer>[1-9]\d?)\s*x\s*(?P<open>\()?\s*"
    r"(?P<inner>[1-9]\d?)\s*x\s*(?P<grams>[1-9]\d{0,3})\s*g\.?\s*(?P<close>\))?"
    r"(?:\s*(?P<total>\d{1,5})\s*g\.?)?\s*$",
    re.IGNORECASE,
)


def _nested_grams(match: re.Match[str]) -> str:
    count = int(match["outer"]) * int(match["inner"])
    grams = int(match["grams"])
    if match["total"]:
        if int(match["total"]) != count * grams:
            return match[0]
    elif not (match["label"] and match["open"] and match["close"]):
        return match[0]
    if count > 999 or count * grams > _PACK_TOTAL_LIMIT * 1000:
        return match[0]
    return f"{count} x {grams} g"


def _tidied(name: str) -> str:
    """The name with its size written the way the rules expect."""
    name = _UNITS_TYPO.sub("uds", name.replace("×", "x"))
    if name.lower().count("x") >= 2 and "+" not in name:
        name = _NESTED_GRAMS.sub(_nested_grams, name)
    if _EGG.search(name):
        name = _EGG_CLASS.sub(" ", name)
        name = _CLIPPED_DOZEN.sub("docena", name)
    without_range = _PIECE_RANGE.sub(" ; ", name).strip(" ;")
    if _OTHER_SIZE.search(without_range):
        name = without_range
    name = _PIECE_WEIGHT_OF_KILO.sub(" ", name)
    name = _SPACED_DECIMAL.sub(lambda m: f"{m[1]},{m[2] or m[3] or m[4]}", name)
    name = _PACK_COMMA.sub(r"\1 ", name)
    name = _THOUSANDS.sub(r"\1\2", name)
    name = _TINY_CENTILITRES.sub(r"\1 l", name)
    name = _CAN_CENTILITRES.sub(r"\1 ml", name)
    name = _STOCK_CENTILITRES.sub(r"\1 ml", name)
    name = _BOTTLE_MILLILITRES.sub(r"\1 cl", name)
    name = _SAFFRON_GRAMS.sub(r"\g<1>0,\2 g", name)
    name = _FREE_EXTRA.sub(" ", name)
    name = _PIECES_CALIBRE.sub(" ", name)
    name = _WASHES_SUM.sub(lambda m: f"{int(m.group(1)) + int(m.group(2))} lavados", name)
    name = _WASHES.sub(" lavados", name)
    name = _CAPSULES_OF.sub(" uds x ", name)
    name = _GLUED_PACK.sub(" pack ", name)
    return _UNITS_BY_WEIGHT.sub(_package_weight, name)


def _package_weight(match: re.Match[str]) -> str:
    grams = int(match.group(2))
    light = _LIGHT_PIECES.search(match.string) and grams >= 15
    baked = _BAKED_PIECES.search(match.string) and grams >= 100
    return f"{match.group(1)} {match.group(2)}" if light or baked else match.group(0)


def _bottles_apart(text: str, quantity: Decimal) -> tuple[Decimal, str, int] | None:
    match = _BOTTLES_APART.search(text)
    if match is None or quantity > 2 or "|" in text or _LOT_TAIL.search(text):
        return None
    return _sized_pack(str(quantity), "l", match.group(1))


def _without_misread(name: str) -> str:
    """The name without the numbers that look like a size and are none.

    The litres of a bin bag say which bin it fits, and `"tinte nº 515 L'OREAL"` is a shade
    followed by a brand.
    """
    name = _ELISION.sub(" · ", name)
    return _BIN_VOLUME.sub(" ", name) if _BIN_BAG.search(name) else name


def _late_size(text: str) -> tuple[Decimal, str, int] | None:
    """The size of a name no other rule reads: rarer units, dozens and a litre in words."""
    match = _LATE_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is not None and unit is not None:
            return (quantity, unit, 1)
    match = _DOZEN.search(text)
    if match is not None:
        units = Decimal(12 if match.group("word").lower() == "docena" else 10)
        if match.group("half"):
            units /= 2
        elif match.group("count"):
            units *= int(match.group("count"))
        return (units.quantize(SIZE_STEP), "ud", 1)
    match = _LATE_COUNT.search(text)
    if match is not None and int(match.group("count")) > 0:
        units = Decimal(match.group("count")) * int(match.group("packs") or 1)
        return (units.quantize(SIZE_STEP), "ud", 1)
    if _HALF_LITRE.search(text):
        return (Decimal("0.5").quantize(SIZE_STEP), "l", 1)
    if _BARE_LITRE.search(text):
        return (Decimal(1).quantize(SIZE_STEP), "l", 1)
    return None


#: Words of a label that say the package holds several units: a plural container, or a gift.
_SEVERAL = re.compile(
    r"\b(?:latas|botellas|botellines|briks|sobres|bolsas|bolsitas|(?<!\d )unidades|envases|tarrinas"
    r"|tarros|tarritos|frascos|paquetes|pastillas|tabletas|raciones|medallones|porciones|packs?"
    r"|variedades|surtid[oa]s?)\b|\+",
    re.IGNORECASE,
)
#: A number of a label that may count units: not a measure, a share, an age or a decimal.
_UNIT_COUNT = re.compile(
    r"(?<![\d.,/])(\d{1,2})(?![\d%]|[.,/]\d|\s*(?:%|años?\b|meses\b|k?g\b|gr\b|[cm]?l\b|cm\b))",
    re.IGNORECASE,
)
_DRAINED = re.compile(r"\bescurrido\b", re.IGNORECASE)
_MEASURE = re.compile(r"(?<![\d.,/])(\d+(?:[.,]\d+)?)\s*(kg|gr?|l|cl|ml)\b", re.IGNORECASE)
#: An outer package: the measure next to it is the one of everything inside.
_OUTER_TOTAL = re.compile(
    r"\b(?:envase|estuche|caja|bolsa|paquete)\W+\d+(?:[.,]\d+)?\s*(?:kg|gr?|l|cl|ml)\s*$",
    re.IGNORECASE,
)
#: No package of a supermarket holds this many kilos or litres; ten times more is grams.
_PACKAGE_LIMIT = Decimal(25)
#: Nor this many litres when the label says nothing about its size (a whole turkey does weigh so).
_UNLABELLED_LIMIT = Decimal(5)


def checked_by_unit_price(
    size: tuple[Decimal | None, str | None, int],
    price: Decimal,
    unit_price: Decimal | None,
    unit: str,
    label: str = "",
) -> tuple[Decimal | None, str | None, int]:
    """The size read from a label, held against the price per kilogram or litre the shop prints.

    A label with a misprint (`"740 kg"` of honey), with no size or with a count alone takes the
    package total that price gives; a pack whose label keeps its count quiet takes the count.
    The printed price has its own mistakes, a bottle of 70 cl at the price of seven litres or a
    pack of twelve at the price of one can, so it only adds units to a label that speaks of
    several, never takes away the ones a pack states and never outweighs a sane label by more
    than drained weight or a rounded piece explains.
    """
    size = _checked(size, price, unit_price, unit, label)
    quantity, read_unit, pack_count = size
    if quantity is None or read_unit not in ("kg", "l") or quantity < _PACKAGE_LIMIT:
        return size
    if quantity < 4 * _PACKAGE_LIMIT:
        return (None, None, 1)
    return ((quantity / 1000).quantize(SIZE_STEP), read_unit, pack_count)


def _checked(
    size: tuple[Decimal | None, str | None, int],
    price: Decimal,
    unit_price: Decimal | None,
    unit: str,
    label: str,
) -> tuple[Decimal | None, str | None, int]:
    if unit_price is None or unit_price <= 0:
        return size
    quantity, read_unit, pack_count = size
    if quantity is not None and read_unit not in ("ud", unit):
        return size
    total = price / unit_price
    step = Decimal("0.001") if total >= Decimal("0.05") else SIZE_STEP
    rounded = total.quantize(step, rounding=ROUND_HALF_UP)
    if rounded <= 0:
        return size
    printed = (rounded, unit, 1)
    if quantity is None and unit == "l" and total > _UNLABELLED_LIMIT:
        return size
    if quantity is None or read_unit != unit:
        return printed
    slack = Decimal("0.03") + Decimal("0.005") / unit_price
    ratio = total / (quantity * pack_count)
    if abs(ratio - 1) <= slack:
        return size
    # A rounded 0.01 €/kg on a 1.5 kg bag can imply over a tonne.
    # Neither that total nor a thousandth of it supersedes a plausible label.
    if quantity < _PACKAGE_LIMIT and total >= _PACKAGE_LIMIT and ratio >= 900:
        return size
    if quantity >= _PACKAGE_LIMIT or ratio >= 900:
        return printed
    outer = _OUTER_TOTAL.search(label)
    if pack_count > 1 and outer and _outer_matches(outer.group(), quantity * pack_count, unit):
        # Both the printed multipack and the outer weight agree (20 x 14 g, 280 g).
        return size
    if outer and _WRAPPED_IN_GROUPS.search(label) and _outer_matches(outer.group(), quantity, unit):
        return size
    label = _PIECES_CALIBRE.sub(" ", label)
    several = _SEVERAL.search(label) is not None
    units = total / quantity
    if pack_count == 1 and ratio > 1 and _states(label, total, unit):
        return printed
    if pack_count == 1 and units >= 2 - slack:
        counts = [int(m.group(1)) for m in _UNIT_COUNT.finditer(label)]
        near = [n for n in counts if n > 1 and abs(units / n - 1) <= max(slack, Decimal("0.08"))]
        if near:
            return (quantity, unit, min(near, key=lambda n: abs(units - n)))
        packs = units.to_integral_value(rounding=ROUND_HALF_UP)
        if several and packs <= 60 and abs(units / packs - 1) <= slack:
            return (quantity, unit, int(packs))
    if pack_count > 1 and abs(units - 1) <= slack:
        return printed if outer is not None and _states(outer.group(), total, unit) else size
    if ratio < Decimal("0.5"):
        return size
    if several or _DRAINED.search(label):
        return printed if ratio <= 60 else size
    return printed if ratio <= Decimal("1.9") else size


def _outer_matches(outer: str, total: Decimal, unit: str) -> bool:
    measure = _MEASURE.search(outer)
    return bool(measure and _normalized_new_size(*measure.groups()) == (total, unit))


def _states(label: str, total: Decimal, unit: str) -> bool:
    """Whether a measure written in the label is the total the printed price gives."""
    for match in _MEASURE.finditer(label):
        quantity, read_unit = _normalized_new_size(match.group(1), match.group(2))
        if quantity and read_unit == unit and abs(quantity / total - 1) <= Decimal("0.03"):
            return True
    return False


def one_package() -> tuple[Decimal, str, int]:
    """The size of a product nobody states one for: one package, as the shopper takes it.

    A lipstick, a mop or a cheese with no weight is sold by the package. Counting it as one
    unit keeps it on the shelves and never makes it look cheap: it stays apart from the
    products that state a weight, and among the counted ones a pack that hides its count
    looks as dear as one unit.
    """
    return (Decimal(1).quantize(SIZE_STEP), "ud", 1)


def states_no_size(
    size: tuple[Decimal | None, str | None, int], chain_code: str, name: str, packaging: str | None
) -> bool:
    """Whether a stored size is the package assumed for a product that states none."""
    return size == one_package() and read_size(chain_code, name, packaging)[0] is None


def _fraction_as_decimal(match: re.Match[str]) -> str:
    value = _FRACTIONS.get((match.group("num"), match.group("den")))
    return match.group(0) if value is None else f"{value} {match.group('unit')}"


#: `"Queso manchego el kilo Casa Del Campo"`, `"Lomo adobado, Kilo (Elaboración propia)"`: the
#: kilogram is the unit of the price wherever the name puts it.
_THE_KILO = re.compile(r"\bel kilo\b|,\s*kilo\b", re.IGNORECASE)


def sold_by_the_kilo(name: str, packaging: str | None = None) -> bool:
    """Whether the name says the product is priced per kilogram and gives no other number.

    `"Pimiento rojo kg"`, `"Ternera para asar Kg."`, `"Langostino cocido 40-60 piezas/kg"`: the
    price is the one of a kilogram, whatever a piece weighs.
    """
    if packaging == LOOSE_PACKAGING:
        return True
    if not isinstance(name, str):
        return False
    text = _GRADE.sub(" ", unicodedata.normalize("NFC", name))
    if _THE_KILO.search(text) and not _DIGIT.search(text):
        return True
    if _PRICED_BY_KILO.search(text):
        return parse_size(name) == (Decimal(1), "kg", 1)
    tail = _BULK_TAIL.search(text)
    return tail is not None and not _DIGIT.search(text[: tail.start()])


def piece_range_endpoint(name: str, count: Decimal) -> bool:
    """Whether a structured count could be a copied endpoint of a printed range."""
    return any(count in (int(m[1]), int(m[2])) for m in _PIECES_CALIBRE.finditer(name))


def has_weight_range(name: str) -> bool:
    """Whether the name carries a weight range that `parse_size` no longer reads as a size."""
    if not isinstance(name, str):
        return False
    if _WHOLE_PIECE.search(name):
        return False
    if _WEIGHT_RANGE.search(name) is not None:
        return True
    unbounded = _WEIGHT_BOUND.sub(" ", name)
    return unbounded != name and parse_size(unbounded)[0] is not None


def fraction_instead_of_denominator(name: str, unit: str, quantity: Decimal) -> Decimal | None:
    """Some structured sizes repeat the 2 in «1/2 kg». Only accept a single fraction."""
    match = _FRACTION.search(name)
    if not match or (match["num"], match["den"]) not in _FRACTIONS:
        return None
    if (
        quantity != int(match["den"])
        or re.search(r"\d\s*[x×]\s*$", name[: match.start()], re.I)
        or re.match(r"\.?\s*[x×]\s*\d", name[match.end() :], re.I)
    ):
        return None
    return single_label_quantity(name, unit)


def single_label_quantity(name: str, unit: str) -> Decimal | None:
    """Return one explicit weight or volume suitable for checking a conflicting size.

    Unlike a search for a comparable measure, picking between two package sizes
    cannot rely on the first weight of a label with both net and drained weights.
    """
    if (
        unit not in ("kg", "l")
        or "+" in name
        or _DRAINED.search(name)
        or re.search(r"\bpacks?\b", name, re.IGNORECASE)
        or len(_MEASURED.findall(name)) != 1
    ):
        return None
    measures = parse_measures(name)
    return measures.get(unit) if len(measures) == 1 else None


def parse_measures(name: str) -> dict[str, Decimal]:
    """Every measure a name states for the whole package: `kg`, `l` and `ud`.

    Chains describe the same product by weight, by volume or by count, and many names give two
    of them: `"café 16 unidades de 11,5 g"` is 16 units and 0.184 kg, `"helado 1000 ml 500 g"`
    is one litre and half a kilo, `"suavizante 59 lavados 1,298 litros"` is 59 washes and
    1.298 l. `parse_size` keeps only one; this reads the first expression of each kind. A weight
    range or an open bound says whom the product is for and is never a measure, and a count
    written as a sum (`"16+16 u"`) is left out. A name that says the product is sold by the
    piece without a count (`"lechuga (peso mínimo 300 g) unidad"`) is one unit.
    """
    if not isinstance(name, str) or not name.strip():
        return {}
    text = _without_misread(_GRADE.sub(" ", _tidied(unicodedata.normalize("NFC", name))))
    fraction = _FRACTION.search(text)
    if fraction is not None:
        # As in `parse_size`: the nominal format gives way to a measure of its kind next to it.
        rest = f"{text[: fraction.start()]} {text[fraction.end() :]}"
        kind = "kg" if fraction.group("unit").lower().startswith("k") else "l"
        text = rest if kind in parse_measures(rest) else _FRACTION.sub(_fraction_as_decimal, text)
    if not _WHOLE_PIECE.search(text):
        text = _WEIGHT_BOUND.sub(" ", _WEIGHT_RANGE.sub(" ", text))
    counted = _COUNTED.search(text)
    if counted and "+" not in text and not _COUNTED.search(text, counted.end()):
        outer = _COUNT_MULTIPLIER.search(text, 0, counted.start())
        if outer and 1 < (total := int(outer[1]) * int(counted["count"])) <= 999:
            text = f"{text[: outer.start()]}{total}{text[counted.end('count') :]}"
            counted = _COUNTED.search(text)
    measures: dict[str, Decimal] = {}
    packs = 1
    for match in _MEASURED.finditer(text):
        quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if quantity is None or unit is None or unit in measures:
            continue
        pack = int(match.group("pack")) if match.group("pack") else 1
        if pack < 1:
            continue
        measures[unit] = (quantity * pack).quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
        packs = max(packs, pack)
    if counted is not None and int(counted.group("count")) >= 1:
        measures["ud"] = Decimal(int(counted.group("count"))).quantize(SIZE_STEP)
    elif packs > 1:
        measures["ud"] = Decimal(packs).quantize(SIZE_STEP)
    elif _SINGLE_UNIT.search(text):
        measures["ud"] = Decimal(1).quantize(SIZE_STEP)
    return measures


def pieces_in_pack(
    quantity: Decimal | None, unit: str | None, pack_count: int | None, stated: Decimal | None
) -> int | None:
    """A retail pack's declared piece count, also for products priced by kg or litre.

    Two different counts may refer to inner bags and their contents. Neither
    proves the requested format in that case.
    """
    packs = max(pack_count or 1, 1)
    if unit == "ud":
        count = quantity * packs if quantity else None
    elif unit in ("kg", "l"):
        if packs > 1 and stated is not None and stated != packs:
            return None
        count = stated if stated is not None else Decimal(packs) if packs > 1 else None
    else:
        return None
    return int(count) if count and count > 0 and count == int(count) else None


_SACHET_FLAVOUR = re.compile(r"\bcon\s+[^0-9+|]+?\s+([1-9]\d?)\b", re.IGNORECASE)


def _assorted_sachets(text: str, packaging: str, quantity: Decimal, packs: int) -> bool:
    """A count per flavour is not the whole box of individually weighed sachets."""
    sized = _PACKAGING_SIZE.match(packaging)
    if not sized or sized["container"].strip().lower() != "sobres":
        return False
    if _normalized_new_size(sized["qty"], sized["unit"]) != (quantity, "kg"):
        return False
    counts = _SACHET_FLAVOUR.findall(text)
    return len(counts) > 1 and sum(map(int, counts)) == packs


def product_measures(
    quantity: Decimal | None,
    unit: str | None,
    pack_count: int,
    text: str,
    packaging: str | None = None,
) -> dict[str, Decimal]:
    """The measures of a product: the size it is stored with and the others its name states.

    The stored size is the one the chain or `parse_size` gave and wins for its own kind; the
    name adds the kinds it does not cover. A pack of several units is also that many units, and
    a product whose `packaging` is a whole piece (a lettuce head, a melon) is one unit whatever
    it weighs. A product stored without a size has no measures: either its name gives none or
    the price guard rejected what it gives (saffron by the gram), and no size is ever invented.
    """
    if quantity is None or unit is None:
        return {}
    if packaging == LOOSE_PACKAGING:
        return {unit: quantity.quantize(SIZE_STEP)}
    measures = parse_measures(text)
    packs = max(pack_count or 1, 1)
    measures[unit] = (quantity * packs).quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
    if unit in ("kg", "l") and "+" in text:
        gift = _multipack_with_gift(unicodedata.normalize("NFKC", text.lower()))
        if gift and gift[0] == (quantity, unit, packs):
            measures["ud"] = Decimal(gift[1]).quantize(SIZE_STEP)
    if unit != "ud" and packs > 1:
        measures.setdefault("ud", Decimal(packs).quantize(SIZE_STEP))
        if (
            unit == "kg"
            and packaging
            and measures["ud"] != packs
            and _assorted_sachets(text, packaging, quantity, packs)
        ):
            measures["ud"] = Decimal(packs).quantize(SIZE_STEP)
    if packaging and _PIECE_PACKAGING.search(packaging):
        measures.setdefault("ud", Decimal(1).quantize(SIZE_STEP))
    return measures


def comparable_size(
    stated: tuple[Decimal | None, str | None, int], measures: dict[str, Decimal], unit: str | None
) -> tuple[Decimal | None, str | None, int]:
    """The size a product is compared by in a canonical of `unit`.

    The stated size when it is already in that unit (a multipack keeps its per-unit size and
    its pack count), the package total of that measure when the product states it, and the
    stated size otherwise: the product then stays apart from the unit of its canonical.
    """
    quantity, stated_unit, _ = stated
    if quantity is None or stated_unit is None or unit is None or stated_unit == unit:
        return stated
    total = measures.get(unit)
    if total is None or total <= 0:
        return stated
    return (total, unit, 1)


def eci_size_name(name: str, packaging: str | None) -> str:
    """Keep the amount sold separate from the item's specifications and side dishes."""
    if packaging:
        # Drinks sold in bottles, not a single 75 cl gift box. The unit price
        # is often absent. Require plural bottles and an explicit box count.
        if (
            re.fullmatch(r"botellas\s*\|\s*\d+(?:[.,]\d+)?\s*(?:cl|ml|l)", packaging, re.I)
            and re.search(r"\b(?:vino|cava|champán)\b", name, re.I)
            and not re.search(r"\+|\bpack\b|\d\s*(?:cl|ml|l)\b", name, re.I)
        ):
            boxes = re.findall(
                r"\b(?:estuche|caja)\s+(?:de\s+)?([2-9]|1[02])\b(?!\s*(?:x|[.,]\d))", name, re.I
            )
            if len(boxes) == 1:
                return f"pack {boxes[0]}"
        # Capacity is a property of the cup, not litres of product.
        if re.match(r"vasos?\s+(?:decorativ[oa]s?|reutilizables?)\b", name, re.I) and re.fullmatch(
            r"paquete\s*\|\s*\d+\s+unidades", packaging, re.I
        ):
            return "Vasos"
        if (
            re.fullmatch(r"tarros\s*\|\s*\d+\s*ml", packaging, re.I)
            and re.search(r"\bcrema\b.*\bpack\s+2\s+reduce\b", name, re.I)
            and not _WEIGHT_ANYWHERE.search(name)
        ):
            return "pack 2"
        if re.fullmatch(r"tubo\s*\|\s*\d+\s*ml", packaging, re.I) and re.search(
            r"\bkit de depilación con crema gel depilatoria\b.*\+\s*bálsamo post-depilación\b",
            name,
            re.I,
        ):
            return "Crema gel depilatoria"
        if (
            re.fullmatch(r"spray\s*\|\s*\d+\s*ml", packaging, re.I)
            and re.search(
                r"\bestuche con eau de toilette (masculina|femenina) natural "
                r"\+ eau de toilette \1 natural spray (\d+) ml\b",
                name,
                re.I,
            )
            and name.count("+") == 1
        ):
            # One spray of each size, of the same fragrance.
            sizes = re.findall(r"(\d+)\s*ml\b", f"{name} {packaging}", re.I)
            if len(sizes) == 2:
                return f"{sum(map(int, sizes))} ml"
    if (
        not packaging
        and re.match(r"neceser\b", name, re.I)
        and name.count("+") >= 2
        and len(re.findall(r"\d+\s*ml\b", name, re.I)) >= 3
    ):
        # A mixed toiletry kit sells by the set, not by the first tube.
        return "1 unidad"
    # The capacity of a pet bowl and the length of a toy (even when ECI
    # prints "cl" for "cm") describe a single accessory. Retain the full
    # title for display and never turn a labelled multipack into one piece.
    if (
        (not packaging or re.fullmatch(r"(?:(?:envase|caja)\W+)?1\s+unidad", packaging, re.I))
        and re.match(
            r"(?:tolva para pienso|comedero(?: y bebedero)?|bebedero|"
            r"plato(?: comedero| de cerámica)?) para (?:perros|gatos|pájaros|roedores)\b"
            r"|stick para perros super flexi play & run\b",
            name,
            re.I,
        )
        and re.search(r"\d\s*(?:[mc]?l|litros?)\b", name, re.I)
        and not re.search(r"\b(?:pack|lote|juego|set)\b|\d\s*(?:uds?|unidades)\b", name, re.I)
        and not _MULTIPACK.search(name)
    ):
        return "1 unidad"
    # A dog's weight limit and the active ingredient on a collar describe
    # the accessory. A single leash or collar is bought by the piece.
    if (
        not packaging or re.fullmatch(r"(?:envase|caja)\W+1\s+unidad", packaging, re.I)
    ) and re.search(
        r"\bcorrea\b.*\bperros?\b.*\bhasta\s+\d+\s*kg\b"
        r"|\d\s*g\s+collar\b.*\bperros?\b",
        name,
        re.I,
    ):
        return "1 unidad"
    if packaging and re.search(r"\d\s*ml\b", packaging, re.I):
        name = re.sub(r"\b\d+(?:[.,]\d+)?\s*g\s+(?:de\s+)?prote[ií]nas?\b", "", name, flags=re.I)
    if re.search(r"\bsteak tartar\b.*\+\s*\d+\s*ml\s+salsa\b", name, re.I):
        name = name.partition("+")[0].strip()
    return name


def size_text(chain_code: str, name: str, packaging: str | None) -> str:
    """The text the chain's adapter reads the size from."""
    if chain_code == "elcorteingles":
        name = eci_size_name(name, packaging)
    if chain_code in NAME_AND_PACKAGING and packaging:
        return f"{name} {packaging}"
    return name


def read_size(
    chain_code: str, name: str, packaging: str | None
) -> tuple[Decimal | None, str | None, int]:
    """The size of a product as its chain writes it: `parse_size` over the chain's size text.

    A chain that writes the size in its packaging and the count of a pack in the name
    (`NAME_AND_PACKAGING`) gives the size of each unit and that count.
    """
    if packaging == LOOSE_PACKAGING:
        return (Decimal(1).quantize(SIZE_STEP), "kg", 1)
    if chain_code in NAME_AND_PACKAGING:
        if chain_code == "elcorteingles":
            name = eci_size_name(name, packaging)
        packed = _pack_of_packaging_size(name, packaging)
        if packed is not None:
            return packed
    text = size_text(chain_code, name, packaging)
    return parse_size(
        text, unit_then_pack=chain_code == "alimerka" and bool(_CAPSULES_THEN_PACK.search(text))
    )


def _pack_of_packaging_size(name: str, packaging: str | None) -> tuple[Decimal, str, int] | None:
    """`"Refresco pack 9 SPRITE"` with packaging `"latas | 33 cl"`: nine units of 33 cl."""
    if not isinstance(name, str) or not packaging:
        return None
    sized = _PACKAGING_SIZE.search(unicodedata.normalize("NFC", packaging))
    if sized is None or sized.group("container").strip().lower() in _OUTER_PACKAGING:
        return None
    text = unicodedata.normalize("NFC", name).replace("×", "x")
    if _WRAPPED_IN_GROUPS.search(text):
        return None
    if _WEIGHT_ANYWHERE.search(_GRADE.sub(" ", text)) or _LOT_TAIL.search(text):
        return None
    packs = list(_NAMED_PACK.finditer(text))
    if len(packs) != 1:
        return None
    noun = packs[0].group("noun")
    if noun is not None and not _CONTAINER_WORD.match(noun.lower()):
        return None
    return _sized_pack(sized.group("qty"), sized.group("unit"), packs[0].group("pack"))


def has_sized_pack(chain_code: str, name: str, packaging: str | None) -> bool:
    """Whether the product states a pack of units with their own weight or volume."""
    if chain_code == "elcorteingles":
        name = eci_size_name(name, packaging)
    if chain_code in NAME_AND_PACKAGING and _pack_of_packaging_size(name, packaging) is not None:
        return True
    text = _GRADE.sub(" ", size_text(chain_code, name, packaging))
    text = unicodedata.normalize("NFC", text).replace("×", "x")
    return _pack_of_sized_units(text, unit_then_pack=False) is not None


def confirmed_pack_count(
    name: str, packaging: str | None, quantity: Decimal, unit: str, count: int
) -> bool:
    """Evidence strong enough to replace an existing multipack count, keeping its size."""
    if "+" in name or count < 1:
        return False
    title = name.replace("×", "x")
    if count == 1 and _PACK_OF_COUNTS.search(title):
        return parse_measures(title).get(unit) == quantity
    outer = _OUTER_TOTAL.fullmatch((packaging or "").strip())
    if not outer or not _outer_matches(outer.group(), quantity * count, unit):
        return False
    if count == 1:
        return _WRAPPED_IN_GROUPS.search(title) is not None
    # A packaging field alone cannot overturn the stored count. Require a second
    # declaration of the same total, including the individual size, in the name.
    return parse_size(title) == (quantity, unit, count)


def grade_numbers(name: str) -> frozenset[int]:
    """The numbers of a name that are no size: grades and the denominator of a fraction.

    `"cordero 6/7 kilo"`, `"intensidad 7"`, `"rulo 1/2 kilo"`: a size stored with one of them
    came from the grade or from the fraction, not from the package.
    """
    if not isinstance(name, str):
        return frozenset()
    graded = {
        int(number) for match in _GRADE.finditer(name) for number in _INTEGER.findall(match[0])
    }
    return frozenset(graded | {int(match.group("den")) for match in _FRACTION.finditer(name)})


def _pack_of_sized_units(text: str, *, unit_then_pack: bool) -> tuple[Decimal, str, int] | None:
    """The per-unit size and the count of a pack the legacy parser read as a single unit.

    A lot that adds more to the pack (`"3 botellas de 75 cl + ... 3 botellas"`, `"33 cl. pack
    4 + 2"`) is none: its total is the sum nobody wrote.
    """
    for match in _PACK_THEN_SIZE.finditer(text):
        if _LOT_TAIL.search(text, match.end()):
            continue
        container, joined = match.group("container"), match.group("sep") is not None
        if not joined:
            poured = match.group("unit").lower() in _VOLUME_UNITS
            if container is None or match.group("lead") is None or not poured:
                continue
        elif container is not None and match.group("lead") is None:
            if container.lower().startswith(("cap", "cáp")) and match.group("sep") == "de":
                continue  # `"50 cápsulas de 45 g"`: the weight of the whole jar
            # `"patata 9/9 bolsa de 2,5 kilos"` after a number is one bag, not that many.
            if not container.lower().endswith("s") or container.lower() in _PACK_PIECES:
                continue
        reading = _sized_pack(match.group("qty"), match.group("unit"), match.group("pack"))
        if reading is not None:
            return reading
    for match in _PACK_THEN_VOLUME.finditer(text):
        if _LOT_TAIL.search(text, match.end()):
            continue
        reading = _sized_pack(match.group("qty"), match.group("unit"), match.group("pack"))
        if reading is not None:
            return reading
    for match in _SIZE_THEN_PACK.finditer(text):
        if _LOT_TAIL.search(text, match.end()):
            continue
        if match.group("container") is None:
            small = match.group("unit").lower() in ("ml", "cl") and match.group("counted")
            if not (small and match.group("pack")) and (
                not unit_then_pack or match.group("counted")
            ):
                continue
        elif match.group("times"):
            continue
        reading = _sized_pack(
            match.group("qty"), match.group("unit"), match.group("times") or match.group("pack")
        )
        if reading is not None:
            return reading
    return None


def _sized_pack(
    raw_quantity: str, raw_unit: str, raw_count: str
) -> tuple[Decimal, str, int] | None:
    count = int(raw_count)
    if count < 2:
        return None
    quantity, unit = _normalized_new_size(raw_quantity, raw_unit)
    if quantity is None or unit is None or quantity * count > _PACK_TOTAL_LIMIT:
        return None
    return (quantity, unit, count)


def _count_then_weight(text: str) -> tuple[Decimal, str, int] | None:
    """A unit count followed by a weight or volume, which wins over the bare count."""
    match = _COUNT_THEN_WEIGHT.search(text)
    if match is None:
        return None
    pack_count = int(match.group("pack"))
    if pack_count <= 0:
        return None
    quantity, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
    if quantity is None or unit is None:
        return None
    return (quantity, unit, pack_count if match.group("sep") else 1)


def _count_and_size_apart(
    text: str, count: Decimal, pack_count: int
) -> tuple[Decimal, str, int] | None:
    """A count and, elsewhere in the name, a weight or a volume: the size is the latter.

    Next to a container word (`"pack 6 uds lata 33 cl"`) it is the size of each unit and the
    count becomes the pack; otherwise (`"6 uds, 370 g"`) it is the total of the package.
    """
    match = _CONTAINER_SIZE.search(text)
    if match is not None:
        per_unit, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
        if per_unit is not None and unit is not None:
            units = int(count) if pack_count == 1 and count == int(count) else pack_count
            return (per_unit, unit, max(units, 1))
    match = _WEIGHT_ANYWHERE.search(text)
    if match is None:
        return None
    total, unit = _normalized_new_size(match.group("qty"), match.group("unit"))
    if total is None or unit is None:
        return None
    return (total, unit, 1)


def _legacy_parse(name: str) -> tuple[Decimal | None, str | None, int]:
    """The size parser the adapters shared before I20 E1; kept byte-for-byte in behavior."""
    if not isinstance(name, str) or not name.strip():
        return (None, None, 1)
    text = name.replace("×", "x")
    match = _MULTIPACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count <= 0:
            return (None, None, 1)
        quantity, unit = _normalized_size(match.group("qty"), match.group("unit"))
        return (quantity, unit, pack_count) if quantity is not None else (None, None, 1)
    match = _SINGLE_SIZE.search(text)
    if match is not None:
        quantity, unit = _normalized_size(match.group("qty"), match.group("unit"))
        if quantity is not None:
            return (quantity, unit, 1)
    match = _COUNT_ONLY_PACK.search(text)
    if match is not None:
        pack_count = int(match.group("pack"))
        if pack_count > 1:
            return (Decimal(1), "ud", pack_count)
    return (None, None, 1)


def _normalized_size(raw_quantity: str, raw_unit: str) -> tuple[Decimal | None, str | None]:
    return _normalize_quantity(raw_quantity, raw_unit, _UNIT_FACTORS)


def _normalized_new_size(raw_quantity: str, raw_unit: str) -> tuple[Decimal | None, str | None]:
    return _normalize_quantity(raw_quantity, raw_unit, _ALL_UNIT_FACTORS)


def _normalize_quantity(
    raw_quantity: str, raw_unit: str, factors: dict[str, tuple[Decimal, str]]
) -> tuple[Decimal | None, str | None]:
    quantity = _quantity_decimal(raw_quantity)
    factor = factors.get(raw_unit.strip().lower())
    if quantity is None or quantity == 0 or factor is None:
        return (None, None)
    divisor, unit = factor
    normalized = (quantity / divisor).quantize(SIZE_STEP, rounding=ROUND_HALF_UP)
    return (normalized, unit) if normalized != 0 else (None, None)


def _quantity_decimal(value: object) -> Decimal | None:
    """A finite non-negative quantity from a size expression, in `SIZE_STEP`."""
    if value is None:
        return None
    text = str(value).strip().replace("\xa0", "").replace(" ", "")
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation, ValueError:
        return None
    if not number.is_finite() or number < 0:
        return None
    return number.quantize(SIZE_STEP, rounding=ROUND_HALF_UP)


# --- promotional packs («N + M gratis») ------------------------------------------------------

_PROMO_NUM = r"(\d+(?:[.,]\d+)?)"
_PROMO_UNIT = r"(kg|g|gr|grs|ml|cl|l)"
_PROMO_UNIT_WORDS = r"(?:uds?|unds?|unid|unidades|uni|u)"
_PROMO_CONTAINERS = r"(?:latas|botellas|botellines|briks|bricks|botes)"
_PROMO_COUNT_NOUN = (
    rf"(?:{_PROMO_UNIT_WORDS}|{_PROMO_CONTAINERS}|dosis|pastillas|lavados|c[aá]psulas|rollos|"
    r"bolsitas|toallitas|pa[nñ]ales|compresas|salvaslips|protegeslips|bayetas|piezas|sobres)"
)
#: «330+70 ml», «200 + 10 ml», «440 +10 ml», «150 g + 20 g gratis»: both parts measured;
#: without a first unit, «45+ 50 ml» (no space before «+», space after) stays an age, not a gift.
_PROMO_MEASURE = re.compile(
    rf"\b{_PROMO_NUM}\s*{_PROMO_UNIT}\s*\+\s*{_PROMO_NUM}\s*{_PROMO_UNIT}\b"
    rf"|\b{_PROMO_NUM}\s*\+\s*{_PROMO_NUM}\s*{_PROMO_UNIT}\b"
)
#: «2 x 192 gr + 145 g»: the second part is added to the whole pack.
_PROMO_TIMES_BEFORE = re.compile(r"\b(\d+)\s*x\s*$")
#: «250 g + 10% gratis», «650+20% ml».
_PROMO_PERCENT = re.compile(
    rf"\b{_PROMO_NUM}\s*{_PROMO_UNIT}\s*\+\s*(\d+)\s*%"
    rf"|\b{_PROMO_NUM}\s*\+\s*(\d+)\s*%\s*{_PROMO_UNIT}\b"
)
#: «4 x 85 g + 2 gratis»: more units of the same size.
_PROMO_MULTIPACK = re.compile(
    rf"\b(\d+)\s*x\s*{_PROMO_NUM}\s*{_PROMO_UNIT}\s*\+\s*(\d+)\s*"
    rf"(?:(?:{_PROMO_COUNT_NOUN}|sobre)\b\.?\s*)?gratis\b"
)
_GIFT_SIZE = re.compile(rf"\s*{_PROMO_NUM}\s*{_PROMO_UNIT}\b")


def _multipack_with_gift(text: str) -> tuple[tuple[Decimal, str, int], int] | None:
    """Keep the piece count even when the free item has a different weight."""
    match = _PROMO_MULTIPACK.search(text)
    if not match:
        return None
    count, each, each_unit, extra = match.groups()
    amount, unit = _normalized_size(each, each_unit)
    if not amount or not unit or not int(count) or not int(extra):
        return None
    pieces = int(count) + int(extra)
    if gift := _GIFT_SIZE.match(text, match.end()):
        bonus, bonus_unit = _normalized_size(*gift.groups())
        if not bonus or bonus_unit != unit:
            return None
        if bonus != amount:
            total = amount * int(count) + bonus * int(extra)
            return (total, unit, 1), pieces
    return (amount, unit, pieces), pieces


def differing_gift_weight(
    name: str, unit: str, stored_pieces: int
) -> tuple[Decimal, str, int] | None:
    """Reweigh a pack only when it already counted all the pieces, including the gift."""
    gift = _multipack_with_gift(unicodedata.normalize("NFKC", name.lower()))
    if gift and gift[1] == stored_pieces and gift[0][1:] == (unit, 1):
        return gift[0]
    return None


#: «30 uds + 30 uds gratis», «15+3 pastillas», «pack 18 + 6 latas gratis», «4+2 Rollos»: a
#: count after the second number (or «gratis») says what is counted.
_PROMO_COUNT = re.compile(
    rf"\b(?P<a>\d+)\s*(?:(?P<na>{_PROMO_COUNT_NOUN})\b\.?)?\s*\+\s*(?P<b>\d+)\s*"
    rf"(?:(?P<nb>{_PROMO_COUNT_NOUN})\b\.?\s*(?:gratis\b)?|gratis\b)"
)
#: «Lote 2 + 1 und.» and «90 ml 3+1 gratis»: the free units are whole items of the size
#: printed.
_PROMO_WHOLE_BEFORE = re.compile(rf"(?:\blote|{_PROMO_NUM}\s*{_PROMO_UNIT}\.?)\s*$")
#: «talla 4 + 2», «etapa 3 + 1 años»: the numbers grade the item.
_PROMO_GRADE = re.compile(r"\b(?:talla|etapa|edad|t\.|n[ºo°])\s*$")
#: Below this a measured «+» is a dose («4,50 g + 2,03 g collar»), not a gift.
_PROMO_LEAST = Decimal("0.01")


def _same_count(first: str | None, second: str | None) -> bool:
    """«16 u + 2 toallitas» counts two things; «30 uds + 30 uds» one."""
    if not first or not second:
        return True
    units = re.compile(rf"^{_PROMO_UNIT_WORDS}$")
    return bool(units.match(first) and units.match(second)) or first[:4] == second[:4]


# Some adapters supply a single unit even when the name specifies the whole pack.
# Bare "N uds Q g" normally states the TOTAL. Require a per-piece marker for weight.
_PORTIONS = re.compile(
    r"\b(?:bolsitas\s+(\d{1,2})\s+u|(\d{1,2})\s+(?:pastillas\s+x|porciones\s+de))"
    r"\s*(\d+(?:[.,]\d+)?)\s*g\b",
    re.I,
)
_DRINK_PACK = re.compile(
    r"\b(?:(?:frigo)?pack[ -](?:de )?|(?:bebida de té|zumo de frutas)\b[^\d+]*"
    r"|\bcervezas?\b[^\d+]*)"
    r"(\d{1,2})\s+(?:un\s+x|uds,\s*de|latas|bot\.\s*x|uds\.?)\s*"
    r"(\d+(?:[.,]\d+)?)\s*(ml|cl)\b",
    re.I,
)
_DRINK_TAIL = re.compile(
    r"\b(?:lata\s+)?(\d+(?:[.,]\d+)?)\s*(ml|cl)\.?\s*(?:pack-|x\s*)"
    r"(\d{1,2})\s*unds\b",
    re.I,
)
_PROTEIN_CLAIM = re.compile(
    r"\bproteínas?\s*\((\d+(?:[.,]\d+)?)\s*g\)\s*(\d+(?:[.,]\d+)?)\s*g\.?\s*$", re.I
)
_GRAM_DECIMAL = re.compile(r"\b(\d{2,3}), (\d)g\.?\s*$", re.I)


def whole_pack_size(
    name: str, size: tuple[Decimal | None, str | None, int]
) -> tuple[Decimal, str, int] | None:
    """Apply the same whole-pack corrections to an observation and to independent title evidence."""
    return labelled_size(name, size) or counted_pack_size(name, size) or promo_pack_size(name, size)


def labelled_size(
    name: str, size: tuple[Decimal | None, str | None, int]
) -> tuple[Decimal, str, int] | None:
    """Repair a single misread measure, never a conflicting, composite or already totalled size."""
    quantity, unit, pack = size
    if not name or pack != 1 or quantity is None or unit not in ("kg", "l") or "+" in name:
        return None
    if unit == "kg":
        claim = _PROTEIN_CLAIM.search(name)
        if claim and not _MEASURE.search(name[: claim.start()]):
            weight, _ = _normalized_new_size(claim[2], "g")
            if quantity == _normalized_new_size(claim[1], "g")[0] and weight and weight > quantity:
                return weight, unit, 1
        decimal = _GRAM_DECIMAL.search(name)
        if (
            decimal
            and quantity == Decimal(decimal[2]) / 1000
            and not _MEASURE.search(name[: decimal.start()])
        ):
            return Decimal(f"{decimal[1]}.{decimal[2]}") / 1000, unit, 1
    if len(_MEASURE.findall(name)) != 1:
        return None
    reading = None
    if unit == "kg" and (portion := _PORTIONS.search(name)):
        # Stock cubes often print the entire box weight after "N pastillas x".
        if portion[2] and not re.search(r"\b(?:mantequilla|pasta almendra)\b", name, re.I):
            return None
        reading = _sized_pack(portion[3], "g", portion[1] or portion[2])
    elif unit == "l":
        if (drink := _DRINK_PACK.search(name)) and re.search(
            r"\b(?:bebida de té|zumo de frutas|cervezas?|latas|bot\.|un\s+x)", name, re.I
        ):
            reading = _sized_pack(drink[2], drink[3], drink[1])
        elif case := re.search(
            r"\bcaja de (\d{1,2}) botellas? de vino\b[^\d]+75\s*cl\.?$", name, re.I
        ):
            reading = _sized_pack("75", "cl", case[1])
        elif tail := _DRINK_TAIL.search(name):
            reading = _sized_pack(tail[1], tail[2], tail[3])
    return reading if reading and reading[:2] == size[:2] else None


_COUNTED_PACK = re.compile(
    r"(?<![\w.,])(?P<outer>\d{1,2})\s+(?:paquetes|unidades|uds\.?)\s+de\s+"
    r"(?P<inner>\d{1,3})\s*(?:unidades|uds?|lavados|dosis|toallitas|pastillas|cápsulas)\b",
    re.IGNORECASE,
)


def counted_pack_size(
    name: str, size: tuple[Decimal | None, str | None, int]
) -> tuple[Decimal, str, int] | None:
    """Recover both counts in «2 paquetes de 50 ud» when the source kept only one."""
    quantity, unit, pack = size
    if unit != "ud" or pack != 1 or not name or "+" in name:
        return None
    match = _COUNTED_PACK.search(name)
    if not match or _MEASURED.search(name):
        return None
    # Do not combine different sizes or count a total that is already explicit.
    rest = name[: match.start()] + " " + name[match.end() :]
    if _COUNTED.search(rest) or _COUNTED_PACK.search(rest):
        return None
    outer, inner = int(match["outer"]), int(match["inner"])
    if min(outer, inner) < 2 or quantity not in (outer, inner):
        return None
    return Decimal(inner), "ud", outer


def promo_pack_size(
    name: str, size: tuple[Decimal | None, str | None, int]
) -> tuple[Decimal, str, int] | None:
    """The whole contents of a pack sold with free units or extra content, from its name.

    The price pays for all of it, so a «30 + 30» pack is 60 tablets, not 30 (as Gadis and Lupa
    stored them) nor 3 (Froiz kept the «+3» of «15+3»). `size` is the size read so far, as
    (`quantity`, `unit`, `pack_count`): free units of an item measured by weight or volume add
    to the pack only when they are cans or bottles of the size printed («18 + 6 latas»); an ice
    cream box «3 + 1 gratis 384 g» already prints the whole weight. Returns None when the name
    prints no such pack.
    """
    if not isinstance(name, str):
        return None
    quantity, unit, _pack = size
    text = unicodedata.normalize("NFKC", name.lower())
    if gift := _multipack_with_gift(text):
        return gift[0]
    if match := _PROMO_PERCENT.search(text):
        groups = match.groups()
        amount_text, amount_unit, percent = (
            (groups[0], groups[1], groups[2]) if groups[0] else (groups[3], groups[5], groups[4])
        )
        amount, normalized = _normalized_size(amount_text, amount_unit)
        if amount is not None and normalized is not None:
            whole = amount * (100 + int(percent)) / 100
            return (whole.quantize(SIZE_STEP, rounding=ROUND_HALF_UP), normalized, 1)
    for match in _PROMO_MEASURE.finditer(text):
        groups = match.groups()
        if groups[0]:
            first, first_unit, second, second_unit = groups[0], groups[1], groups[2], groups[3]
        else:
            plus = text.index("+", match.start())
            if (
                plus > 0
                and text[plus - 1] != " "
                and plus + 1 < len(text)
                and text[plus + 1] == " "
            ):
                continue  # «45+ 50 ml»: an age or a grade, not extra content
            if _PROMO_GRADE.search(text[: match.start()]):
                continue
            first, second, second_unit = groups[4], groups[5], groups[6]
            first_unit = second_unit
        one, unit_one = _normalized_size(first, first_unit)
        two, unit_two = _normalized_size(second, second_unit)
        if one is not None and two is not None and unit_one == unit_two and unit_one:
            if times := _PROMO_TIMES_BEFORE.search(text[: match.start()]):
                one *= int(times.group(1))
            if one + two >= _PROMO_LEAST:
                return (one + two, unit_one, 1)
    for match in _PROMO_COUNT.finditer(text):
        plus = text.index("+", match.start())
        if text[plus - 1] != " " and text[plus + 1] == " ":
            continue  # «talla 5+ 40 pañales», «45+ 50 ml»: an age or a size, not a gift
        if _PROMO_GRADE.search(text[: match.start()]):
            continue
        if not _same_count(match["na"], match["nb"]):
            continue
        total = int(match["a"]) + int(match["b"])
        if not 1 < total <= 500:
            continue
        if unit in (None, "ud"):
            return (Decimal(total), "ud", 1)
        containers = re.compile(rf"^{_PROMO_CONTAINERS}$")
        units = re.compile(rf"^{_PROMO_UNIT_WORDS}$")
        if quantity is not None and (
            any(noun and containers.match(noun) for noun in (match["na"], match["nb"]))
            or (
                # «12+4 pastillas» of a 160 g box are cubes in it, not more boxes.
                all(not noun or units.match(noun) for noun in (match["na"], match["nb"]))
                and _PROMO_WHOLE_BEFORE.search(text[: match.start()])
            )
        ):
            return (quantity, unit, total)
        return None
    return None
