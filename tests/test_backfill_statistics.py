"""Tests for scripts/backfill_statistics.py: pages, columns, hourly values, report.

Pages are synthetic or come from tests/mock_api_server.py (invented IDs,
values and names), never from a capture of the real website.
"""

import importlib.util
import io
import math
import re
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from aiohttp import web
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    async_list_statistic_ids,
    statistics_during_period,
)
from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import (
    DistanceConverter,
    PressureConverter,
    SpeedConverter,
    TemperatureConverter,
)
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.mobile_alerts import web_viewer
from custom_components.mobile_alerts.api import MobileAlertsApi
from tests import mock_api_server
from tests.mock_api_server import (
    VIEWER_DEAD_DEVICE,
    VIEWER_PHONE_ID,
    _viewer_overview,
    _viewer_start_page,
)

SCRIPT = Path(__file__).parent.parent / "scripts" / "backfill_statistics.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("backfill_statistics", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


backfill = _load_script()
Stat = backfill.Stat

VENDOR_ID = "00000000-0000-0000-0000-000000000000"  # the mock's


def _page(rows, columns=("Temperatur", "Luftfeuchte")) -> str:
    """A device page like the website's: form, then the table."""
    head = "".join(f'<th class="measurement">{label}</th>' for label in columns)
    body = "".join(
        f'<tr><td class="timestamp">{time}</td>'
        + "".join(f'<td class="measurement">{cell}</td>' for cell in cells)
        + "</tr>"
        for time, cells in rows
    )
    return (
        "<html><body><table><tr><th>Sensor</th></tr><tr><td>menu</td></tr></table>"
        '<form id="MeasurementDetails"><input name="deviceid" type="hidden" '
        'value="0300CAFE0001"><table class="table table-striped">'
        f'<tr><th class="timestamp">Zeitpunkt</th>{head}</tr>{body}</table>'
        "</form></body></html>"
    )


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("-9,9 C", (-9.9, "°C")),
        ("21,3 °C", (21.3, "°C")),
        ("45,0%", (45.0, "%")),
        ("45%", (45.0, "%")),
        ("1013,2 hPa", (1013.2, "hPa")),
        ("3.2 m/s", (3.2, "m/s")),
        ("4,3 km/h", (pytest.approx(4.3 / 3.6), "m/s")),  # wind on the page
        ("Nordost", (45.0, "°")),  # wind direction as the page shows it
        ("Süd-Südwest", (202.5, "°")),
        ("ssw", (202.5, "°")),
        ("Sued", (180.0, "°")),
        ("Nordnordwest", (337.5, "°")),
        ("Norden", (0.0, "°")),  # the page's north
        ("Osten", (90.0, "°")),
        ("Sueden", (180.0, "°")),
        ("Westen", (270.0, "°")),
        ("−0,5 C", (-0.5, "°C")),
        ("850 ppm", (850.0, "ppm")),
        (" 0,3\xa0mm ", (0.3, "mm")),
        ("---", None),
        ("nein", None),
        ("12,0 K", None),
        ("", None),
    ],
)
def test_parse_value(cell, expected):
    """Decimal comma or point, the unit from the cell; anything else unreadable."""
    assert backfill.parse_value(cell) == expected


def test_parse_measurements():
    """The table with a timestamp header; times on the page clock, newest first."""
    table = backfill.parse_measurements(
        _page(
            [
                ("05.12.2026 23:56:12", ["-1,2 C", "88,0%"]),
                ("05.12.2026 23:49:09", ["-1,1 C", "87,5%"]),
            ],
            columns=("Temperatur Au&szlig;en", "Luftfeuchte"),
        )
    )

    assert table.columns == ["Temperatur Außen", "Luftfeuchte"]
    assert table.rows == [
        (datetime(2026, 12, 5, 23, 56, 12, tzinfo=UTC), ["-1,2 C", "88,0%"]),
        (datetime(2026, 12, 5, 23, 49, 9, tzinfo=UTC), ["-1,1 C", "87,5%"]),
    ]
    assert table.earliest is None  # no date pickers' script
    assert backfill.parse_measurements(_page([])).rows == []
    # The date pickers' earliest date, on the page clock
    script = "<script>var minDate = moment.unix(1788739200);</script>"
    assert backfill.parse_measurements(_page([]) + script).earliest == datetime(
        2026, 9, 7, tzinfo=UTC
    )
    script = "<script>var minDate = moment.unix(99999999999);</script>"
    assert backfill.parse_measurements(_page([]) + script).earliest is None


@pytest.mark.parametrize(
    ("page", "message"),
    [
        ("<html><p>Our new dashboard</p></html>", "no table"),
        (_page([("2026-12-05 23:56", ["1,0 C", "50%"])]), "time '2026-12-05 23:56'"),
        (_page([("05.12.2026 23:56:12", ["1,0 C"])]), "rows don't fit"),
    ],
)
def test_parse_measurements_changed(page, message):
    """A page that doesn't look like the measurement page stops the run."""
    with pytest.raises(backfill.WebsiteError, match=message):
        backfill.parse_measurements(page)


def test_parse_overview():
    """Sensors with their names, and the fields the device links carry."""
    overview = backfill.parse_overview(_viewer_overview(VIEWER_PHONE_ID))

    assert overview.sensors["090005AC99E3"] == "Wohnzimmer / Sofa"
    assert overview.vendor_id == VENDOR_ID
    assert overview.app_bundle == "de.synertronixx.remotemonitor"


def test_parse_overview_otherwise():
    """Unknown phone ID, no sensors, or a changed page."""
    with pytest.raises(backfill.UnknownPhoneIdError):
        backfill.parse_overview(_viewer_start_page("unknown"))
    empty = '<a href="/Home/SensorsOverview?phoneid=1">Sensors</a>'
    assert backfill.parse_overview(empty).sensors == {}
    with pytest.raises(backfill.WebsiteError, match="changed"):
        backfill.parse_overview("<html><p>Our new dashboard</p></html>")


TS = int(datetime(2026, 11, 3, 13, 4, 20, tzinfo=UTC).timestamp())
MEASUREMENT = {
    "idx": 7,
    "ts": TS,
    "c": TS + 40,
    "lb": False,
    "t1": 21.3,
    "t2": -2.5,
    "h": 45.0,
    "h2": 88.0,
}
STATION = ("Temperatur Innen", "Luftfeuchte Innen", "Temperatur Außen", "Luft Außen")


def _table(rows) -> "backfill.Table":
    return backfill.Table(
        list(STATION), [(backfill.page_time(time), cells) for time, cells in rows]
    )


def test_check_columns():
    """The API's reading is found at its time plus the offset; columns by value."""
    table = _table(
        [
            ("03.11.2026 14:11:23", ["21,4 C", "45,0%", "-2,6 C", "88,0%"]),
            ("03.11.2026 14:04:20", ["21,3 C", "45,0%", "-2,5 C", "88,0%"]),
            ("03.11.2026 13:57:17", ["21,3 C", "45,0%", "-2,5 C", "87,0%"]),
        ]
    )

    assert backfill.check_columns(table, MEASUREMENT) == backfill.ColumnCheck(
        {0: "t1", 1: "h", 2: "t2", 3: "h2"}, timedelta(hours=1), "ts"
    )


def test_api_times():
    """The API's times also as text or with decimals, as some of its values."""
    table = _table([("03.11.2026 14:04:20", ["21,3 C", "45,0%", "-2,5 C", "88,0%"])])
    found = backfill.ColumnCheck(
        {0: "t1", 1: "h", 2: "t2", 3: "h2"}, timedelta(hours=1), "ts"
    )
    for stamp in (str(TS), float(TS), f"{TS}.6"):
        measurement = {**MEASUREMENT, "ts": stamp}
        assert backfill.check_columns(table, measurement) == found, stamp
        assert backfill._last_seen(measurement) == datetime.fromtimestamp(TS, UTC)
    device = backfill.Device(
        "0300CAFE0001", "Attic", [], columns=list(STATION), rows=dict(table.rows)
    )
    assert backfill._unchecked_text(device, {"ts": str(TS), "c": "soon"})[0] == (
        "  Attic: the API's last reading: ts 2026-11-03 13:04:20 UTC; "
    )
    # Not a time: as if missing
    for stamp in ("soon", None, True, -1, 2**32, math.nan):
        assert backfill._last_seen({"ts": stamp}) == datetime.fromtimestamp(0, UTC)


def test_check_columns_cases():
    """Ties by key order; the arrival time; stable values; no reading."""
    same = {**MEASUREMENT, "t2": 21.3}
    row = ["21,3 C", "45,0%", "21,3 C", "88,0%"]
    assert backfill.check_columns(
        _table([("03.11.2026 14:04:20", row)]), same
    ).columns == {0: "t1", 1: "h", 2: "t2", 3: "h2"}

    row = ["21,3 C", "45,0%", "-2,5 C", "88,0%"]
    arrived = backfill.check_columns(
        _table([("03.11.2026 14:05:00", row)]), MEASUREMENT
    )
    assert (arrived.time_field, arrived.offset) == ("c", timedelta(hours=1))
    # Rows at both times: the measured time wins
    both = _table([("03.11.2026 14:05:00", row), ("03.11.2026 14:04:20", row)])
    assert backfill.check_columns(both, MEASUREMENT).time_field == "ts"

    # The same values again 15 minutes later: the whole hour wins ...
    stable = _table([("03.11.2026 14:19:20", row), ("03.11.2026 14:04:20", row)])
    assert backfill.check_columns(stable, MEASUREMENT).offset == timedelta(hours=1)
    # ... but two whole hours can't be told apart
    twice = _table([("03.11.2026 15:04:20", row), ("03.11.2026 14:04:20", row)])
    assert backfill.check_columns(twice, MEASUREMENT) is None
    # ... nor two quarter hours; then the arrival time isn't tried either
    quarters = _table(
        [
            ("03.11.2026 14:34:20", row),
            ("03.11.2026 14:19:20", row),
            ("03.11.2026 14:05:00", row),
        ]
    )
    assert backfill.check_columns(quarters, MEASUREMENT) is None

    other = _table([("03.11.2026 14:04:20", ["21,3 C", "45,0%", "-2,4 C", "88,0%"])])
    assert backfill.check_columns(other, MEASUREMENT) is None
    seconds_off = _table([("03.11.2026 14:04:21", row)])
    assert backfill.check_columns(seconds_off, MEASUREMENT) is None
    # A column the API's values can't be read from (a water flag) is left out
    water = backfill.Table(
        ["Temperatur", "Luftfeuchte", "Wasser"],
        [(backfill.page_time("03.11.2026 14:04:20"), ["21,3 C", "45,0%", "nein"])],
    )
    flagged = {"ts": TS, "t1": 21.3, "h": 45.0, "t2": 0}
    assert backfill.check_columns(water, flagged).columns == {0: "t1", 1: "h"}
    contact = {"ts": TS, "w": False}
    assert (
        backfill.check_columns(_table([("03.11.2026 14:04:20", row)]), contact) is None
    )
    # The API sends wind speeds in m/s as text, the page shows km/h (as seen)
    wind = backfill.Table(
        ["Windgeschwindigkeit", "Böe", "Windrichtung"],
        [
            (
                backfill.page_time("03.11.2026 14:04:20"),
                ["4,3 km/h", "10,8 km/h", "Nordost"],
            )
        ],
    )
    sent = {"ts": TS, "ws": "1.2", "wg": "3", "wd": 2, "ap": "n/a"}
    # The direction: the API's 0-15 times 22.5° (2: 45°, "Nordost")
    assert backfill.check_columns(wind, sent).columns == {
        0: "ws",
        1: "wg",
        2: "wd_degrees",
    }
    numbers = [backfill._number(value) for value in (3, 1.5, "0.6", "n/a", None, True)]
    assert numbers == [3.0, 1.5, 0.6, None, None, None]


def _at(minutes: float) -> datetime:
    return datetime(2026, 11, 3, 10, tzinfo=UTC) + timedelta(minutes=minutes)


def test_hourly_statistics():
    """Each value holds until the next, at most `hold`; 5-minute means averaged."""
    hours = backfill.hourly_statistics(
        [(_at(30), 22.0), (_at(0), 20.0)], timedelta(hours=1)
    )

    assert hours == {
        _at(0): Stat(21.0, 20.0, 22.0),
        _at(60): Stat(22.0, 22.0, 22.0),  # held until 11:30
    }
    # The first value in the middle of a window counts from its own time
    assert backfill.hourly_statistics([(_at(2), 5.0)], timedelta(minutes=3)) == {
        _at(0): Stat(5.0, 5.0, 5.0)
    }
    # No hour in a gap longer than `hold`
    gap = backfill.hourly_statistics(
        [(_at(0), 1.0), (_at(185), 2.0)], timedelta(minutes=20)
    )
    assert sorted(gap) == [_at(0), _at(180)]
    assert backfill.hourly_statistics([], timedelta(hours=1)) == {}


def test_hourly_circular_mean():
    """Angles: 350° and 10° average to 0°, not 180°; min and max as numbers."""
    samples = [(_at(0), 350.0), (_at(30), 10.0), (_at(60), 90.0), (_at(75), 180.0)]
    samples.append((_at(120), 270.0))

    hours = backfill.hourly_statistics(samples, timedelta(hours=1), circular=True)

    north = Stat(0.0, 0.0, 0.0)
    assert backfill._difference(hours[_at(0)], north, "mean", True) == pytest.approx(
        0.0, abs=1e-9
    )
    assert (hours[_at(0)].min, hours[_at(0)].max) == (10.0, 350.0)
    # 15 minutes at 90°, 45 at 180°: the direction of the summed vectors
    assert hours[_at(60)].mean == pytest.approx(
        math.degrees(math.atan2(0.25, -0.75)) % 360
    )
    assert hours[_at(120)].mean == pytest.approx(270.0)  # not -90°
    arithmetic = backfill.hourly_statistics(samples, timedelta(hours=1))
    assert arithmetic[_at(0)].mean == pytest.approx(180.0)


def test_compare_angles():
    """Mean angles the smaller way round: 355° and 5° are 10° apart."""
    entity = backfill.Entity("sensor.direction", "0B00CAFE0001", "wd_degrees", "°")
    ours, theirs = Stat(355.0, 0.0, 337.5), Stat(5.0, 0.0, 337.5)

    # Min and max are numbers, as Home Assistant keeps them: 355 and 5 differ
    low, other_low = Stat(0.0, 355.0, 355.0), Stat(0.0, 5.0, 355.0)

    backfill._compare(
        entity, {_at(0): ours, _at(60): low}, {_at(0): theirs, _at(60): other_low}, 10.0
    )

    assert (entity.same, entity.differs) == (1, 1)
    entity.differences = []
    assert backfill.largest_difference((_at(0), ours, theirs), angle=True) == 10.0
    assert backfill.largest_difference((_at(0), ours, theirs)) == 350.0

    # The largest differences: angles the smaller way round (40°, not 320°)
    temperature = backfill.Entity("sensor.attic", "0300CAFE0001", "t1", "°C")
    temperature.differences = [(_at(0), Stat(20.0, 20.0, 20.0), Stat(70, 20, 20))]
    entity.differences = [(_at(60), Stat(350.0, 0, 0), Stat(30.0, 0, 0))]
    report = backfill.Report(UTC, _at(120), {"°C": 0.2, "°": 10.0})
    report.entities = [entity, temperature]
    report.compared = (_at(0), _at(120))
    lines = backfill.format_report(report).splitlines()
    first = lines.index("Largest differences (mean / min / max):") + 1
    assert [line.split()[0] for line in lines[first : first + 2]] == [
        "sensor.attic",
        "sensor.direction",
    ]


async def test_compare_circular_means():
    """The cloud's hours of a direction are circular means (here: north)."""
    entity = backfill.Entity("sensor.direction", "0B00CAFE0001", "wd_degrees", "°")
    rows = {
        datetime(2026, 9, 10, 13, minutes, tzinfo=UTC): [direction]
        for minutes, direction in ((0, "Nordnordwest"), (30, "Nordnordost"))
    }
    device = backfill.Device(
        "0B00CAFE0001",
        "Wind",
        [entity],
        months=[date(2026, 9, 1)],
        rows=rows,
        columns=["Windrichtung"],
        check=backfill.ColumnCheck({0: "wd_degrees"}, timedelta(hours=1), "ts"),
    )
    report = backfill.Report(UTC, datetime(2026, 9, 10, 14, tzinfo=UTC), {"°": 10.0})
    report.offset = timedelta(hours=1)
    report.entities = [entity]
    north = datetime(2026, 9, 10, 12, tzinfo=UTC).timestamp() * 1000
    hass = _HomeAssistant([{"start": north, "mean": 0.0, "min": 22.5, "max": 337.5}])

    await backfill._async_compare(
        hass, report, {"0B00CAFE0001": device}, datetime(2026, 9, 10, 16, tzinfo=UTC)
    )

    assert (entity.same, entity.differs) == (1, 0)


def test_hold_time():
    """Six send intervals: the median gap between messages."""
    times = [_at(7 * n) for n in range(10)] + [_at(200)]
    assert backfill.hold_time(times) == timedelta(minutes=42)
    assert backfill.hold_time([]) == timedelta(minutes=42)


