"""The preprocessor lexicon built from the real packaged seed (decision 0014)."""

import importlib.util
import json
import os
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from smart_basket.preprocessor import InMemoryLexicon, Preprocessor
from smart_basket.seed import DEFAULT_DATA_DIR
from smart_basket.seed.loader import load_seed
from smart_basket.vocabulary import build_lexicon, export_lexicon
from smart_basket.vocabulary.build import hidden_category_ids

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")]

BENCH_DIR = Path(__file__).parents[3] / "experiments" / "llm-benchmark"


@pytest.fixture(scope="module")
def bench():
    if not (BENCH_DIR / "bench.py").exists():
        pytest.skip("experiments/llm-benchmark not available")
    spec = importlib.util.spec_from_file_location("bench", BENCH_DIR / "bench.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def lists():
    return json.loads((BENCH_DIR / "lists.json").read_text(encoding="utf-8"))


def test_one_generic_term_per_category_with_forms(session, lexicon):
    expected = session.execute(
        text("select count(*) from category where cardinality(forms) > 0")
    ).scalar_one()
    terms = lexicon.generic_terms()
    assert len(terms) == expected
    assert len({term.key for term in terms}) == len(terms)
    assert all(term.forms for term in terms)
    assert all(term.canonical_id is None for term in terms)

    by_key = {term.key: term for term in terms}
    pan = by_key["pan_molde"]
    assert pan.name == "Pan de molde"
    assert "pan de molde" in pan.forms
    assert pan.base_unit == "kg"
    assert pan.default_quantity == Decimal("0.45")
    assert pan.category == "panaderia"
    assert pan.vague is False

    leche = by_key["leche"]
    assert leche.base_unit == "l"
    assert leche.default_quantity == Decimal("1")
    assert leche.category == "lacteos_huevos"
    assert "leche semidesnatada" in leche.forms

    fruta = by_key["fruta"]
    assert fruta.vague is True
    assert fruta.category == "fruta_verdura"


def test_brands_and_variants_come_from_their_sources(session, lexicon):
    expected_brands = session.execute(text("select count(*) from brand")).scalar_one()
    variants = json.loads((DEFAULT_DATA_DIR / "variants_es.json").read_text(encoding="utf-8"))
    assert len(lexicon.brands()) == expected_brands
    assert len(lexicon.variants()) == len(variants["variants"])
    assert {v.key for v in lexicon.variants()} == {v["key"] for v in variants["variants"]}


def test_seed_brand_aliases_and_implies_reach_the_lexicon(session, lexicon):
    brands = {brand.name: brand for brand in lexicon.brands()}
    cocacola = brands["Coca-Cola"]
    assert cocacola.aliases == ("coca-cola", "coca cola", "cocacola", "coke")
    assert cocacola.implies == "refresco_cola"
    assert cocacola.is_private_label is False

    hacendado = brands["Hacendado"]
    assert hacendado.is_private_label is True
    assert hacendado.implies is None

    assert brands["Actimel"].implies == "bebida_lactobacilos"
    assert brands["Activia"].implies == "bifidus"
    # `match_name` false exports only the explicit aliases, never the bare name.
    assert brands["Dia"].aliases == ()
    assert brands["Gallo"].aliases == ("pastas gallo",)
    assert brands["Gallo"].implies is None


def test_a_category_removed_from_the_file_leaves_the_lexicon(session, tmp_path):
    data_dir = tmp_path / "seed"
    shutil.copytree(DEFAULT_DATA_DIR, data_dir)

    def without_platano(nodes: list[dict]) -> list[dict]:
        kept = []
        for node in nodes:
            if node["key"] == "platano":
                continue
            for named in ("options", "usual"):
                if named in node:
                    node[named] = [key for key in node[named] if key != "platano"]
            node["children"] = without_platano(node.get("children", []))
            kept.append(node)
        return kept

    path = data_dir / "taxonomy_es.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["categories"] = without_platano(data["categories"])
    path.write_text(json.dumps(data), encoding="utf-8")
    report = load_seed(session, data_dir)
    session.commit()

    assert "platano" in report.stale_categories
    forms = session.execute(text("select forms from category where key = 'platano'")).scalar_one()
    assert forms == []
    assert "platano" not in {term.key for term in build_lexicon(session).generic_terms()}


def test_an_emptied_category_gives_no_term_and_one_never_filled_keeps_it(session):
    assert {"uva", "pera"} <= {term.key for term in build_lexicon(session).generic_terms()}
    insert = text(
        "insert into canonical_product (category_id, name, variant_key, base_unit) "
        "select id, :name, '', base_unit from category where key = :key returning id"
    )
    try:
        # «Uva» holds a canonical with nothing on sale: its products may come back.
        grape = session.execute(insert, {"name": "Uva blanca", "key": "uva"}).scalar_one()
        assert "uva" in {term.key for term in build_lexicon(session).generic_terms()}
        # A merge takes it to «Manzana»: what «Uva» held lives in another category.
        apple = session.execute(insert, {"name": "Fruta", "key": "manzana"}).scalar_one()
        session.execute(
            text("update canonical_product set merged_into = :apple where id = :grape"),
            {"apple": apple, "grape": grape},
        )
        keys = {term.key for term in build_lexicon(session).generic_terms()}
        assert "uva" not in keys
        assert "manzana" in keys
        assert "pera" in keys  # it never held a canonical: the catalog may not be ingested yet
    finally:
        session.rollback()


def _agent_leaf(session, key: str, name: str, form: str) -> int:
    """A leaf beside «Pera» as the catalog agent adds them: a category and its proposal."""
    leaf = session.execute(
        text(
            "insert into category (parent_id, name, level, key, base_unit, forms) "
            "select parent_id, :name, level, :key, base_unit, array[:form] "
            "from category where key = 'pera' returning id"
        ),
        {"key": key, "name": name, "form": form},
    ).scalar_one()
    session.execute(
        text(
            "insert into category_closure (ancestor_id, descendant_id, depth) "
            "select ancestor_id, :leaf, depth from category_closure cc "
            "join category pera on pera.id = cc.descendant_id and pera.key = 'pera' "
            "where cc.depth > 0 union all select :leaf, :leaf, 0"
        ),
        {"leaf": leaf},
    )
    session.execute(
        text(
            "insert into catalog_leaf_proposal "
            "  (category_key, category_name, signals_json, product_ids_json) "
            "values (:key, :name, '{}', '[]')"
        ),
        {"key": key, "name": name},
    )
    return leaf


def test_a_leaf_the_agent_never_filled_gives_no_term(session):
    try:
        leaf = _agent_leaf(session, "peras_de_agua", "Peras de agua", "peras de agua")
        assert "peras_de_agua" not in {t.key for t in build_lexicon(session).generic_terms()}
        # A canonical with nothing on sale leaves it unfilled: a line would find nothing there.
        canonical = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:leaf, 'Pera de agua', '', 'kg') returning id"
            ),
            {"leaf": leaf},
        ).scalar_one()
        assert "peras_de_agua" not in {t.key for t in build_lexicon(session).generic_terms()}
        assert leaf in hidden_category_ids(session)
        # A product on sale makes it a leaf like any other.
        session.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method) "
                "select id, 'p-agua', 'Pera de agua', :canonical, 'rule' "
                "from chain order by id limit 1"
            ),
            {"canonical": canonical},
        )
        assert "peras_de_agua" in {t.key for t in build_lexicon(session).generic_terms()}
        assert leaf not in hidden_category_ids(session)
    finally:
        session.rollback()


