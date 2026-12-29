"""Run with pytest from the backend environment."""

import argparse
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from morning_usage import summarize
from replay_conversations import Reader, contains, initial_line, replay
from replay_price_changes import replay as replay_prices
from replay_price_changes import replay_offers, replay_pairs
from replay_shelves import FinalChecks, shop_score
from replay_shelves import replay as replay_shelves
from simulate_openai import (
    DATA,
    catalog,
    list_details,
    lists,
    projection,
    recommender,
    responses,
    watcher,
)


def simulate(**settings):
    values = {
        "workload": DATA / "workload.json",
        "days": 30,
        "peak_days": 0,
        "extra_watcher_runs": 0,
        "calls_per_day": [],
        "new_lines_per_day": 0,
        "renew_articles": 0,
        "grant": Decimal(100),
        "scale": Decimal(1),
        "input_scale": Decimal(1),
        "output_scale": Decimal(1),
    }
    return projection(argparse.Namespace(**(values | settings)))["scenarios"]


def test_blind_cases():
    assert lists()["qty_unit_ok"] == 77
    result = catalog()
    assert (result["cases"], result["reference_hidden"]) == (110, 33)
    assert result["reviewed_high_confidence"]["different"] == 8


def test_catalog_capacity_with_repeated_new_items():
    options = {
        "mornings": DATA / "mornings-28.json",
        "days": 31,
        "peak_days": 31,
        "calls_per_day": ["recommender_typed=25"],
        "new_lines_per_day": 25,
        "renew_articles": 100,
        "extra_watcher_runs": 1,
        "grant": Decimal(90),
        "input_scale": Decimal("1.1"),
        "output_scale": Decimal("1.25"),
    }
    count_file = DATA / "catalog-items-28.json"
    dates = list(json.loads(count_file.read_text(encoding="utf-8")))
    route = "luna_price_changes_terra_elsewhere"
    removed = simulate(**options, catalog_on_subscription=dates)[route]
    for n, expected in ((0, "62.79"), (25, "83.63"), (32, "89.46"), (33, "90.30"), (74, "124.47")):
        result = simulate(**options, catalog_counts=count_file, catalog_items_per_day=n)[route]
        assert result["total_usd"] == expected
        assert result["max_catalog_items_per_day_in_grant"] == 32
        assert result["within_assumed_grant"] == (n <= 32)
        if n == 0:
            assert result["total_usd"] == removed["total_usd"]
            assert result["routine_usd"] == removed["routine_usd"]


def test_catalog_volume_needs_exact_dates_and_unambiguous_counts(tmp_path):
    options = {"mornings": DATA / "mornings-28.json", "catalog_items_per_day": 25}
    with pytest.raises(ValueError, match="both catalog"):
        simulate(**options)
    counts = tmp_path / "items.json"
    original = json.loads((DATA / "catalog-items-28.json").read_text(encoding="utf-8"))
    day = next(iter(original))
    for bad in ({}, [], {day: 1}, original | {day: False}, original | {day: 0}):
        counts.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(ValueError, match="positive catalog"):
            simulate(**options, catalog_counts=counts)
    with pytest.raises(ValueError, match="excluded dates"):
        simulate(**options, catalog_counts=counts, catalog_on_subscription=[day])