async def test_hourly_values_as_home_assistant_computes_them(
    recorder_mock, hass: HomeAssistant, freezer
):
    """Home Assistant's own compiler gives the same hours from the same values."""
    assert await async_setup_component(hass, "sensor", {})
    attributes = {
        "state_class": "measurement",
        "unit_of_measurement": "°C",
        "device_class": "temperature",
    }
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) + timedelta(
        hours=1
    )
    # A value before the first hour, irregular times, one on a window's
    # start, a 25-minute gap. One on the second hour's start: the value it
    # replaces (26.0) still counts for that hour's max, at Home Assistant too.
    seconds = (
        -587,
        125,
        580,
        900,
        1019,
        1410,
        2941,
        3300,
        3600,
        4082,
        4544,
        6030,
        6420,
        6909,
        7830,
        9000,
    )
    values = (20.1, 20.4, 20.0, 21.7, 19.3, 22.5, 18.9, 26.0, 21.0, 20.8, 25.0)
    values += (17.5, 21.1, 22.2, 19.9, 20.5)
    samples = []
    for second, value in zip(seconds, values, strict=True):
        moment = hour + timedelta(seconds=second)
        freezer.move_to(moment)
        hass.states.async_set("sensor.outside", str(value), attributes)
        await hass.async_block_till_done()
        samples.append((moment, value))
    await async_wait_recording_done(hass)
    freezer.move_to(hour + timedelta(hours=3, minutes=1))
    for window in range(36):
        do_adhoc_statistics(hass, start=hour + window * backfill.WINDOW)
    await async_wait_recording_done(hass)

    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        hour,
        hour + timedelta(hours=3),
        {"sensor.outside"},
        "hour",
        None,
        {"mean", "min", "max"},
    )
    ours = backfill.hourly_statistics(samples, timedelta(hours=1))

    assert len(rows["sensor.outside"]) == 3
    assert rows["sensor.outside"][1]["max"] == 26.0
    for row in rows["sensor.outside"]:
        stat = ours[datetime.fromtimestamp(row["start"], UTC)]
        assert (stat.mean, stat.min, stat.max) == (
            pytest.approx(row["mean"]),
            row["min"],
            row["max"],
        )


async def test_circular_hours_as_home_assistant_computes_them(
    recorder_mock, hass: HomeAssistant, freezer
):
    """Home Assistant's circular mean for angles gives the same hours."""
    if "measurement_angle" not in {member.value for member in SensorStateClass}:
        pytest.skip("this Home Assistant has no circular mean (before 2025.4)")
    assert await async_setup_component(hass, "sensor", {})
    attributes = {"state_class": "measurement_angle", "unit_of_measurement": "°"}
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) + timedelta(
        hours=1
    )
    # Around north, then opposite directions, then a turn through south
    seconds = (-300, 240, 610, 1300, 2100, 3000, 3600, 4200, 5000, 6100, 7000, 8000)
    values = (337.5, 22.5, 0.0, 315.0, 45.0, 180.0, 0.0, 337.5, 90.0, 202.5, 157.5)
    values += (270.0,)
    samples = []
    for second, value in zip(seconds, values, strict=True):
        moment = hour + timedelta(seconds=second)
        freezer.move_to(moment)
        hass.states.async_set("sensor.direction", str(value), attributes)
        await hass.async_block_till_done()
        samples.append((moment, value))
    await async_wait_recording_done(hass)
    freezer.move_to(hour + timedelta(hours=3, minutes=1))
    for window in range(36):
        do_adhoc_statistics(hass, start=hour + window * backfill.WINDOW)
    await async_wait_recording_done(hass)

    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        hour,
        hour + timedelta(hours=3),
        {"sensor.direction"},
        "hour",
        None,
        {"mean"},
    )
    ours = backfill.hourly_statistics(samples, timedelta(hours=1), circular=True)

    assert len(rows["sensor.direction"]) == 3
    for row in rows["sensor.direction"]:
        stat = ours[datetime.fromtimestamp(row["start"], UTC)]
        assert backfill._difference(stat, Stat(row["mean"], 0, 0), "mean", True) == (
            pytest.approx(0.0, abs=1e-6)
        )


def test_total_chain():
    """Rises add up; a dip lowers the sum; below 90 % a new cycle adds itself."""
    chain = backfill.total_chain(
        [
            (_at(20), 105),
            (_at(0), 100),
            (_at(40), 102),  # a dip: the total read lower
            (_at(60), 110),
            (_at(70), 99),  # exactly 90 %: still a dip
            (_at(80), 20),  # the counter restarted
            (_at(90), 25),
        ]
    )

    assert chain == [
        (_at(0), 100, 0),
        (_at(20), 105, 5),
        (_at(40), 102, 2),
        (_at(60), 110, 10),
        (_at(70), 99, -1),
        (_at(80), 20, 19),
        (_at(90), 25, 24),
    ]
    assert backfill.total_chain([]) == []


def test_hourly_totals():
    """Each hour's total and sum at its end; held through hours without messages."""
    chain = backfill.total_chain([(_at(10), 5), (_at(70), 6), (_at(200), 7)])

    assert backfill.hourly_totals(chain, _at(240)) == {
        _at(0): (5, 0),
        _at(60): (6, 1),
        _at(120): (6, 1),
        _at(180): (7, 2),
    }
    # A message on the hour counts for the hour it starts
    chain = backfill.total_chain([(_at(0), 1), (_at(60), 2)])
    assert backfill.hourly_totals(chain, _at(120)) == {_at(0): (1, 0), _at(60): (2, 1)}
    assert backfill.hourly_totals([], _at(60)) == {}


def _rain(
    ha_totals: dict[datetime, tuple[float, float]],
    missing: list[datetime],
    differing: tuple[datetime, ...] = (),
) -> "backfill.Entity":
    """A rain entity: the cloud's total rises by 1 an hour, 10 at 10:30 to 14 at 14:30."""
    entity = backfill.Entity("sensor.rain", "150005AC99E5", "r", "mm")
    entity.chain = backfill.total_chain(
        [(_at(30 + 60 * n), 10.0 + n) for n in range(5)]
    )
    entity.covered = _at(300)
    entity.ha_totals = ha_totals
    hours = backfill.hourly_totals(entity.chain, entity.covered)
    entity.missing_hours = {hour: Stat(*[hours[hour][0]] * 3) for hour in missing}
    entity.differences = [
        (hour, Stat(*[hours[hour][0]] * 3), Stat(*[ha_totals[hour][0]] * 3))
        for hour in differing
    ]
    return entity


def _hour(n: int) -> datetime:
    return _at(60 * (n - 10))


def test_sum_rows():
    """Imported sums continue Home Assistant's: the rain per hour stays right."""
    # The last hour of Home Assistant's before, else its first after
    entity = _rain({_hour(12): (12.0, 100.0)}, [_hour(n) for n in (10, 11, 13, 14)])
    assert backfill.sum_rows(entity) == {
        _hour(10): (10.0, 98.0),
        _hour(11): (11.0, 99.0),
        _hour(13): (13.0, 101.0),
        _hour(14): (14.0, 102.0),
    }
    # An hour that differs isn't one to continue from; overwritten, it continues
    entity = _rain(
        {_hour(12): (12.0, 100.0), _hour(13): (20.0, 500.0)},
        [_hour(n) for n in (10, 11, 14)],
        differing=(_hour(13),),
    )
    assert backfill.sum_rows(entity)[_hour(14)] == (14.0, 102.0)
    assert backfill.sum_rows(entity, overwrite=True) == {
        _hour(10): (10.0, 98.0),
        _hour(11): (11.0, 99.0),
        _hour(13): (13.0, 101.0),
        _hour(14): (14.0, 102.0),
    }
    # Only hours that differ: those then, as they stay
    entity = _rain(
        {_hour(12): (20.0, 300.0), _hour(13): (20.0, 500.0)},
        [_hour(n) for n in (10, 11, 14)],
        differing=(_hour(12), _hour(13)),
    )
    assert backfill.sum_rows(entity) == {
        _hour(10): (10.0, 298.0),
        _hour(11): (11.0, 299.0),
        _hour(14): (14.0, 501.0),
    }
    # All overwritten: the last, which Home Assistant's later hours continue
    assert backfill.sum_rows(entity, overwrite=True) == {
        _hour(10): (10.0, 497.0),
        _hour(11): (11.0, 498.0),
        _hour(12): (12.0, 499.0),
        _hour(13): (13.0, 500.0),
        _hour(14): (14.0, 501.0),
    }
    # Home Assistant's rain between its hours differs (98 mm in hour 13):
    # each hour continues the one before, so that stays in Home Assistant's
    entity = _rain(
        {_hour(10): (10.0, 100.0), _hour(13): (13.0, 200.0)},
        [_hour(n) for n in (11, 12, 14)],
    )
    assert backfill.sum_rows(entity) == {
        _hour(11): (11.0, 101.0),
        _hour(12): (12.0, 102.0),
        _hour(14): (14.0, 201.0),
    }
    # Home Assistant's total within the tolerance: the cloud's rain counts
    entity = _rain({_hour(14): (14.1, 200.0)}, [_hour(13)])
    assert backfill.sum_rows(entity) == {_hour(13): (13.0, 199.0)}


def test_sum_rows_outside_the_clouds_totals():
    """Home Assistant's hours before the cloud's first total or after the last read."""
    # 9.0 at 9:00, 10.0 at 10:30: 1 mm of rain in between
    entity = _rain({_hour(8): (9.0, 50.0)}, [_hour(10), _hour(11)])
    assert backfill.sum_rows(entity) == {
        _hour(10): (10.0, 51.0),
        _hour(11): (11.0, 52.0),
    }
    # A counter restart in between: the new cycle's whole total
    entity = _rain({_hour(8): (100.0, 50.0)}, [_hour(10)])
    assert backfill.sum_rows(entity) == {_hour(10): (10.0, 60.0)}
    # After the range: 14.0 at 14:30, 14.5 at 16:00
    entity = _rain({_hour(15): (14.5, 300.0)}, [_hour(10), _hour(14)])
    assert backfill.sum_rows(entity) == {
        _hour(10): (10.0, 295.5),
        _hour(14): (14.0, 299.5),
    }
    # ... and the counter restarted
    entity = _rain({_hour(15): (2.0, 300.0)}, [_hour(14)])
    assert backfill.sum_rows(entity) == {_hour(14): (14.0, 298.0)}


def test_held_hours():
    """Hours that differ where Home Assistant held one value."""
    entity = backfill.Entity("sensor.t", "0300CAFE0001", "t1", "°C")
    entity.differences = [
        (_hour(10), Stat(20.0, 19.5, 20.5), Stat(18.0, 18.0, 18.0)),  # held
        (_hour(11), Stat(20.0, 19.5, 20.5), Stat(18.5, 18.0, 19.0)),  # its own
    ]
    assert backfill.held_hours(entity) == [_hour(10)]
    # Rain: the same total as its hour before (none before 11:00; 13:00 rose)
    rain = _rain(
        {_hour(11): (10.0, 100.0), _hour(12): (10.0, 100.0), _hour(13): (11.0, 101.0)},
        [],
        differing=(_hour(11), _hour(12), _hour(13)),
    )
    assert backfill.held_hours(rain) == [_hour(12)]


def test_overwrite_hold():
    """Not to overwrite where Home Assistant's next hour would get rain below 0."""
    # Home Assistant held 11 mm from 11:00 on (e.g. it wasn't running), also
    # in its hour 14:00, not compared yet
    entity = _rain(
        {_hour(n): (11.0, 100.0) for n in (11, 12, 13)},
        [_hour(10)],
        differing=(_hour(12), _hour(13)),
    )
    entity.ha_recent = {_hour(14): (11.0, 100.0)}
    hold = backfill.Hold(_hour(14), -2.0, 11.0, 13.0)
    assert backfill.overwrite_hold(entity) == hold
    # Its 14:00 with the new total; or below 0 by rounding (not one flip)
    entity.ha_recent = {_hour(14): (14.0, 103.0)}
    assert backfill.overwrite_hold(entity) is None
    entity.ha_recent = {_hour(14): (12.95, 101.95)}
    assert backfill.overwrite_hold(entity) is None
    entity.ha_recent = {_hour(14): (12.742, 101.742)}
    assert backfill.overwrite_hold(entity).rain == pytest.approx(-0.258)
    # A compared hour too
    entity.ha_recent = {}
    entity.differences.pop()
    assert backfill.overwrite_hold(entity) == backfill.Hold(_hour(13), -1.0, 11.0, 12.0)
    # On hold: its hours that differ stay, the missing ones are imported
    entity = _rain(
        {_hour(n): (11.0, 100.0) for n in (11, 12, 13)},
        [_hour(10)],
        differing=(_hour(12), _hour(13)),
    )
    entity.hold = hold
    assert list(backfill.hours_to_import(entity, overwrite=True)) == [_hour(10)]
    assert backfill.sum_rows(entity, overwrite=True) == {_hour(10): (10.0, 99.0)}
    report = backfill.Report(UTC, _at(0), {}, entities=[entity])
    assert backfill.import_counts(report, overwrite=True) == (1, 0, 1)
    entity.hold = None
    assert backfill.import_counts(report, overwrite=True) == (1, 2, 1)


def test_import_rows_of_sums():
    """Totals and sums in Home Assistant's unit; a sum has no offset."""
    entity = _rain({_hour(12): (12.0, 100.0)}, [_hour(13)])
    entity.conversion = (0.1, 5.0)  # invented: an offset to show it isn't added

    assert backfill.import_rows(entity) == [
        {"start": _hour(13).isoformat(), "state": 13.0 * 0.1 + 5.0, "sum": 101.0 * 0.1}
    ]


async def test_sums_as_home_assistant_computes_them(
    recorder_mock, hass: HomeAssistant, freezer
):
    """Home Assistant's own compiler gives the same totals and sums per hour."""
    assert await async_setup_component(hass, "sensor", {})
    attributes = {
        "state_class": "total_increasing",
        "unit_of_measurement": "mm",
        "device_class": "precipitation",
    }
    hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) + timedelta(
        hours=1
    )
    # A total before the first hour, rain, a dip, a restarted counter, and
    # an hour without messages
    seconds = (-587, 125, 900, 1410, 2941, 3600, 4082, 6030, 6909)
    values = (10.0, 10.258, 10.516, 10.258, 10.774, 11.032, 0.258, 0.516, 0.774)
    samples = []
    for second, value in zip(seconds, values, strict=True):
        moment = hour + timedelta(seconds=second)
        freezer.move_to(moment)
        hass.states.async_set("sensor.rain", str(value), attributes)
        await hass.async_block_till_done()
        samples.append((moment, value))
    await async_wait_recording_done(hass)
    freezer.move_to(hour + timedelta(hours=3, minutes=1))
    for window in range(36):
        do_adhoc_statistics(hass, start=hour + window * backfill.WINDOW)
    await async_wait_recording_done(hass)

    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        hour,
        hour + timedelta(hours=3),
        {"sensor.rain"},
        "hour",
        None,
        {"state", "sum"},
    )
    ours = backfill.hourly_totals(
        backfill.total_chain(samples), hour + timedelta(hours=3)
    )

    assert len(rows["sensor.rain"]) == 3
    for row in rows["sensor.rain"]:
        total, running = ours[datetime.fromtimestamp(row["start"], UTC)]
        assert (total, running) == pytest.approx((row["state"], row["sum"]))


def test_months():
    """What the website states the cloud keeps: 90 days, 18 months for Pro sensors."""
    now = datetime(2026, 12, 6, 15, tzinfo=UTC)

    assert backfill.oldest_month("0300CAFE0001", now) == date(2026, 9, 1)
    assert backfill.oldest_month("0900CAFE0001", now) == date(2025, 6, 1)
    assert backfill.oldest_data("0300CAFE0001", now) == now - timedelta(days=90)
    assert backfill.oldest_data("0B00CAFE0001", now) == now.replace(year=2025, month=6)
    assert backfill.stated_text("0300CAFE0001") == "90 days"
    assert backfill.stated_text("0E00CAFE0001") == "18 months"
    assert backfill.months_before(date(2026, 1, 1), 1) == date(2025, 12, 1)
    assert backfill.months_between(date(2026, 10, 1), date(2027, 1, 1)) == [
        date(2027, 1, 1),
        date(2026, 12, 1),
        date(2026, 11, 1),
        date(2026, 10, 1),
    ]


def test_compare():
    """Each hour: missing in HA, same within the tolerance, differs, HA only."""
    entity = backfill.Entity("sensor.x", "0300CAFE0001", "t1", "°C")
    cloud = {_at(0): Stat(20, 19, 21), _at(60): Stat(20, 19, 21)}
    cloud[_at(120)] = Stat(20, 19, 21)
    ha = {_at(60): Stat(20.25, 19.25, 20.75), _at(120): Stat(20.5, 19, 21)}
    ha[_at(180)] = Stat(1, 1, 1)

    backfill._compare(entity, cloud, ha, 0.25)

    assert (entity.missing, entity.same, entity.differs, entity.ha_only) == (1, 1, 1, 1)
    assert entity.differences == [(_at(120), cloud[_at(120)], ha[_at(120)])]


class _Clock:
    """A clock that moves only when slept on, or when told to."""

    def __init__(self) -> None:
        self.now = 0.0
        self.pauses: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


