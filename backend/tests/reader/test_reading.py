"""What the reader asks the model and what it keeps of the answers, without a database."""

from dataclasses import replace
from decimal import Decimal

import pytest

from smart_basket.llm import LLMError
from smart_basket.reader.reading import (
    CLOSE,
    EXPECTED,
    OTHER,
    OTHER_BRAND,
    VERSION,
    Article,
    Must,
    about_to_buy,
    agreed,
    as_labelled,
    check,
    judge,
    names_a_thing,
    of_the_brand,
    off_the_shelf,
    read_lines,
    settled,
    told_by_labels,
    without_the_unasked,
)
from smart_basket.reader.service import _size_written, _without_the_amount
from smart_basket.reader.shelves import Look, ShelfProduct, Shelves


class Model:
    name = "fake"

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def generate_json(self, system, user, schema):
        self.asked.append(user)
        return self.answer


def product(product_id, name, *, chain=1, shelf="Galletas", article=None, size="1 kg", **more):
    return ShelfProduct(
        product_id=product_id,
        chain_id=chain,
        name=name,
        size=size,
        canonical_id=more.get("canonical", product_id),
        article=article or name,
        category_id=more.get("category", 1),
        shelf=shelf,
        rank=more.get("rank", 0),
        price=Decimal("1.00"),
        unit_price=more.get("unit_price", 1.0),
    )


def raw(line, text, **more):
    return {
        "line": line,
        "text": text,
        "means": "",
        "names": [],
        "says": "nothing",
        "amount": 1,
        "unit": "ud",
        "each_g": 0,
        "brand": None,
        "open": False,
        **more,
    }


def test_every_article_of_a_line_is_read_with_its_amount() -> None:
    model = Model(
        {
            "articles": [
                raw(2, "aguacates", says="pieces", amount=3, each_g=200),
                raw(1, "lechuga"),
                raw(1, "tomates", says="measure", amount=1, unit="kg", each_g=100),
                raw(7, "una línea que nadie escribió"),
                raw(2, "  "),
            ]
        }
    )

    read = read_lines(model, {1: "lechuga y 1 kg de tomates", 2: "3 aguacates"})

    assert [(a.line, a.text, a.quantity, a.unit, a.piece) for a in read] == [
        (1, "lechuga", None, "ud", None),
        # A weight already says how much: the pieces do not count.
        (1, "tomates", Decimal(1), "kg", None),
        (2, "aguacates", Decimal(3), "ud", Decimal("0.2")),
    ]


@pytest.mark.parametrize(
    ("said", "read"),
    [
        ({"says": "nothing", "amount": 1}, (None, "ud", None)),
        ({"says": "packs", "amount": 2, "each_g": 400}, (Decimal(2), "ud", None)),
        # Paper cups are pieces, but nobody weighs them.
        ({"says": "pieces", "amount": 50}, (Decimal(50), "ud", Decimal(0))),
        ({"says": "people", "amount": 8, "each_g": 250}, (Decimal(8), "ud", Decimal("0.25"))),
        ({"says": "people", "amount": 8}, (None, "ud", None)),
        ({"says": "measure", "amount": 10, "unit": "l"}, (Decimal(10), "l", None)),
        # A measure without its unit, a negative amount and an unknown way say nothing.
        ({"says": "measure", "amount": 10}, (None, "ud", None)),
        ({"says": "pieces", "amount": -2}, (None, "ud", None)),
        ({"says": "algo", "amount": 2}, (None, "ud", None)),
    ],
)
def test_how_much_a_line_asks_for(said, read) -> None:
    (article,) = read_lines(Model({"articles": [raw(1, "algo", **said)]}), {1: "algo de 10 l"})

    assert (article.quantity, article.unit, article.piece) == read


def test_an_answer_without_articles_is_an_error() -> None:
    with pytest.raises(LLMError):
        read_lines(Model({"articles": "ninguno"}), {1: "arroz"})


def test_each_product_gets_the_mark_of_its_number() -> None:
    shown = [product(10, "B galletas"), product(20, "A galletas"), product(30, "C galletas")]
    model = Model({"marks": "1A, 2: b; 3-N 9A"})

    marks = judge(model, "galletas", "", shown)

    # Numbered by shelf and name, whatever order they came in.
    assert marks == {20: EXPECTED, 10: VERSION, 30: OTHER}