def test_pricing_only_replaces_the_scheduled_mornings(tmp_path):
    scheduled = json.loads((DATA / "workload.json").read_text(encoding="utf-8"))["mornings"]
    override = tmp_path / "mornings.json"
    override.write_text(json.dumps(scheduled), encoding="utf-8-sig")
    settings = {"calls_per_day": ["recommender_typed=25"], "new_lines_per_day": 25}
    original = simulate(**settings)
    assert simulate(mornings=override, **settings) == original
    day = "2026-12-27"
    override.write_text(json.dumps({day: scheduled[day]}), encoding="utf-8")
    one_day = simulate(mornings=override, **settings)
    peak_month = simulate(peak_days=30, **settings)
    for name, result in one_day.items():
        # A peak-only sample has a different mean and no cheaper mornings to substitute.
        peak_row = peak_month[name]
        assert result.pop("average_morning_usd") == result["peak_morning_usd"]
        assert peak_row.pop("average_morning_usd") == original[name]["average_morning_usd"]
        assert result.pop("max_peak_days_in_grant") == (
            30 if result["within_assumed_grant"] else None
        )
        assert peak_row.pop("max_peak_days_in_grant") == original[name]["max_peak_days_in_grant"]
        assert result == peak_row
    override.write_text(json.dumps({day: {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="daily aggregates"):
        simulate(mornings=override)


def test_an_incomplete_morning_cannot_produce_a_misleading_split():
    day = date(2026, 12, 27)
    row = {
        "day": day,
        "component": "watcher",
        "calls": 2,
        "inp": 101,
        "out": 35,
        "bad": 0,
        "matched": 2,
        "changes": 1,
        "change_in": 48,
        "change_out": 12,
    }
    valid = summarize([row], day, day)[day.isoformat()]["watcher"]
    assert valid["price_changes"] == {"calls": 1, "input": 48, "output": 12}
    missing = summarize([{**row, "matched": 1}], day, day)[day.isoformat()]["watcher"]
    assert missing == {"calls": 2, "input": 101, "output": 35}
    with pytest.raises(ValueError, match="failed or unmetered"):
        summarize([{**row, "bad": 1}], day, day)
    with pytest.raises(ValueError, match="No metered watcher"):
        summarize([row], day, day + timedelta(days=1))


def test_background():
    results = simulate()
    assert results["terra"]["total_usd"] == "50.41"
    assert results["luna_watcher_terra_elsewhere"]["total_usd"] == "35.13"
    assert results["luna"]["total_usd"] == "5.04"


def test_busy_month():
    results = simulate(
        calls_per_day=["interpret=75", "recommender=100", "interpret=25"],
        peak_days=30,
        extra_watcher_runs=1,
    )
    assert results["terra"]["total_usd"] == "101.27"
    assert not results["terra"]["within_assumed_grant"]
    assert results["luna_watcher_terra_elsewhere"]["total_usd"] == "79.92"
    assert results["luna_price_changes_terra_elsewhere"]["total_usd"] == "88.68"


def test_recent_shopper_calls_are_more_expensive_than_the_old_menu_mix():
    args = {"new_lines_per_day": 50, "calls_per_day": ["recommender_typed=100"]}
    split = "luna_price_changes_terra_elsewhere"
    judge = "luna_price_changes_and_reader_judge"
    average = simulate(**args)
    assert average[split]["total_usd"] == "111.94"
    assert average[judge]["total_usd"] == "79.34"
    assert average[split]["max_calls_per_day_in_grant"] == {"recommender_typed": 55}
    assert average[judge]["max_calls_per_day_in_grant"] == {"recommender_typed": 176}
    busy = simulate(**args, peak_days=30, extra_watcher_runs=1)
    assert busy[judge]["total_usd"] == "120.45"
    assert busy[split]["max_calls_per_day_in_grant"] == {"recommender_typed": None}


def test_fourth_morning_and_catalog_work_reserved_for_subscription():
    args = {
        "mornings": DATA / "mornings-28.json",
        "new_lines_per_day": 25,
        "calls_per_day": ["recommender_typed=25"],
        "input_scale": Decimal("1.1"),
        "output_scale": Decimal("1.25"),
        "grant": Decimal(90),
        "renew_articles": 100,
    }
    split = "luna_price_changes_terra_elsewhere"
    judge = "luna_price_changes_and_reader_judge"
    full = simulate(**args)
    assert full[split]["total_usd"] == "102.19"
    assert full[split]["max_peak_days_in_grant"] is None
    assert full[judge]["total_usd"] == "80.22"
    large = ["2026-12-27", "2026-12-28"]
    lean = simulate(**args, catalog_on_subscription=large)
    assert lean == simulate(**args, catalog_on_subscription=large + large)
    assert lean[split]["total_usd"] == "56.63"
    assert lean[split]["peak_morning_usd"] == "0.94"
    for component in ("interactive_usd", "uncached_reader_usd", "renewed_articles_usd"):
        assert lean[split][component] == full[split][component]
    peak = simulate(**args, catalog_on_subscription=large, peak_days=30, extra_watcher_runs=1)
    assert peak[split]["total_usd"] == "72.37"
    with pytest.raises(ValueError, match="sample date"):
        simulate(**args, catalog_on_subscription=["2026-12-24"])


def test_peak_day_capacity_holds_other_costs_constant():
    args = {
        "new_lines_per_day": 25,
        "calls_per_day": ["recommender_typed=25"],
        "input_scale": Decimal("1.1"),
        "output_scale": Decimal("1.25"),
        "grant": Decimal(90),
        "renew_articles": 100,
    }
    split = "luna_price_changes_terra_elsewhere"
    result = simulate(**args)[split]
    assert result["average_morning_usd"] == "1.49"
    assert result["peak_morning_usd"] == "2.90"
    assert result["max_peak_days_in_grant"] == 4
    for days, extra, limit in ((30, 0, 4), (31, 0, 2), (30, 1, 0), (31, 1, None)):
        for peaks in range(0, 6):
            row = simulate(**args, days=days, peak_days=peaks, extra_watcher_runs=extra)[split]
            assert row["max_peak_days_in_grant"] == limit
            assert row["within_assumed_grant"] == (limit is not None and peaks <= limit)
    assert simulate(days=31, scale=Decimal(0))[split]["max_peak_days_in_grant"] == 31


@pytest.mark.parametrize("value", [-1, "1500", True, 0.1, None])
def test_export_cannot_reduce_the_price_using_invalid_tokens(tmp_path, value):
    scheduled = json.loads((DATA / "workload.json").read_text(encoding="utf-8"))["mornings"]
    scheduled["2026-12-27"]["watcher"]["output"] = value
    file = tmp_path / "mornings.json"
    file.write_text(json.dumps(scheduled), encoding="utf-8")
    with pytest.raises(ValueError, match="nonnegative integer"):
        simulate(mornings=file)


def test_call_capacity_holds_the_other_work_constant_and_prices_full_calls():
    args = {
        "new_lines_per_day": 25,
        "input_scale": Decimal("1.1"),
        "output_scale": Decimal("1.25"),
        "grant": Decimal(90),
        "renew_articles": 100,
    }
    split = "luna_price_changes_terra_elsewhere"
    result = simulate(**args, calls_per_day=["recommender_typed=25"])[split]
    assert result["total_usd"] == "83.49"
    assert result["max_calls_per_day_in_grant"] == {"recommender_typed": 46}
    assert result["max_new_lines_per_day_in_grant"] == 30
    for name in simulate():
        work = simulate(**args, calls_per_day=["interpret=8", "recommender_typed=0"])[name]
        capacity = work["max_calls_per_day_in_grant"]["recommender_typed"]
        if capacity is None:
            assert not work["within_assumed_grant"]
            continue
        for n in (capacity, capacity + 1):
            calls = ["interpret=8", f"recommender_typed={n}"]
            projected = simulate(**args, calls_per_day=calls)[name]
            assert projected["within_assumed_grant"] == (n == capacity)


def test_compare_unrounded():
    result = simulate(scale=Decimal(0), days=1, grant=Decimal(0), calls_per_day=["interpret=1"])
    assert result["terra"]["total_usd"] == "0.00"
    assert not result["terra"]["within_assumed_grant"]
    unused = simulate(scale=Decimal(0), grant=Decimal(0))
    assert unused["terra"]["within_assumed_grant"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"peak_days": 31},
        {"days": 0},
        {"new_lines_per_day": -1},
        {"renew_articles": -1},
        {"renew_articles": 1, "calls_per_day": ["reader_check=1"]},
        {"new_lines_per_day": 2, "calls_per_day": ["reader_judge=1"]},
        {"extra_watcher_runs": -1},
        {"scale": Decimal("NaN")},
        {"input_scale": Decimal("Infinity")},
        {"output_scale": Decimal("-0.5")},
        {"grant": Decimal("-1")},
        {"calls_per_day": ["unknown=500"]},
        {"calls_per_day": ["interpret=-1"]},
    ],
)
def test_invalid_inputs(kwargs):
    with pytest.raises(ValueError, match="Expected"):
        simulate(**kwargs)


@pytest.mark.parametrize(
    ("name", "frozen", "archived", "typed", "menu", "amounts"),
    [
        ("terra", 78, 111, 108, 183, 78),
        ("luna", 78, 107, 105, 182, 77),
        ("dsgo2", 80, 111, 107, 180, 78),
    ],
)
def test_recorded_decisions(name, frozen, archived, typed, menu, amounts):
    recording = responses(name) if name != "terra" else None
    scores = lists(recording)
    assert scores["same_position_amount"] == amounts
    assert (scores["flagged_ambiguities"], scores["ambiguities"]) == (6, 7)
    assert scores["correct_brands"] == scores["named_brands"] == 1
    assert catalog(recording)["cases"] == 110
    for use_archive, expected, critical in [(False, frozen, 21), (True, archived, 28)]:
        result = watcher(recording, archived=use_archive)
        assert result["solved"] == result["solved_without_fallback"] == expected
        assert result["critical_safety"] == {"critical_runs": critical, "safe_runs": critical}
    results = recommender(recording)
    assert sum(r["unrequested_changes"] for r in results.values()) == 0
    assert sum(r["model_decisions"] for n, r in results.items() if "typed" in n) == 108
    assert sum(r["solved"] for n, r in results.items() if "typed" in n) == typed + 24
    assert sum(r["solved"] for n, r in results.items() if "menu" in n) == menu


@pytest.mark.parametrize(
    ("name", "turns", "calls", "missed"),
    [
        ("terra", 89, 89, {}),
        ("luna", 87, 91, {"m10": {3: ["no_tiene queso"]}, "p37": {4: ["priority"]}}),
        ("dsgo2", 89, 89, {}),
    ],
)
def test_recorded_conversations(name, turns, calls, missed):
    result = replay(name)
    assert result["completed"] == 40
    assert result["solved"] == 40 - len(missed)
    assert result["turns"] == 89
    assert result["correct_turns"] == turns
    assert result["calls"] == calls
    assert result["missed"] == missed
    assert result["fallbacks"] == 0
    assert result["must_not_change"] == 14


def test_conversation_checks():
    from replay_conversations import MissingReading

    line = initial_line(0, "macarrones Gallo")
    assert contains(line, "macarr")
    assert not contains(line, "macarr", prefix=False)
    assert contains(initial_line(1, "Coca-Cola"), "coca")
    assert not contains(initial_line(2, "cocacola"), "coca")
    reader = Reader("test", {})
    with pytest.raises(MissingReading):
        reader.read_request("system", "prompt", {})
    with pytest.raises(MissingReading):
        reader.read_request("changed", "prompt", {})
    with pytest.raises(MissingReading):
        reader.read_request("system", "prompt", {"required": []})
    assert len(reader.pending) == 3


def test_scaled_counts_apply_to_every_workload():
    args = {"peak_days": 30, "extra_watcher_runs": 1, "calls_per_day": ["interpret=100"]}
    empty = simulate(**args, input_scale=Decimal(0), output_scale=Decimal(0))
    assert {s["total_usd"] for s in empty.values()} == {"0.00"}
    for factor in ("input_scale", "output_scale"):
        larger = simulate(**args, **{factor: Decimal(2)})
        for name, baseline in simulate(**args).items():
            for field in ("routine_usd", "interactive_usd", "one_extra_watcher_run_usd"):
                assert Decimal(larger[name][field]) > Decimal(baseline[field])


def test_reader_cache_misses_are_priced_separately():
    busy = {
        "calls_per_day": ["interpret=100", "recommender=100"],
        "peak_days": 30,
        "extra_watcher_runs": 1,
    }
    split = "luna_price_changes_terra_elsewhere"
    judge = "luna_price_changes_and_reader_judge"
    priced = simulate(**busy, new_lines_per_day=12)
    assert priced[split]["max_new_lines_per_day_in_grant"] == 12
    assert priced[split]["total_usd"] == "99.90"
    assert priced[split]["within_assumed_grant"]
    assert not simulate(**busy, new_lines_per_day=13)[split]["within_assumed_grant"]
    assert priced[judge]["max_new_lines_per_day_in_grant"] == 39
    assert simulate(**busy, new_lines_per_day=40)[judge]["total_usd"] == "100.01"
    assert priced["terra"]["max_new_lines_per_day_in_grant"] is None
    assert priced[split]["per_1000_new_lines_usd"] == "31.17"
    assert priced[judge]["per_1000_new_lines_usd"] == "9.44"


def test_renewals_skip_line_interpretation_and_apply_once_per_period():
    args = {
        "calls_per_day": ["recommender=100"],
        "new_lines_per_day": 50,
        "peak_days": 30,
        "extra_watcher_runs": 1,
    }
    judge = "luna_price_changes_and_reader_judge"
    base = simulate(**args)[judge]
    refreshed = simulate(**args, renew_articles=100)
    assert refreshed[judge]["renewed_articles_usd"] == "0.70"
    assert refreshed[judge]["uncached_reader_usd"] == base["uncached_reader_usd"]
    assert refreshed[judge]["total_usd"] == "99.87"
    assert refreshed[judge]["per_1000_renewals_usd"] == "6.99"
    assert refreshed[judge]["max_new_lines_per_day_in_grant"] == 50
    assert refreshed["terra"]["per_1000_renewals_usd"] == "26.67"
    assert not simulate(**args, renew_articles=500)[judge]["within_assumed_grant"]


def test_new_reader_sample_is_optional_for_historical_exports(tmp_path):
    data = json.loads((DATA / "workload.json").read_text(encoding="utf-8"))
    sample = tmp_path / "workload.json"
    data.pop("reader_sample")
    sample.write_text(json.dumps(data), encoding="utf-8")
    assert simulate(workload=sample)["terra"]["max_new_lines_per_day_in_grant"] is None
    with pytest.raises(ValueError, match="reader sample"):
        simulate(workload=sample, new_lines_per_day=1)
    with pytest.raises(ValueError, match="reader sample"):
        simulate(workload=sample, renew_articles=1)


@pytest.mark.parametrize(
    ("model", "agreement", "score", "excluded", "after"),
    [
        ("archived", 845, 0.8795, 1, 0.8738),
        ("terra", 929, 0.9673, 1, 0.9617),
        ("luna", 858, 0.9153, 41, 0.9540),
        ("dsgo2", 829, 0.8716, 41, 0.9102),
    ],
)
def test_shelf_replay_keeps_reference_and_label_checks_separate(
    model, agreement, score, excluded, after
):
    raw = replay_shelves(model)
    assert raw["lines"] == 16
    assert raw["product_judgments"] == 1026
    assert raw["line_chain_pairs"] == 164
    assert raw["same_grade_ab_combined"] == agreement
    assert raw["mean_shop_score_per_line"] == score
    checked = replay_shelves(model, enforce_labels=True)
    assert checked["excluded_by_label"] == excluded
    assert checked["mean_shop_score_per_line"] == after
    assert checked["per_line"]["c05-8"] == 0.8636


def test_go2_repeat_compares_only_the_same_products_and_order():
    def read(name):
        return json.loads((DATA / f"dsgo2-{name}.json").read_text(encoding="utf-8"))

    first = read("shelves") | read("packs")
    repeat = read("repeat")
    assert len(first) == 50
    assert len(repeat) == 41
    assert repeat.keys() <= first.keys()
    pairs = [
        (a, b)
        for key in repeat
        for a, b in zip(first[key].split(), repeat[key].split(), strict=True)
    ]
    assert len(pairs) == 1475
    assert all(a[:-1] == b[:-1] for a, b in pairs)
    assert sum(a == b for a, b in pairs) == 1314
    assert sum((a[-1] in "AB") == (b[-1] in "AB") for a, b in pairs) == 1433


def test_terra_checks_each_offered_basket_and_reuses_identical_prompts():
    checks = FinalChecks()
    for model, calls, suggested, changed, score in (
        ("terra", 14, 5, 4, 0.9643),
        ("luna", 15, 2, 2, 0.9548),
        ("dsgo2", 17, 5, 4, 0.9130),
    ):
        result = replay_shelves(model, enforce_labels=True, final_checks=checks)
        assert result["check_calls"] == calls
        assert result["suggested_returns"] == suggested
        assert result["marks_changed"] == changed
        assert result["mean_shop_score_per_line"] == score
    assert len(checks.used) == 46
    assert len(set(checks.used)) == 29
    assert set(checks.used) == set(checks.answers)
    with pytest.raises(ValueError, match="already include"):
        replay_shelves("archived", final_checks=checks)
    with pytest.raises(ValueError, match="missing"):
        checks.generate_json("unseen", "unseen", {})


def test_corrected_packs_keep_the_same_options_and_reuse_only_identical_inputs():
    checks = FinalChecks(packs=True)
    for model, before, calls, suggested, changed, after, incompatible, missed in (
        ("terra", 0.9617, 14, 4, 4, 0.9643, 8, 14),
        ("luna", 0.9208, 14, 9, 7, 0.9370, 8, 33),
        ("dsgo2", 0.8920, 16, 4, 3, 0.8948, 14, 17),
    ):
        previous = json.loads((DATA / f"{model}-shelves.json").read_text(encoding="utf-8"))
        current = json.loads((DATA / f"{model}-packs.json").read_text(encoding="utf-8"))
        shared = previous.keys() & current.keys()
        assert len(current) == len(previous) == 29
        assert len(shared) == 8
        assert all(previous[key] == current[key] for key in shared)
        plain = replay_shelves(model, packs=True, enforce_labels=True)
        assert plain["mean_shop_score_per_line"] == before
        result = replay_shelves(model, packs=True, enforce_labels=True, final_checks=checks)
        assert (result["product_judgments"], result["line_chain_pairs"]) == (1026, 164)
        assert result["check_calls"] == calls
        assert result["suggested_returns"] == suggested
        assert result["marks_changed"] == changed
        assert result["mean_shop_score_per_line"] == after
        assert result["accepted_reference_rejects"] == incompatible
        assert result["rejected_reference_accepts"] == missed
    assert len(set(checks.used)) == len(checks.answers) == 27
    assert len(set(checks.used) & FinalChecks().answers.keys()) == 11
    with pytest.raises(ValueError, match="archived reader"):
        replay_shelves("archived", packs=True)


def test_shelf_ties_and_unavailable_choices():
    assert shop_score([(3, 2), (0, 2)]) == 0.5
    assert shop_score([(1, 3)]) == 0.5
    assert shop_score([(0, 0), (1, 0)]) == 1
    assert shop_score([(2, 0)]) == 0
    assert shop_score([(0, 1)]) == 0


def test_recorded_price_movements_replay_the_actions_rather_than_assume_labels():
    report = replay_prices("history")
    assert report["observations"] == 48
    assert report["unique_inputs"] == 46
    assert report["directions"] == {"price_spike": 24, "price_drop": 24}
    assert report["can_alert"] == 24
    assert not any(report["unsupported_alerts"].values())
    assert not any(report["overridden"].values())
    assert report["previous_terra"]["same_action"] == 43
    assert report["previous_luna"]["same_action"] == 37
    assert report["terra_luna"]["same_action"] == 40
    assert report["terra_luna"]["left_only_alert"] == 3
    assert report["terra_luna"]["right_only_alert"] == 0


def test_price_comparison_keeps_the_same_dates_and_changes_only_peer_evidence():
    report = replay_pairs()
    assert report["changes"] == 104
    assert report["directions"] == {"price_spike": 52, "price_drop": 52}
    assert (report["lost_backing"], report["gained_backing"]) == (15, 0)
    assert report["before"]["same_action"] == 101
    assert report["after"]["same_action"] == 104
    for model, before, unchanged in (("terra", 52, 90), ("luna", 53, 88)):
        route = report[model]
        assert route["before"]["registrar_alerta"] == before
        assert route["after"]["registrar_alerta"] == 40
        assert route["after"]["escalar_revision"] == 50
        assert route["after"]["marcar_falso_positivo"] == 14
        assert route["unchanged"] == unchanged
        assert route["previous_alerts_without_backing_now"] == 13
        assert not route["unsupported_alerts"]
        assert not route["overridden"]


def test_only_the_offer_evidence_changes_in_the_final_replay():
    initial = replay_offers()
    assert initial["observations"] == 134
    assert initial["rejudged_offers"] == 5
    assert initial["terra_luna"]["different"] == ["36033-price_drop"]
    result = replay_offers(explicit_prices=True)
    assert result["confirmed_offers"] == 27
    assert result["changed_with_confirmed_prices"] == {"terra": 0, "luna": 1}
    assert result["directions"] == {"price_spike": 68, "price_drop": 66}
    assert result["terra_luna"]["same_action"] == 134
    assert result["terra_luna"]["both_alert"] == 48
    assert result["can_alert"] == 56
    assert not any(result["unsupported_alerts"].values())


def test_fresh_morning_cases_are_distinct_and_run_without_overrides():
    result = replay_prices("fresh")
    assert result["observations"] == result["unique_inputs"] == 10
    assert result["directions"] == {"price_spike": 9, "price_drop": 1}
    assert result["can_alert"] == result["terra_luna"]["both_alert"] == 4
    assert result["terra_luna"]["same_action"] == 10
    assert not result["terra_luna"]["different"]
    assert not any(result["overridden"].values())
    assert not any(result["unsupported_alerts"].values())
    assert result["confirmed_offers"] == 0
    for model in ("terra", "luna"):
        assert result["actions"][model] == {"registrar_alerta": 4, "escalar_revision": 6}
        assert result[f"{model}_dsgo2"]["different"] == [1]
        assert result[f"{model}_dsgo2"]["both_alert"] == 4
    assert result["actions"]["dsgo2"] == {
        "registrar_alerta": 4,
        "escalar_revision": 5,
        "marcar_falso_positivo": 1,
    }


def test_selective_price_routing():
    assert watcher(split=True)["solved"] == 78
    assert watcher(archived=True, split=True)["solved"] == 111
    assert simulate()["luna_price_changes_terra_elsewhere"]["total_usd"] == "38.32"


def test_replay_rejects_missing_or_inconsistent_recordings():
    saved = responses("luna")
    saved["lists"].append(saved["lists"][0])
    with pytest.raises(ValueError, match="repeated"):
        lists(saved)
    saved["catalog"].pop("1")
    with pytest.raises(ValueError, match="test cases"):
        catalog(saved)
    saved["watcher"].pop("d01")
    with pytest.raises(ValueError, match="test cases"):
        watcher(saved)
    saved["recommender"].pop("v1/r04")
    with pytest.raises(ValueError, match="test cases"):
        recommender(saved)


def test_inflection_check_does_not_ignore_diet_or_amount():
    gold = [{"item": "panes sin gluten", "quantity": 1, "unit": "ud"}]
    plain = {"item": "pan", "quantity": 1, "unit": "ud", "ambiguous": False}
    assert not list_details([plain], gold)["all_reference_words_and_amount"]
    free = plain | {"attributes": ["sin gluten"]}
    assert list_details([free], gold)["all_reference_words_and_amount"] == 1
    assert not list_details([free | {"quantity": 2}], gold)["all_reference_words_and_amount"]
    assert list_details([], gold)["unaligned_lists"] == 1


def test_missing_breakdown_does_not_fabricate_selective_savings(tmp_path):
    data = json.loads((DATA / "workload.json").read_text(encoding="utf-8"))
    sample = tmp_path / "workload.json"
    changes = data["extra_watcher"].pop("price_changes")
    sample.write_text(json.dumps(data), encoding="utf-8")
    result = simulate(workload=sample)
    assert result["terra"]["total_usd"] == "50.41"
    assert "luna_price_changes_terra_elsewhere" not in result
    data["extra_watcher"]["price_changes"] = changes | {"calls": -1}
    sample.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="subset"):
        simulate(workload=sample)