class _Session:
    """Records the requests; answers each with an empty device page."""

    def __init__(self, clock: _Clock | None = None, durations=()) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.clock = clock
        self.durations = list(durations)  # how long each answer takes

    def request(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.clock is not None:
            self.clock.now += self.durations.pop(0)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        return None

    status = 200

    async def text(self) -> str:
        return _page([])


async def test_month_form():
    """A month as the website's form asks for it (fields as in a browser)."""
    session = _Session()
    viewer = backfill.WebViewer(session, "https://viewer.example/", 0)
    overview = backfill.Overview({"0300CAFE0001": "x"}, "vendor", "bundle")

    await viewer.async_month(overview, "0300CAFE0001", date(2026, 11, 1))

    ((method, url, kwargs),) = session.calls
    assert (method, url) == ("POST", "https://viewer.example/Home/MeasurementDetails")
    assert kwargs["data"] == {
        "deviceid": "0300CAFE0001",
        "vendorid": "vendor",
        "appbundle": "bundle",
        # The form's times read as UTC, as the website's own script sends them
        "fromepoch": "1793491200",
        "toepoch": "1796083200",
        "from": "01.11.2026 00:00",
        "to": "01.12.2026 00:00",
        "area": "month",
    }
    assert kwargs["headers"]["Origin"] == "https://viewer.example"
    assert kwargs["headers"]["Referer"] == (
        "https://viewer.example/Home/MeasurementDetails"
    )


async def test_requests_start_to_start():
    """At most one request every `pause` s, however fast the answers come."""
    clock = _Clock()
    session = _Session(clock, [1.0, 0.5, 4.0, 0.0])
    viewer = backfill.WebViewer(
        session, "https://viewer.example/", 3.0, clock.sleep, clock=clock
    )
    assert viewer.elapsed == 0.0
    overview = backfill.Overview({"0300CAFE0001": "x"}, "vendor", "bundle")

    for _ in range(4):
        await viewer.async_device_page(overview, "0300CAFE0001")

    # Started at 0, 3 and 6 s; the third answer took 4 s: the fourth at once
    assert clock.pauses == [2.0, 2.5]
    assert clock.now == viewer.elapsed == 10.0


async def test_months_end_with_the_last_reading(mock_api):
    """No month after a device's last reading; a range after it: nothing read."""
    mock_api.state.stale.add("090005AC99E2")  # last reading 3 days ago
    mock_api.history_period = 3600
    real_now = dt_util.utcnow()
    now = real_now + timedelta(days=70)
    first = (real_now - timedelta(days=35)).date().replace(day=1)
    async with backfill.aiohttp.ClientSession() as session:
        (measurement,) = (
            await backfill.async_last_measurements(
                session, MobileAlertsApi.API_URL, ["090005AC99E2"]
            )
        ).values()
        last_seen = datetime.fromtimestamp(measurement["ts"], UTC)
        seen = (last_seen + timedelta(hours=14)).date().replace(day=1)
        viewer = backfill.WebViewer(session, web_viewer.WEB_URL, 0)
        overview = await viewer.async_overview(VIEWER_PHONE_ID)
        device = backfill.Device("090005AC99E2", "Küche", [])
        options = backfill.Options("", "", "", first_month=first)
        assert (
            await _read_one(viewer, overview, device, measurement, options, now) is None
        )
        assert device.months == backfill.months_between(first, seen)

        requests = viewer.requests
        later = backfill.Options("", "", "", first_month=backfill.next_month(seen))
        assert (
            await _read_one(viewer, overview, device, measurement, later, now)
            == "no data in the range"
        )
        assert viewer.requests == requests


def test_offset_most_devices_agree():
    """A device whose page times differ from the others' is left out."""
    report = backfill.Report(UTC, _at(0), {})
    devices = {}
    for device_id, hours in (("0300CAFE0001", 1), ("0300CAFE0002", 2)):
        entity = backfill.Entity(f"sensor.d{device_id[-1]}", device_id, "t1", "°C")
        report.entities.append(entity)
        devices[device_id] = backfill.Device(
            device_id,
            device_id,
            [entity],
            check=backfill.ColumnCheck({0: "t1"}, timedelta(hours=hours), "ts"),
        )
    for device_id in ("0300CAFE0003", "0300CAFE0004"):
        entity = backfill.Entity(f"sensor.d{device_id[-1]}", device_id, "t1", "°C")
        report.entities.append(entity)
        devices[device_id] = backfill.Device(
            device_id,
            "",
            [entity],
            check=backfill.ColumnCheck({0: "t1"}, timedelta(hours=1), "c"),
        )

    backfill._apply_offset(report, devices)

    assert report.offset == timedelta(hours=1)
    assert list(devices) == ["0300CAFE0001", "0300CAFE0003", "0300CAFE0004"]
    assert [entity.entity_id for entity in report.entities] == [
        "sensor.d1",
        "sensor.d3",
        "sensor.d4",
    ]
    assert report.skipped == ["sensor.d2: its page times differ from the others"]
    assert report.time_field == "c"  # most devices


class _HomeAssistant:
    """Answers statistics queries from a list of hourly rows, as HA filters them."""

    def __init__(self, rows: list[dict] | dict[str, list[dict]]) -> None:
        self.rows = rows  # the same for every entity, or by entity
        self.queries: list[dict] = []

    async def async_command(self, command: str, **fields):
        self.queries.append({"type": command, **fields})
        start, end = (
            datetime.fromisoformat(fields[name]) for name in ("start_time", "end_time")
        )
        (statistic_id,) = fields["statistic_ids"]
        rows = (
            self.rows.get(statistic_id, [])
            if isinstance(self.rows, dict)
            else self.rows
        )
        return {
            statistic_id: [
                row
                for row in rows
                if start <= datetime.fromtimestamp(row["start"] / 1000, UTC) < end
            ]
        }


async def test_compare_from_the_first_whole_hour():
    """From the first whole hour with data; cells of another unit not used."""
    now = datetime(2026, 12, 6, 15, 20, tzinfo=UTC)
    entity = backfill.Entity(
        "sensor.attic", "0300CAFE0001", "t1", "°C", unit_class="temperature"
    )
    humidity = backfill.Entity("sensor.attic_humidity", "0300CAFE0001", "h", "%")
    rows = {
        datetime(2026, 9, 7, 17, 30, tzinfo=UTC) + timedelta(minutes=30 * n): [
            f"{20 + n},0 C"
        ]
        for n in range(6)
    }
    rows[datetime(2026, 9, 7, 18, 10, tzinfo=UTC)] = ["50,0%"]  # not a temperature
    device = backfill.Device(
        "0300CAFE0001",
        "Attic",
        [entity, humidity],
        months=[date(2026, 9, 1)],
        rows=rows,
        columns=["Temperatur"],
        check=backfill.ColumnCheck({0: "t1"}, timedelta(hours=1), "ts"),
    )
    report = backfill.Report(UTC, now.replace(minute=0) - timedelta(hours=2), {})
    report.tolerances = {"°C": 0.2}
    report.offset = timedelta(hours=1)
    report.entities = [entity, humidity]
    # Data from 7 September, 16:30 UTC: from 17:00 (an hour from the 6th and
    # the hour with only the first half hour aren't compared)
    hass = _HomeAssistant(
        [
            {
                "start": datetime(2026, 9, 6, 10, tzinfo=UTC).timestamp() * 1000,
                "mean": 1.0,
                "min": 1.0,
                "max": 1.0,
            },
            {  # no mean (e.g. a sensor without state class then): not counted
                "start": datetime(2026, 9, 7, 20, tzinfo=UTC).timestamp() * 1000,
                "mean": None,
                "min": None,
                "max": None,
            },
        ]
    )

    await backfill._async_compare(hass, report, {"0300CAFE0001": device}, now)

    assert report.entities == [entity]
    assert report.skipped == [
        "sensor.attic_humidity: no column on the page has its values"
    ]
    assert device.unreadable == {"50,0%": 1}
    # 17:00 to 21:00: the last value holds 6 send intervals (3 hours)
    assert (entity.missing, entity.same, entity.differs, entity.ha_only) == (5, 0, 0, 0)
    assert hass.queries == [
        {
            "type": "recorder/statistics_during_period",
            "start_time": "2026-09-07T17:00:00+00:00",
            "end_time": "2026-09-30T23:00:00+00:00",  # 1 October on the page
            "statistic_ids": ["sensor.attic"],
            "period": "hour",
            "types": ["mean", "min", "max"],
            "units": {"temperature": "°C"},
        }
    ]
    report.devices = [device]
    text = backfill.format_report(report)
    assert "Hours from 2026-09-07 17:00 to 2026-09-30 23:00 (UTC):" in text
    assert (
        "  Attic: 7 messages from 2026-09-07 16:30, 2026-09 to 2026-09;"
        " the website's earliest date not on its page, 90 days as stated\n"
    ) in text
    device.oldest_month_empty = True
    device.earliest = datetime(2026, 9, 7, tzinfo=UTC)
    assert (
        "  Attic: 7 messages from 2026-09-07 16:30, 2026-09 to 2026-09,"
        " none in 2026-09; the website from 2026-09-07\n"
    ) in backfill.format_report(report)
    assert "    Temperatur -> sensor.attic" in text
    assert "Wind direction" not in text  # no angles compared
    assert '    cells that can\'t be read: 1 ("50,0%" 1)' in text
    # The 5 most frequent texts, each cut to 20 characters
    device.unreadable.update({"---": 5, "OFL": 3, "": 2, "a": 1})
    assert (
        '    cells that can\'t be read: 12 ("---" 5, "OFL" 3, "" 2, "50,0%" 1, "a" 1)\n'
    ) in backfill.format_report(report)
    device.unreadable.update({"b": 1, "Sensorfehler (Kabel defekt)": 4})
    assert (
        "    cells that can't be read: 17 "
        '("---" 5, "Sensorfehler (Kabel " 4, "OFL" 3, "" 2, "50,0%" 1, …)'
    ) in backfill.format_report(report)
    assert "sensor.attic_humidity: no column on the page has its values" in text


async def test_compare_rain():
    """Rain: totals exact from the flips, from the hours the cloud keeps."""
    now = datetime(2026, 12, 6, 15, 20, tzinfo=UTC)
    rain = backfill.Entity(
        "sensor.rain", "1500CAFE0001", "r", "mm", unit_class="distance"
    )
    flips = backfill.Entity("sensor.rain_flips", "1500CAFE0001", "rf", "flips")
    broken = backfill.Entity("sensor.broken_rain", "1500CAFE0002", "r", "mm")
    broken_flips = backfill.Entity(
        "sensor.broken_rain_flips", "1500CAFE0002", "rf", "flips"
    )
    page = datetime(2026, 9, 7, 16, 50, tzinfo=UTC)  # the page's clock: UTC+1
    devices = {
        "1500CAFE0001": backfill.Device(
            "1500CAFE0001",
            "Garden",
            [rain, flips],
            months=[date(2026, 9, 1)],
            rows={
                page + timedelta(minutes=minutes): [cell]
                for minutes, cell in (
                    (0, "10,1 mm"),  # the first: its hour (15:00) compared
                    (40, "10,3 mm"),
                    (100, "10,6 mm"),
                    (35000, "11,1 mm"),  # October (e.g. today's page): not read
                )
            },
            columns=["Regen"],
            check=backfill.ColumnCheck({0: "r"}, timedelta(hours=1), "ts"),
            flips_from_rain=True,
            earliest=datetime(2026, 9, 7, tzinfo=UTC),  # the page's clock
        ),
        "1500CAFE0002": backfill.Device(  # every total unreadable
            "1500CAFE0002",
            "Broken",
            [broken, broken_flips],
            months=[date(2026, 9, 1)],
            rows={page: ["---"]},
            columns=["Regen"],
            check=backfill.ColumnCheck({0: "r"}, timedelta(hours=1), "ts"),
            flips_from_rain=True,
        ),
    }
    report = backfill.Report(UTC, now.replace(minute=0) - timedelta(hours=2), {})
    report.tolerances = {"mm": 0.3, "flips": 1.0}
    report.offset = timedelta(hours=1)
    report.entities = [rain, flips, broken, broken_flips]
    # From the first message's hour: its total at the hour's end is exact
    start, end = (
        datetime(2026, 9, 7, 15, tzinfo=UTC),
        datetime(2026, 9, 30, 23, tzinfo=UTC),
    )
    own = {
        "start": datetime(2026, 9, 7, 17, tzinfo=UTC).timestamp() * 1000,
        "state": 10.578,
        "sum": 5.0,
    }
    later = {  # after the range: to continue from, not compared
        "start": datetime(2026, 10, 2, 10, tzinfo=UTC).timestamp() * 1000,
        "state": 11.094,
        "sum": 6.0,
    }
    first = {  # the first message's hour
        "start": datetime(2026, 9, 7, 15, tzinfo=UTC).timestamp() * 1000,
        "state": 10.062,
        "sum": 4.5,
    }
    hass = _HomeAssistant(
        {"sensor.rain": [first, own, later], "sensor.broken_rain": [own]}
    )

    await backfill._async_compare(hass, report, devices, now)

    assert report.entities == [rain, broken]
    assert report.skipped == [
        "sensor.rain_flips: no hours in HA to continue its sum from",
        "sensor.broken_rain_flips: no column on the page has its values",
    ]
    # 10,1 mm on the page: 39 flips of 0.258 mm
    assert rain.chain == [
        (page - timedelta(hours=1), 10.062, 0.0),
        (page - timedelta(minutes=20), 10.32, pytest.approx(0.258)),
        (page + timedelta(minutes=40), 10.578, pytest.approx(0.516)),
    ]
    assert rain.covered == end
    assert len(rain.ha_totals) == 3
    hours = int((end - start).total_seconds() // 3600)
    assert (rain.missing, rain.same, rain.differs, rain.ha_only) == (hours - 2, 2, 0, 0)
    assert min(rain.missing_hours) == start + timedelta(hours=1)
    assert report.compared == (start, end)
    assert (broken.missing, broken.same, broken.ha_only) == (0, 0, 1)
    # Home Assistant's hours to continue from: from the page's earliest date
    # (its midnight is 23:00 UTC), and its later hours too
    assert hass.queries[0] == {
        "type": "recorder/statistics_during_period",
        "start_time": "2026-09-06T23:00:00+00:00",
        "end_time": "2026-12-06T13:00:00+00:00",
        "statistic_ids": ["sensor.rain"],
        "period": "hour",
        "types": ["state", "sum"],
        "units": {"distance": "mm"},
    }
    # If the page names none: from what the website states (90 days)
    assert hass.queries[2]["statistic_ids"] == ["sensor.broken_rain"]
    assert hass.queries[2]["start_time"] == "2026-09-07T15:00:00+00:00"


async def test_compare_rain_after_a_restart():
    """Home Assistant's later hours, not compared yet: whether to overwrite."""
    now = datetime(2026, 12, 10, 17, 30, tzinfo=UTC)
    until = datetime(2026, 12, 10, 15, tzinfo=UTC)

    def hour(n: int) -> datetime:
        return datetime(2026, 12, 10, n, tzinfo=UTC)

    def ha_row(n: int, total: float, running: float) -> dict:
        return {"start": hour(n).timestamp() * 1000, "state": total, "sum": running}

    async def compare(rows: list[dict]):
        rain = backfill.Entity("sensor.rain", "1500CAFE0001", "r", "mm")
        device = backfill.Device(
            "1500CAFE0001",
            "Garden",
            [rain],
            months=[date(2026, 12, 1)],
            rows={  # the page's clock: UTC+1
                hour(n + 1) + timedelta(minutes=10): [cell]
                for n, cell in ((10, "10,0 mm"), (12, "11,0 mm"), (14, "12,0 mm"))
            },
            columns=["Regen"],
            check=backfill.ColumnCheck({0: "r"}, timedelta(hours=1), "ts"),
            earliest=datetime(2026, 12, 10, tzinfo=UTC),
        )
        report = backfill.Report(UTC, until, {"mm": 0.3}, entities=[rain])
        report.offset = timedelta(hours=1)
        hass = _HomeAssistant(rows)
        await backfill._async_compare(hass, report, {"1500CAFE0001": device}, now)
        return rain, hass.queries

    # Home Assistant held 10 mm from 12:00 on, also at 15:00 (not compared)
    held = [ha_row(n, 10.0, 50.0) for n in range(10, 16)]
    rain, queries = await compare(held)
    assert (rain.same, rain.differs) == (2, 3)
    assert rain.ha_recent == {hour(15): (10.0, 50.0)}
    assert rain.hold == backfill.Hold(hour(15), -2.0, 10.0, 12.0)
    assert (queries[-1]["start_time"], queries[-1]["end_time"]) == (
        until.isoformat(),
        now.isoformat(),
    )
    # Its 15:00 with the new total: to overwrite
    rain, _ = await compare([*held[:-1], ha_row(15, 12.5, 52.5)])
    assert rain.hold is None
    # Nothing differs: no hours after the compared ones read
    rain, queries = await compare(
        [
            ha_row(n, total, running)
            for n, total, running in (
                (10, 10.0, 50.0),
                (11, 10.0, 50.0),
                (12, 11.0, 51.0),
                (13, 11.0, 51.0),
                (14, 12.0, 52.0),
            )
        ]
    )
    assert (rain.same, rain.differs, rain.hold, len(queries)) == (5, 0, None, 1)


async def test_hours_compared_with_rain():
    """Rain from its first message's hour, means from the first whole hour."""
    now = datetime(2026, 12, 6, 15, 20, tzinfo=UTC)

    async def compared(*devices, minutes=10, until=now):
        """The hours compared, for devices with these (key, unit) pairs."""
        report = backfill.Report(UTC, until, {})
        report.tolerances = {"°C": 0.2, "mm": 0.3}
        report.offset = timedelta(hours=1)
        # The month on the page from 31 August, 23:00 UTC: the first message
        # at 1 September, 00:30 UTC (page 01:30), then every `minutes`
        rows = {
            datetime(2026, 9, 1, 1, 30, tzinfo=UTC) + timedelta(minutes=minutes * n): [
                "20,0 C",
                "1,0 mm",
            ]
            for n in range(3)
        }
        pages = {}
        for number, keys in enumerate(devices, 1):
            device_id = f"0800CAFE000{number}"
            entities = [
                backfill.Entity(f"sensor.{key}_{number}", device_id, key, unit)
                for key, unit in keys
            ]
            report.entities.extend(entities)
            pages[device_id] = backfill.Device(
                device_id,
                device_id,
                entities,
                months=[date(2026, 9, 1)],
                rows=rows,
                columns=["Temperatur", "Regen"],
                check=backfill.ColumnCheck({0: "t1", 1: "r"}, timedelta(hours=1), "ts"),
            )
        await backfill._async_compare(_HomeAssistant([]), report, pages, now)
        return report.compared

    rain, temperature = ("r", "mm"), ("t1", "°C")
    begin = datetime(2026, 8, 31, 23, tzinfo=UTC)
    first = datetime(2026, 9, 1, 0, tzinfo=UTC)
    end = datetime(2026, 9, 30, 23, tzinfo=UTC)
    # Data later than the range's start (beyond 6 send intervals)
    assert await compared([rain]) == (first, end)
    assert await compared([temperature]) == (first + timedelta(hours=1), end)
    assert await compared([rain, temperature]) == (first, end)
    assert await compared([temperature], [rain]) == (first, end)
    # Data from the range's start (within 6 send intervals): means from it
    assert await compared([rain], minutes=30) == (first, end)
    assert await compared([temperature], minutes=30) == (begin, end)
    assert await compared([rain, temperature], minutes=30) == (begin, end)
    # Until the month's first hour: the rain hour, nothing after it
    assert await compared([rain, temperature], until=first) == (first, first)


async def test_hours_compared():
    """The header names the hours compared, from all devices' ranges."""
    now = datetime(2026, 12, 6, 15, 20, tzinfo=UTC)
    report = backfill.Report(UTC, now.replace(minute=0) - timedelta(hours=2), {})
    report.tolerances = {"°C": 0.2}
    report.offset = timedelta(hours=1)
    devices = {}
    for device_id, month in (("0300CAFE0002", 11), ("0300CAFE0001", 9)):
        entity = backfill.Entity(f"sensor.{device_id}", device_id, "t1", "°C")
        report.entities.append(entity)
        devices[device_id] = backfill.Device(
            device_id,
            device_id,
            [entity],
            months=[date(2026, month, 1)],
            rows={datetime(2026, month, 10, 12, tzinfo=UTC): ["20,0 C"]},
            columns=["Temperatur"],
            check=backfill.ColumnCheck({0: "t1"}, timedelta(hours=1), "ts"),
        )

    await backfill._async_compare(_HomeAssistant([]), report, devices, now)

    # September from its first message (on the hour), to the end of November
    assert report.compared == (
        datetime(2026, 9, 10, 11, tzinfo=UTC),
        datetime(2026, 11, 30, 23, tzinfo=UTC),
    )
    report.time_zone = ZoneInfo("Europe/Berlin")
    assert "Hours from 2026-09-10 13:00 to 2026-12-01 00:00 (Europe/Berlin):" in (
        backfill.format_report(report)
    )


def test_statistics_times():
    """Milliseconds since 1970, or ISO text from older versions."""
    moment = datetime(2026, 9, 7, 16, tzinfo=UTC)
    assert backfill._time(moment.timestamp() * 1000) == moment
    assert backfill._time("2026-09-07T18:00:00+02:00") == moment


class _Registry:
    """Home Assistant with a time zone it doesn't know and no usable entities."""

    async def async_command(self, command: str, **fields):
        if command == "get_config":
            return {"time_zone": "Mars/Olympus"}
        assert command == "config/entity_registry/list"
        return [
            {
                "platform": "mobile_alerts",
                "unique_id": "gateway_0A1B_upload",
                "entity_id": "sensor.gateway_last_upload",
            },
            {
                "platform": "mobile_alerts",
                "unique_id": "0300CAFE0001_battery",
                "entity_id": "sensor.attic_battery",
            },
            {
                "platform": "mobile_alerts",
                "unique_id": "0300CAFE0002t1",  # not asked for (--device)
                "entity_id": "sensor.cellar_temperature",
            },
            {"platform": "other", "unique_id": "0300CAFE0001t1", "entity_id": "x.y"},
        ]


async def test_nothing_to_compare():
    """No entities with statistics: no further requests, said so."""
    report = await backfill._async_read_home_assistant(
        _Registry(),
        backfill.Options("", "", "", devices=frozenset({"0300CAFE0001"})),
        _at(0),
    )

    assert report.time_zone is UTC
    assert (report.entities, report.skipped) == ([], [])
    assert "No MOBILE-ALERTS entities with statistics found." in (
        backfill.format_report(report)
    )


class _LowerCase:
    """Home Assistant with a sensor from YAML, its device ID in lower case."""

    async def async_command(self, command: str, **fields):
        if command == "get_config":
            return {"time_zone": "UTC"}
        if command == "config/entity_registry/list":
            return [
                {
                    "platform": "mobile_alerts",
                    "unique_id": "0300cafe0001t1",
                    "entity_id": "sensor.attic",
                },
                {
                    "platform": "mobile_alerts",
                    "unique_id": "0300cafe0001h",
                    "entity_id": "sensor.attic_humidity",
                    "disabled_by": "user",
                },
            ]
        assert command == "recorder/get_statistics_metadata"
        return [
            {
                "statistic_id": "sensor.attic",
                "has_sum": False,
                "mean_type": 1,
                "statistics_unit_of_measurement": "°C",
            }
        ]


async def test_device_ids_in_lower_case():
    """A device ID from YAML in lower case: the cloud's (upper case)."""
    report = await backfill._async_read_home_assistant(
        _LowerCase(),
        backfill.Options("", "", "", devices=frozenset({"0300CAFE0001"})),
        _at(0),
    )

    assert [(entity.entity_id, entity.device_id) for entity in report.entities] == [
        ("sensor.attic", "0300CAFE0001")
    ]
    assert report.skipped == ["sensor.attic_humidity: disabled"]


def test_progress_texts():
    """Counts and durations in the progress lines."""
    assert backfill._count(0, "sensor") == "0 sensors"
    assert backfill._count(1, "sensor") == "1 sensor"
    assert backfill._count(2, "sensor") == "2 sensors"
    assert backfill._count(2, "entity", "entities") == "2 entities"
    assert backfill._duration(89) == "89 s"
    assert backfill._duration(90) == "2 min"
    assert backfill._duration(13 * 60 + 20) == "13 min"


async def test_page_without_the_reading(mock_api, monkeypatch):
    """A page without the API's last reading: shown for a bug report, no IDs."""
    stamp = time.time() - 600
    monkeypatch.setattr(
        mock_api,
        "viewer_history",
        lambda *args: [
            (stamp - 600 * n, {"t1": 99.9 - n, "h": 10.0, "t2": 5.0})
            for n in (3, 2, 1, 0)
        ],
    )
    report = backfill.Report(UTC, _at(0), {})
    entity = backfill.Entity("sensor.kitchen", "090005AC99E2", "t1", "°C")
    report.entities.append(entity)
    devices = {"090005AC99E2": backfill.Device("090005AC99E2", "", [entity])}
    now = dt_util.utcnow()
    options = backfill.Options(
        "",
        "",
        VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=now.date().replace(day=1),
        pause=0,
    )
    async with backfill.aiohttp.ClientSession() as session:
        await backfill._async_read_website(
            session,
            options,
            report,
            devices,
            now,
            backfill.asyncio.sleep,
            print,
            backfill.monotonic,
        )

    ((device, measurement),) = report.unchecked
    assert device.name == "Küche"
    lines = backfill.format_report(report).splitlines()
    start = lines.index(
        "Pages without the API's last reading (for a bug report, no IDs):"
    )
    measured, received = (
        datetime.fromtimestamp(measurement[name], UTC) for name in ("ts", "c")
    )
    page = datetime.fromtimestamp(stamp, UTC) + timedelta(hours=1)
    rows = [page - timedelta(minutes=10 * n) for n in range(3)]
    assert lines[start + 1 : start + 7] == [
        (
            f"  Küche: the API's last reading: ts {measured:%Y-%m-%d %H:%M:%S} UTC, "
            f"c {received:%Y-%m-%d %H:%M:%S} UTC; t1 {measurement['t1']!r}, "
            f"t2 {measurement['t2']!r}, h {measurement['h']!r}, lb False"
        ),
        "    columns: Temperatur | Luftfeuchte | Temperatur Kabel",
        # The 3 newest rows
        f"    {rows[0]:%d.%m.%Y %H:%M:%S}: 99,9 C | 10,0% | 5,0 C",
        f"    {rows[1]:%d.%m.%Y %H:%M:%S}: 98,9 C | 10,0% | 5,0 C",
        f"    {rows[2]:%d.%m.%Y %H:%M:%S}: 97,9 C | 10,0% | 5,0 C",
        "",
    ]
    text = "\n".join(lines)
    for secret in ("090005AC99E2", VIEWER_PHONE_ID, VENDOR_ID):
        assert secret not in text


async def _read_one(viewer, overview, device, measurement, options, now):
    """One device read as the run reads them all; why it's left out."""
    results, refusal, unread = await backfill._async_read_devices(
        viewer, overview, [(device, measurement)], options, now
    )
    assert (refusal, unread) == (None, {})
    return results[device.device_id]


class _Pages:
    """A sensor's pages on the website: today's and the months'."""

    def __init__(self, today: "backfill.Table", months: dict) -> None:
        self.today = today
        self.months = months
        self.read: list = []
        self.planned = 0

    async def async_device_page(self, overview, device_id):
        self.read.append("today")
        return self.today

    async def async_month(self, overview, device_id, month):
        self.read.append(month)
        return self.months.get(month, backfill.Table([], []))


async def test_months_back_to_the_first_without_data():
    """Back to the first month without data, also before the page's earliest date."""
    now = datetime(2026, 11, 3, 15, tzinfo=UTC)
    row = ["21,3 C", "45,0%", "-2,5 C", "88,0%"]
    today = _table([("03.11.2026 14:04:20", row)])
    today.earliest = datetime(2014, 1, 1, tzinfo=UTC)  # as the type 18 pages
    nov, oct, sep, aug, jul, jun = (date(2026, month, 1) for month in range(11, 5, -1))
    months = {
        nov: backfill.Table(list(STATION), []),  # nothing yet this month
        oct: _table([("10.10.2026 10:00:00", row)]),
        sep: _table([("01.10.2026 00:00:00", row)]),  # another month's row
        aug: _table([("10.08.2026 10:00:00", row)]),
        jul: _table([("10.07.2026 10:00:00", row)]),
    }
    options = backfill.Options("", "", "")
    pages = _Pages(today, months)
    # Announced: today, 90 days back (August) and the month before it
    pages.planned = 1 + 5
    device = backfill.Device("1800CAFE0001", "Barometer", [])

    assert await _read_one(pages, None, device, MEASUREMENT, options, now) is None
    # Not stopped by the empty newest month; stopped by September
    assert pages.read == ["today", nov, oct, sep]
    assert (device.months, device.oldest_month_empty) == ([nov, oct, sep], True)
    assert device.earliest == datetime(2014, 1, 1, tzinfo=UTC)
    assert pages.planned == len(pages.read)

    # --from: every month back to it, beyond the estimate too
    options = backfill.Options("", "", "", first_month=jun)
    pages = _Pages(today, months)
    pages.planned = 1 + 6
    await _read_one(pages, None, device, MEASUREMENT, options, now)
    assert pages.read == ["today", nov, oct, sep, aug, jul, jun]
    assert device.oldest_month_empty is True
    assert pages.planned == len(pages.read)

    # Before the page's earliest date too, to the first month without data
    months[sep] = _table([("10.09.2026 10:00:00", row)])
    for earliest in (datetime(2026, 10, 15, tzinfo=UTC), None):
        today.earliest = earliest
        pages = _Pages(today, months)
        pages.planned = 1 + 5
        await _read_one(
            pages, None, device, MEASUREMENT, backfill.Options("", "", ""), now
        )
        assert pages.read == ["today", nov, oct, sep, aug, jul, jun]
        assert (device.oldest_month_empty, device.earliest) == (True, earliest)
        assert pages.planned == len(pages.read)

    # Only the newest month may be empty: --to before the data, not on to 2014
    del months[aug], months[jul]
    later = backfill.Options("", "", "", last_month=aug)
    pages = _Pages(today, months)
    await _read_one(pages, None, device, MEASUREMENT, later, now)
    assert pages.read[:3] == ["today", aug, jul]
    assert device.months == [aug, jul]


class _Website:
    """Several sensors' pages; the requests in order, refused from `refuse_at` on."""

    def __init__(self, sensors: dict, refuse_at: int | None = None) -> None:
        self.sensors = sensors  # device ID: (today, {month: table})
        self.refuse_at = refuse_at
        self.read: list = []
        self.planned = 0

    def _request(self, device_id, what) -> None:
        self.read.append((device_id[-1], what))
        if self.refuse_at is not None and len(self.read) >= self.refuse_at:
            raise backfill.RefusedError(429, "60")

    async def async_device_page(self, overview, device_id):
        self._request(device_id, "today")
        return self.sensors[device_id][0]

    async def async_month(self, overview, device_id, month):
        self._request(device_id, month.month)
        return self.sensors[device_id][1].get(month, backfill.Table([], []))


def _sensor(*months, today=True):
    """A sensor's pages: today's (with the last reading) and these months'."""
    row = ["21,3 C", "45,0%", "-2,5 C", "88,0%"]
    return _table([("03.11.2026 14:04:20", row)] if today else []), {
        date(2026, month, 1): _table([(f"10.{month:02d}.2026 10:00:00", row)])
        for month in months
    }


async def test_months_in_turns():
    """The pages, then the months in turns, each sensor to its own end."""
    now = datetime(2026, 11, 3, 15, tzinfo=UTC)
    website = _Website(
        {
            "1800CAFE0001": _sensor(11, 10, 9, 8, 7),  # back to June
            "0300CAFE0002": _sensor(11),  # new in November
            "0300CAFE0003": _sensor(11, 10),
        }
    )
    devices = [
        (backfill.Device(device_id, device_id, []), MEASUREMENT)
        for device_id in website.sensors
    ]
    website.planned = 3 * (1 + 5)  # each: as stated (90 days) and one more

    results, refusal, unread = await backfill._async_read_devices(
        website, None, devices, backfill.Options("", "", ""), now
    )

    assert (results, refusal, unread) == (dict.fromkeys(website.sensors), None, {})
    assert website.read == [
        ("1", "today"),
        ("2", "today"),
        ("3", "today"),
        ("1", 11),
        ("2", 11),
        ("3", 11),
        ("1", 10),
        ("2", 10),  # without data: 2 has ended
        ("3", 10),
        ("1", 9),
        ("3", 9),  # 3 has ended
        ("1", 8),
        ("1", 7),
        ("1", 6),
    ]
    assert [device.months[-1].month for device, _ in devices] == [6, 10, 9]
    assert website.planned == len(website.read)


async def test_refused_keeps_what_was_read():
    """After a refusal no more requests; the devices keep what was read."""
    now = datetime(2026, 11, 3, 15, tzinfo=UTC)
    sensors = {
        "1800CAFE0001": _sensor(11, 10, 9),
        "0300CAFE0002": _sensor(11, 10),
        "0300CAFE0003": _sensor(11),
    }
    options = backfill.Options("", "", "")

    def devices():
        return [
            (backfill.Device(device_id, device_id, []), MEASUREMENT)
            for device_id in sensors
        ]

    # In the months' second turn: every device has its newest month
    website, read = _Website(sensors, refuse_at=8), devices()
    results, refusal, unread = await backfill._async_read_devices(
        website, None, read, options, now
    )
    assert website.read[-2:] == [("1", 10), ("2", 10)]  # the last refused
    assert len(website.read) == 8
    assert str(refusal) == (
        "the website wants fewer requests (HTTP 429), it asks to wait 60 s"
    )
    assert results == dict.fromkeys(sensors)
    assert [device.months for device, _ in read] == [
        [date(2026, 11, 1), date(2026, 10, 1)],
        [date(2026, 11, 1)],
        [date(2026, 11, 1)],
    ]
    # Not read to their end: each with the month it needs next (the refused
    # one too)
    assert unread == {
        "1800CAFE0001": date(2026, 9, 1),
        "0300CAFE0002": date(2026, 10, 1),
        "0300CAFE0003": date(2026, 10, 1),
    }

    # Among the pages: none has months, none is compared
    website, read = _Website(sensors, refuse_at=2), devices()
    results, refusal, unread = await backfill._async_read_devices(
        website, None, read, options, now
    )
    assert website.read == [("1", "today"), ("2", "today")]
    assert results == dict.fromkeys(sensors, backfill.NOT_READ)
    assert refusal is not None
    assert unread == dict.fromkeys(sensors, date(2026, 11, 1))

    # A device whose check needs a month (--to: the last reading not read)
    sensors["1800CAFE0001"] = _sensor(10, 9, today=False)
    to_october = backfill.Options("", "", "", last_month=date(2026, 10, 1))
    # ... after a refusal in the turns: left out, without a request
    website, read = _Website(sensors, refuse_at=10), devices()
    results, refusal, unread = await backfill._async_read_devices(
        website, None, read, to_october, now
    )
    assert website.read[-1] == ("1", 8)  # refused
    assert len(website.read) == 10
    assert results["1800CAFE0001"] == backfill.NOT_CHECKED
    # Read again from its newest month; the others were read to their end
    assert unread == {"1800CAFE0001": date(2026, 10, 1)}
    # ... refused for the check: that device is left out, the others are
    # checked without requests
    website, read = _Website(sensors, refuse_at=11), devices()
    results, refusal, unread = await backfill._async_read_devices(
        website, None, read, to_october, now
    )
    assert website.read[-2:] == [("1", 8), ("1", 11)]  # the last refused
    assert len(website.read) == 11
    assert results == {
        "1800CAFE0001": backfill.NOT_CHECKED,
        "0300CAFE0002": None,
        "0300CAFE0003": None,
    }
    assert refusal is not None
    assert unread == {"1800CAFE0001": date(2026, 10, 1)}


def test_continuation():
    """After a refusal: the run's own options, for what wasn't read."""
    report = backfill.Report(UTC, _at(0), {})
    program = ["python", "scripts/backfill_statistics.py"]
    arguments = backfill.parse_arguments([])
    assert backfill.continuation(arguments, report, program) is None

    report.unread = {
        "1800CAFE0001": date(2023, 7, 1),
        "0B00CAFE0002": date(2023, 8, 1),
    }
    assert backfill.continuation(arguments, report, program) == (
        "python scripts/backfill_statistics.py --to 2023-08"
        " --device 1800CAFE0001 --device 0B00CAFE0002"
    )
    arguments = backfill.parse_arguments(
        ["--url", "http://ha.example:8124", "--from", "2021-01", "--to", "2026-11"]
        + ["--device", "1800cafe0001", "--device", "0B00CAFE0002", "--device"]
        + ["0300CAFE0003", "--pause", "2.5", "--tolerance", "C=0.5"]
        + ["--tolerance", "deg=15", "--tolerance", "m/s=1", "--overwrite", "--yes"]
    )
    assert backfill.continuation(arguments, report, ["/my python", "x.py"]) == (
        "'/my python' x.py --url http://ha.example:8124 --from 2021-01"
        " --to 2023-08 --device 1800CAFE0001 --device 0B00CAFE0002 --pause 2.5"
        " --tolerance C=0.5 --tolerance deg=15 --tolerance m/s=1 --overwrite --yes"
    )
    # The report: the command after the refusal
    report.refusal = "the website wants fewer requests (HTTP 429)"
    assert (
        "Compared is what was read before.\nTo read on later, for what wasn't"
        " read:\n  python x.py --to 2023-08\n"
    ) in backfill.format_report(report, command="python x.py --to 2023-08")


async def test_refused_in_a_run(mock_api):
    """The run goes on with what was read; the report says so."""
    now = dt_util.utcnow()
    this_month = now.date().replace(day=1)
    last_month = backfill.months_before(this_month, 1)

    async def run(**months):
        report = backfill.Report(UTC, _at(0), {})
        devices = {}
        for device_id in ("090005AC99E2", "030005AC99E8"):
            entity = backfill.Entity(f"sensor.{device_id}", device_id, "t1", "°C")
            report.entities.append(entity)
            devices[device_id] = backfill.Device(device_id, "", [entity])
        options = backfill.Options(
            "",
            "",
            VIEWER_PHONE_ID,
            web_url=web_viewer.WEB_URL,
            api_url=MobileAlertsApi.API_URL,
            pause=0,
            **months,
        )
        async with backfill.aiohttp.ClientSession() as session:
            await backfill._async_read_website(
                session,
                options,
                report,
                devices,
                now,
                backfill.asyncio.sleep,
                messages.append,
                backfill.monotonic,
            )
        return report, devices

    # Start page, overview, the two pages, the newest months; then refused
    mock_api.state.web_busy_after = 6
    messages = []
    report, devices = await run(first_month=last_month)

    assert report.requests == 7
    assert report.refusal == (
        "the website wants fewer requests (HTTP 429), it asks to wait 60 s"
    )
    assert (
        "Website: stopped, the website wants fewer requests (HTTP 429), it asks"
        in (messages[-3])
    )
    assert [device.months for device in devices.values()] == [[this_month]] * 2
    assert report.skipped == []
    assert 0 < report.web_seconds < 30
    assert report.unread == dict.fromkeys(devices, last_month)

    # Read on, as the report's command does
    mock_api.state.web = "ok"
    report, devices = await run(first_month=last_month, last_month=last_month)

    assert (report.requests, report.refusal, report.unread) == (6, None, {})
    assert [device.months for device in devices.values()] == [[last_month]] * 2


def test_held_hours_in_the_report(monkeypatch):
    """Periods in which Home Assistant held one value, the newest last."""

    def hour(n: int) -> datetime:
        return datetime(2026, 12, 10, n, tzinfo=UTC)

    flat, cloud = Stat(18.0, 18.0, 18.0), Stat(20.0, 19.5, 20.5)
    t1 = backfill.Entity("sensor.t1", "0300CAFE0001", "t1", "°C", differs=5)
    t1.differences = [(hour(n), cloud, flat) for n in (1, 2, 3, 7)]
    t1.differences.append((hour(8), cloud, Stat(18.0, 17.0, 19.0)))  # its own
    t2 = backfill.Entity("sensor.t2", "0300CAFE0002", "t1", "°C", differs=3)
    t2.differences = [(hour(n), cloud, flat) for n in (2, 3, 4)]
    report = backfill.Report(
        ZoneInfo("Europe/Berlin"), hour(15), {"°C": 0.2}, entities=[t1, t2]
    )
    report.compared = (hour(0), hour(15))
    heading = (
        "\n\nHours that differ where Home Assistant held one value (e.g. hours it"
        " wasn't running: it fills them with its last value when it starts"
        " again):\n"
    )
    assert (
        heading + "  2026-12-10 02:00 to 2026-12-10 06:00: 6 hours of 2 entities\n"
        "  2026-12-10 08:00 to 2026-12-10 09:00: 1 hour of 1 entity\n"
        "  7 of the 8 hours that differ.\n"
    ) in backfill.format_report(report)
    monkeypatch.setattr(backfill, "HELD_PERIODS", 2)
    assert "not listed" not in backfill.format_report(report)
    monkeypatch.setattr(backfill, "HELD_PERIODS", 1)
    assert (
        heading + "  (1 earlier period not listed)\n"
        "  2026-12-10 08:00 to 2026-12-10 09:00: 1 hour of 1 entity\n"
    ) in backfill.format_report(report)
    t1.differences = t2.differences = [(hour(8), cloud, Stat(18.0, 17.0, 19.0))]
    assert "held" not in backfill.format_report(report)


def test_hold_in_the_report():
    """Why the hours that differ of a rain entity aren't overwritten."""

    def hour(n: int) -> datetime:
        return datetime(2026, 12, 10, n, tzinfo=UTC)

    rain = backfill.Entity("sensor.rain", "1500CAFE0001", "rf", "flips", differs=1)
    rain.differences = [(hour(14), Stat(*[16792.0] * 3), Stat(*[16762.0] * 3))]
    rain.covered = hour(15)
    rain.hold = backfill.Hold(hour(15), -30.0, 16762.0, 16792.0)
    report = backfill.Report(
        ZoneInfo("Europe/Berlin"), hour(15), {"flips": 1.0}, entities=[rain]
    )
    report.compared = (hour(14), hour(15))
    fact = (
        "\n\n--overwrite leaves the hours that differ of these entities as they"
        " are, as a later hour's rain would go below 0:\n"
        "  sensor.rain: {} would get -30 flips: Home Assistant's total there is"
        " 16762, the cloud's before 16792."
    )
    # Not compared yet: from when it is
    assert backfill.format_report(report, overwrite=True).endswith(
        fact.format("2026-12-10 16:00")
        + " That hour is compared from 2026-12-10 19:00: run again then.\n\n"
        "Nothing to import."
    )
    # After the months read; compared
    rain.hold = backfill.Hold(hour(14), -30.0, 16762.0, 16792.0)
    rain.covered = hour(14)
    assert (
        fact.format("2026-12-10 15:00") + " That hour is after the months read (--to)."
    ) in backfill.format_report(report)
    rain.covered = hour(15)
    assert (fact.format("2026-12-10 15:00") + "\n\nNothing to import") in (
        backfill.format_report(report)
    )


def test_refusal_in_the_report():
    """The requests, their time, and the refusal."""
    report = backfill.Report(UTC, _at(0), {}, requests=65, web_seconds=125.0)
    assert "Website: 65 requests in 2 min." in backfill.format_report(report)
    assert "refused" not in backfill.format_report(report)
    report.refusal = "the website wants fewer requests (HTTP 429)"
    assert (
        "Website: 65 requests in 2 min.\nIt refused the last one: the website wants"
        " fewer requests (HTTP 429). Compared is what was read before.\n\n"
    ) in backfill.format_report(report)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("60", "60 s"),
        (" 300 ", "5 min"),
        ("Thu, 10 Dec 2026 18:05:00 GMT", "until 18:05 UTC"),
        ("Thu, 10 Dec 2026 19:05:00 +0100", "until 18:05 UTC"),
        ("soon", None),
        ("", None),
        (None, None),
    ],
)
def test_retry_after(value, text):
    """The wait the website asks for, as text; nothing if it can't be read."""
    assert backfill._wait_text(value) == text