def test_a_judge_that_skips_most_products_is_an_error() -> None:
    shown = [product(n, f"Galletas {n}") for n in range(1, 6)]

    with pytest.raises(LLMError):
        judge(Model({"marks": "1A 2A"}), "galletas", "", shown)


def test_a_product_that_does_not_say_gluten_free_is_never_bought_for_a_coeliac() -> None:
    shown = [
        product(1, "Galletas"),
        product(2, "Galletas s/gl"),
        product(3, "Galletas X", article="Galletas sin gluten"),
    ]

    marks = judge(Model({"marks": "1A 2A 3A"}), "galletas sin gluten", "", shown)

    assert marks == {1: OTHER, 2: EXPECTED, 3: EXPECTED}


def test_another_brand_only_serves_when_nobody_sells_the_one_named() -> None:
    assert settled({1: EXPECTED, 2: OTHER_BRAND}) == {1: EXPECTED, 2: OTHER}
    assert settled({1: OTHER, 2: OTHER_BRAND}) == {1: OTHER, 2: CLOSE}


def test_an_allergen_the_label_does_not_rule_out_is_told_to_the_shopper() -> None:
    shown = [product(1, "Galletas María"), product(2, "Galletas sin frutos secos")]

    marks = judge(Model({"marks": "1A 2A"}), "galletas sin frutos secos", "", shown)

    assert marks == {1: CLOSE, 2: EXPECTED}


def test_the_same_article_has_the_same_mark_in_every_shop() -> None:
    shown = [
        product(n, "Cola zero zero 2 l", chain=n, canonical=5, size="2 l") for n in range(1, 5)
    ] + [product(9, "Cola zero zero pack", canonical=5, size="4 l en 2")]
    marks = {1: VERSION, 2: VERSION, 3: EXPECTED, 4: VERSION, 9: CLOSE}

    assert agreed(marks, "cola zero", shown) == {
        1: VERSION,
        2: VERSION,
        3: VERSION,
        4: VERSION,
        9: CLOSE,
    }


def test_the_brand_the_line_names_keeps_its_own_mark() -> None:
    shown = [product(1, "Crema de cacao Nutella", canonical=5)] + [
        product(n, "Crema de cacao", chain=n, canonical=5) for n in (2, 3, 4)
    ]
    marks = {1: EXPECTED, 2: OTHER, 3: OTHER, 4: OTHER}

    assert agreed(marks, "nutella", shown) == marks


def test_the_shelves_are_searched_by_every_name_of_the_article() -> None:
    shelves = Shelves(
        [
            product(1, "Rodillo quitapelusas", shelf="Limpieza de la ropa"),
            product(2, "Rodillo de cocina", shelf="Menaje", unit_price=0.5),
            product(3, "Leche entera", shelf="Leche"),
        ]
    )

    around = shelves.around(["rodillo quitapelos", "rodillo quitapelusas"]).products

    assert around[0].product_id == 1
    assert 3 not in {p.product_id for p in around}


def test_nothing_is_shown_for_what_no_shop_sells() -> None:
    shelves = Shelves([product(n, f"Queso {n} de cabra") for n in range(1, 30)])

    assert shelves.around(["transportín homologado de avión"]) == Look([])


def test_one_type_does_not_hide_the_others() -> None:
    juices = [
        product(n, f"Zumo de naranja {n}", shelf="Zumos", category=1, unit_price=0.1)
        for n in range(1, 30)
    ]
    others = [product(n, f"Leche {n}", shelf="Leche", category=3) for n in range(100, 300)]
    orange = product(99, "Naranja de mesa", shelf="Naranjas", category=2)
    shelves = Shelves([*juices, *others, orange])

    assert 99 in {p.product_id for p in shelves.around(["naranjas para zumo"]).products}


def test_the_judge_is_told_that_the_count_is_not_its_job() -> None:
    model = Model({"marks": "1A 2A"})
    shown = [product(1, "Cola lata"), product(2, "Cola 24 latas")]

    judge(model, "24 latas de cola", "", shown, counts=True)
    judge(model, "cola", "", shown)

    counted, plain = (asked for asked in model.asked)
    assert "CANTIDAD:" in counted
    assert "CANTIDAD:" not in plain


def test_a_line_carries_what_the_catalog_calls_its_word() -> None:
    model = Model({"articles": []})
    read_lines(model, {1: "petisuis", 2: "pan"}, {1: "petisuis = Petit suisse"})

    assert model.asked == ["1. petisuis || petisuis = Petit suisse\n2. pan"]


