"""Exercise the offline audit without a DB or retailer connections."""

import gzip
import hashlib
import json
import runpy
import sys
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from smart_basket.ingestion import verified_sizes as rules
from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.elcorteingles import DEFAULT_SECTIONS, INITIAL_URL

audit = runpy.run_path(
    str(Path(__file__).resolve().parents[3] / "scripts/check_verified_formats.py")
)
ONE = Decimal(1), "ud", 1
UNKNOWN = None, None, 1
KEY = "mercadona", "example"


def product(size=ONE):
    return ProductObservation("example", "Sample", None, None, "test", *size, Decimal(2), None)


def test_primary_guard_checks_unmodified_size_and_reports_misses(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, UNKNOWN, ONE))
    current = audit["review"]("mercadona", product(UNKNOWN))
    assert current["input"][2] == UNKNOWN
    assert current["status"] == "correction_applicable"
    assert current["guards"]["size"]
    assert current["input_state"] == "expected"
    fixed = audit["review"]("mercadona", product())
    assert fixed["status"] == "already_correct"
    assert not fixed["guards"]["size"]
    assert fixed["format_ok"]
    assert fixed["input_state"] == "already_target"
    wrong = audit["review"]("mercadona", product((Decimal(3), "ud", 1)))
    assert wrong["status"] == "still_incorrect"
    assert wrong["input_state"] == "changed_size"
    assert not wrong["format_ok"]


def test_reworded_twin_pack_is_correct_but_still_reports_the_old_guard_miss():
    grapes = replace(
        product((Decimal("0.12"), "kg", 2)),
        sku="10032799",
        name="Uvas de la suerte 120 g. pack 2 Mocitos",
        price=Decimal("1.75"),
        price_per_unit=Decimal("7.29"),
    )
    reviewed = audit["review"]("alimerka", grapes)
    assert reviewed["status"] == "already_correct"
    assert not reviewed["guards"]["size"]
    assert reviewed["measures"]["kg"] == Decimal("0.24")
    single = audit["review"]("alimerka", replace(grapes, pack_count=1))
    assert single["status"] == "still_incorrect"


def test_title_only_correction_requires_identical_input_label(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, ONE, ONE))
    monkeypatch.setitem(rules._NAMES, KEY, "Correct title")
    result = audit["review"]("mercadona", product())
    assert result["status"] == "correction_applicable"
    assert result["output"] == ("Correct title", None, ONE)
    drift = audit["review"]("mercadona", replace(product(), packaging="Other"))
    assert drift["status"] == "still_incorrect"
    assert drift["input_state"] == "changed_title_or_label"


def test_secondary_guard_uses_corrected_size(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, UNKNOWN, ONE))
    monkeypatch.setitem(rules._ADDITIONAL, KEY, ("Sample", None, ONE, "kg", Decimal("0.52")))
    result = audit["review"]("mercadona", product(UNKNOWN))
    assert result["guards"] == {"size": True, "additional": True}
    assert result["measures"] == {"ud": 1, "kg": Decimal("0.52")}


def test_quality_default_is_not_an_actual_single_unit(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, (Decimal(2), "ud", 1), ONE))
    result = audit["review"]("mercadona", product(UNKNOWN))
    assert result["status"] == "quality_only"
    assert result["input"][2] == UNKNOWN
    assert result["output"][2] == ONE
    assert not result["guards"]["size"]


def test_packaging_change_alone_is_a_correction(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, ONE, ONE))
    monkeypatch.setitem(rules.POCKET_PACKS, KEY, ("Sample", None, 1, "Sample"))
    result = audit["review"]("mercadona", product())
    assert result["status"] == "correction_applicable"
    assert result["output"][1] == "1 paquetes de bolsillo"


def test_historical_only_inputs_do_not_require_a_listing_but_active_secondary_rules_do(monkeypatch):
    monkeypatch.setitem(rules._HISTORICAL_INPUTS, KEY, ("Sample", None, UNKNOWN, ONE))
    assert "example" not in audit["targets"]("mercadona")
    extra = ("Sample", None, ONE, "kg", Decimal("0.5"))
    monkeypatch.setitem(rules._ADDITIONAL, KEY, extra)
    assert "example" in audit["targets"]("mercadona")
    result = audit["review"]("mercadona", product())
    assert result["input_state"] == "secondary_only"
    assert result["guards"] == {"additional": True}
    assert result["format_ok"]


