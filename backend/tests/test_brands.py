"""Brand terms against product names: apart, together or hyphenated, never split."""

from smart_basket.brands import brand_parts, contains_brand, matches_brand


def test_hyphenated_words_split_into_parts() -> None:
    assert brand_parts("Tónica FEVER-TREE 20 cl") == ("tonica", "fever", "tree", "20", "cl")


def test_a_brand_matches_written_apart_together_or_hyphenated() -> None:
    term = brand_parts("El Pozo")
    for name in ("Lomo EL POZO", "Lomo ELPOZO bandeja", "Lomo El-Pozo"):
        assert contains_brand(brand_parts(name), term), name


def test_a_one_word_brand_is_never_split() -> None:
    assert not contains_brand(brand_parts("Jamón de la casa"), brand_parts("Lacasa"))
    assert contains_brand(brand_parts("Turrón LACASA"), brand_parts("Lacasa"))


def test_a_brand_needs_its_whole_spelling() -> None:
    assert not contains_brand(brand_parts("Elpozuelo"), brand_parts("El Pozo"))
    assert not contains_brand(brand_parts("Tónica Fever"), brand_parts("Fever Tree"))


def test_matches_brand_takes_any_term() -> None:
    assert matches_brand("Tónica Premium Indian FEVER-TREE", ["fever tree"])
    assert matches_brand("Bebida de zumo CAPRI-SUN multifrutas", ["capri sun"])
    assert not matches_brand("Zumo de naranja", ["capri sun"])