def test_retry_after_without_a_time_zone(monkeypatch):
    """A date without a time zone ("-0000") is UTC, not the computer's time."""
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        text = backfill._wait_text("Thu, 10 Dec 2026 18:05:00 -0000")
    finally:
        monkeypatch.undo()
        time.tzset()
    assert text == "until 18:05 UTC"


async def test_months_from_the_mocks_pages(mock_api):
    """The mock's pages: 90 days back, or since 2014 and data for 120 days."""
    async with backfill.aiohttp.ClientSession() as session:
        ids = ["030005AC99E8", "180005AC99E7"]
        measurements = await backfill.async_last_measurements(
            session, MobileAlertsApi.API_URL, ids
        )
        viewer = backfill.WebViewer(session, web_viewer.WEB_URL, 0)
        overview = await viewer.async_overview(VIEWER_PHONE_ID)
        now = dt_util.utcnow()
        this_month = now.date().replace(day=1)
        devices = {}
        for device_id in ids:
            devices[device_id] = backfill.Device(device_id, device_id, [])
            await _read_one(
                viewer,
                overview,
                devices[device_id],
                measurements[device_id],
                backfill.Options("", "", ""),
                now,
            )

    standard, unlimited = devices.values()
    earliest = mock_api.viewer_earliest("030005AC99E8")
    assert standard.earliest == earliest
    # The month before the earliest date's too, to find it without data
    assert standard.months == backfill.months_between(
        backfill.months_before(earliest.date().replace(day=1), 1), this_month
    )
    assert standard.oldest_month_empty
    first = min(standard.rows)
    assert earliest <= first < earliest + timedelta(seconds=mock_api.history_period)

    assert unlimited.earliest == datetime(2014, 1, 1, tzinfo=UTC)
    since = (now - timedelta(days=120)).date().replace(day=1)
    assert unlimited.months == backfill.months_between(
        backfill.months_before(since, 1), this_month
    )
    assert unlimited.oldest_month_empty