def test_the_brand_of_the_line_and_the_size_it_counts_go_first() -> None:
    others = [
        product(n, "Lavavajillas a mano", article=f"L{n}", unit_price=0.1) for n in range(1, 9)
    ]
    shelves = Shelves([*others, product(50, "Vajillas Fairy ultra", unit_price=5.0)])
    names = ["fairy", "Lavavajillas a mano"]

    assert 50 not in {p.product_id for p in shelves.around(names).products}
    assert shelves.around(names, brand="Fairy").products[0].product_id == 50


@pytest.mark.parametrize(
    ("line", "amount", "unit", "read"),
    [
        ("vino tinto, garrafa", 5, "l", (None, "ud", None)),
        ("vino, garrafa de 5 l", 5, "l", (Decimal(5), "l", None)),
        ("medio kilo de fresas", 500, "g", (Decimal(500), "g", None)),
    ],
)
def test_a_measure_nobody_wrote_is_not_an_amount(line, amount, unit, read) -> None:
    said = raw(1, line, says="measure", amount=amount, unit=unit)
    (article,) = read_lines(Model({"articles": [said]}), {1: line})

    assert (article.quantity, article.unit, article.piece) == read


def test_the_amount_is_not_a_word_to_look_for() -> None:
    sugar = Article(1, "azúcar 3 kg", "", (), Decimal(3), "kg")

    assert _without_the_amount(sugar, ["azúcar 3 kg", "Azúcar blanco 3 kg"]) == [
        "azúcar",
        "Azúcar blanco",
    ]
    assert _without_the_amount(Article(1, "pañales 3 kg", "", ()), ["pañales 3 kg"]) == [
        "pañales 3 kg"
    ]


def test_the_size_a_line_writes_is_looked_for_as_a_size() -> None:
    oil = Article(1, "aceite de girasol 5L x2", "", (), Decimal(10), "l")
    assert _size_written(oil, "aceite de girasol 5L x2") == 5
    assert _size_written(replace(oil, unit="ud"), "bolsas de 30 l") is None


def test_some_of_the_size_of_the_line_are_always_shown() -> None:
    small = [
        replace(product(n, "Agua sin gas", article=f"a{n}"), net=1.0, each=1.0) for n in range(1, 9)
    ]
    carafe = replace(product(50, "Agua sin gas", article="b", unit_price=9.0), net=5.0, each=5.0)
    shelves = Shelves([*small, carafe])

    def shown(**more):
        return {p.product_id for p in shelves.around(["agua sin gas"], **more).products}

    assert 50 not in shown()
    assert shown(size=5.0) == shown() | {50}
    assert shown(piece=Decimal("4.5")) == shown() | {50}


@pytest.mark.parametrize(
    ("line", "plain", "said"),
    [
        ("caldo de verduras bajo en sal", "Caldo de verduras", "Caldo de verduras bajo en sal"),
        ("natillas 0% de vainilla", "Natillas de vainilla", "Natillas de vainilla 0% azúcares"),
        ("gelatina sin azúcar", "Gelatina de fresa", "Gelatina zero"),
        ("crema sin perfume", "Crema corporal", "Crema corporal sin perfume"),
    ],
)
def test_what_a_line_leaves_out_is_the_closest_thing_while_the_label_does_not_say_it(
    line: str, plain: str, said: str
) -> None:
    shown = [product(1, plain), product(2, said, article="otro")]
    marks = judge(Model({"marks": "1A 2A"}), line, "", shown)
    assert sorted(marks.items()) == [(1, CLOSE), (2, EXPECTED)]


def test_cans_are_not_bottles_without_saying_so() -> None:
    shown = [
        product(1, "Cerveza Mahou botella 25 cl"),
        product(2, "Cerveza Mahou lata 33 cl", article="b"),
        product(3, "Cerveza Mahou 33 cl", article="c"),
    ]
    marks = judge(Model({"marks": "1A 2A 3A"}), "mahou 24 latas", "", shown)
    assert marks[1] == CLOSE
    assert marks[2] == marks[3] == EXPECTED


