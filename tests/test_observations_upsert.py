"""Observation table: a second fetch the same day must not create a duplicate (series, period, known_from) key."""

from __future__ import annotations

from datetime import date

import pandas as pd

from kpif_nowcast import observations as obs
from kpif_nowcast.warehouse import CHECKS, connect

KEY = "hh_consumption_yy"


def _upsert(values: dict[str, float], day: date) -> int:
    s = pd.Series(values)
    s.index = pd.PeriodIndex(s.index, freq="M")
    return obs.upsert(KEY, s, fetched_at=day)


def test_same_day_refetch_replaces_instead_of_duplicating(tmp_path, monkeypatch):
    monkeypatch.setattr(obs, "PATH", tmp_path / "obs.parquet")
    _upsert({"2026-08": 1.0, "2026-09": 2.0}, date(2026, 11, 20))  # backfill
    # dawn run on release day: October appears (known_from = fetch day, before the calendar date)
    assert _upsert({"2026-08": 1.0, "2026-09": 2.0, "2026-10": 3.0}, date(2026, 12, 4)) == 1
    # afternoon run the same day: October and September changed after the 08:00 release
    assert _upsert({"2026-08": 1.0, "2026-09": 2.5, "2026-10": 3.4}, date(2026, 12, 4)) == 2
    t = obs.load(raw=True)
    assert not t.duplicated(["series", "period", "known_from"]).any()
    oct_ = t[t["period"] == "2026-10"]
    assert len(oct_) == 1 and oct_["value"].item() == 3.4 and oct_["source"].item() == "fetch"
    sep = t[t["period"] == "2026-09"].sort_values("known_from")
    assert list(sep["value"]) == [2.0, 2.5] and list(sep["source"]) == ["backfill", "revision"]
    # a later day's revision is a new vintage as before
    assert _upsert({"2026-08": 1.0, "2026-09": 2.5, "2026-10": 3.6}, date(2026, 12, 11)) == 1
    s = obs.as_of(KEY, "2026-12-10", obs.load(raw=True))
    assert s[pd.Period("2026-10", "M")] == 3.4
    # the DuckDB data test agrees
    con = connect(obs.PATH)
    assert con.execute(CHECKS["unique_key"]).df().empty


def test_same_day_refetch_of_a_revision_updates_it(tmp_path, monkeypatch):
    monkeypatch.setattr(obs, "PATH", tmp_path / "obs.parquet")
    _upsert({"2026-09": 2.0}, date(2026, 11, 20))
    assert _upsert({"2026-09": 2.2}, date(2026, 12, 4)) == 1
    assert _upsert({"2026-09": 2.3}, date(2026, 12, 4)) == 1
    assert _upsert({"2026-09": 2.3}, date(2026, 12, 4)) == 0
    t = obs.load(raw=True)
    assert len(t) == 2 and t.sort_values("known_from")["value"].tolist() == [2.0, 2.3]