async def test_pages_with_other_columns():
    """Pages with other columns: left out, one column check can't hold for all."""
    now = datetime(2026, 11, 3, 15, tzinfo=UTC)
    october = date(2026, 10, 1)
    options = backfill.Options("", "", "", first_month=october, last_month=october)
    today = _table([("03.11.2026 14:04:20", ["21,3 C", "45,0%", "-2,5 C", "88,0%"])])
    swapped = backfill.Table(
        [*STATION[2:], *STATION[:2]],
        [
            (
                backfill.page_time("03.10.2026 10:00:00"),
                ["-2,5 C", "88,0%", "21,3 C", "45,0%"],
            )
        ],
    )
    device = backfill.Device("0300CAFE0001", "Attic", [])
    why = await _read_one(
        _Pages(today, {october: swapped}), None, device, MEASUREMENT, options, now
    )
    assert why == "its pages have different columns"

    # The same columns: together; a page without rows has none to compare
    same = _table([("03.10.2026 10:00:00", ["20,0 C", "40,0%", "-1,0 C", "80,0%"])])
    for months in ({october: same}, {}):
        device = backfill.Device("0300CAFE0001", "Attic", [])
        pages = _Pages(today, months)
        assert await _read_one(pages, None, device, MEASUREMENT, options, now) is None
        assert (device.columns, len(device.rows)) == (list(STATION), 1 + len(months))
        assert pages.read == ["today", october]
    # Only pages without rows: the columns of the first
    device = backfill.Device("0300CAFE0001", "Attic", [])
    assert (
        await _read_one(
            _Pages(backfill.Table(list(STATION), []), {}),
            None,
            device,
            MEASUREMENT,
            options,
            now,
        )
        == backfill.UNCHECKED
    )
    assert device.columns == list(STATION)


async def test_last_reading_at_a_months_end():
    """Its row on the next month's page (page clock UTC+1): that month is read."""
    november = date(2026, 11, 1)
    options = backfill.Options("", "", "", first_month=november, last_month=november)
    stamp = int(datetime(2026, 11, 30, 23, 30, tzinfo=UTC).timestamp())
    measurement = {**MEASUREMENT, "ts": stamp, "c": stamp + 40}
    reading = ["21,3 C", "45,0%", "-2,5 C", "88,0%"]
    other = ["20,0 C", "40,0%", "-1,0 C", "80,0%"]
    pages = _Pages(
        _table([("08.12.2026 10:00:00", other)]),
        {
            november: _table([("30.11.2026 23:50:00", other)]),
            date(2026, 10, 1): _table([("31.10.2026 23:50:00", other)]),
            date(2026, 12, 1): _table([("01.12.2026 00:30:00", reading)]),
        },
    )
    device = backfill.Device("0300CAFE0001", "Attic", [])
    now = datetime(2026, 12, 8, 9, tzinfo=UTC)

    assert await _read_one(pages, None, device, measurement, options, now) is None
    assert device.check.offset == timedelta(hours=1)
    assert pages.read == ["today", november, date(2026, 12, 1)]
    assert pages.planned == 1

    # Found in its UTC month: no other read (1 November, 5:00 UTC)
    stamp = int(datetime(2026, 11, 1, 5, tzinfo=UTC).timestamp())
    measurement = {**MEASUREMENT, "ts": stamp, "c": stamp + 40}
    pages.months[november] = _table([("01.11.2026 06:00:00", reading)])
    september = date(2026, 9, 1)
    device = backfill.Device("0300CAFE0001", "Attic", [])
    pages.read = []
    assert (
        await _read_one(
            pages,
            None,
            device,
            measurement,
            backfill.Options("", "", "", first_month=september, last_month=september),
            now,
        )
        is None
    )
    assert pages.read == ["today", september, november]

    # Not after the current month: 30 November, 20:00 UTC, two hours ago
    stamp = int(datetime(2026, 11, 30, 20, tzinfo=UTC).timestamp())
    measurement = {**MEASUREMENT, "ts": stamp, "c": stamp + 40}
    device = backfill.Device("0300CAFE0001", "Attic", [])
    pages.read = []
    assert (
        await _read_one(
            pages,
            None,
            device,
            measurement,
            options,
            datetime(2026, 11, 30, 22, tzinfo=UTC),
        )
        == backfill.UNCHECKED
    )
    assert pages.read == ["today", november]


async def test_left_out_without_a_page_for_bug_reports(mock_api, monkeypatch):
    """Only a page the check failed on is shown for a bug report."""

    async def read_devices(viewer, overview, to_read, options, now):
        return (
            {
                device.device_id: "its pages have different columns"
                for device, _ in to_read
            },
            None,
            {},
        )

    monkeypatch.setattr(backfill, "_async_read_devices", read_devices)
    report = backfill.Report(UTC, _at(0), {})
    entity = backfill.Entity("sensor.kitchen", "090005AC99E2", "t1", "°C")
    report.entities.append(entity)
    devices = {"090005AC99E2": backfill.Device("090005AC99E2", "", [entity])}
    now = dt_util.utcnow()
    options = backfill.Options(
        "",
        "",
        VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=now.date().replace(day=1),
        pause=0,
    )
    async with backfill.aiohttp.ClientSession() as session:
        await backfill._async_read_website(
            session,
            options,
            report,
            devices,
            now,
            backfill.asyncio.sleep,
            print,
            backfill.monotonic,
        )

    assert report.skipped == ["sensor.kitchen: its pages have different columns"]
    assert report.unchecked == []


async def test_nothing_in_the_range(mock_api):
    """A range after a device's last reading: left out without reading its pages."""
    report = backfill.Report(UTC, _at(0), {})
    entity = backfill.Entity("sensor.kitchen", "090005AC99E2", "t1", "°C")
    report.entities.append(entity)
    devices = {"090005AC99E2": backfill.Device("090005AC99E2", "", [entity])}
    now = dt_util.utcnow()
    options = backfill.Options(
        "",
        "",
        VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=backfill.next_month(now.date().replace(day=1)),
        pause=0,
    )
    messages = []
    async with backfill.aiohttp.ClientSession() as session:
        await backfill._async_read_website(
            session,
            options,
            report,
            devices,
            now,
            backfill.asyncio.sleep,
            messages.append,
            backfill.monotonic,
        )

    assert (devices, report.requests) == ({}, 2)
    assert report.skipped == ["sensor.kitchen: no data in the range"]
    assert messages[-1] == "  Küche: left out, no data in the range"


