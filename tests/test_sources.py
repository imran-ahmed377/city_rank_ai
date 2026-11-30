"""Tests for the parsing logic of each data source (no network calls)."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pandas as pd
import pytest

from city_rank.catalog import METRICS_BY_KEY
from city_rank.cities import CITIES, CITIES_BY_SLUG
from city_rank.sources import ALL_SOURCES, air_quality, amenities, climate, crime, housing, jobs, population, statcan, traffic

TORONTO = CITIES_BY_SLUG["toronto"]


# --------------------------------------------------------------------------- StatCan
def test_coordinate_is_padded_to_ten_members():
    assert statcan.coordinate(19, 1) == "19.1.0.0.0.0.0.0.0.0"
    with pytest.raises(ValueError):
        statcan.coordinate()


@pytest.mark.parametrize(
    "ref, freq, expected",
    [("2025-01-01", 12, "2025"), ("2026-09-01", 6, "2026-09"), ("2026-04-01", 9, "2026-Q2")],
)
def test_period_label(ref, freq, expected):
    assert statcan.period_label(ref, freq) == expected


def test_parse_response_keys_by_coordinate_and_skips_failures():
    # Results deliberately out of order and with one failure, like the real WDS.
    payload = [
        {"status": "SUCCESS", "object": {"coordinate": "2.1.0.0.0.0.0.0.0.0", "vectorDataPoint": [
            {"refPer": "2025-01-01", "value": 70.0, "frequencyCode": 12},
            {"refPer": "2024-01-01", "value": 65.0, "frequencyCode": 12},
        ]}},
        {"status": "FAILED", "object": "Invalid coordinate"},
        {"status": "SUCCESS", "object": {"coordinate": "1.1.0.0.0.0.0.0.0.0", "vectorDataPoint": [
            {"refPer": "2025-01-01", "value": None, "frequencyCode": 12},
        ]}},
    ]
    series = statcan.parse_response(payload)
    assert set(series) == {"1.1.0.0.0.0.0.0.0.0", "2.1.0.0.0.0.0.0.0.0"}
    points = series["2.1.0.0.0.0.0.0.0.0"]
    assert [p.ref_period for p in points] == ["2024-01-01", "2025-01-01"]  # sorted oldest first
    assert statcan.latest(series["1.1.0.0.0.0.0.0.0.0"]) is None          # suppressed value


def test_pct_change():
    points = [statcan.DataPoint("2024-01-01", 100.0, 12), statcan.DataPoint("2025-01-01", 103.0, 12)]
    assert statcan.pct_change(points) == (3.0, "2024–2025")
    assert statcan.pct_change(points[:1]) is None


@pytest.mark.parametrize("module", [crime, jobs, population, housing])
def test_statcan_tables_cover_every_city_exactly_once(module):
    # Across a module's tables, every configured city has exactly one StatCan member.
    # (Places StatCan doesn't publish, e.g. Scarborough's population, are listed in NOT_PUBLISHED.)
    seen: list[str] = []
    for _, geo_ids in module.STATCAN_TABLES:
        assert set(geo_ids) <= set(CITIES_BY_SLUG)
        seen += list(geo_ids)
    unavailable = getattr(module, "NOT_PUBLISHED", frozenset())
    assert not set(seen) & unavailable
    assert sorted(seen + list(unavailable)) == sorted(CITIES_BY_SLUG)


def test_gta_cities_share_toronto_metro_jobs_and_rent_but_not_population():
    from city_rank.cities import GTA_SLUGS, metro_period
    assert {jobs.GEO_IDS[s] for s in GTA_SLUGS} == {26}            # Toronto CMA
    assert {housing.GEO_IDS[s] for s in GTA_SLUGS} == {125}         # Toronto CMA
    municipalities = GTA_SLUGS - population.NOT_PUBLISHED                  # all but Scarborough
    assert len({population.CSD_GEO_IDS[s] for s in municipalities}) == len(municipalities)  # each its own
    assert crime.POLICE_SERVICES["scarborough"] == crime.POLICE_SERVICES["toronto"]
    assert metro_period("brampton", "2026-09") == "2026-09 · Toronto metro"
    assert metro_period("calgary", "2026-09") == "2026-09"


def test_fetch_series_requests_each_shared_series_once():
    sent = {}

    class FakeSession:
        def post(self, url, json, timeout):
            sent["body"] = json

            class R:
                def raise_for_status(self): pass
                def json(self):
                    return [{"status": "SUCCESS", "object": {"coordinate": "26.5.1.1.0.0.0.0.0.0", "vectorDataPoint": [
                        {"refPer": "2026-09-01", "value": 7.0, "frequencyCode": 6}]}}]
            return R()

    coords = {"toronto": "26.5.1.1.0.0.0.0.0.0", "mississauga": "26.5.1.1.0.0.0.0.0.0"}
    series = statcan.fetch_series(FakeSession(), 14100459, coords)
    assert len(sent["body"]) == 1                       # one request entry...
    assert set(series) == {"toronto", "mississauga"}   # ...answers both cities


# --------------------------------------------------------------------------- Climate
def test_climate_summary_counts_thresholds():
    daily = pd.DataFrame(
        {
            "temp_max_c": [31.0, 10.0, -15.0],
            "temp_min_c": [20.0, 0.0, -25.0],
            "precip_mm": [0.0, 5.0, 1.0],
            "snowfall_cm": [0.0, 0.0, 4.0],
            "sunshine_h": [10.0, 5.0, 2.5],
        }
    )
    values = {r["metric"]: r["value"] for r in climate.summarise(TORONTO, daily, "p")}
    assert values["hot_days"] == 1
    assert values["cold_days"] == 1
    assert values["wet_days"] == 2
    assert values["snowfall_cm"] == 4.0
    assert values["sunshine_hours"] == 18.0  # rounded to whole hours


def test_climate_window_ends_yesterday():
    start, end = climate.date_window(date(2026, 10, 14))
    assert end == "2026-10-13"
    assert (date.fromisoformat(end) - date.fromisoformat(start)).days == climate.WINDOW_DAYS - 1


# --------------------------------------------------------------------------- Air quality
def test_air_quality_ignores_forecast_hours():
    payload = {
        "hourly": {"time": ["2026-10-14T10:00", "2026-10-14T11:00", "2026-10-14T12:00"], "pm2_5": [10.0, 20.0, 99.0]},
        "current": {"time": "2026-10-14T11:00", "us_aqi": 42},
    }
    values = {r["metric"]: r["value"] for r in air_quality.parse(TORONTO, payload)}
    assert values["pm25_mean_90d"] == 15.0  # the 12:00 forecast hour is excluded
    assert values["us_aqi_current"] == 42


# --------------------------------------------------------------------------- Amenities
def test_amenities_query_and_parse():
    query = amenities.build_query(TORONTO)
    assert query.count("out count;") == len(amenities.FEATURES)
    counts = list(range(5, 5 + len(amenities.FEATURES)))
    payload = {"elements": [{"type": "count", "tags": {"total": str(n)}} for n in counts]}
    rows = amenities.parse_counts(TORONTO, payload, "2026-10-14")
    assert [r["value"] for r in rows] == counts
    # Bus stops are counted in a union with transit platforms (both OSM tagging styles).
    assert '(node["highway"="bus_stop"]' in query
    with pytest.raises(ValueError):
        amenities.parse_counts(TORONTO, {"elements": []}, "x")


# --------------------------------------------------------------------------- Traffic
def test_sample_points_surround_the_centre():
    points = traffic.sample_points(TORONTO)
    assert len(points) == 1 + len(traffic.COMPASS_BEARINGS)
    north = points[1]
    assert north[0] > TORONTO.latitude and north[1] == pytest.approx(TORONTO.longitude)


@pytest.mark.parametrize(
    "utc, expected",
    [
        (datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc), True),   # Wed 08:00 in Toronto (EDT)
        (datetime(2026, 10, 14, 17, 0, tzinfo=timezone.utc), False),  # Wed 13:00 - midday
        (datetime(2026, 10, 14, 21, 0, tzinfo=timezone.utc), True),   # Wed 17:00
        (datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc), False),  # Saturday
    ],
)
def test_rush_hour_detection(utc, expected):
    assert traffic.in_rush_hour(TORONTO, utc) is expected


def test_congestion_average_filters_bad_readings():
    now = datetime(2026, 10, 14, 22, tzinfo=timezone.utc)
    samples = pd.DataFrame(
        {
            "sampled_at_utc": ["2026-10-14T21:00:00Z"] * 4 + ["2026-08-01T21:00:00Z"],
            "city": ["toronto"] * 5,
            "point": [0, 1, 2, 3, 4],
            "current_speed_kmh": [30, 60, 10, 10, 10],
            "free_flow_speed_kmh": [60, 60, 60, 60, 60],
            "confidence": [1.0, 1.0, 0.2, 1.0, 1.0],   # point 2: low confidence
            "road_closure": [False, False, False, True, False],  # point 3: closed
        }
    )
    summary = traffic.congestion_by_city(samples, now)
    row = summary.iloc[0]
    # Only points 0 (50% slower) and 1 (0%) count; point 4 is outside the 30-day window.
    assert row["congestion_pct"] == pytest.approx(25.0)
    assert row["samples"] == 2


# --------------------------------------------------------------------------- Registry / catalog
def test_every_catalog_metric_has_a_registered_source():
    names = {s.name for s in ALL_SOURCES}
    assert {m.source for m in METRICS_BY_KEY.values()} <= names


def test_city_slugs_are_unique():
    assert len({c.slug for c in CITIES}) == len(CITIES) == 30


# --------------------------------------------------------------------------- Traffic history (local time)
def _samples(rows):
    """Traffic samples from (utc timestamp, city, current speed) tuples; free flow 100 km/h."""
    return pd.DataFrame(
        [{"sampled_at_utc": t, "city": c, "point": i, "current_speed_kmh": v, "free_flow_speed_kmh": 100,
          "confidence": 1.0, "road_closure": False} for i, (t, c, v) in enumerate(rows)]
    )


def test_local_time_puts_evening_samples_on_the_right_day():
    # 00:30 UTC Tuesday = 17:30 Monday in Vancouver (evening rush, local Monday).
    df = traffic.with_local_time(traffic.valid_readings(_samples([("2026-10-27T00:30:00Z", "vancouver", 60)])))
    row = df.iloc[0]
    assert (row["local_date"], row["weekday"], row["rush"]) == ("2026-10-26", "Monday", "evening")


def test_daily_and_weekday_summaries_split_morning_and_evening():
    samples = _samples([
        ("2026-10-26T12:00:00Z", "toronto", 80),   # Mon 08:00 EDT -> morning, 20% slower
        ("2026-10-26T21:00:00Z", "toronto", 60),   # Mon 17:00 EDT -> evening, 40% slower
        ("2026-11-02T13:00:00Z", "toronto", 70),   # next Mon 08:00 EST -> morning, 30% slower
    ])
    daily = traffic.daily_congestion(samples)
    assert list(daily["date"]) == ["2026-10-26", "2026-11-02"]
    assert list(daily["weekday"]) == ["Monday", "Monday"]
    first = daily.iloc[0]
    assert first["morning_pct"] == pytest.approx(20) and first["evening_pct"] == pytest.approx(40)

    weekly = traffic.weekday_congestion(samples)
    monday = weekly[weekly["weekday"] == "Monday"].iloc[0]
    assert monday["morning_pct"] == pytest.approx(25)   # mean of 20 and 30
    assert monday["samples"] == 3


def test_traffic_history_is_never_pruned(store, monkeypatch):
    # An old sample must survive a new run (the history keeps accumulating).
    store.append_history("traffic_samples", _samples([("2025-01-06T13:00:00Z", "toronto", 50)]),
                         key=["sampled_at_utc", "city", "point"])
    monkeypatch.setenv("TOMTOM_API_KEY", "")
    traffic.fetch(None, CITIES, store)
    assert len(store.load_history("traffic_samples")) == 1


def test_traffic_guards_skip_recent_cities_and_respect_daily_cap():
    now = datetime(2026, 10, 26, 12, 30, tzinfo=timezone.utc)      # Monday 08:30 in Toronto
    history = _samples([("2026-10-26T12:00:00Z", "toronto", 50)])  # Toronto sampled 30 min ago
    recent, budget = traffic.sampling_limits(history, now)
    assert recent == {"toronto"} and budget == traffic.DAILY_REQUEST_CAP - 1

    calls = []
    class FakeSession:
        def get(self, url, params, timeout):
            calls.append(params["point"])
            class R:
                ok = True
                def json(self):
                    return {"flowSegmentData": {"currentSpeed": 50, "freeFlowSpeed": 60, "confidence": 1}}
            return R()

    cities = [CITIES_BY_SLUG["toronto"], CITIES_BY_SLUG["mississauga"]]
    samples = traffic.take_samples(FakeSession(), "key", cities, now, force=False, history=history)
    assert set(samples["city"]) == {"mississauga"}    # Toronto skipped: sampled this hour
    assert len(calls) == len(traffic.sample_points(cities[1]))

    # With the 24-hour cap used up, nothing is requested at all.
    full = _samples([("2026-10-26T11:00:00Z", "calgary", 50)] * traffic.DAILY_REQUEST_CAP)
    calls.clear()
    assert traffic.take_samples(FakeSession(), "key", cities, now, force=False, history=full).empty
    assert calls == []


# --------------------------------------------------------------------------- Catalog decisions (2026-11-30)
def test_presets_cover_every_category_and_balanced_is_the_default():
    from city_rank.catalog import CATEGORIES, PRESETS, default_weights
    keys = {c.key for c in CATEGORIES}
    for preset in PRESETS:
        assert set(preset.weights) == keys
        assert all(0 <= w <= 10 for w in preset.weights.values())
    assert PRESETS[0].key == "balanced"
    assert {k: float(v) for k, v in PRESETS[0].weights.items()} == default_weights()


def test_amenities_weigh_as_much_as_safety_and_growth_is_not_scored():
    from city_rank.catalog import CATEGORIES_BY_KEY, METRICS_BY_KEY
    assert CATEGORIES_BY_KEY["amenities"].default_weight == CATEGORIES_BY_KEY["safety"].default_weight
    assert METRICS_BY_KEY["population_growth_pct"].category is None