def test_a_leaf_that_only_offers_linked_canonicals_keeps_its_term(session):
    # Decision 0030: a canonical of «Pera» listed under the agent's leaf is on sale there too.
    try:
        leaf = _agent_leaf(session, "peras_de_agua", "Peras de agua", "peras de agua")
        canonical = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "select id, 'Pera de agua', '', 'kg' from category where key = 'pera' "
                "returning id"
            )
        ).scalar_one()
        session.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method) "
                "select id, 'p-agua', 'Pera de agua', :canonical, 'rule' "
                "from chain order by id limit 1"
            ),
            {"canonical": canonical},
        )
        link = text(
            "insert into canonical_category_link (canonical_id, category_id, accepted, source, "
            "batch) values (:canonical, :leaf, :accepted, 'llm', 'test')"
        )
        session.execute(link, {"canonical": canonical, "leaf": leaf, "accepted": False})
        assert "peras_de_agua" not in {t.key for t in build_lexicon(session).generic_terms()}
        assert leaf in hidden_category_ids(session)
        session.execute(
            text("update canonical_category_link set accepted = true where category_id = :leaf"),
            {"leaf": leaf},
        )
        assert "peras_de_agua" in {t.key for t in build_lexicon(session).generic_terms()}
        assert leaf not in hidden_category_ids(session)
    finally:
        session.rollback()


def test_an_article_takes_its_name_from_the_shelf_that_had_it(session):
    """«Peras urracas», a word of «Pera», go to their own type once it sells."""

    def owners(form: str) -> set[str]:
        return {t.key for t in build_lexicon(session).generic_terms() if form in t.forms}

    try:
        session.execute(
            text("update category set forms = forms || '{peras urracas}'::text[] where key='pera'")
        )
        leaf = _agent_leaf(session, "pera_urraca", "Pera urraca", "pera urraca de lena")
        assert owners("peras urracas") == {"pera"}
        canonical = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:leaf, 'Pera urraca', '', 'kg') returning id"
            ),
            {"leaf": leaf},
        ).scalar_one()
        session.execute(
            text(
                "insert into chain_product (chain_id, chain_sku, name, canonical_id, match_method) "
                "select (select min(id) from chain), 'c-' || n, 'Pera urraca', :canonical, 'rule' "
                "from generate_series(1, 5) n"
            ),
            {"canonical": canonical},
        )
        assert owners("peras urracas") == set()
        assert owners("pera urraca") == {"pera_urraca"}
    finally:
        session.rollback()