def test_secondary_only_rule_checks_total_pieces(monkeypatch):
    size = Decimal("0.5"), "kg", 1
    monkeypatch.setitem(rules._PIECES, KEY, ("Sample", None, size, Decimal(12)))
    result = audit["review"]("mercadona", product(size))
    assert "example" in audit["targets"]("mercadona")
    assert result["expected_input"] is None
    assert result["input_state"] == "secondary_only"
    assert result["status"] == "correction_applicable"
    assert result["measures"]["ud"] == 12
    drift = audit["review"]("mercadona", replace(product(size), name="Another"))
    assert drift["status"] == "still_incorrect"


@pytest.mark.parametrize(
    ("chain", "url"),
    [
        ("mercadona", "https://tienda.mercadona.es/api/categories/?lang=es"),
        ("gadis", "https://catalog.gadisline.com/api/v3/catalog/categories"),
        ("lupa", "/santander/"),
        ("alimerka", "https://www.alimerkaonline.es/"),
        ("froiz", audit["backfill"].SITEMAP_URL),
        ("aldi", audit["backfill"].ALGOLIA_QUERY_URL),
        ("dia", "/"),
        ("alcampo", "https://radarsuper.com/alcampo"),
        ("carrefour", "https://www.carrefour.es/cloud-api/"),
    ],
)
def test_non_product_pages_are_not_parser_errors(chain, url):
    assert not audit["is_listing"](chain, url)


def page(root, number, name="Sample"):
    file = root / "raw" / "mercadona" / f"{number}.json.gz"
    file.parent.mkdir(parents=True, exist_ok=True)
    raw = {"id": "example", "display_name": name, "price_instructions": {"unit_price": "2"}}
    body = json.dumps({"categories": [{"id": 1, "name": "A", "products": [raw]}]}).encode()
    file.write_bytes(gzip.compress(body))
    url = "https://tienda.mercadona.es/api/categories/12/?lang=es"
    return number, url, str(file.relative_to(root)), hashlib.sha256(body).hexdigest(), 200


def test_replay_reports_missing_rules_and_conflicting_listings(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "_VERIFIED", {KEY: ("Sample", None, UNKNOWN, ONE)})
    monkeypatch.setattr(rules, "_NAMES", {KEY: "New"})
    monkeypatch.setattr(rules, "_ADDITIONAL", {})
    monkeypatch.setattr(rules, "_PIECES", {("mercadona", "gone"): ("Gone", None, ONE, Decimal(2))})
    report = audit["audit"](
        "mercadona", 17, [page(tmp_path, 1), page(tmp_path, 2, "Drift")], tmp_path
    )
    assert report["errors"] == []
    assert report["counts"]["products"] == 1
    assert report["totals"] == {"mixed": 1, "absent": 1}
    mixed, missing = report["items"]
    assert mixed["format_ok"] is False
    assert missing["format_ok"] is None
    assert missing["price_is_current"] is None
    assert not report["ok"]


def test_correct_final_format_is_not_proof_of_guard_coverage(monkeypatch):
    monkeypatch.setitem(rules._VERIFIED, KEY, ("Sample", None, UNKNOWN, ONE))
    entry = audit["review"]("mercadona", product())
    counts = Counter(products=1)
    report = audit["summarize"]("mercadona", 1, "succeeded", {"example": [entry]}, counts, [])
    assert report["items"][0]["format_ok"]
    assert report["items"][0]["missed_guard"]
    assert report["counts"]["already_target"] == 1
    assert not report["ok"]


def test_digest_and_chain_directory_before_parsing(tmp_path):
    n, url, path, sha, status = page(tmp_path, 1)
    bad = [(n, url, path, "a" * 64, status), (2, url, "raw/other/file", sha, status)]
    report = audit["audit"]("mercadona", 18, bad, tmp_path)
    assert report["counts"]["products"] == 0
    assert "SHA-256" in report["errors"][0]["error"]
    assert "outside" in report["errors"][1]["error"]
    assert not report["ok"]


def test_replay_skips_nonlisting_403_and_rejects_partial_coverage(monkeypatch, tmp_path):
    monkeypatch.setattr(rules, "_VERIFIED", {KEY: ("Sample", None, UNKNOWN, ONE)})
    monkeypatch.setattr(rules, "_ADDITIONAL", {})
    monkeypatch.setattr(rules, "_PIECES", {})
    pages = [(1, "/navigation", "missing", "", 403), page(tmp_path, 2)]
    report = audit["audit"]("mercadona", 19, pages, tmp_path)
    assert report["ok"]
    assert report["counts"]["not_listing"] == 1
    assert not audit["audit"]("mercadona", 19, pages, tmp_path, "partial")["ok"]


