"""Only the stale queue marker changes. Every business decision remains intact."""

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from smart_basket.agent.catalog_entry import RETRY_DAYS, load_products
from smart_basket.matching.reviews import reconcile, review_report, undo_reconciliation

pytestmark = pytest.mark.db


@pytest.fixture
def batch(catalog):
    session = catalog.session
    session.execute(
        text("insert into zone (chain_id, kind, code) select id, 'chain', 'all' from chain")
    )
    session.execute(
        text(
            "insert into chain_product_zone (chain_product_id, zone_id) "
            "select p.id, z.id from chain_product p join zone z on z.chain_id = p.chain_id"
        )
    )
    session.execute(
        text(
            "insert into canonical_product (name, category_id, base_unit) "
            "select name, id, 'kg' from category "
            "where key in ('platano', 'uva', 'manzana') order by id"
        )
    )
    session.execute(text("update chain_product set canonical_id = 1, match_method = 'entry'"))
    session.execute(
        text(
            "insert into match_review (chain_product_id, created_at, candidates) "
            "select id, now() - interval '1 day', '[{\"category_key\": \"uva\"}]' "
            "from chain_product order by id"
        )
    )
    session.execute(
        text(
            "insert into catalog_entry "
            "(chain_product_id, run_id, item_name, canonical_id, created, model) "
            "select id, gen_random_uuid(), name, canonical_id, false, 'test' from chain_product"
        )
    )
    session.execute(
        text(
            "insert into product_match (chain_product_id, canonical_id, method) "
            "select id, canonical_id, match_method from chain_product"
        )
    )
    return session


def _snapshot(session):
    return session.execute(
        text(
            "select p.id, p.canonical_id, p.match_method, m.id, m.method, e.id, e.canonical_id, "
            "r.id, r.created_at, r.candidates from chain_product p "
            "join product_match m on m.chain_product_id = p.id "
            "join catalog_entry e on e.chain_product_id = p.id "
            "join match_review r on r.chain_product_id = p.id order by p.id"
        )
    ).all()


def test_unassigned_includes_deferred_products_without_a_pending_review(batch):
    batch.execute(
        text("update chain_product set canonical_id = null, match_method = null where id <= 3")
    )
    batch.execute(text("update catalog_entry set canonical_id = null where chain_product_id <= 3"))
    batch.execute(text("delete from match_review where chain_product_id = 2"))
    batch.execute(
        text("update chain_product_zone set is_available = false where chain_product_id = 3")
    )
    report = review_report(batch)
    assert {item["product_id"]: item["queue"] for item in report.unassigned} == {
        1: "pending",
        2: "outside queue",
    }
    assert all(item["comparison"] == "deferred" for item in report.unassigned)
    assert all(item["entry_at"] for item in report.unassigned)
    assert not report.manual
    assert report.ids == (4, 5, 6, 7, 8, 9)


def test_retry_schedule_matches_the_loader_even_when_latest_name_differs(batch):
    batch.execute(
        text("update chain_product set canonical_id = null, match_method = null where id <= 5")
    )
    batch.execute(text("update catalog_entry set canonical_id = null where chain_product_id <= 5"))
    batch.execute(
        text(
            "update catalog_entry set decided_at = now() - make_interval(days => :days) "
            "where chain_product_id = 1"
        ),
        {"days": RETRY_DAYS},
    )
    batch.execute(text("update catalog_entry set undone_at = now() where chain_product_id = 2"))
    batch.execute(text("update chain_product set chain_sku = 'flyer:3' where id = 3"))
    batch.execute(text("update chain_product set name = 'Renamed' where id = 4"))
    batch.execute(
        text(
            "insert into catalog_entry (chain_product_id, run_id, item_name, created, model, "
            "decided_at, reason) values (5, gen_random_uuid(), 'Old label', false, 'test', "
            "now() + interval '1 minute', 'waiting: unknown sabor; old')"
        )
    )
    rows = {item["product_id"]: item for item in review_report(batch).unassigned}
    ready = {i for i, row in rows.items() if row["entry_status"] == "ready"}
    assert ready == {item.product_id for item in load_products(batch)} == {1, 2, 4}
    assert rows[3]["entry_status"] == "flyer"
    assert rows[5]["entry_status"] == "deferred"
    assert rows[5]["unknown_attributes"] == []
    retry = batch.scalar(text("select now() + make_interval(days => :days)"), {"days": RETRY_DAYS})
    assert rows[5]["retry_at"] == retry.isoformat()
    assert all(not rows[i]["retry_at"] for i in range(1, 5))


