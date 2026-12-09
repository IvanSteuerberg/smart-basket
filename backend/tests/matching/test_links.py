"""The leaf-link candidate rule and the stored verdicts (decision 0030)."""

from __future__ import annotations

from smart_basket.matching.links import Canonical, Leaf, candidates, leaf_words, name_words, stem


def test_stem_drops_plural_and_gender():
    assert stem("congelados") == stem("congelada") == stem("congelado")
    assert stem("lonchas") == stem("loncha")
    assert stem("quesos") == stem("queso")
    assert stem("filetes") == stem("filete")
    assert stem("mejillones") == stem("mejillon")
    assert stem("nueces") == stem("nuez")


def test_a_leaf_proposes_its_words_unless_it_names_alternatives_or_one_word():
    assert leaf_words("Queso en lonchas") == name_words("queso lonchas")
    assert leaf_words("Queso curado y semicurado") is None
    assert leaf_words("Queso (otros)") is None
    assert leaf_words("Queso") is None


def test_candidates_are_canonicals_of_sibling_leaves_saying_every_word():
    leaves = [
        Leaf(1, "queso_lonchas", "Queso en lonchas", 10),
        Leaf(2, "queso_gouda", "Queso gouda", 10),
        Leaf(3, "queso_rallado", "Queso rallado", 10),
        Leaf(4, "jamon_lonchas", "Jamón en lonchas", 20),
    ]
    canonicals = [
        Canonical(100, "Queso en lonchas", 1, 5),
        Canonical(101, "Queso gouda en lonchas", 2, 3),
        Canonical(102, "Queso gouda", 2, 4),
        Canonical(103, "Queso rallado de mezcla", 3, 2),
        Canonical(104, "Queso en lonchas con jamón", 4, 1),
    ]
    found = {(c.canonical_id, c.to_key) for c in candidates(leaves, canonicals)}
    # Gouda slices are sliced cheese and gouda; the leaf of another parent is not a sibling, and
    # «Queso rallado» is empty of gouda.
    assert found == {(101, "queso_lonchas")}


def test_an_empty_leaf_proposes_nothing():
    leaves = [
        Leaf(1, "queso_lonchas", "Queso en lonchas", 10),
        Leaf(2, "queso_gouda", "Queso gouda", 10),
    ]
    assert candidates(leaves, [Canonical(101, "Queso gouda en lonchas", 2, 3)]) == []