ECI = "elcorteingles"
ROOT = "https://www.elcorteingles.es/supermercado/"
MILK = Decimal("1"), "l", 1


@pytest.fixture
def grid_rules(monkeypatch):
    key = ECI, "B123"
    monkeypatch.setattr(rules, "_VERIFIED", {key: ("Milk", "1 L", MILK, MILK)})
    monkeypatch.setattr(rules, "_NAMES", {key: "Milk corrected"})
    monkeypatch.setattr(rules, "_PIECES", {})
    monkeypatch.setattr(rules, "_ADDITIONAL", {})
    monkeypatch.setattr(rules, "_ECI_SECONDARY", {"B123": ("ud", Decimal(2))})


def grid_data(slug="frescos", title="Milk"):
    card = [f"{ROOT}B123-milk/", title, "1 L", "2,00 €", "2 € / Litro", [], "", True]
    return {
        "zone": "24001",
        "section": dict(DEFAULT_SECTIONS)[slug],
        "url": f"{ROOT}{slug}/",
        "at": "2025-01-01T10:00:00Z",
        "rows": [card],
        "count": 1,
        "total": 1,
    }


def save_fragment(folder, data):
    body = json.dumps(data).encode()
    slug = data["url"].split("/")[-2]
    path = folder / f"{slug}-{data['count']}-{hashlib.sha256(body).hexdigest()[:12]}.json"
    path.write_bytes(body)
    return path


@pytest.mark.usefixtures("grid_rules")
def test_directory_mode_needs_no_db_and_does_not_claim_coverage(tmp_path, monkeypatch, capsys):
    save_fragment(tmp_path, grid_data())
    main = audit["main"]
    monkeypatch.setitem(main.__globals__, "load", lambda _: pytest.fail("unexpected DB read"))
    monkeypatch.setattr(sys, "argv", ["check", "--grid-dir", str(tmp_path)])
    assert main() == 0
    data = json.loads(capsys.readouterr().out)
    assert not data["no_run"]
    report = data["runs"][0]
    assert report["complete"] is None
    assert report["run"] is None
    assert report["totals"] == {"correction_applicable": 1}
    entry = report["items"][0]["evidence"][0]
    assert entry["guards"] == {"size": True, "secondary": True}
    assert entry["row"] == 1
    assert entry["raw_id"] == f"frescos-1-{entry['sha256'][:12]}.json"


@pytest.mark.usefixtures("grid_rules")
def test_absent_grid_sku_is_informational_only_with_other_matches(tmp_path, monkeypatch):
    save_fragment(tmp_path, grid_data())
    monkeypatch.setitem(rules._VERIFIED, (ECI, "B456"), ("Other", "1 L", MILK, MILK))
    result = audit["audit_grid"](tmp_path)
    assert result["ok"]
    assert result["totals"]["absent"] == 1
    assert not audit["audit_grid"](tmp_path, strict=True)["ok"]
    monkeypatch.delitem(rules._VERIFIED, (ECI, "B123"))
    assert not audit["audit_grid"](tmp_path)["ok"]


@pytest.mark.usefixtures("grid_rules")
def test_grid_reviews_repeated_sightings_and_rejects_tampering(tmp_path):
    save_fragment(tmp_path, grid_data())
    other = save_fragment(tmp_path, grid_data("bebes", "Drift"))
    report = audit["audit_grid"](tmp_path)
    assert report["totals"] == {"mixed": 1}
    assert len(report["items"][0]["evidence"]) == 2
    assert report["counts"]["guard_misses"] == 1
    assert not report["ok"]
    other.write_bytes(b"not JSON")
    assert "SHA-256" in audit["audit_grid"](tmp_path)["errors"][0]["error"]


@pytest.mark.usefixtures("grid_rules")
@pytest.mark.parametrize(("photo", "edition"), [("other.jpg", "changed"), ("", "missing")])
def test_grid_photo_drift_cannot_change_the_audit_target(tmp_path, monkeypatch, photo, edition):
    monkeypatch.setitem(rules._ECI_FORMATS, "B123", SimpleNamespace(photo="expected.jpg"))
    monkeypatch.setitem(rules._LABELS, "B123", "Verified 1 L")
    data = grid_data()
    if photo:
        data["rows"][0][6] = f"https://cdn.grupoelcorteingles.es/SGFM/{photo}"
    save_fragment(tmp_path, data)
    report = audit["audit_grid"](tmp_path)
    entry = report["items"][0]["evidence"][0]
    assert entry["input_state"] == "expected"
    assert entry["edition"] == edition
    assert entry["target"] == ("Milk corrected", "Verified 1 L", MILK)
    assert not entry["guards"]["size"]
    assert not entry["format_ok"]
    assert report["counts"]["edition_mismatches"] == 1
    assert not report["ok"]


