"""Only packet counts supported by an exact retailer label are counted as such."""

from dataclasses import replace
from decimal import Decimal

import pytest

from smart_basket.ingestion.base import ProductObservation
from smart_basket.ingestion.store import _quality_checked
from smart_basket.ingestion.verified_sizes import verified_size
from smart_basket.packet_counts import POCKET_PACKS, counts_packets


@pytest.mark.parametrize(("chain", "sku"), list(POCKET_PACKS))
def test_pocket_labels_keep_packets_without_inventing_a_tissue_count(chain, sku):
    name, packaging, count, label = POCKET_PACKS[chain, sku]
    before = ProductObservation(
        sku, name, packaging, None, None, Decimal(count), "ud", 1, Decimal("1.50"), None
    )
    actual = _quality_checked(before, chain_code=chain)
    assert (actual.base_quantity, actual.pack_count, actual.base_unit) == (1, count, "ud")
    assert actual.name == label
    assert actual.packaging == f"{count} paquetes de bolsillo"
    row = {"name": label, "base_quantity": 1, "base_unit": "ud", "pack_count": count}
    assert counts_packets(row)
    assert not counts_packets({**row, "base_quantity": 7})
    assert not counts_packets({**row, "pack_count": count + 1})
    assert verified_size(chain, replace(before, sku=sku + "1")) is None
    assert verified_size(chain, replace(before, name=name + " 10x9")) is None
    assert verified_size(chain, replace(before, packaging="10 x 9")) is None
    assert verified_size(chain, replace(before, base_quantity=Decimal(count + 1))) is None
    assert verified_size(chain, replace(before, base_quantity=Decimal(7), pack_count=count)) is None