async def test_website_shows_nothing(mock_api, monkeypatch):
    """No page has a device's last reading: left out, no offset."""
    monkeypatch.setattr(mock_api, "viewer_history", lambda *args: [])
    report = backfill.Report(UTC, _at(0), {})
    entity = backfill.Entity("sensor.kitchen", "090005AC99E2", "t1", "°C")
    report.entities.append(entity)
    devices = {"090005AC99E2": backfill.Device("090005AC99E2", "", [entity])}
    options = backfill.Options(
        "",
        "",
        VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=dt_util.utcnow().date().replace(day=1),
        pause=0,
    )
    messages = []
    async with backfill.aiohttp.ClientSession() as session:
        await backfill._async_read_website(
            session,
            options,
            report,
            devices,
            dt_util.utcnow(),
            backfill.asyncio.sleep,
            messages.append,
            backfill.monotonic,
        )
    backfill._apply_offset(report, devices)

    assert devices == {}
    assert report.offset is None
    assert report.skipped == [
        (
            "sensor.kitchen: its last reading from the API isn't on the page "
            "(columns unchecked)"
        )
    ]
    assert messages == [
        "API: last readings of 1 sensor",
        "Website 1/2: start page",
        "Website 2/2: sensor overview",
        "Website: 1 sensor, 2 requests, one every 0 s (about 2 s)",
        "Website 3/4: Küche, today's page",
        f"Website 4/4: Küche, {options.first_month:%Y-%m}",
        (
            "  Küche: left out, its last reading from the API isn't on the page "
            "(columns unchecked)"
        ),
    ]


@pytest.mark.parametrize(
    ("mode", "message"),
    [
        ("http429", r"fewer requests \(HTTP 429\)"),
        ("http500", "answered HTTP 500"),
        ("success_false", "reported an error"),
        ("timeout", "didn't answer"),
    ],
)
async def test_api_errors(mock_api, monkeypatch, mode, message):
    """The documented API failing stops the run."""
    mock_api.state.mode = mode
    mock_api.timeout_delay = 1
    monkeypatch.setattr(backfill, "REQUEST_TIMEOUT", 0.1)
    async with backfill.aiohttp.ClientSession() as session:
        with pytest.raises(backfill.ApiError, match=message):
            await backfill.async_last_measurements(
                session, MobileAlertsApi.API_URL, ["090005AC99E2"]
            )


# Home Assistant closes the connection itself after a wrong token. When the
# script's close reply arrives after that (a slow machine), aiohttp (3.14)
# schedules the closed connection's heartbeat again: a timer Home Assistant
# never cancels, harmless outside the test's cleanup check.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_home_assistant_refuses_the_token(
    hass: HomeAssistant, hass_client_no_auth
):
    """A wrong token."""
    assert await async_setup_component(hass, "websocket_api", {})
    url = str((await hass_client_no_auth()).make_url("/"))
    async with backfill.aiohttp.ClientSession() as session:
        with pytest.raises(backfill.HomeAssistantError, match="refused the token"):
            await backfill.HomeAssistant.async_connect(session, url, "wrong")


async def test_home_assistant_command_fails(
    hass: HomeAssistant, hass_client_no_auth, hass_access_token
):
    """A failing command."""
    assert await async_setup_component(hass, "websocket_api", {})
    url = str((await hass_client_no_auth()).make_url("/"))
    async with backfill.aiohttp.ClientSession() as session:
        client = await backfill.HomeAssistant.async_connect(
            session, url, hass_access_token
        )
        with pytest.raises(backfill.HomeAssistantError, match="Home Assistant: nope: "):
            await client.async_command("nope")
        await client.async_close()


async def test_website_sends_what_cant_be_read(aiohttp_client, socket_enabled):
    """A page not in its declared character set: stopped."""

    async def start(request):
        return web.Response(body=b"Au\xdfen", content_type="text/html", charset="utf-8")

    app = web.Application()
    app.router.add_get("/", start)
    url = str((await aiohttp_client(app)).make_url("")).rstrip("/")
    async with backfill.aiohttp.ClientSession() as session:
        viewer = backfill.WebViewer(session, url, 0)
        with pytest.raises(backfill.WebsiteError, match="a page that can't be read"):
            await viewer.async_overview("123456789012")


async def test_api_entries_without_a_device_id(aiohttp_client, socket_enabled):
    """Entries without a device ID are passed over; IDs in upper case."""

    async def lastmeasurement(request):
        return web.json_response(
            {
                "success": True,
                "devices": [
                    {"measurement": {"ts": 1}},
                    {"deviceid": 7, "measurement": {"ts": 2}},
                    {"deviceid": "0300cafe0001", "measurement": {"ts": 3}},
                    {"deviceid": "0300CAFE0002"},
                ],
            }
        )

    app = web.Application()
    app.router.add_post("/lastmeasurement", lastmeasurement)
    url = str((await aiohttp_client(app)).make_url("/lastmeasurement"))
    async with backfill.aiohttp.ClientSession() as session:
        assert await backfill.async_last_measurements(
            session, url, ["0300CAFE0001", "0300CAFE0002"]
        ) == {"0300CAFE0001": {"ts": 3}}


async def test_home_assistant_answers_oddly(aiohttp_client, socket_enabled):
    """Not Home Assistant's greeting, or the connection closed."""
    behaviour = {"mode": "hello"}

    async def websocket(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        if behaviour["mode"] == "hello":
            await socket.send_json({"type": "hello"})
        else:
            await socket.send_json({"type": "auth_required"})
            await socket.receive()
            if behaviour["mode"] in ("command", "result"):
                await socket.send_json({"type": "auth_ok"})
                command = (await socket.receive()).json()
                if behaviour["mode"] == "result":
                    # Something else first: only the command's result counts
                    await socket.send_json({"id": 99, "type": "event"})
                    await socket.send_json(
                        {"id": command["id"], "type": "result", "success": True}
                        | {"result": {"time_zone": "UTC"}}
                    )
                    await socket.receive()
        await socket.close()
        return socket

    app = web.Application()
    app.router.add_get("/api/websocket", websocket)
    url = str((await aiohttp_client(app)).make_url("/"))
    async with backfill.aiohttp.ClientSession() as session:
        with pytest.raises(backfill.HomeAssistantError, match="unexpected answer"):
            await backfill.HomeAssistant.async_connect(session, url, "token")
        behaviour["mode"] = "auth"
        with pytest.raises(backfill.HomeAssistantError, match="closed the connection"):
            await backfill.HomeAssistant.async_connect(session, url, "token")
        behaviour["mode"] = "command"
        client = await backfill.HomeAssistant.async_connect(session, url, "token")
        with pytest.raises(backfill.HomeAssistantError, match="closed the connection"):
            await client.async_command("get_config")
        await client.async_close()
        behaviour["mode"] = "result"
        client = await backfill.HomeAssistant.async_connect(session, url, "token")
        assert await client.async_command("get_config") == {"time_zone": "UTC"}
        await client.async_close()


@pytest.mark.parametrize(
    "error",
    [
        backfill.aiohttp.ClientConnectionError("Cannot write to closing transport"),
        ConnectionResetError(),
    ],
)
async def test_home_assistant_connection_lost(error):
    """A connection Home Assistant closed meanwhile: stopped with a message."""

    class _Closed:
        async def send_json(self, data):
            raise error

    with pytest.raises(backfill.HomeAssistantError, match="closed the connection"):
        await backfill.HomeAssistant(_Closed()).async_command("get_config")


def test_browser_identity_is_the_add_dialogs():
    """The same fixed browser as the add dialog, only in German."""
    for header in ("User-Agent", "Accept"):
        assert backfill.BROWSER_HEADERS[header] == web_viewer.BROWSER_HEADERS[header]
    assert backfill.BROWSER_HEADERS["Accept-Language"].startswith("de")


async def test_website_requests(mock_api):
    """As a browser: start page, overview, device page, month; paced."""
    clock = _Clock()

    async with backfill.aiohttp.ClientSession() as session:
        viewer = backfill.WebViewer(
            session, web_viewer.WEB_URL, 3.0, clock.sleep, clock=clock
        )
        overview = await viewer.async_overview(VIEWER_PHONE_ID)
        today = await viewer.async_device_page(overview, "090005AC99E2")
        month = (dt_util.utcnow().date().replace(day=1) - timedelta(days=1)).replace(
            day=1
        )
        table = await viewer.async_month(overview, "090005AC99E2", month)

    assert clock.pauses == [3.0, 3.0, 3.0]
    assert [
        (entry["method"], entry["path"], entry["browser"])
        for entry in mock_api.state.web_requests
    ] == [
        ("GET", "/", True),
        ("POST", "/", True),
        ("GET", "/Home/MeasurementDetails", True),
        ("POST", "/Home/MeasurementDetails", True),
    ]
    assert today.columns == ["Temperatur", "Luftfeuchte", "Temperatur Kabel"]
    assert table.rows
    assert {(time.year, time.month) for time, _ in table.rows} == {
        (month.year, month.month)
    }


@pytest.mark.parametrize(
    ("web", "message"),
    [
        ("blocked", r"refused the request \(HTTP 403\)"),
        ("busy", r"wants fewer requests \(HTTP 429\), it asks to wait 60 s$"),
        ("down", "answered HTTP 503"),
        ("changed", "page has changed: no table"),
    ],
)
async def test_website_stops(mock_api, web, message):
    """A refusal, an error or a changed page stops the run."""
    async with backfill.aiohttp.ClientSession() as session:
        viewer = backfill.WebViewer(session, web_viewer.WEB_URL, 0)
        overview = await viewer.async_overview(VIEWER_PHONE_ID)
        mock_api.state.web = web
        with pytest.raises(backfill.WebsiteError, match=message):
            await viewer.async_device_page(overview, "090005AC99E2")


async def test_website_unreachable(socket_enabled):
    """No connection: stopped, without the URL (it can hold the vendor ID)."""
    async with backfill.aiohttp.ClientSession() as session:
        viewer = backfill.WebViewer(session, "http://127.0.0.1:9", 0)
        with pytest.raises(backfill.WebsiteError) as caught:
            await viewer.async_overview(VIEWER_PHONE_ID)
    assert "127.0.0.1" not in str(caught.value)


async def test_last_reading_in_another_month(mock_api):
    """Not sent today, not in the range: its month is read for the check."""
    mock_api.state.stale.add("090005AC99E2")  # last reading 3 days ago
    now = dt_util.utcnow()
    month = (now - timedelta(days=100)).date().replace(day=1)
    async with backfill.aiohttp.ClientSession() as session:
        measurements = await backfill.async_last_measurements(
            session, MobileAlertsApi.API_URL, ["090005AC99E2"]
        )
        messages = []
        viewer = backfill.WebViewer(
            session, web_viewer.WEB_URL, 0, progress=messages.append
        )
        overview = await viewer.async_overview(VIEWER_PHONE_ID)
        viewer.planned = 4  # start page, overview, the device's page, the month
        device = backfill.Device("090005AC99E2", "Küche", [])
        why = await _read_one(
            viewer,
            overview,
            device,
            measurements["090005AC99E2"],
            backfill.Options("", "", "", first_month=month, last_month=month),
            now,
        )

    assert why is None
    assert device.months == [month]
    assert device.check.offset == timedelta(hours=1)
    # Start page, overview, the device's page, the range's month, then (the
    # reading not found) the month of the last reading
    assert viewer.requests == 5
    seen = datetime.fromtimestamp(measurements["090005AC99E2"]["ts"], UTC)
    assert messages[2:] == [
        "Website 3/4: Küche, today's page",
        f"Website 4/4: Küche, {month:%Y-%m}",
        f"Website 5/5: Küche, {seen:%Y-%m}",
    ]


async def test_website_too_slow(monkeypatch):
    """No answer in time: stopped."""

    class _Slow(_Session):
        async def __aenter__(self):
            await backfill.asyncio.sleep(1)

    monkeypatch.setattr(backfill, "REQUEST_TIMEOUT", 0.01)
    viewer = backfill.WebViewer(_Slow(), "https://viewer.example", 0)
    with pytest.raises(backfill.WebsiteError, match="didn't answer within 0.01 s"):
        await viewer.async_overview(VIEWER_PHONE_ID)


async def test_api_unreachable(socket_enabled):
    """No connection to the API: stopped."""
    async with backfill.aiohttp.ClientSession() as session:
        with pytest.raises(backfill.ApiError, match="ClientConnectorError"):
            await backfill.async_last_measurements(
                session, "http://127.0.0.1:9/api", ["090005AC99E2"]
            )


async def test_unknown_phone_id(mock_api):
    """The website shows its start page again."""
    async with backfill.aiohttp.ClientSession() as session:
        viewer = backfill.WebViewer(session, web_viewer.WEB_URL, 0)
        with pytest.raises(backfill.UnknownPhoneIdError):
            await viewer.async_overview("999999999999")


def _metadata(
    entity_id: str,
    unit: str,
    unit_class: str | None,
    *,
    mean: bool = True,
    has_sum: bool = False,
) -> StatisticMetaData:
    """Statistics metadata as the recorder of this Home Assistant version wants it."""
    metadata = {
        "has_sum": has_sum,
        "name": None,
        "source": "recorder",
        "statistic_id": entity_id,
        "unit_of_measurement": unit,
    }
    try:
        from homeassistant.components.recorder.models import (
            StatisticMeanType,
        )
    except ImportError:  # before 2025.4
        metadata["has_mean"] = mean
    else:
        metadata["mean_type"] = (
            StatisticMeanType.ARITHMETIC if mean else StatisticMeanType.NONE
        )
    if "unit_class" in StatisticMetaData.__annotations__:
        metadata["unit_class"] = unit_class
    return metadata


async def test_report(
    recorder_mock,
    hass: HomeAssistant,
    mock_api,
    hass_client_no_auth,
    hass_access_token,
    monkeypatch,
):
    """The whole run against Home Assistant and the mock: last month's hours."""
    assert await async_setup_component(hass, "websocket_api", {})
    assert await async_setup_component(hass, "config", {})
    mock_api.history_period = 1200
    registry = er.async_get(hass)
    entities = {
        "090005AC99E2t1": "sensor.kitchen_temperature",
        "090005AC99E2h": "sensor.kitchen_humidity",
        "090005AC99E2t2": "sensor.kitchen_cable",  # no statistics yet
        "150005AC99E5r": "sensor.garden_rain",  # no sum in HA's statistics
        "150005AC99E5rf": "sensor.garden_rain_flips",  # a sum and a mean in HA
        "090005AC99E4t1": "sensor.office_temperature",  # disabled
        f"{VIEWER_DEAD_DEVICE}t1": "sensor.old_temperature",  # no API reading
        "0E0005AC9900t1": "sensor.neighbour_temperature",  # not on the phone
        "0B0005AC99E6ws": "sensor.roof_wind_speed",  # text from the API, km/h in HA
        "0B0005AC99E6wg": "sensor.roof_wind_gust",  # Beaufort in HA
        "0B0005AC99E6wd_degrees": "sensor.roof_wind_direction",  # an angle
        "107EEEB46F00h": "sensor.pond_humidity",  # a sum in HA's statistics
        "107EEEB46F00t2": "sensor.pond_cable",  # no mean in HA's statistics
    }
    for unique_id, entity_id in entities.items():
        registry.async_get_or_create(
            "sensor",
            "mobile_alerts",
            unique_id,
            suggested_object_id=entity_id.split(".")[1],
            disabled_by=er.RegistryEntryDisabler.USER
            if entity_id == "sensor.office_temperature"
            else None,
        )
    registry.async_get_or_create("sensor", "other", "090005AC99E2t1")

    now = dt_util.utcnow()
    this_month = now.date().replace(day=1)
    month = (this_month - timedelta(days=1)).replace(day=1)
    # The range on the page clock (UTC+1): its hours in UTC
    start = datetime(month.year, month.month, 1, tzinfo=UTC) - timedelta(hours=1)
    end = min(
        datetime(this_month.year, this_month.month, 1, tzinfo=UTC) - timedelta(hours=1),
        now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2),
    )
    hours = int((end - start).total_seconds() // 3600)
    history = mock_api.viewer_history(
        "090005AC99E2", start.timestamp(), end.timestamp()
    )
    expected = backfill.hourly_statistics(
        [
            (datetime.fromtimestamp(stamp, UTC), values["t1"])
            for stamp, values in history
        ],
        timedelta(seconds=6 * 1200),
    )
    same, differs = start + timedelta(hours=10), start + timedelta(hours=11)

    def stat(moment, plus=0.0):
        return {
            "start": moment,
            "mean": expected[moment].mean + plus,
            "min": expected[moment].min,
            "max": expected[moment].max,
        }

    def fahrenheit(row):
        return {
            key: value * 1.8 + 32 if key != "start" else value
            for key, value in row.items()
        }

    # In °F: Home Assistant converts its statistics to the cloud's °C
    async_import_statistics(
        hass,
        _metadata("sensor.kitchen_temperature", "°F", "temperature"),
        [fahrenheit(stat(same, 0.1)), fahrenheit(stat(differs, 2.0))],
    )
    for entity_id in (
        "sensor.kitchen_humidity",
        "sensor.old_temperature",
        "sensor.neighbour_temperature",
    ):
        unit = "%" if entity_id.endswith("humidity") else "°C"
        async_import_statistics(
            hass,
            _metadata(entity_id, unit, None if unit == "%" else "temperature"),
            [{"start": start - timedelta(days=3), "mean": 1, "min": 1, "max": 1}],
        )
    one = {"start": start - timedelta(days=3), "mean": 1, "min": 1, "max": 1}
    async_import_statistics(
        hass, _metadata("sensor.roof_wind_gust", "Beaufort", None), [one]
    )
    # Wind speed in km/h, as Home Assistant shows it in the metric system
    wind = backfill.hourly_statistics(
        [
            (datetime.fromtimestamp(stamp, UTC), values["ws"])
            for stamp, values in mock_api.viewer_history(
                "0B0005AC99E6", start.timestamp(), end.timestamp()
            )
        ],
        timedelta(seconds=6 * 1200),
    )[same]
    # The mock's direction doesn't change: ESE (6), 135°
    async_import_statistics(
        hass,
        _metadata("sensor.roof_wind_direction", "°", None),
        [{"start": same, "mean": 135.0, "min": 135.0, "max": 135.0}],
    )
    async_import_statistics(
        hass,
        _metadata("sensor.roof_wind_speed", "km/h", "speed"),
        [
            {
                "start": same,
                "mean": wind.mean * 3.6,
                "min": wind.min * 3.6,
                "max": wind.max * 3.6,
            }
        ],
    )
    async_import_statistics(
        hass,
        _metadata("sensor.pond_humidity", "%", None, has_sum=True),
        [{**one, "sum": 1.0, "state": 1.0}],
    )
    async_import_statistics(
        hass,
        _metadata("sensor.pond_cable", "°C", "temperature", mean=False),
        [{"start": one["start"], "state": 1.0}],
    )
    async_import_statistics(
        hass,
        _metadata("sensor.garden_rain", "mm", "distance", mean=False),
        [{"start": one["start"], "state": 1.0}],
    )
    async_import_statistics(
        hass,
        _metadata("sensor.garden_rain_flips", None, None, has_sum=True),
        [{**one, "sum": 1.0, "state": 1.0}],
    )
    await async_wait_recording_done(hass)
    client = await hass_client_no_auth()
    pauses = []
    messages = []
    connections = []
    connect = backfill.HomeAssistant.async_connect

    async def tracked_connect(session, url, token):
        connections.append(await connect(session, url, token))
        return connections[-1]

    monkeypatch.setattr(backfill.HomeAssistant, "async_connect", tracked_connect)

    async def sleep(seconds):
        # Home Assistant closes connections that don't answer its pings for
        # 55 s + 27 s: none is open while the website is read
        assert all(hass._websocket.closed for hass in connections)
        pauses.append(seconds)

    options = backfill.Options(
        ha_url=str(client.make_url("/")),
        token=hass_access_token,
        phone_id=VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=month,
        last_month=month,
        pause=2.0,
    )
    report = await backfill.async_report(
        options, now=now, sleep=sleep, progress=messages.append, clock=lambda: 0.0
    )

    results = {
        entity.entity_id: (entity.missing, entity.same, entity.differs, entity.ha_only)
        for entity in report.entities
    }
    assert results == {
        "sensor.kitchen_temperature": (hours - 2, 1, 1, 0),
        "sensor.kitchen_humidity": (hours, 0, 0, 0),
        "sensor.roof_wind_speed": (hours - 1, 1, 0, 0),
        "sensor.roof_wind_direction": (hours - 1, 1, 0, 0),
    }
    assert sorted(report.skipped) == [
        "sensor.garden_rain: not a sum in HA",
        "sensor.garden_rain_flips: not a sum in HA",
        "sensor.kitchen_cable: no statistics in HA yet",
        "sensor.neighbour_temperature: not on this phone ID",
        "sensor.office_temperature: disabled",
        "sensor.old_temperature: the API has no reading",
        "sensor.pond_cable: not an arithmetic mean in HA",
        "sensor.pond_humidity: a sum in HA",
        (
            "sensor.roof_wind_gust: unit Beaufort in HA, not convertible from the "
            "cloud's m/s"
        ),
    ]
    # Start page, overview, each device's page and its month
    assert (report.requests, pauses) == (6, [2.0] * 5)
    kitchen, roof = report.devices
    assert messages == [
        "Home Assistant: reading entities and statistics",
        "Home Assistant: 6 entities of 4 sensors to compare, 7 left out",
        "API: last readings of 4 sensors",
        "Website 1/2: start page",
        "Website 2/2: sensor overview",
        "  Alte Station: left out, the API has no reading",
        "  sensor.neighbour_temperature: left out, not on this phone ID",
        "Website: 2 sensors, 4 requests, one every 2 s (about 8 s)",
        # The pages, then the months in turns
        "Website 3/6: Küche, today's page",
        "Website 4/6: Dach Wind, today's page",
        f"Website 5/6: Küche, {month:%Y-%m}",
        f"Website 6/6: Dach Wind, {month:%Y-%m}",
        f"  Küche: {len(kitchen.rows)} messages",
        f"  Dach Wind: {len(roof.rows)} messages",
        "Comparing 4 entities with Home Assistant's hours",
    ]
    assert report.offset == timedelta(hours=1)
    assert report.ha_version == (MAJOR_VERSION, MINOR_VERSION)
    text = backfill.format_report(report)
    assert "Page times are UTC+01:00, the time measured." in text
    assert "Temperatur Kabel -> t2 (no entity)" in text
    assert "Windrichtung -> sensor.roof_wind_direction" in text
    assert (
        "  Wind direction: circular means (350° and 10° make 0°); Home Assistant's "
        "own hours are arithmetic means, so hours with wind around north differ."
    ) in text
    first, last = (moment.astimezone(report.time_zone) for moment in (start, end))
    assert (
        f"Hours from {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M}"
        f" ({report.time_zone}):" in text
    )
    assert (
        "Same: mean, min and max within °C 0.2, % 1, hPa 0.3, ppm 10, m/s 0.3, ° 10,"
        " mm 0.3, flips 1." in text
    )
    assert (
        f"sensor.kitchen_temperature {differs.astimezone(report.time_zone):%Y-%m-%d %H:%M}"
        in text
    )
    assert (
        "Compared in the cloud's units; converted from Home Assistant's: "
        "sensor.kitchen_temperature (°F), sensor.roof_wind_speed (km/h)." in text
    )
    assert VIEWER_PHONE_ID not in text
    assert VENDOR_ID not in text
    to_import = sum(missing for missing, _, _, _ in results.values())
    assert text.endswith(
        f"To import: {to_import} missing hours of 4 entities."
        " Hours that differ stay as they are (--overwrite replaces them)."
    )
    # Read, then compared: a connection each, both closed
    assert len(connections) == 2
    assert all(hass._websocket.closed for hass in connections)

    # The import: the missing hours, in Home Assistant's units and with its
    # metadata; its own hours stay
    compared = {entity.entity_id: entity for entity in report.entities}
    metadata = sorted(
        await async_list_statistic_ids(hass, set(compared)),
        key=lambda item: item["statistic_id"],
    )
    connections.clear()
    messages.clear()
    assert await backfill.async_import(options, report, messages.append) == to_import
    await async_wait_recording_done(hass)

    assert messages == [
        f"Home Assistant: sensor.kitchen_temperature: {hours - 2} hours imported",
        f"Home Assistant: sensor.kitchen_humidity: {hours} hours imported",
        f"Home Assistant: sensor.roof_wind_speed: {hours - 1} hours imported",
        f"Home Assistant: sensor.roof_wind_direction: {hours - 1} hours imported",
    ]
    assert len(connections) == 1
    assert connections[0]._websocket.closed
    assert (
        sorted(
            await async_list_statistic_ids(hass, set(compared)),
            key=lambda item: item["statistic_id"],
        )
        == metadata
    )
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        set(compared),
        "hour",
        None,
        {"mean", "min", "max"},
    )
    for entity_id, (factor, offset) in (
        ("sensor.kitchen_temperature", (1.8, 32)),
        ("sensor.kitchen_humidity", (1, 0)),
        ("sensor.roof_wind_speed", (3.6, 0)),
        ("sensor.roof_wind_direction", (1, 0)),
    ):
        entity = compared[entity_id]
        stored = {
            datetime.fromtimestamp(row["start"], UTC): row for row in rows[entity_id]
        }
        assert len(stored) == hours
        for hour, stat in entity.missing_hours.items():
            assert (
                stored[hour]["mean"],
                stored[hour]["min"],
                stored[hour]["max"],
            ) == pytest.approx(
                (
                    stat.mean * factor + offset,
                    stat.min * factor + offset,
                    stat.max * factor + offset,
                )
            ), (entity_id, hour)
    kitchen = {
        datetime.fromtimestamp(row["start"], UTC): row
        for row in rows["sensor.kitchen_temperature"]
    }
    assert kitchen[differs]["mean"] == pytest.approx(
        (expected[differs].mean + 2.0) * 1.8 + 32
    )
    assert kitchen[same]["mean"] == pytest.approx(
        (expected[same].mean + 0.1) * 1.8 + 32
    )
    # The mock's direction doesn't change: 135° in every hour, also imported
    assert [row["mean"] for row in rows["sensor.roof_wind_direction"]] == (
        pytest.approx([135.0] * hours)
    )

    # A second run: nothing missing, nothing imported, no connection for it
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert {
        entity.entity_id: (entity.missing, entity.same, entity.differs, entity.ha_only)
        for entity in report.entities
    } == {
        "sensor.kitchen_temperature": (0, hours - 1, 1, 0),
        "sensor.kitchen_humidity": (0, hours, 0, 0),
        "sensor.roof_wind_speed": (0, hours, 0, 0),
        "sensor.roof_wind_direction": (0, hours, 0, 0),
    }
    assert backfill.format_report(report).endswith(
        "Nothing to import. Hours that differ stay as they are"
        " (--overwrite replaces them)."
    )
    connections.clear()
    assert await backfill.async_import(options, report) == 0
    assert connections == []

    # Overwrite: the hour that differs gets the cloud's values; the one
    # within the tolerance stays Home Assistant's
    assert backfill.format_report(report, overwrite=True).endswith(
        "To import: 0 missing hours and 1 hour that differ (overwritten), of 1 entity."
    )
    ((hour, cloud, _),) = report.entities[0].differences
    assert hour == differs
    messages.clear()
    assert (
        await backfill.async_import(options, report, messages.append, overwrite=True)
        == 1
    )
    await async_wait_recording_done(hass)
    assert messages == [
        "Home Assistant: sensor.kitchen_temperature: 1 hour imported (1 overwritten)"
    ]
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        {"sensor.kitchen_temperature"},
        "hour",
        None,
        {"mean", "min", "max"},
    )
    kitchen = {
        datetime.fromtimestamp(row["start"], UTC): row
        for row in rows["sensor.kitchen_temperature"]
    }
    assert len(kitchen) == hours
    assert (
        kitchen[differs]["mean"],
        kitchen[differs]["min"],
        kitchen[differs]["max"],
    ) == pytest.approx(
        (cloud.mean * 1.8 + 32, cloud.min * 1.8 + 32, cloud.max * 1.8 + 32)
    )
    assert kitchen[same]["mean"] == pytest.approx(
        (expected[same].mean + 0.1) * 1.8 + 32
    )
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert [
        (entity.missing, entity.same, entity.differs) for entity in report.entities
    ] == [(0, hours, 0)] * 4
    assert backfill.format_report(report, overwrite=True).endswith("Nothing to import.")
    connections.clear()
    assert await backfill.async_import(options, report, overwrite=True) == 0
    assert connections == []

    # Every device left out on the website: nothing to compare, no new connection
    connections.clear()
    options.devices = frozenset({"0E0005AC9900"})
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert (report.entities, report.skipped) == (
        [],
        ["sensor.neighbour_temperature: not on this phone ID"],
    )
    assert len(connections) == 1

    # Only this month, in its first hour: no whole hour of it to compare yet
    options.devices = frozenset()
    options.first_month = options.last_month = this_month
    early = datetime(this_month.year, this_month.month, 1, 0, 30, tzinfo=UTC)
    report = await backfill.async_report(options, now=early, sleep=sleep)
    page_start = early.replace(minute=0) - timedelta(hours=1)
    assert report.compared == (page_start, page_start)
    assert {
        (entity.missing, entity.same, entity.differs, entity.ha_only)
        for entity in report.entities
    } == {(0, 0, 0, 0)}


