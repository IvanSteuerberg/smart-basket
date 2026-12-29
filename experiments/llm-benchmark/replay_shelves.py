"""Replay a previously opened sample of shelf judgments, including in-store tie scoring."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from contextlib import nullcontext
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from statistics import mean

from smart_basket.reader.reading import Article, agreed, judge, settled
from smart_basket.reader.service import PRODUCTS_PER_CALL, ShelfReader
from smart_basket.reader.shelves import ShelfProduct, Shelves, _size
from smart_basket.recommender.catalog import _declares, _line_claims

DATA = Path(__file__).parent / "terra-20261228"
SAMPLE = "f7697c222028034e7e14c0d6ab38f8e5af647e52d0f7cc40803b706ad3f2c0ca"


def sample() -> list[dict]:
    raw = (DATA / "shelves.jsonl").read_text(encoding="utf-8")
    if sha256(raw.encode()).hexdigest() != SAMPLE:
        raise ValueError("Shelf fixtures changed")
    return [json.loads(row) for row in raw.splitlines()]


def prompt_id(system, prompt, schema):
    contract = json.dumps([system, prompt, schema], sort_keys=True, ensure_ascii=False)
    return sha256(contract.encode()).hexdigest()


class Recorded:
    def __init__(self, model: str, *, packs: bool = False):
        variant = "packs" if packs else "shelves"
        self.answers = json.loads((DATA / f"{model}-{variant}.json").read_text(encoding="utf-8"))

    def generate_json(self, system, prompt, schema):
        key = prompt_id(system, prompt, schema)
        if key not in self.answers:
            raise ValueError("Shelf prompt changed or recording is missing")
        response = self.answers.pop(key)
        marks = [int(n) for n in re.findall(r"(\d+)\s*[:.=-]?\s*[ABCMN]\b", response.upper())]
        count = len(prompt.split("\nPRODUCTOS:\n", 1)[1].splitlines())
        if marks != list(range(1, count + 1)):
            raise ValueError("Expected one mark per product in presentation order")
        return {"marks": response}


class FinalChecks:
    """Different judges can propose identical baskets. Reuse the same blind check across them."""

    def __init__(self, *, packs: bool = False):
        path = DATA / ("terra-pack-checks.json" if packs else "terra-final-checks.json")
        self.answers = json.loads(path.read_text(encoding="utf-8"))
        self.used = []
        self.proposed = 0

    def generate_json(self, system, prompt, schema):
        key = prompt_id(system, prompt, schema)
        if key not in self.answers:
            raise ValueError("Final check changed or recording is missing")
        self.used.append(key)
        answer = self.answers[key]
        self.proposed += len(answer["returned"])
        return answer


def product(row: list, position: int, *, packs: bool = False) -> ShelfProduct:
    pid, chain, canonical, name, article, size, price, _, _ = row
    amount, _, number = size.partition(" en ")
    value, unit = amount.split()
    quantity = Decimal(value.replace(",", "."))
    count = int(number or 1) if packs else 1
    if packs:
        size = _size(quantity, unit, count)
    # The original archive already preserves shelf order. Only the sort position matters here.
    return ShelfProduct(
        product_id=pid,
        chain_id=chain,
        name=name,
        size=size,
        canonical_id=canonical,
        article=article,
        category_id=0,
        shelf=f"{position:04}",
        rank=0,
        price=Decimal(price),
        unit_price=float(Decimal(price) / (quantity * count)),
    )


def line_marks(case: dict, provider: Recorded, products: list[ShelfProduct]) -> list[int]:
    found = {}
    for start in range(0, len(products), PRODUCTS_PER_CALL):
        chunk = products[start : start + PRODUCTS_PER_CALL]
        found.update(judge(provider, case["line"], case["meaning"], chunk))
    final = agreed(settled(found), case["line"], products)
    return [final[p.product_id] for p in products]


def shop_score(pairs: list[tuple[int, int]]) -> float:
    """Credit tied best choices in proportion to how many satisfy the reference intention."""
    wanted = max(ref for ref, _ in pairs)
    offered = max(value for _, value in pairs)
    if not offered:
        return float(wanted <= 1)
    if not wanted:
        return 0.0
    valid = [ref >= min(wanted, 2) for ref, value in pairs if value == offered]
    # The reference would only accept this alternative with an explicit warning.
    return mean(valid) * (0.5 if offered >= 2 and wanted == 1 else 1.0)


def replay(
    model: str,
    *,
    enforce_labels: bool = False,
    final_checks: FinalChecks | None = None,
    packs: bool = False,
) -> dict:
    if packs and model == "archived":
        raise ValueError("The archived reader did not see the corrected packs")
    provider = None if model == "archived" else Recorded(model, packs=packs)
    if final_checks and provider is None:
        raise ValueError("The archived decisions already include their original review")
    if final_checks:
        reviewer = ShelfReader(final_checks, final_checks, Shelves([]), nullcontext, "offline")
        before, suggested = len(final_checks.used), final_checks.proposed
    changed = 0
    results = {}
    count = exact = incompatible = missed = shops = excluded = 0
    for case in sample():
        rows = case["products"]
        products = [product(row, n, packs=packs) for n, row in enumerate(rows)]
        scores = (
            [row[-1] for row in rows] if provider is None else line_marks(case, provider, products)
        )
        if final_checks:
            marks = {p.product_id: v for p, v in zip(products, scores, strict=True)}
            article = Article(0, case["line"], case["meaning"], ())
            final = reviewer._checked(article, marks, products)
            changed += sum(final[key] != value for key, value in marks.items())
            scores = [final[p.product_id] for p in products]
        groups = defaultdict(list)
        claims = _line_claims(case["line"]) if enforce_labels else frozenset()
        for row, mark in zip(rows, scores, strict=True):
            if mark and claims and not _declares({"name": row[3]}, claims):
                mark = 0
                excluded += 1
            reference = row[-2]
            count += 1
            exact += int(min(mark, 2) == min(reference, 2))
            incompatible += int(mark >= 2 and reference == 0)
            missed += int(mark == 0 and reference >= 2)
            groups[row[1]].append((reference, mark))
        shops += len(groups)
        results[case["id"]] = mean(shop_score(group) for group in groups.values())
    if provider is not None and provider.answers:
        raise ValueError("Unused shelf recordings")
    result = {
        "lines": len(results),
        "product_judgments": count,
        "excluded_by_label": excluded,
        "line_chain_pairs": shops,
        "same_grade_ab_combined": exact,
        "accepted_reference_rejects": incompatible,
        "rejected_reference_accepts": missed,
        "mean_shop_score_per_line": round(mean(results.values()), 4),
        "per_line": {k: round(v, 4) for k, v in results.items()},
    }

    if final_checks:
        result.update(
            check_calls=len(final_checks.used) - before,
            suggested_returns=final_checks.proposed - suggested,
            marks_changed=changed,
        )
    return result


if __name__ == "__main__":
    models = ["archived", "terra", "luna", "dsgo2"]
    checks = FinalChecks()
    report = {}
    for tag in models:
        report[tag] = {"raw": replay(tag), "checked": replay(tag, enforce_labels=True)}
        if tag != "archived":
            report[tag]["reviewed"] = replay(tag, enforce_labels=True, final_checks=checks)
    if set(checks.used) != set(checks.answers):
        raise ValueError("Unused final checks")
    pack_checks = FinalChecks(packs=True)
    for tag in models[1:]:
        report[tag]["packs"] = replay(tag, packs=True, enforce_labels=True)
        report[tag]["packs_reviewed"] = replay(
            tag, packs=True, enforce_labels=True, final_checks=pack_checks
        )
    if set(pack_checks.used) != set(pack_checks.answers):
        raise ValueError("Unused final checks for multipacks")
    print(json.dumps(report, indent=2))