@pytest.mark.usefixtures("grid_rules")
def test_grid_retains_sold_out_evidence_but_requires_current_target(tmp_path):
    data = grid_data()
    data["rows"][0][-1] = False
    save_fragment(tmp_path, data)
    save_fragment(tmp_path, grid_data("bebes"))
    report = audit["audit_grid"](tmp_path)
    item = report["items"][0]
    assert item["format_ok"]
    assert not item["price_is_current"]
    assert len(item["evidence"]) == 2
    assert report["counts"]["not_current"] == 1
    assert report["totals"]["absent"] == 0
    assert not report["ok"]


@pytest.mark.usefixtures("grid_rules")
def test_local_grid_rejects_impossible_section_counts(tmp_path):
    data = grid_data()
    data["rows"].append([f"{ROOT}B456-other/", *data["rows"][0][1:]])
    data["count"] += 1
    save_fragment(tmp_path, data)
    report = audit["audit_grid"](tmp_path)
    assert "declared total" in report["errors"][0]["error"]
    assert not report["ok"]


@pytest.mark.usefixtures("grid_rules")
def test_grid_rejects_empty_missing_stock_and_mixed_sources(tmp_path):
    assert not audit["audit_grid"](tmp_path)["ok"]
    data = grid_data()
    data["rows"][0].pop()
    path = save_fragment(tmp_path, data)
    assert "availability" in audit["audit_grid"](tmp_path)["errors"][0]["error"]
    path.unlink()
    save_fragment(tmp_path, grid_data())
    save_fragment(tmp_path, {**grid_data("bebes"), "zone": "28224"})
    assert "Mixed" in audit["audit_grid"](tmp_path)["errors"][0]["error"]


@pytest.mark.usefixtures("grid_rules")
def test_worker_grid_requires_opening_and_verified_full_archive(tmp_path):
    folder = tmp_path / "raw" / ECI
    folder.mkdir(parents=True)

    def page_record(number, url, body, status=None):
        path = folder / f"{number}.gz"
        path.write_bytes(gzip.compress(body))
        sha = hashlib.sha256(body).hexdigest()
        return number, url, str(path.relative_to(tmp_path)), sha, status

    pages = [page_record(1, INITIAL_URL, b"<html>", 200)]
    for index, (slug, _) in enumerate(DEFAULT_SECTIONS, 2):
        data = grid_data(slug)
        pages.append(page_record(index, data["url"], json.dumps(data).encode()))

    def replay(records):
        return audit["audit"](ECI, 3, records, tmp_path)

    assert replay(pages)["ok"]
    assert not replay(pages[:-1])["ok"]
    assert not replay(pages[1:])["ok"]
    assert not replay([])["ok"]
    assert not audit["audit"](ECI, 3, pages, tmp_path, "partial")["ok"]
    pages[-1] = (99, "wrong", *pages[-1][2:])
    assert "URL" in replay(pages)["errors"][0]["error"]
    pages[0] = (*pages[0][:3], "bad", 200)
    assert "SHA-256" in replay(pages)["errors"][0]["error"]


@pytest.fixture
def history(tmp_path, monkeypatch, grid_rules):
    monkeypatch.setattr(audit["html"], "DEFAULT_SECTIONS", (("frescos", "Frescos"),))
    folder = tmp_path / "raw" / ECI
    folder.mkdir(parents=True)
    start = datetime(2026, 12, 23, tzinfo=UTC)
    end = start + timedelta(minutes=5)

    def page(number, sku, zone="28224", count=2, stock=""):
        body = f"""
        <span>Envío a</span><span>{zone}</span>
        <div data-lr-plp-total-pages="2"><p>({count})</p></div>
        <div class="artwork product">
        <div class="food-product-preview-responsive__status_flow">{stock}</div>
        <div class="food-product-preview-responsive__image_block"></div>
        <div class="food-prices__price">2,00 €</div>
        <a class="food-product-preview-responsive__description"
           href="/supermercado/{sku}-milk/">Milk</a>
        <span class="food-product-preview-responsive__sale_type">1 L</span>
        </div>""".encode()
        sha = hashlib.sha256(body).hexdigest()
        path = folder / f"{sha}.gz"
        path.write_bytes(gzip.compress(body))
        url = "/supermercado/frescos/" + ("2/" if number == 2 else "")
        return number, url, str(path.relative_to(tmp_path)), sha, 200, start

    pages = [page(1, "B123"), page(2, "B999")]

    def replay(records=pages, status="succeeded", expected=2, **kwargs):
        return audit["audit_html"](tmp_path, 229, records, status, start, end, expected, **kwargs)

    return pages, page, replay


