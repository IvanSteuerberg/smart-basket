"""Weekly shopping times, interpreted conservatively for incomplete OSM data."""

from datetime import date

import pytest

from smart_basket.stores.hours import weekly_hours

SUNDAY = date(2026, 12, 27)


@pytest.mark.parametrize(
    ("raw", "status", "slots"),
    [
        (None, "unknown", ()),
        ("PH 10:00-17:00", "unknown", ()),
        ("Mo off", "unknown", ()),
        ("Su off", "closed", ()),
        ("Mo-Sa 09:00-21:30", "closed", ()),
        ("Mo-Sa 09:00-22:00; Su 10:00-22:00", "open", ("10:00–22:00",)),
        ("PH,Mo-Su 09:30-21:30", "open", ("09:30–21:30",)),
        ("Fr-Mo 09:00-14:00,16:30-20:30", "open", ("09:00–14:00", "16:30–20:30")),
        ("Mo-Su 09:00-18:00; Su off", "closed", ()),
        ("24/7", "open", ("00:00–24:00",)),
        ("Sa 21:00-02:00", "open", ("00:00–02:00",)),
        ("Su 20:00-00:00", "open", ("20:00–24:00",)),
        ("Mo-Fr 10:00-17:00; Su by appointment", "unknown", ()),
        ("Mo-Sa 09:00-24:30", "unknown", ()),
        ("Su[1] 09:00-22:00", "unknown", ()),
    ],
)
def test_sunday_hours(raw, status, slots):
    assert weekly_hours(raw, SUNDAY) == (status, slots)