def test_a_shop_with_nothing_good_is_looked_at_on_the_shelf_of_the_others() -> None:
    strip = replace(product(1, "Regleta de 4 tomas", article="Regleta"), chain_id=1, category_id=7)
    hidden = replace(product(2, "Base múltiple", article="Regleta"), chain_id=2, category_id=7)
    cider = replace(product(3, "Cider Ladrón", article="Sidra"), chain_id=2, category_id=9)
    shelves = Shelves([strip, hidden, cider])

    more = shelves.on_shelves({7}, {2}, ["ladrón de enchufes", "regleta"], {1, 3})

    assert [p.product_id for p in more] == [2]
    assert shelves.on_shelves({7}, {2}, ["regleta"], {1, 2, 3}) == []


def test_a_label_says_what_a_line_has_to_have_in_any_of_its_ways() -> None:
    must = Must("con cierre fácil", ("cierre facil", "autocierre"))

    assert must.met_by("Bolsas de basura con Autocierre 30 L")
    assert must.met_by("Bolsas cierre-fácil")
    assert not must.met_by("Bolsas de basura 30 L")
    # Not in the middle of another word.
    assert not Must("sin sal", ("sal",)).met_by("Tortitas universal")


def test_without_what_it_has_to_have_a_product_is_the_closest_thing() -> None:
    sushi = product(1, "Arroz sushi")
    brown = product(2, "Arroz integral")
    marks = as_labelled(
        {1: EXPECTED, 2: VERSION}, (Must("para sushi", ("sushi",)),), [sushi, brown]
    )

    assert marks == {1: EXPECTED, 2: CLOSE}


def test_the_musts_of_a_line_are_read_folded() -> None:
    lines = Model(
        {"articles": [raw(1, "crema", musts=[{"says": "para el acné", "labels": ["Acné", ""]}, 3])]}
    )

    assert read_lines(lines, {1: "crema para el acné"})[0].musts == (
        Must("para el acné", ("acne",)),
    )


def test_two_articles_with_the_text_of_the_line_are_told_apart() -> None:
    line = "platos de cartón y vasos"
    lines = Model({"articles": [raw(1, line, names=["Platos"]), raw(1, line, names=["Platos"])]})

    assert [article.text for article in read_lines(lines, {1: line})] == [
        "platos de cartón",
        "vasos",
    ]


def test_an_article_said_twice_is_bought_once() -> None:
    lines = Model({"articles": [raw(1, "pan de molde"), raw(1, "pan de molde")]})

    assert len(read_lines(lines, {1: "pan de molde"})) == 1


@pytest.mark.parametrize("says", ["2,7 kg", "el más grande", "en brik", "1 ración", "barato"])
def test_how_much_and_in_what_is_not_for_the_label(says) -> None:
    lines = Model({"articles": [raw(1, "cacao", musts=[{"says": says, "labels": ["x"]}])]})

    assert read_lines(lines, {1: "cacao"})[0].musts == ()


@pytest.mark.parametrize("says", ["nº 9", "factor 50", "85", "talla M", "en rodajas", "0%"])
def test_a_number_that_says_which_is_for_the_label(says) -> None:
    lines = Model({"articles": [raw(1, "vela", musts=[{"says": says, "labels": ["x"]}])]})

    assert [must.says for must in read_lines(lines, {1: "vela"})[0].musts] == [says]


def test_what_no_label_says_is_missing_from_none() -> None:
    grill = Must("para la parrilla", ("parrilla",))
    rennet = Must("sin cuajo animal", ("cuajo vegetal",))
    sushi = Must("para sushi", ("sushi",))
    brand = Must("Relec", ("relec",))
    article = Article(1, "x", "", (), brand="Relec", musts=(grill, rennet, sushi, brand))
    shown = [
        product(1, "Arroz sushi", chain=1),
        product(2, "Arroz para sushi", chain=2),
        product(3, "Arroz para parrilla", chain=1),
        product(4, "Salsa para parrilla", chain=2),
    ]
    marks = {1: EXPECTED, 2: VERSION, 3: EXPECTED, 4: OTHER}

    # One shop says «parrilla» of a good product, and the other says it of a sauce.
    assert told_by_labels(article, marks, shown) == (rennet, sushi, brand)


def test_what_does_not_say_the_brand_is_of_another() -> None:
    shown = [
        product(1, "Crema de manos concentrada Neutrogena 50 ml"),
        product(2, "Crema de manos con aloe"),
        product(3, "Jamón"),
    ]
    marks = {1: EXPECTED, 2: VERSION, 3: OTHER}

    assert of_the_brand(marks, "Neutrogena", shown) == {1: EXPECTED, 2: OTHER_BRAND, 3: OTHER}
    assert of_the_brand(marks, None, shown) == marks