async def test_rain(
    recorder_mock,
    hass: HomeAssistant,
    mock_api,
    hass_client_no_auth,
    hass_access_token,
    monkeypatch,
):
    """Rain: totals compared at the hour's end; imported sums continue HA's."""
    assert await async_setup_component(hass, "websocket_api", {})
    assert await async_setup_component(hass, "config", {})
    mock_api.history_period = 1200
    registry = er.async_get(hass)
    for unique_id, entity_id in (
        ("150005AC99E5r", "sensor.garden_rain"),
        ("150005AC99E5rf", "sensor.garden_rain_flips"),
    ):
        registry.async_get_or_create(
            "sensor", "mobile_alerts", unique_id, suggested_object_id=entity_id[7:]
        )
    now = dt_util.utcnow()
    this_month = now.date().replace(day=1)
    month = (this_month - timedelta(days=1)).replace(day=1)
    start = datetime(month.year, month.month, 1, tzinfo=UTC) - timedelta(hours=1)
    end = min(
        datetime(this_month.year, this_month.month, 1, tzinfo=UTC) - timedelta(hours=1),
        now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2),
    )
    hours = int((end - start).total_seconds() // 3600)

    def cloud_flips():
        """The cloud's flips: each hour's count at its end, and their sum."""
        history = mock_api.viewer_history(
            "150005AC99E5", start.timestamp(), end.timestamp()
        )
        chain = backfill.total_chain(
            [
                (datetime.fromtimestamp(stamp, UTC), values["rf"])
                for stamp, values in history
            ]
        )
        return chain[0][1], backfill.hourly_totals(chain, end)

    def inches(mm):
        return mm / 25.4

    _, flips = cloud_flips()
    assert len(flips) == hours
    same, differs = start + timedelta(hours=10), start + timedelta(hours=20)
    rain = {
        hour: (count * 0.258, running * 0.258)
        for hour, (count, running) in flips.items()
    }
    # Home Assistant's own hours in inches: two as the cloud has them, one
    # that differs, all with its own sums
    own = {
        same: (rain[same][0], 100.0),
        same + backfill.HOUR: (
            rain[same + backfill.HOUR][0],
            100.0 + rain[same + backfill.HOUR][1] - rain[same][1],
        ),
        differs: (rain[differs][0] + 5.0, 500.0),
    }
    async_import_statistics(
        hass,
        _metadata("sensor.garden_rain", "in", "distance", mean=False, has_sum=True),
        [
            {"start": hour, "state": inches(total), "sum": inches(running)}
            for hour, (total, running) in own.items()
        ],
    )
    # The flips: only an hour older than the cloud keeps
    flips_metadata = _metadata(
        "sensor.garden_rain_flips", None, None, mean=False, has_sum=True
    )
    async_import_statistics(
        hass,
        flips_metadata,
        [{"start": start - timedelta(days=200), "state": 1.0, "sum": 1.0}],
    )
    await async_wait_recording_done(hass)
    client = await hass_client_no_auth()

    async def sleep(_seconds):
        pass

    options = backfill.Options(
        ha_url=str(client.make_url("/")),
        token=hass_access_token,
        phone_id=VIEWER_PHONE_ID,
        web_url=web_viewer.WEB_URL,
        api_url=MobileAlertsApi.API_URL,
        first_month=month,
        last_month=month,
        devices=frozenset({"150005AC99E5"}),
    )

    def results(report):
        return {
            entity.entity_id: (entity.missing, entity.same, entity.differs)
            for entity in report.entities
            if not entity.ha_only  # Home Assistant's hours outside the range
        }

    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert results(report) == {"sensor.garden_rain": (hours - 3, 2, 1)}
    assert report.skipped == [
        "sensor.garden_rain_flips: no hours in HA to continue its sum from"
    ]

    # Its last hour before the range, one flip below the cloud's first
    first, _ = cloud_flips()
    own_first = first - 1
    before = start - timedelta(hours=2)
    async_import_statistics(
        hass, flips_metadata, [{"start": before, "state": own_first, "sum": 40.0}]
    )
    await async_wait_recording_done(hass)
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert results(report) == {
        "sensor.garden_rain": (hours - 3, 2, 1),
        "sensor.garden_rain_flips": (hours, 0, 0),
    }
    text = backfill.format_report(report)
    assert "    Regen -> sensor.garden_rain, sensor.garden_rain_flips" in text
    ((hour, cloud, ha),) = report.entities[0].differences
    assert (hour, ha.mean) == (differs, pytest.approx(cloud.mean + 5.0))
    local = differs.astimezone(report.time_zone)
    assert (
        f"  sensor.garden_rain {local:%Y-%m-%d %H:%M}:"
        f" cloud {cloud.mean:g}, HA {ha.mean:g} (total)"
    ) in text
    assert "  Rain: the total at the hour's end. Imported hours continue" in text
    assert "sensor.garden_rain (in)" in text
    assert text.endswith(
        f"To import: {2 * hours - 3} missing hours of 2 entities."
        " Hours that differ stay as they are (--overwrite replaces them)."
    )

    assert await backfill.async_import(options, report) == 2 * hours - 3
    await async_wait_recording_done(hass)

    async def stored():
        rows = await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            before,
            end,
            {"sensor.garden_rain", "sensor.garden_rain_flips"},
            "hour",
            None,
            {"state", "sum"},
        )
        return {
            entity_id: {
                datetime.fromtimestamp(row["start"], UTC): (row["state"], row["sum"])
                for row in entity_rows
            }
            for entity_id, entity_rows in rows.items()
        }

    # Every hour's rain is the cloud's: the sums continue Home Assistant's
    # hour before the range and its hour 10, which stay as they were
    first, flips = cloud_flips()
    rows = await stored()
    base = 100.0 - flips[same][1] * 0.258
    assert len(rows["sensor.garden_rain"]) == hours
    for hour, (count, running) in flips.items():
        total, running_mm = own.get(hour, (count * 0.258, base + running * 0.258))
        assert rows["sensor.garden_rain"][hour] == pytest.approx(
            (inches(total), inches(running_mm))
        ), hour
        assert rows["sensor.garden_rain_flips"][hour] == pytest.approx(
            (count, 40.0 + first - own_first + running)
        ), hour
    assert rows["sensor.garden_rain_flips"][before] == (own_first, 40.0)

    # A second run: nothing missing; overwritten, the hour that differs
    # continues the hour before it
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert results(report) == {
        "sensor.garden_rain": (0, hours - 1, 1),
        "sensor.garden_rain_flips": (0, hours, 0),
    }
    assert await backfill.async_import(options, report, overwrite=True) == 1
    await async_wait_recording_done(hass)
    _, flips = cloud_flips()
    count, running = flips[differs]
    assert (await stored())["sensor.garden_rain"][differs] == pytest.approx(
        (inches(count * 0.258), inches(base + running * 0.258))
    )
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert results(report) == {
        "sensor.garden_rain": (0, hours, 0),
        "sensor.garden_rain_flips": (0, hours, 0),
    }

    # The API's flips aren't its total / 0.258: none from the page's totals
    monkeypatch.setattr(mock_api_server, "RAIN_PER_FLIP", 0.3)
    report = await backfill.async_report(options, now=now, sleep=sleep)
    assert [entity.entity_id for entity in report.entities] == ["sensor.garden_rain"]
    assert report.skipped == [
        "sensor.garden_rain_flips: no column on the page has its values"
    ]