def test_a_form_cut_in_the_middle_is_no_word_of_its_shelf(session):
    try:
        session.execute(
            text("update category set forms = forms || '{peras con}'::text[] where key='pera'")
        )
        assert not any("peras con" in t.forms for t in build_lexicon(session).generic_terms())
    finally:
        session.rollback()


def test_a_shared_form_is_one_whatever_its_accents(session):
    try:
        # The agent's leaf says «péra»; the seeded «Pera» says «pera». The matcher reads both
        # alike, so the form stays with the one that has products on sale.
        leaf = _agent_leaf(session, "pera_conferencia", "Pera conferencia", "péra")
        canonical = session.execute(
            text(
                "insert into canonical_product (category_id, name, variant_key, base_unit) "
                "values (:leaf, 'Pera conferencia', '', 'kg') returning id"
            ),
            {"leaf": leaf},
        ).scalar_one()
        session.execute(
            text(
                "insert into chain_product "
                "  (chain_id, chain_sku, name, canonical_id, match_method) "
                "select id, 'p1', 'Pera conferencia', :canonical, 'rule' "
                "from chain order by id limit 1"
            ),
            {"canonical": canonical},
        )
        terms = {term.key: term for term in build_lexicon(session).generic_terms()}
        assert "péra" in terms["pera_conferencia"].forms
        assert "pera" not in getattr(terms.get("pera"), "forms", ())
    finally:
        session.rollback()


def test_export_round_trips(lexicon, tmp_path):
    path = tmp_path / "lexicon.json"
    export_lexicon(lexicon, path)

    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"generic", "brands", "variants"}

    loaded = InMemoryLexicon.from_json(path)
    assert loaded.generic_terms() == lexicon.generic_terms()
    assert loaded.brands() == lexicon.brands()
    assert loaded.variants() == lexicon.variants()
    assert loaded.units() == lexicon.units()


def test_preprocessor_resolves_seed_brands(pp: Preprocessor):
    for phrase in ("Cocacola", "coca cola zero"):
        item = pp.preprocess(phrase).items[0]
        assert item.brand == "Coca-Cola", phrase
        assert item.generic_key == "refresco_cola", phrase
        assert item.resolved is True, phrase

    colacao = pp.preprocess("colacao").items[0]
    assert colacao.brand == "Cola Cao"
    assert colacao.generic_key == "cacao_soluble"
    assert colacao.resolved is True


def test_ordinary_words_are_not_taken_as_brands(pp: Preprocessor):
    gallo = pp.preprocess("1 kg de gallo").items[0]
    assert gallo.generic_key == "gallo_pescado"
    assert gallo.brand is None
    assert gallo.resolved is True

    actimel = pp.preprocess("actimel").items[0]
    assert actimel.brand == "Actimel"
    assert actimel.generic_key == "bebida_lactobacilos"
    assert actimel.resolved is True

    pan = pp.preprocess("pan del dia").items[0]
    assert pan.generic_key == "pan"
    assert pan.brand is None


def test_preprocessor_resolves_seed_terms(pp: Preprocessor):
    pan = pp.preprocess("pan de molde").items[0]
    assert pan.generic_key == "pan_molde"
    assert pan.resolved is True

    leche = pp.preprocess("2 l de leche semidesnatada").items[0]
    assert leche.generic_key == "leche"
    assert leche.quantity == Decimal(2)
    assert leche.unit == "l"
    assert leche.resolved is True

    fruta = pp.preprocess("fruta").items[0]
    assert fruta.generic_key == "fruta"
    assert fruta.resolved is False
    assert fruta.ambiguous is True
    assert "vague_item" in fruta.reasons


def test_rules_only_on_the_benchmark_lists(pp, bench, lists):
    assert len(lists) == 8
    rows, tp, pred, gold, qty_ok, resolved, lines = [], 0, 0, 0, 0, 0, 0
    for lst in lists:
        result = pp.preprocess(lst["text"])
        schema = result.to_schema()
        assert bench.valid_items(schema), lst["id"]
        s = bench.score(schema["items"], lst["gold"])
        rows.append(
            (
                lst["id"],
                s["f1"],
                s["qty_unit_ok"],
                s["gold"],
                sum(i.resolved for i in result.items),
                len(result.items),
            )
        )
        tp, pred, gold, qty_ok = (
            tp + s["tp"],
            pred + s["pred"],
            gold + s["gold"],
            qty_ok + s["qty_unit_ok"],
        )
        resolved += sum(i.resolved for i in result.items)
        lines += len(result.items)
    mean_f1 = sum(r[1] for r in rows) / len(rows)
    precision, recall = tp / pred, tp / gold
    micro_f1 = 2 * precision * recall / (precision + recall)
    print("\nlist  F1     qty+unit ok  resolved by rules")
    for list_id, f1, ok, n_gold, n_res, n_lines in rows:
        print(f"{list_id:4}  {f1:.3f}  {ok:2}/{n_gold:<2}        {n_res:2}/{n_lines}")
    print(
        f"mean F1 {mean_f1:.3f}, micro F1 {micro_f1:.3f}, quantity and unit right "
        f"{qty_ok}/{gold}, resolved without LLM {resolved}/{lines} ({resolved / lines:.0%})"
    )