@pytest.mark.parametrize(
    ("brand", "name"),
    [
        ("ColaCao", "Cacao soluble COLA CAO Original"),
        ("KH7", "Quitagrasas KH-7 780 ml"),
        ("Mahou 5 Estrellas", "Cerveza especial Mahou"),
        ("La Casera", "Gaseosa casera"),
    ],
)
def test_a_brand_is_written_in_several_ways(brand, name) -> None:
    assert of_the_brand({1: EXPECTED}, brand, [product(1, name)]) == {1: EXPECTED}


def test_nobody_gets_a_beer_without_alcohol_unasked() -> None:
    shown = [
        replace(product(1, "Cerveza Estrella Galicia lata"), shelf="Cerveza"),
        replace(product(2, "Cerveza 0,0 tostada"), shelf="Cerveza tostada"),
        replace(product(3, "Desodorante roll on sin alcohol"), shelf="Desodorante"),
        replace(product(4, "Café molido descafeinado"), shelf="Café"),
        replace(product(5, "Cacao soluble 0% azúcares"), shelf="Cacao"),
    ]
    marks = dict.fromkeys((1, 2, 3, 4, 5), EXPECTED)

    assert without_the_unasked(marks, ["algo"], shown) == {
        1: EXPECTED,
        2: OTHER,
        3: EXPECTED,
        4: OTHER,
        5: VERSION,
    }
    # The line, or how it was understood, asks for it.
    asked = ["cerveza para el conductor", "cerveza sin alcohol", "descafeinado", "0% azúcar"]
    assert without_the_unasked(marks, asked, shown) == marks


def test_a_version_stands_where_some_shop_has_the_thing() -> None:
    shown = [
        product(1, "San Jacobos", chain=1, category=7),
        product(2, "Sanjacobos de jamón", chain=2, category=7),
        product(3, "San Jacobos", chain=3, category=7),
        product(4, "Croquetas de jamón", chain=4, category=8),
        product(5, "San Jacobos de pavo", chain=5, category=7),
    ]
    marks = {1: EXPECTED, 2: EXPECTED, 3: EXPECTED, 4: VERSION, 5: VERSION}

    assert off_the_shelf(marks, shown) == {**marks, 4: CLOSE}
    # Two shops do not say where a thing stands.
    assert off_the_shelf({**marks, 3: VERSION}, shown) == {**marks, 3: VERSION}


def test_an_article_does_not_keep_the_words_of_the_other() -> None:
    line = "taco de jamón y algo de picar"
    names = ["taco de jamón", "patatas fritas de bolsa"]
    model = Model(
        {
            "articles": [
                {**raw(1, line), "names": names, "means": "jamón y patatas"},
                {**raw(1, "algo de picar"), "names": ["patatas fritas"]},
            ]
        }
    )

    ham, snack = read_lines(model, {1: line})

    assert (ham.text, ham.names, ham.means) == ("taco de jamón", ("taco de jamón",), "")
    assert snack.text == "algo de picar"


def test_one_shop_is_enough_to_say_how_a_thing_is() -> None:
    pads = Must("postparto", ("postparto", "post parto"))
    article = Article(1, "compresas postparto", "", (), musts=(pads,))
    shown = [product(1, "Posparto compresas", chain=1), product(2, "Compresas maxi", chain=2)]
    marks = {1: EXPECTED, 2: VERSION}

    assert told_by_labels(article, marks, shown) == (pads,)
    assert as_labelled(marks, (pads,), shown) == {1: EXPECTED, 2: CLOSE}
    assert not Must("x", ("postre",)).met_by("Pasta")


@pytest.mark.parametrize(
    ("line", "names", "says"),
    [
        ("Mi champú", ("champú", "champú uso diario"), True),
        ("algo de fruta ya cortada", ("fruta cortada",), True),
        ("helado, algo que les guste a los críos", ("helado infantil", "polos"), True),
        ("algo de picar", ("algo de picar", "patatas fritas", "snacks para picar"), False),
        ("cosas para la merienda", (), False),
    ],
)
def test_a_line_that_names_the_thing_is_not_too_open(line, names, says) -> None:
    assert names_a_thing(Article(1, line, "", names, is_open=True)) is says


