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


def test_the_catalog_brand_filter_reads_the_same_spellings() -> None:
    import re

    from smart_basket.api.products import _brand_pattern

    pattern = re.compile(_brand_pattern("el pozo"))
    for name in ("lomo el pozo", "lomo elpozo bandeja", "lomo el-pozo"):
        assert pattern.search(name), name
    assert not pattern.search("lomo elpozuelo")
    assert not re.search(_brand_pattern("lacasa"), "jamon de la casa")
    assert re.search(_brand_pattern("lay's"), "patatas lay s gourmet")