def test_html_requires_full_scope_and_honest_dates(history):
    pages, page, replay = history
    report = replay()
    assert report["ok"], report["errors"]
    assert report["counts"]["products"] == 2
    assert report["source_zone"] == "28224"
    assert report["totals"] == {"correction_applicable": 1}
    assert report["items"][0]["evidence"][0]["sha256"] == pages[0][3]
    assert not replay(expected=3)["complete"]
    assert not replay(status="partial")["complete"]
    for records in (
        pages[:-1],
        pages[::-1],
        pages + pages[:1],
        [pages[0], page(2, "B123")],
        [pages[0], page(2, "B999", "24001")],
        [pages[0], page(2, "B999", count=3)],
        [page(1, "B123", count=3), page(2, "B999", count=3)],
    ):
        assert not replay(records)["complete"]
    earlier = pages[1][5] - timedelta(seconds=1)
    for index, value in [(1, INITIAL_URL), (3, "bad"), (4, 403), (5, earlier), (5, None)]:
        invalid = list(pages[1])
        invalid[index] = value
        assert not replay([pages[0], invalid])["complete"]


def test_html_sold_out_target_is_present_but_not_current(history):
    pages, page, replay = history
    result = replay([page(1, "B123", stock="Agotado temporalmente"), pages[1]])
    assert result["complete"]
    assert not result["ok"]
    assert result["counts"]["available_products"] == 1
    assert result["counts"]["not_current"] == 1
    assert result["items"][0]["price_is_current"] is False
    assert result["totals"]["absent"] == 0


def test_html_mode_is_explicit_and_never_a_grid_fallback(history, monkeypatch, tmp_path, capsys):
    pages, _, _ = history
    main = audit["main"]
    monkeypatch.setitem(
        main.__globals__, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path)
    )

    def load(ids, *, historical=False):
        assert ids == [229]
        if historical:
            return [(ECI, 229, "succeeded", pages, pages[0][5], pages[1][5], 2)]
        return [(ECI, 229, "succeeded", [p[:5] for p in pages])]

    monkeypatch.setitem(main.__globals__, "load", load)
    monkeypatch.setitem(main.__globals__, "targets", lambda chain: ["B123", "B456"])
    monkeypatch.setattr(sys, "argv", ["check", "--eci-html-run", "229"])
    assert main() == 0
    result = json.loads(capsys.readouterr().out)["runs"][0]
    assert result["totals"]["absent"] == 1
    assert result["counts"]["current"] == 1
    monkeypatch.setattr(sys, "argv", ["check", "--eci-html-run", "229", "--strict"])
    assert main() == 1
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["check", "--run", "229"])
    assert main() == 1
    assert "Missing ECI opening document" in capsys.readouterr().out


def test_default_does_not_require_eci_or_drop_regular_chains(monkeypatch, capsys, tmp_path):
    main = audit["main"]
    chains = {"aldi", "alimerka", "alcampo", "carrefour", "dia", "froiz", "gadis", "lupa"}
    chains.add("mercadona")
    assert set(audit["CHAINS"]) == chains
    runs = [(chain, i, "succeeded", []) for i, chain in enumerate(sorted(chains))]
    monkeypatch.setitem(main.__globals__, "load", lambda ids: runs)

    def report(chain, *_, strict=False):
        return {"chain": chain, "ok": True}

    monkeypatch.setitem(main.__globals__, "audit", report)
    monkeypatch.setattr(sys, "argv", ["check"])
    assert main() == 0
    data = json.loads(capsys.readouterr().out)
    assert data["not_audited"] == [ECI, "flyers"]
    assert {row["chain"] for row in data["runs"]} == chains
    runs.pop()
    assert main() == 1
    monkeypatch.setattr(sys, "argv", ["check", "--run", "316", "--grid-dir", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