def test_a_brand_behind_de_las_de_is_no_use() -> None:
    litoral = Must("de las de litoral", ("litoral",))
    article = Article(1, "lentejas de lata de las de litoral", "", (), musts=(litoral,))
    shown = [product(1, "Lenteja Litoral", chain=1), product(2, "Lentejas cocidas", chain=2)]

    assert told_by_labels(article, {1: EXPECTED, 2: EXPECTED}, shown) == (litoral,)


@pytest.mark.parametrize("says", ["que sea vegano", "halal", "ecológicas"])
def test_a_diet_that_no_label_says_is_missing_from_all(says) -> None:
    demand = Must(says, ("x",))
    article = Article(1, "vino verdejo", "", (), musts=(demand,))

    assert told_by_labels(article, {1: EXPECTED}, [product(1, "Verdejo")]) == (demand,)


@pytest.mark.parametrize(
    ("line", "unit", "read"),
    [
        ("turrón del blando, 1.880 o El Lobo", "g", (None, "ud")),
        ("queso curado, media pieza", "kg", (None, "ud")),
        ("medio kilo de fresas", "kg", (Decimal("0.5"), "kg")),
        ("arroz 1kg", "kg", (Decimal("0.5"), "kg")),
    ],
)
def test_a_number_that_is_a_brand_or_half_a_piece_is_no_weight(line, unit, read) -> None:
    answer = {"articles": [raw(1, line, says="measure", amount=0.5, unit=unit)]}

    (article,) = read_lines(Model(answer), {1: line})

    assert (article.quantity, article.unit) == read
    assert article.large == ("media pieza" in line)


def test_what_is_said_of_the_other_article_is_not_said_of_this_one() -> None:
    both = "Platos y vasos desechables de plástico o cartón."
    line = "platos y vasos de usar y tirar"
    answer = {
        "articles": [
            raw(1, "Platos desechables", means=both),
            raw(1, "Vasos desechables", means="Vasos de un solo uso."),
        ]
    }

    plates, cups = read_lines(Model(answer), {1: line})

    assert (plates.means, cups.means) == ("", "Vasos de un solo uso.")


def test_what_is_about_to_be_bought_is_the_cheapest_of_the_best() -> None:
    products = [
        product(1, "Gaseosa", unit_price=0.4),
        product(2, "Gaseosa fina", unit_price=0.5),
        product(3, "Gaseosa cara", unit_price=0.9),
        product(4, "Refresco de limón", unit_price=0.1),
        product(5, "Agua con gas", chain=2, unit_price=0.1),
    ]
    marks = {1: EXPECTED, 2: EXPECTED, 3: EXPECTED, 4: VERSION, 5: CLOSE}

    # The last shop has only the closest thing, and the shopper is told so.
    assert {p.product_id for p in about_to_buy(marks, products)} == {1, 2}


def test_a_product_goes_back_when_its_number_and_its_name_agree() -> None:
    # By name: 1 the cola, 2 to 4 the lemonades.
    products = [
        product(1, "Gaseosa Dia"),
        product(2, "Gaseosa Froiz"),
        product(3, "Cola Dia"),
        product(4, "Gaseosa Lupa"),
    ]

    def returned(*named):
        answer = {"returned": [{"number": n, "product": p, "why": "es cola"} for n, p in named]}
        return check(Model(answer), "gaseosa", "", products)

    assert returned((1, "Cola Dia")) == {3}
    assert returned((2, "Cola Dia"), (9, "Cola Dia"), (1, "")) == set()
    # Sending most of them back is reading the line as another thing.
    assert returned((1, "Cola Dia"), (2, "Gaseosa Dia"), (3, "Gaseosa Froiz")) == set()


@pytest.mark.parametrize(
    ("line", "answered", "read"),
    [
        ("cola 2L, 4 botellas y 2 de ellas zero", (4, 2), [2, 2]),
        ("5 colas y 2 de ellas zero", (3, 2), [3, 2]),
        ("6 yogures, 2 de ellos de fresa", (2, 6), [2, 4]),
        ("4 colas y 2 aguas", (4, 2), [4, 2]),
    ],
)
def test_some_of_them_are_not_bought_twice(line, answered, read) -> None:
    first, second = (
        raw(1, name, says="packs", amount=n) for name, n in zip("ab", answered, strict=True)
    )

    articles = read_lines(Model({"articles": [first, second]}), {1: line})

    assert [article.quantity for article in articles] == read