def test_arguments():
    """Months, devices, tolerances and the pause from the command line."""
    arguments = backfill.parse_arguments(
        ["--from", "2026-09", "--to", "2026-11", "--device", "0300cafe0001"]
        + ["--tolerance", "C=0.3", "--tolerance", "%=2", "--tolerance", "deg=15"]
        + ["--pause", "2"]
    )

    assert (arguments.first_month, arguments.last_month) == (
        date(2026, 9, 1),
        date(2026, 11, 1),
    )
    assert arguments.devices == ["0300CAFE0001"]
    assert dict(arguments.tolerance) == {"°C": 0.3, "%": 2.0, "°": 15.0}
    assert arguments.pause == 2.0
    assert backfill.parse_arguments([]).pause == 1.0
    for wrong in (
        ["--from", "11/2026"],
        ["--device", "kitchen"],
        ["--tolerance", "K=1"],
        ["--tolerance", "C=-1"],
        ["--tolerance", "C=a"],
        ["--tolerance", "C=nan"],
        ["--tolerance", "C=inf"],
        ["--pause", "0.5"],
        ["--pause", "nan"],
        ["--pause", "inf"],
    ):
        with pytest.raises(SystemExit):
            backfill.parse_arguments(wrong)


def test_phone_id(monkeypatch):
    """From the environment or asked for; 12 digits, spaces allowed."""
    monkeypatch.setenv(backfill.PHONE_ID_ENV, "1234 5678 9012")
    assert backfill.read_phone_id() == "123456789012"

    monkeypatch.delenv(backfill.PHONE_ID_ENV)
    monkeypatch.setattr(backfill.getpass, "getpass", lambda prompt: "12345")
    with pytest.raises(backfill.StopError, match="12 digits"):
        backfill.read_phone_id()


def test_main(monkeypatch, capsys, socket_enabled):
    """No token: a hint. Home Assistant unreachable: stopped, nothing written."""
    monkeypatch.delenv(backfill.TOKEN_ENV, raising=False)
    assert backfill.main([]) == 1
    assert "long-lived access token" in capsys.readouterr().err

    monkeypatch.setenv(backfill.TOKEN_ENV, "secret-token")
    monkeypatch.setenv(backfill.PHONE_ID_ENV, VIEWER_PHONE_ID)
    assert backfill.main(["--url", "http://127.0.0.1:9"]) == 1
    output = capsys.readouterr()
    assert "Stopped: can't connect to Home Assistant" in output.err
    # Progress on stderr, with the time; the report alone on stdout
    assert re.search(
        r"^\d\d:\d\d:\d\d Home Assistant: reading entities", output.err, re.MULTILINE
    )
    assert output.out == ""
    assert "Nothing was written" in output.err
    for secret in ("secret-token", VIEWER_PHONE_ID):
        assert secret not in output.out + output.err


def test_main_reads_on(monkeypatch, capsys):
    """After a refusal: the command to read on, in the report and on stderr."""
    monkeypatch.setenv(backfill.TOKEN_ENV, "secret-token")
    monkeypatch.setenv(backfill.PHONE_ID_ENV, VIEWER_PHONE_ID)
    report = backfill.Report(UTC, _at(0), {}, requests=9)
    report.refusal = "the website wants fewer requests (HTTP 429)"
    report.unread = {"1800CAFE0001": date(2023, 7, 1)}

    async def fake_report(options, *, progress):
        return report

    monkeypatch.setattr(backfill, "async_report", fake_report)
    monkeypatch.setattr(sys, "argv", ["scripts/backfill_statistics.py"])
    monkeypatch.setattr(sys, "executable", "/home/me/.venv/bin/python")

    assert backfill.main(["--pause", "2"]) == 0
    output = capsys.readouterr()
    command = (
        "python scripts/backfill_statistics.py --to 2023-07 --device 1800CAFE0001"
        " --pause 2"
    )
    assert f"To read on later, for what wasn't read:\n  {command}\n" in output.out
    assert f"To read on later: {command}\n" in output.err
    for secret in ("secret-token", VIEWER_PHONE_ID):
        assert secret not in output.out + output.err


def test_import_metadata():
    """Home Assistant's own metadata back, with the fields its version knows."""
    entity = backfill.Entity(
        "sensor.wind", "0B00CAFE0001", "ws", "m/s", conversion=(3.6, 0.0)
    )
    entity.metadata = {
        "statistic_id": "sensor.wind",
        "display_unit_of_measurement": "km/h",
        "has_mean": True,
        "mean_type": 1,
        "has_sum": False,
        "name": None,
        "source": "recorder",
        "statistics_unit_of_measurement": "km/h",
        "unit_class": "speed",
    }
    assert backfill.import_metadata(entity) == {
        "has_sum": False,
        "name": None,
        "source": "recorder",
        "statistic_id": "sensor.wind",
        "unit_of_measurement": "km/h",
        "mean_type": 1,
        "unit_class": "speed",
    }
    # mean_type and unit_class from 2025.11: 2025.4 to 2025.10 list them, but
    # their import refuses them and requires has_mean
    assert backfill.import_metadata(entity, (2025, 11)) == backfill.import_metadata(
        entity
    )
    old = backfill.import_metadata(entity, (2025, 10))
    assert (old["has_mean"], "mean_type" in old, "unit_class" in old) == (
        True,
        False,
        False,
    )
    del entity.metadata["has_mean"]  # removed from the list in later versions
    assert backfill.import_metadata(entity, (2025, 10))["has_mean"] is True
    entity.metadata["mean_type"] = 0
    assert backfill.import_metadata(entity, (2025, 10))["has_mean"] is False
    assert [
        backfill.ha_version(text)
        for text in ("2025.3.4", "2025.11.0.dev20251009", "2026.12.0b1", None, "dev")
    ] == [(2025, 3), (2025, 11), (2026, 12), None, None]
    # Before mean_type and unit_class
    entity.metadata = {
        "statistic_id": "sensor.wind",
        "has_mean": True,
        "has_sum": False,
        "name": "Wind",
        "statistics_unit_of_measurement": "km/h",
    }
    assert backfill.import_metadata(entity) == {
        "has_sum": False,
        "name": "Wind",
        "source": "recorder",
        "statistic_id": "sensor.wind",
        "unit_of_measurement": "km/h",
        "has_mean": True,
    }
    # The hours in order, in Home Assistant's unit
    entity.missing_hours = {
        datetime(2026, 12, 1, 2, tzinfo=UTC): Stat(2.0, 1.0, 3.0),
        datetime(2026, 12, 1, 1, tzinfo=UTC): Stat(1.0, 0.5, 2.0),
    }
    assert backfill.import_rows(entity) == [
        {"start": "2026-12-01T01:00:00+00:00", "mean": 3.6, "min": 1.8, "max": 7.2},
        {
            "start": "2026-12-01T02:00:00+00:00",
            "mean": 7.2,
            "min": 3.6,
            "max": pytest.approx(10.8),
        },
    ]
    entity.conversion = (1.8, 32.0)
    assert backfill.import_rows(entity)[0]["min"] == pytest.approx(32.9)
    # An hour that differs: only with overwrite, in time order
    entity.conversion = (1.0, 0.0)
    entity.differences = [
        (
            datetime(2026, 12, 1, 0, tzinfo=UTC),
            Stat(5.0, 4.0, 6.0),
            Stat(9.0, 8.0, 10.0),
        )
    ]
    assert len(backfill.import_rows(entity)) == 2
    assert [row["start"][11:13] for row in backfill.import_rows(entity, True)] == [
        "00",
        "01",
        "02",
    ]
    assert backfill.import_rows(entity, True)[0]["mean"] == 5.0  # the cloud's


def test_conversions_are_home_assistants():
    """The import converts as Home Assistant converts its statistics."""
    converters = {
        converter.UNIT_CLASS: converter
        for converter in (
            DistanceConverter,
            PressureConverter,
            SpeedConverter,
            TemperatureConverter,
        )
    }
    for cloud_unit, (unit_class, units) in backfill.CONVERTIBLE.items():
        if unit_class is None:  # the rain's flip count: no unit
            assert units == {None: (1.0, 0.0)}
            continue
        converter = converters[unit_class]
        assert cloud_unit in units
        for unit, (factor, offset) in units.items():
            assert unit in converter.VALID_UNITS
            for value in (-12.5, 0.0, 1013.2):
                assert value * factor + offset == pytest.approx(
                    converter.convert(value, cloud_unit, unit), rel=1e-12, abs=1e-9
                ), (cloud_unit, unit)


async def test_import_stops(monkeypatch):
    """500 hours per request; a failure says how many were imported."""
    entity = backfill.Entity("sensor.attic", "0300CAFE0001", "t1", "°C")
    entity.metadata = {
        "statistics_unit_of_measurement": "°C",
        "mean_type": 1,
        "unit_class": "temperature",
    }
    first = datetime(2026, 9, 1, tzinfo=UTC)
    entity.missing_hours = {
        first + timedelta(hours=n): Stat(20.0, 19.0, 21.0) for n in range(1200)
    }
    other = backfill.Entity("sensor.cellar", "0300CAFE0002", "t1", "°C")
    report = backfill.Report(UTC, datetime(2026, 12, 1, tzinfo=UTC), {})
    report.entities = [other, entity]
    report.ha_version = (2025, 10)  # before the import took unit_class
    calls = []
    closed = []

    class _Connection:
        async def async_command(self, command, **fields):
            calls.append((command, len(fields["stats"]), fields["stats"][0]["start"]))
            assert fields["metadata"]["statistic_id"] == "sensor.attic"
            assert "unit_class" not in fields["metadata"]
            assert "mean_type" not in fields["metadata"]
            assert fields["metadata"]["has_mean"] is True
            if len(calls) == 2:
                raise backfill.HomeAssistantError(
                    "Home Assistant: recorder/import_statistics: failed"
                )

        async def async_close(self):
            closed.append(True)

    async def connect(session, url, token):
        return _Connection()

    monkeypatch.setattr(backfill.HomeAssistant, "async_connect", connect)
    options = backfill.Options(ha_url="http://ha", token="t", phone_id="1")

    with pytest.raises(backfill.StopError) as caught:
        await backfill.async_import(options, report)

    assert str(caught.value) == (
        "Home Assistant: recorder/import_statistics: failed; 500 of 1200 hours were"
        " imported before, run again for the rest (imported hours count as the same)"
    )
    assert calls == [
        ("recorder/import_statistics", 500, "2026-09-01T00:00:00+00:00"),
        ("recorder/import_statistics", 500, "2026-09-21T20:00:00+00:00"),
    ]
    assert closed == [True]
    # Nothing missing: no connection
    report.entities = [other]
    assert await backfill.async_import(options, report) == 0
    assert len(calls) == 2


def test_main_imports(monkeypatch, capsys):
    """After the report: asked on the terminal, or --yes; no terminal: no."""
    monkeypatch.setenv(backfill.TOKEN_ENV, "secret-token")
    monkeypatch.setenv(backfill.PHONE_ID_ENV, VIEWER_PHONE_ID)
    entity = backfill.Entity("sensor.attic", "0300CAFE0001", "t1", "°C")
    entity.missing_hours = {
        datetime(2026, 9, 1, n, tzinfo=UTC): Stat(20.0, 19.0, 21.0) for n in range(3)
    }
    report = backfill.Report(UTC, datetime(2026, 12, 1, tzinfo=UTC), {})
    report.entities = [entity]
    report.compared = (
        datetime(2026, 9, 1, tzinfo=UTC),
        datetime(2026, 9, 2, tzinfo=UTC),
    )
    imports = []
    failure = []

    async def fake_report(options, *, progress):
        return report

    async def fake_import(options, report, progress, *, overwrite):
        assert options.token == "secret-token"
        imports.append(overwrite)
        if failure:
            raise failure[0]
        return sum(
            len(backfill.hours_to_import(entity, overwrite))
            for entity in report.entities
        )

    monkeypatch.setattr(backfill, "async_report", fake_report)
    monkeypatch.setattr(backfill, "async_import", fake_import)

    class _Terminal(io.StringIO):
        def isatty(self):
            return True

    class _Interrupted(_Terminal):
        def readline(self, *args):
            raise KeyboardInterrupt

    def run(arguments=(), stdin=None):
        monkeypatch.setattr(sys, "stdin", stdin or io.StringIO(""))
        code = backfill.main(list(arguments))
        return code, capsys.readouterr()

    question = (
        "Import 3 missing hours of 1 entity into Home Assistant? It can't be"
        " undone: make a backup first. [y/N] "
    )
    # No terminal to ask: not imported
    code, output = run()
    assert code == 0
    assert "To import: 3 missing hours of 1 entity." in output.out
    assert output.out.endswith("Not imported.\n")
    assert (
        "Not imported: no terminal to ask. Run again with --yes to import."
        in output.err
    )
    assert imports == []
    # Asked: no, Enter, Ctrl-C
    for stdin in (_Terminal("n\n"), _Terminal("\n"), _Interrupted()):
        code, output = run(stdin=stdin)
        assert (code, output.out.endswith("Not imported.\n")) == (0, True)
        assert question in output.err
    assert imports == []
    # Asked: yes, also in German
    for answer in ("y\n", " Ja \n"):
        code, output = run(stdin=_Terminal(answer))
        assert code == 0
        assert output.err.endswith(question)
        assert output.out.endswith("Imported 3 hours into Home Assistant.\n")
    # --yes: not asked
    code, output = run(["--yes"], _Terminal("n\n"))
    assert (code, question in output.err) == (0, False)
    assert output.out.endswith("Imported 3 hours into Home Assistant.\n")
    assert imports == [False] * 3
    # Stopped while importing
    failure.append(backfill.StopError("Home Assistant closed the connection; 2 of"))
    code, output = run(["--yes"])
    assert code == 1
    assert "Stopped: Home Assistant closed the connection; 2 of." in output.err
    assert "Nothing was written" not in output.err
    assert output.out.endswith("Stopped while importing (see the error output).\n")
    failure[0] = KeyboardInterrupt()
    code, output = run(["--yes"])
    assert code == 1
    assert "Stopped while importing: some hours may be imported." in output.err
    assert output.out.endswith("Stopped while importing.\n")
    # Nothing missing: not asked
    entity.missing_hours.clear()
    code, output = run(stdin=_Terminal("y\n"))
    assert (code, question in output.err) == (0, False)
    assert output.out.endswith("Nothing to import.\n")
    assert len(imports) == 5
    for secret in ("secret-token", VIEWER_PHONE_ID):
        assert secret not in output.out + output.err

    # Hours that differ: they stay, unless --overwrite
    failure.clear()
    entity.missing_hours = {
        datetime(2026, 9, 1, n, tzinfo=UTC): Stat(20.0, 19.0, 21.0) for n in range(3)
    }
    entity.differences = [
        (
            datetime(2026, 9, 1, 5 + n, tzinfo=UTC),
            Stat(20.0, 19.0, 21.0),
            Stat(22.0, 21.0, 23.0),
        )
        for n in range(2)
    ]
    entity.differs = 2
    kept = " Hours that differ stay as they are (--overwrite replaces them).\n"
    code, output = run(stdin=_Terminal("y\n"))
    assert f"To import: 3 missing hours of 1 entity.{kept}" in output.out
    assert output.err.endswith(question)
    assert output.out.endswith("Imported 3 hours into Home Assistant.\n")
    assert imports[-1] is False
    code, output = run(["--overwrite"], _Terminal("y\n"))
    assert (
        "To import: 3 missing hours and 2 hours that differ (overwritten), of 1"
        " entity.\n" in output.out
    )
    assert output.err.endswith(
        "Import 3 missing hours and 2 hours that differ (overwritten), of 1 entity"
        " into Home Assistant? It can't be undone: make a backup first. [y/N] "
    )
    assert output.out.endswith(
        "Imported 5 hours into Home Assistant, 2 of them overwritten.\n"
    )
    assert imports[-1] is True
    # Only hours that differ: asked only with --overwrite
    entity.missing_hours.clear()
    code, output = run(stdin=_Terminal("y\n"))
    assert "[y/N]" not in output.err
    assert output.out.endswith(f"Nothing to import.{kept}")
    code, output = run(["--overwrite", "--yes"])
    assert output.out.endswith(
        "Imported 2 hours into Home Assistant, 2 of them overwritten.\n"
    )
    assert imports[-1] is True
