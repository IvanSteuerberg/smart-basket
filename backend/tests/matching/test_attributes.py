"""I21 E0b attribute classes: lookup, identity keys and the remaining stubs."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from alembic import command
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from smart_basket.db.migrate import alembic_config
from smart_basket.llm.base import LLMQuotaError
from smart_basket.matching import attributes
from smart_basket.matching.attributes import (
    SEPARATING,
    Attribute,
    AttributeClass,
    AttributeClasses,
    AttributeSource,
    ClassificationReport,
)

URL = os.environ.get("TEST_DATABASE_URL")
requires_db = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture(scope="module")
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    command.upgrade(alembic_config(URL), "head")
    eng = create_engine(URL)
    yield eng
    eng.dispose()


@pytest.fixture
def db(engine) -> Iterator[Session]:
    with engine.connect() as connection:
        transaction = connection.begin()
        session = Session(bind=connection, join_transaction_mode="create_savepoint")
        session.execute(
            text(
                "truncate variant_attribute, canonical_product, category_closure, category "
                "restart identity cascade"
            )
        )
        yield session
        session.close()
        transaction.rollback()


def _add_category(session: Session) -> int:
    return session.execute(
        text(
            "insert into category (key, name, level) values ('lacteos', 'Lácteos', 1) returning id"
        )
    ).scalar_one()


def _add_canonical(session: Session, category_id: int, name: str, variant_key: str) -> None:
    session.execute(
        text(
            "insert into canonical_product (category_id, name, variant_key, base_unit) "
            "values (:category, :name, :variant, 'kg')"
        ),
        {"category": category_id, "name": name, "variant": variant_key},
    )


def _classes() -> AttributeClasses:
    return AttributeClasses(
        [
            Attribute("mini", AttributeClass.SIZE, AttributeSource.RULE),
            Attribute("24_unidades", AttributeClass.SIZE, AttributeSource.RULE),
            Attribute("integral", AttributeClass.IDENTITY, AttributeSource.RULE),
            Attribute("formato:peso", AttributeClass.UNIT, AttributeSource.RULE),
            Attribute(
                "chocolate", AttributeClass.IDENTITY, AttributeSource.RULE, "sabor:chocolate"
            ),
            Attribute("hacendado", AttributeClass.PREFERENCE, AttributeSource.AUTHOR),
        ]
    )


def test_unknown_token_is_identity() -> None:
    classes = _classes()

    assert classes.classify("desconocido") is AttributeClass.IDENTITY
    assert classes.get("desconocido") is None


def test_identity_key_drops_size_and_preference() -> None:
    classes = _classes()

    assert classes.identity_key("integral|mini|sabor:fresa|24_unidades") == "integral|sabor:fresa"
    assert classes.identity_key("hacendado|integral") == "integral"


def test_identity_key_keeps_unit_and_normalizes() -> None:
    classes = _classes()

    assert classes.identity_key("chocolate|formato:peso") == "formato:peso|sabor:chocolate"


def test_identity_key_deduplicates_and_sorts() -> None:
    classes = _classes()

    assert classes.identity_key("chocolate|integral|chocolate") == "integral|sabor:chocolate"
    assert classes.normalize("chocolate") == "sabor:chocolate"


def test_identity_key_empty_and_spaces() -> None:
    classes = _classes()

    assert classes.split("") == []
    assert classes.split(" a | b | ") == ["a", "b"]
    assert classes.identity_key("") == ""
    assert classes.identity_key("mini|hacendado") == ""


def test_preference_tokens() -> None:
    classes = _classes()

    assert classes.preference_tokens("hacendado|integral|hacendado") == ("hacendado",)


def test_len_and_classification_report() -> None:
    classes = _classes()

    assert len(classes) == 6
    report = ClassificationReport(
        tokens_total=6,
        by_rule=5,
        by_llm=0,
        unclassified=1,
        by_class={"identity": 2},
        llm_calls=0,
        dry_run=True,
    )
    assert report.dry_run is True


def test_separating_is_identity_and_unit() -> None:
    assert frozenset({AttributeClass.IDENTITY, AttributeClass.UNIT}) == SEPARATING


@pytest.mark.parametrize("token", ["formato:peso", "formato:volumen", "formato:unidades"])
def test_rule_marks_the_unit_tokens(token: str) -> None:
    attribute = attributes.rule_attribute(token, ())

    assert attribute is not None
    assert attribute.cls is AttributeClass.UNIT
    assert attribute.source is AttributeSource.RULE


@pytest.mark.parametrize("token", ["sabor:fresa", "talla:xl", "tono:rojo", "color:azul"])
def test_rule_marks_prefixed_identity_tokens(token: str) -> None:
    attribute = attributes.rule_attribute(token, ())

    assert attribute is not None
    assert attribute.cls is AttributeClass.IDENTITY


def test_rule_marks_lexicon_variants_as_identity() -> None:
    attribute = attributes.rule_attribute("sin lactosa", {"sin lactosa"})

    assert attribute is not None
    assert attribute.cls is AttributeClass.IDENTITY


@pytest.mark.parametrize(
    "token",
    [
        "24_unidades",
        "4u",
        "12uds",
        "6_piezas",
        "2x125g",
        "500g",
        "1kg",
        "1l",
        "pack",
        "familiar",
        "formato_ahorro",
    ],
)
def test_rule_marks_size_tokens(token: str) -> None:
    attribute = attributes.rule_attribute(token, ())

    assert attribute is not None
    assert attribute.cls is AttributeClass.SIZE


@pytest.mark.parametrize("token", ["mini", "grande", "xl"])
def test_rule_leaves_ambiguous_size_words_to_the_model(token: str) -> None:
    assert attributes.rule_attribute(token, ()) is None


@pytest.mark.parametrize("token", ["1", "3", "38", "2025"])
def test_rule_keeps_bare_numbers_as_identity(token: str) -> None:
    attribute = attributes.rule_attribute(token, ())

    assert attribute is not None
    assert attribute.cls is AttributeClass.IDENTITY


@pytest.mark.parametrize("token", ["0", "00", "000"])
def test_rule_leaves_zero_only_tokens_unclassified(token: str) -> None:
    assert attributes.rule_attribute(token, ()) is None


@pytest.mark.parametrize(
    "token", ["intensidad:alta", "origen:espana", "relleno:queso", "salsa:tomate", "desconocido"]
)
def test_rule_leaves_other_tokens_unclassified(token: str) -> None:
    assert attributes.rule_attribute(token, ()) is None


class _FakeProvider:
    name = "fake"
    model = "fake-model"

    def __init__(self, answers: list[object]) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    def generate_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append(user)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer  # type: ignore[return-value]


def test_llm_accepts_valid_answers_and_ignores_invented_and_duplicates() -> None:
    provider = _FakeProvider(
        [
            {
                "items": [
                    {"token": "activia", "class": "preference"},
                    {"token": "integral", "class": "identity", "normalized_to": "integral"},
                    {"token": "activia", "class": "size"},
                    {"token": "inventado", "class": "identity"},
                ]
            }
        ]
    )

    result = attributes.classify_tokens_with_llm(provider, ["activia", "integral"], {})

    by_token = {attribute.token: attribute for attribute in result}
    assert set(by_token) == {"activia", "integral"}
    assert by_token["activia"].cls is AttributeClass.PREFERENCE
    assert by_token["activia"].model == "fake-model"
    assert by_token["integral"].normalized_to == "integral"
    assert len(provider.calls) == 1


def test_llm_never_accepts_the_unit_class() -> None:
    provider = _FakeProvider([{"items": [{"token": "formato:peso", "class": "unit"}]}])

    assert attributes.classify_tokens_with_llm(provider, ["formato:peso"], {}) == []


def test_llm_retries_once_on_an_invalid_answer() -> None:
    provider = _FakeProvider(
        [
            {"nope": []},
            {"items": [{"token": "mini", "class": "size"}]},
        ]
    )

    result = attributes.classify_tokens_with_llm(provider, ["mini"], {})

    assert [attribute.cls for attribute in result] == [AttributeClass.SIZE]
    assert len(provider.calls) == 2
    assert "no era válida" in provider.calls[1]


def test_llm_gives_up_after_two_invalid_answers() -> None:
    provider = _FakeProvider([{"nope": []}, {"still": "not-items"}])

    assert attributes.classify_tokens_with_llm(provider, ["mini"], {}) == []
    assert len(provider.calls) == 2


def test_llm_quota_error_propagates() -> None:
    provider = _FakeProvider([LLMQuotaError("no balance")])

    with pytest.raises(LLMQuotaError):
        attributes.classify_tokens_with_llm(provider, ["mini"], {})


@requires_db
@pytest.mark.db
def test_save_attributes_respects_an_author_override(db: Session) -> None:
    db.execute(
        text(
            "insert into variant_attribute (token, class, source) "
            "values ('marca', 'identity', 'author')"
        )
    )

    written = attributes.save_attributes(
        db,
        [
            Attribute("marca", AttributeClass.PREFERENCE, AttributeSource.LLM),
            Attribute("nuevo", AttributeClass.SIZE, AttributeSource.RULE),
        ],
    )

    rows = dict(db.execute(text("select token, class from variant_attribute")).all())
    assert written == 1
    assert rows == {"marca": "identity", "nuevo": "size"}


@requires_db
@pytest.mark.db
def test_load_attribute_classes_reads_the_table(db: Session) -> None:
    db.execute(
        text(
            "insert into variant_attribute (token, class, normalized_to, source, model) "
            "values ('chocolate', 'identity', 'sabor:chocolate', 'llm', 'fake')"
        )
    )

    classes = attributes.load_attribute_classes(db)

    assert classes.classify("chocolate") is AttributeClass.IDENTITY
    assert classes.normalize("chocolate") == "sabor:chocolate"


def _seed_variants(session: Session) -> None:
    category_id = _add_category(session)
    _add_canonical(session, category_id, "Yogur fresa", "sabor:fresa|pack|activia")
    # "aniversario" is not a lexicon variant, so only the model can classify it; "integral"
    # would be identity by rule because the general variants ship it.
    _add_canonical(session, category_id, "Yogur natural", "sabor:fresa|pack|aniversario")


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_with_provider_saves_every_class(db: Session) -> None:
    _seed_variants(db)
    provider = _FakeProvider(
        [
            {
                "items": [
                    {"token": "activia", "class": "preference"},
                    {"token": "aniversario", "class": "identity"},
                ]
            }
        ]
    )

    report = attributes.classify_variant_tokens(db, provider, dry_run=False)

    assert report.tokens_total == 4
    assert (report.by_rule, report.by_llm, report.unclassified, report.llm_calls) == (2, 2, 0, 1)
    assert report.by_class == {"identity": 2, "size": 1, "preference": 1}
    assert report.dry_run is False
    assert dict(db.execute(text("select token, class from variant_attribute")).all()) == {
        "sabor:fresa": "identity",
        "pack": "size",
        "activia": "preference",
        "aniversario": "identity",
    }
    model = db.execute(
        text("select model from variant_attribute where token = 'activia'")
    ).scalar_one()
    assert model == "fake-model"


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_without_provider_leaves_the_rest_unclassified(
    db: Session,
) -> None:
    _seed_variants(db)

    report = attributes.classify_variant_tokens(db, None, dry_run=False)

    assert (report.by_rule, report.by_llm, report.unclassified, report.llm_calls) == (2, 0, 2, 0)
    assert {row[0] for row in db.execute(text("select token from variant_attribute"))} == {
        "sabor:fresa",
        "pack",
    }


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_limit_truncates_the_pending_tokens(db: Session) -> None:
    _seed_variants(db)

    report = attributes.classify_variant_tokens(db, None, dry_run=False, limit=1)

    assert (report.by_rule, report.by_llm, report.unclassified) == (1, 0, 0)
    assert dict(db.execute(text("select token, class from variant_attribute")).all()) == {
        "pack": "size"
    }


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_dry_run_writes_nothing(db: Session) -> None:
    _seed_variants(db)
    provider = _FakeProvider(
        [
            {
                "items": [
                    {"token": "activia", "class": "preference"},
                    {"token": "aniversario", "class": "identity"},
                ]
            }
        ]
    )

    report = attributes.classify_variant_tokens(db, provider, dry_run=True)

    assert report.dry_run is True
    assert report.by_llm == 2
    assert db.execute(text("select count(*) from variant_attribute")).scalar_one() == 0


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_links_flavour_synonyms(db: Session) -> None:
    category_id = _add_category(db)
    _add_canonical(db, category_id, "Chocolate", "chocolate")
    _add_canonical(db, category_id, "Chocolate sabor", "sabor:chocolate")

    report = attributes.classify_variant_tokens(db, None, dry_run=False)

    assert report.by_rule == 2
    rows = dict(db.execute(text("select token, normalized_to from variant_attribute")).all())
    assert rows == {"chocolate": None, "sabor:chocolate": "chocolate"}


def test_normalize_follows_a_chain_of_synonyms() -> None:
    classes = attributes.AttributeClasses(
        [
            Attribute("choco", AttributeClass.IDENTITY, AttributeSource.LLM, "sabor:chocolate"),
            Attribute(
                "sabor:chocolate", AttributeClass.IDENTITY, AttributeSource.RULE, "chocolate"
            ),
            Attribute("a", AttributeClass.IDENTITY, AttributeSource.LLM, "b"),
            Attribute("b", AttributeClass.IDENTITY, AttributeSource.LLM, "a"),
        ]
    )

    assert classes.normalize("choco") == "chocolate"
    assert classes.identity_key("choco|sabor:chocolate") == "chocolate"
    assert classes.normalize("a") in {"a", "b"}


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_drops_invalid_model_synonyms(db: Session) -> None:
    category_id = _add_category(db)
    _add_canonical(
        db,
        category_id,
        "Yogur envasado",
        "sabor:queso|24_unidades|activia|relleno:queso|envase:vidrio|etiqueta:nueva",
    )
    provider = _FakeProvider(
        [
            {
                "items": [
                    {"token": "activia", "class": "preference", "normalized_to": "sabor:queso"},
                    {
                        "token": "relleno:queso",
                        "class": "identity",
                        "normalized_to": "sabor:inexistente",
                    },
                    {
                        "token": "envase:vidrio",
                        "class": "identity",
                        "normalized_to": "24_unidades",
                    },
                    {
                        "token": "etiqueta:nueva",
                        "class": "identity",
                        "normalized_to": "activia",
                    },
                ]
            }
        ]
    )

    report = attributes.classify_variant_tokens(db, provider, dry_run=False)

    assert report.by_llm == 4
    assert dict(db.execute(text("select token, normalized_to from variant_attribute")).all()) == {
        "sabor:queso": None,
        "24_unidades": None,
        "activia": None,
        "relleno:queso": None,
        "envase:vidrio": None,
        "etiqueta:nueva": None,
    }


@pytest.mark.parametrize(
    ("token", "target", "expected"),
    [
        ("choco", "sabor:chocolate", True),
        ("relleno:queso", "sabor:queso", True),
        ("fresa", "sabor:chocolate", False),
        ("sin", "sabor:sin", True),
        ("leche", "sabor:lechuga", False),
    ],
)
def test_a_model_synonym_must_share_the_stem(token: str, target: str, expected: bool) -> None:
    assert attributes._same_stem(token, target) is expected


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_keeps_a_valid_model_synonym(db: Session) -> None:
    category_id = _add_category(db)
    _add_canonical(db, category_id, "Chocolate relleno", "sabor:queso|relleno:queso")
    provider = _FakeProvider(
        [
            {
                "items": [
                    {
                        "token": "relleno:queso",
                        "class": "identity",
                        "normalized_to": "sabor:queso",
                    }
                ]
            }
        ]
    )

    attributes.classify_variant_tokens(db, provider, dry_run=False)

    row = db.execute(
        text("select normalized_to from variant_attribute where token = 'relleno:queso'")
    ).scalar_one()
    assert row == "sabor:queso"


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("sin gluten", "sin_gluten"),
        ("sin_azucar", "sin_azúcar"),
        ("almendras", "con_almendras"),
        ("almendra", "almendras"),
        ("en_aceite_de_oliva", "aceite_oliva"),
        ("natural", "al_natural"),
        ("limones", "limon"),
        ("sabor:fresa", "fresas"),
        ("sabor:pollo_e_higado", "pollo_higado"),
        ("a_la_madrileña", "madrileña"),
    ],
)
def test_spelling_key_joins_spelling_variants(left: str, right: str) -> None:
    assert attributes.spelling_key(left) == attributes.spelling_key(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("azucar", "sin_azucar"),
        ("zero", "zero_zero"),
        ("pollo", "para:pollo"),
        ("chocolate_blanco", "chocolate"),
        ("vitamina_e", "vitaminas"),
        ("vitamina_a", "vitamina"),
        ("vitamina_a_d", "vitamina_d"),
        ("cuna", "cuña"),
        ("spf50", "spf50+"),
        ("7_anos", "+7_anos"),
        ("vegetal", "con_vegetales"),
    ],
)
def test_spelling_key_keeps_different_attributes_apart(left: str, right: str) -> None:
    assert attributes.spelling_key(left) != attributes.spelling_key(right)


def test_spelling_synonyms_map_to_the_most_common_spelling() -> None:
    frequency = {"almendra": 136, "almendras": 93, "con_almendras": 11, "talla:m": 5, "size": 3}
    classes = {
        "almendras": Attribute("almendras", AttributeClass.IDENTITY, AttributeSource.RULE),
        "size": Attribute("size", AttributeClass.SIZE, AttributeSource.RULE),
        "sizes": Attribute("sizes", AttributeClass.SIZE, AttributeSource.RULE),
    }

    synonyms = {a.token: a for a in attributes.spelling_synonyms(frequency, classes)}

    assert set(synonyms) == {"almendras", "con_almendras"}
    assert synonyms["almendras"].normalized_to == "almendra"
    assert synonyms["almendras"].source is AttributeSource.RULE
    assert synonyms["con_almendras"].cls is AttributeClass.IDENTITY


def test_spelling_synonyms_leave_mapped_and_non_identity_tokens() -> None:
    frequency = {"fresa": 10, "fresas": 2, "sabor:fresa": 5, "packs": 2, "pack": 1}
    classes = {
        "sabor:fresa": Attribute(
            "sabor:fresa", AttributeClass.IDENTITY, AttributeSource.RULE, normalized_to="fresa"
        ),
        "pack": Attribute("pack", AttributeClass.SIZE, AttributeSource.RULE),
        "packs": Attribute("packs", AttributeClass.SIZE, AttributeSource.RULE),
    }

    synonyms = attributes.spelling_synonyms(frequency, classes)

    assert [(a.token, a.normalized_to) for a in synonyms] == [("fresas", "fresa")]


@requires_db
@pytest.mark.db
def test_classify_variant_tokens_links_spelling_variants(db: Session) -> None:
    category_id = _add_category(db)
    _add_canonical(db, category_id, "Turrón — almendra", "almendra")
    _add_canonical(db, category_id, "Turrón — con almendras", "con_almendras")

    report = attributes.classify_variant_tokens(db, None, dry_run=False)

    assert report.spelling_synonyms == 1
    rows = dict(db.execute(text("select token, normalized_to from variant_attribute")).all())
    assert rows["con_almendras"] == "almendra"
    assert attributes.load_attribute_classes(db).identity_key("con_almendras") == "almendra"