def test_matching_labels_and_images_never_authorize_assignment(batch):
    batch.execute(
        text(
            "update chain_product set name = 'Empanada de carne o atún', "
            "image_url = 'https://example.org/shared' where id <= 4"
        )
    )
    batch.execute(
        text(
            "update catalog_entry set item_name = 'Empanada de carne o atún', "
            "reason = 'waiting: unknown sabor, relleno; valores: ...' where chain_product_id <= 4"
        )
    )
    batch.execute(
        text("update chain_product set canonical_id = null, match_method = null where id = 1")
    )
    batch.execute(text("update catalog_entry set canonical_id = null where chain_product_id = 1"))
    batch.execute(text("update chain_product set is_active = false where id = 3"))
    batch.execute(
        text("update chain_product_zone set is_available = false where chain_product_id = 4")
    )
    report = review_report(batch)
    (item,) = report.unassigned
    assert item["possible_alternatives"]
    assert item["unknown_attributes"] == ["sabor", "relleno"]
    (ref,) = item["same_label_references"]
    assert ref["product_id"] == 2
    assert ref["same_image_url"]
    assert 1 not in report.ids
    assert not batch.scalar(text("select canonical_id from chain_product where id = 1"))


def test_report_close_and_undo_are_idempotent_and_preserve_evidence(batch, tmp_path):
    before = _snapshot(batch)
    report = review_report(batch)
    journal = tmp_path / "reviews.json"
    assert len(report.ids) == 9
    assert batch.scalar(text("select count(*) from match_review where status = 'pending'")) == 9
    assert reconcile(batch, report.fingerprint, journal) == 9
    assert reconcile(batch, report.fingerprint, journal) == 0
    assert not review_report(batch).ids
    assert _snapshot(batch) == before
    assert set(json.loads(journal.read_text())) == {"ids", "fingerprint", "closed_at"}
    assert undo_reconciliation(batch, journal) == 9
    assert undo_reconciliation(batch, journal) == 0
    assert review_report(batch) == report
    assert _snapshot(batch) == before


def test_ambiguous_prior_or_unavailable_assignments_are_kept(batch, tmp_path):
    for sql in (
        "update chain_product set name = 'Changed' where id = 1",
        "update match_review set created_at = now() where chain_product_id = 2",
        "update catalog_entry set undone_at = now() where chain_product_id = 3",
        "update chain_product set match_method = 'flyer' where id = 4",
        "delete from product_match where chain_product_id = 5",
        "update chain_product_zone set is_available = false where chain_product_id = 6",
        "update chain_product set canonical_id = null, match_method = null where id = 7",
        "insert into catalog_entry "
        "(chain_product_id, run_id, item_name, canonical_id, created, model) "
        "select id, gen_random_uuid(), name, 2, false, 'conflict' from chain_product where id = 8",
    ):
        batch.execute(text(sql))
    report = review_report(batch)
    assert report.ids == (9,)
    assert reconcile(batch, report.fingerprint, tmp_path / "batch.json") == 1
    assert batch.scalar(text("select count(*) from match_review where status = 'pending'")) == 8


def test_a_stale_unit_route_cannot_prove_the_assignment_it_protects(batch):
    batch.execute(text("update chain_product set base_unit = 'kg', base_quantity = 1 where id = 1"))
    batch.execute(
        text(
            "insert into canonical_split (source_canonical_id, kind, children) values "
            """(1, 'unit', '[{"canonical_id": 2, "product_ids": []}]')"""
        )
    )
    report = review_report(batch)
    assert 1 not in report.ids
    assert any(
        item["product_id"] == 1 and item["reason"] == "route conflict" for item in report.manual
    )


def test_live_routes_must_agree_even_for_direct_matches(batch):
    batch.execute(
        text(
            "insert into canonical_split (source_canonical_id, kind, children) values "
            """(1, 'segment', '[{"canonical_id": 2, "product_ids": [1, 2]}]')"""
        )
    )
    batch.execute(text("update chain_product set canonical_id = 2 where id = 2"))
    batch.execute(text("update chain_product set canonical_id = 3 where id = 3"))
    report = review_report(batch)
    assert report.ids == (2, 4, 5, 6, 7, 8, 9)
    assert report.counts["pending", "match after split or regroup", "eligible"] == 1
    assert report.counts["pending", "direct match", "route conflict"] == 1
    batch.execute(text("update canonical_product set merged_into = 3 where id = 1"))
    assert review_report(batch).ids == (2, 3)


def test_flyer_evidence_is_reported_but_does_not_authorize_closure(batch, tmp_path):
    for sql in (
        "insert into flyer (chain_id, source, slug, title, valid, pages) "
        "select id, 'test', 'sample', 'Sample', daterange(current_date, null), 1 from chain",
        "update chain_product set chain_sku = concat('flyer:1:p1:', id, ':', 1), "
        "match_method = 'flyer' where id <= 4",
        "insert into flyer_product (chain_product_id, flyer_id, page, position, valid, store_ids) "
        "select id, 1, 1, id, daterange(current_date, null), '{}' from chain_product where id <= 4",
        "insert into flyer_offer "
        "(flyer_id, page, position, offer, status, matcher, choices, decided_at) "
        """select 1, 1, id, '{}', 'matched', 'test', '[{"canonical_id": 1}]', """
        "now() - interval '3 days' from chain_product where id <= 4",
        "update product_match set method = 'flyer' where chain_product_id = 2",
        "update flyer_offer set choices = '[]' where position = 3",
        "insert into canonical_split (source_canonical_id, kind, children) values "
        """(1, 'segment', '[{"canonical_id": 2, "product_ids": [4]}]')""",
        "update chain_product set canonical_id = null, match_method = null where id = 5",
        "update catalog_entry set canonical_id = null where chain_product_id = 5",
    ):
        batch.execute(text(sql))
    report = review_report(batch)
    assert [row["reason"] for row in report.manual] == [
        "flyer confirms later entry",
        "later flyer assignment",
        "other source",
        "flyer route conflict",
    ]
    assert all(
        set(row)
        == {
            "review_id",
            "product_id",
            "entry_id",
            "original_canonical_id",
            "current_canonical_id",
            "comparison",
            "reason",
        }
        for row in report.manual
    )
    assert report.ids == (6, 7, 8, 9)
    assert reconcile(batch, report.fingerprint, tmp_path / "batch.json") == 4


def test_another_writer_aborts_the_batch_before_the_journal(batch, engine, tmp_path):
    # The fixture already holds a write lock in a separate transaction.
    journal = tmp_path / "reviews.json"
    report = review_report(batch)
    with Session(engine) as other, pytest.raises(OperationalError) as failure:
        reconcile(other, report.fingerprint, journal)
    assert failure.value.orig.sqlstate == "55P03"
    assert not journal.exists()


def test_refuse_drift_or_an_existing_journal_before_closing(batch, tmp_path):
    journal = tmp_path / "batch.json"
    report = review_report(batch)
    batch.execute(text("update match_review set candidates = '[]' where id = 1"))
    with pytest.raises(ValueError, match="changed"):
        reconcile(batch, report.fingerprint, journal)
    assert not journal.exists()
    journal.write_text("existing")
    with pytest.raises(FileExistsError):
        reconcile(batch, review_report(batch).fingerprint, journal)
    assert journal.read_text() == "existing"
    assert batch.scalar(text("select count(*) from match_review where status = 'pending'")) == 9


@pytest.mark.parametrize(
    "change",
    [
        "update match_review set resolved_at = now() + interval '1 day' where id = 1",
        "insert into match_review (chain_product_id) values (1)",
        "insert into match_review (chain_product_id, status, resolved_at) "
        "values (1, 'accepted', now())",
        "update chain_product set name = 'Changed' where id = 1",
    ],
)
def test_undo_refuses_to_interfere_with_later_decisions(batch, tmp_path, change):
    journal = tmp_path / "batch.json"
    reconcile(batch, review_report(batch).fingerprint, journal)
    batch.execute(text(change))
    states = text("select id, status, resolved_at from match_review order by id")
    before = batch.execute(states).all()
    with pytest.raises(ValueError, match="Cannot undo"):
        undo_reconciliation(batch, journal)
    assert batch.execute(states).all() == before
