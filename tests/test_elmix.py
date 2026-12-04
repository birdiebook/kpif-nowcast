"""Elen i Europa: Energy-Charts parsing, hourly aggregation, carbon intensity, flows and offline replay."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

from kpif_nowcast import elmix
from kpif_nowcast.sources import energycharts as ec

# Production type names as Energy-Charts gives them (public_power, Germany and others)
EC_NAMES = ["Hydro pumped storage consumption", "Cross border electricity trading", "Nuclear", "Hydro Run-of-River",
            "Biomass", "Fossil brown coal / lignite", "Fossil hard coal", "Fossil oil", "Fossil coal-derived gas",
            "Fossil gas", "Geothermal", "Hydro water reservoir", "Hydro pumped storage", "Others", "Waste",
            "Wind offshore", "Wind onshore", "Solar", "Load", "Residual load", "Renewable share of generation",
            "Renewable share of load", "Battery Storage (Discharge)", "Battery Storage (Charge) consumption"]

TODAY = date(2026, 12, 4)  # window = 2026-11-27 .. 2026-12-03


def _ts(days: int = 9, step_min: int = 15) -> list[int]:
    start = int(pd.Timestamp("2026-11-26T00:00", tz="UTC").timestamp())
    return list(range(start, start + days * 86400, step_min * 60))


def _power_payload(levels: dict[str, float], step_min: int = 15) -> dict:
    ts = _ts(step_min=step_min)
    return {"unix_seconds": ts, "production_types": [{"name": n, "data": [v] * len(ts)} for n, v in levels.items()]}


def _price_payload(v: float) -> dict:
    ts = _ts(step_min=60)
    return {"unix_seconds": ts, "price": [v] * len(ts), "unit": "EUR / MWh"}


def _cbet_payload(flows: dict[str, float]) -> dict:
    ts = _ts()
    return {"unix_seconds": ts, "countries": [{"name": n, "data": [v] * len(ts)} for n, v in flows.items()]}


def test_every_known_name_is_classified_on_purpose():
    cats = {n: elmix.classify(n)[0] for n in EC_NAMES}
    assert cats["Nuclear"] == "Kärnkraft" and cats["Fossil brown coal / lignite"] == "Kol"
    assert cats["Fossil coal-derived gas"] == "Kol" and cats["Fossil gas"] == "Gas" and cats["Fossil oil"] == "Olja"
    assert cats["Hydro Run-of-River"] == cats["Hydro water reservoir"] == "Vatten"
    assert cats["Hydro pumped storage"] == "Lagring" and cats["Battery Storage (Discharge)"] == "Lagring"
    assert cats["Wind offshore"] == cats["Wind onshore"] == "Vind" and cats["Solar"] == "Sol"
    for n in ["Load", "Residual load", "Renewable share of load", "Cross border electricity trading",
              "Hydro pumped storage consumption", "Battery Storage (Charge) consumption"]:
        assert cats[n] is None, n  # not generation
    assert elmix.classify("Fossil brown coal / lignite")[1] > elmix.classify("Fossil hard coal")[1] > elmix.classify("Fossil gas")[1]
    assert elmix.classify("Something new")[0] == "Övrigt"
    assert set(elmix.DISPLAY) == {elmix.FOLD.get(c, c) for c in elmix.CATEGORIES}
    assert len(elmix.DISPLAY) <= 8  # categorical palette cap


def test_hourly_mix_intensity_and_shares():
    raw = ec.parse_public_power(_power_payload({"Nuclear": 1000, "Fossil hard coal": 1000, "Load": 2500,
                                                "Hydro pumped storage consumption": 300}))
    w = ec.window(7, TODAY)
    mix = elmix.hourly_mix(raw, w)
    assert set(mix["cat"]) == {"Kärnkraft", "Kol"}  # load and pumping dropped
    assert mix["t"].min() == pd.Timestamp("2026-11-27 00:00") and mix["t"].max() == pd.Timestamp("2026-12-03 23:00")
    assert mix.groupby("t").size().eq(2).all() and len(mix) == 2 * 7 * 24
    assert elmix._intensity(mix) == pytest.approx((12 + 820) / 2)
    assert elmix._share(mix, elmix.FOSSIL) == pytest.approx(50)
    load = elmix.hourly_load(raw, w)
    assert len(load) == 7 * 24 and load.eq(2500).all()


def test_quarter_hours_are_averaged_not_summed():
    raw = ec.parse_public_power(_power_payload({"Solar": 400}, step_min=15))
    mix = elmix.hourly_mix(raw, ec.window(7, TODAY))
    assert mix["mw"].eq(400).all()


def test_flows_direction_dedupe_and_net_import():
    w = ec.window(7, TODAY)
    se = elmix.hourly_flows(ec.parse_cbet(_cbet_payload({"Norway": 1.0, "Germany": -0.5, "Finland": -0.2, "sum": 0.3})), "se", w)
    de = elmix.hourly_flows(ec.parse_cbet(_cbet_payload({"Sweden": 0.5, "Poland": -1.0, "sum": -0.5})), "de", w)
    pairs, net = elmix.flow_rows([se, de])
    p = {(r["from"], r["to"]): r for r in pairs.to_dict("records")}
    # positive = import into the reporter: Norway -> Sweden, Sweden -> Germany, Germany -> Poland
    assert ("no", "se") in p and ("se", "de") in p and ("se", "fi") in p and ("de", "pl") in p
    assert len(pairs) == 4  # Sweden-Germany reported by both, kept once (first reporter)
    assert p[("se", "de")]["reporter"] == "se" and p[("no", "se")]["gw"] == pytest.approx(1.0)
    assert p[("no", "se")]["gwh"] == pytest.approx(7 * 24)
    assert net["se"].eq(0.3).all() and len(net["se"]) == 7 * 24


def test_text_rows_coupling_and_spread():
    idx = pd.date_range("2026-11-27", periods=48, freq="h")
    price = {"SE4": pd.Series([50.0] * 24 + [80.0] * 24, index=idx), "DE-LU": pd.Series([50.5] * 24 + [100.0] * 24, index=idx),
             "SE1": pd.Series(20.0, index=idx), "SE3": pd.Series(60.0, index=idx)}
    land = pd.DataFrame([{"cc": "se", "net_import_gwh": -2500.0, "fossil_pct": 1.0, "co2": 30.0},
                         {"cc": "de", "net_import_gwh": 100.0, "fossil_pct": 52.0, "co2": 420.0}])
    t = elmix.text_rows(land, price).set_index("key")
    assert t.loc["coupling_se4_de", "value"] == pytest.approx(50)
    assert t.loc["spread_se3_se1", "value"] == pytest.approx(40) and "flaskhals." in t.loc["spread_se3_se1", "text"]
    assert "exporterade" in t.loc["se_net", "text"] and "2,50 TWh" in t.loc["se_net", "text"]
    assert "52 %" in t.loc["de_fossil", "text"]


def test_geo_file_is_europe_and_covers_data_countries():
    g = elmix.geo_rows()
    assert set(ec.COUNTRIES) <= set(g["cc"])
    for polys in g["polygons"]:
        for poly in polys:
            for ring in poly:
                assert len(ring) >= 4
                lons, lats = [p[0] for p in ring], [p[1] for p in ring]
                assert -32 < min(lons) and max(lons) < 70 and 25 < min(lats) and max(lats) < 82
    assert g.loc[g["cc"] == "se", "name"].item() == "Sverige"


def test_build_offline_from_saved_raw_files(tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "RAW_DIR", tmp_path)
    monkeypatch.setattr(ec, "COUNTRIES", ("se", "de"))
    monkeypatch.setattr(ec, "ZONES", ("SE1", "SE3", "SE4", "DE-LU"))
    monkeypatch.setattr(ec, "FLOW_COUNTRIES", ("se", "de"))
    monkeypatch.setattr(elmix, "MIX_COUNTRIES", ("se", "de"))
    files = {
        "public_power_se": _power_payload({"Nuclear": 6000, "Hydro water reservoir": 8000, "Wind onshore": 3000, "Load": 15000}),
        "public_power_de": _power_payload({"Fossil brown coal / lignite": 10000, "Fossil gas": 15000, "Wind onshore": 20000,
                                           "Solar": 5000, "Fossil oil": 500, "Load": 55000}),
        "price_se1": _price_payload(20), "price_se3": _price_payload(60), "price_se4": _price_payload(90),
        "price_delu": _price_payload(90),
        "cbet_se": _cbet_payload({"Norway": 1.0, "Germany": -0.6, "sum": -2.0}),
        "cbet_de": _cbet_payload({"Sweden": 0.6, "France": 1.5, "sum": 3.0}),
    }
    for name, payload in files.items():
        (tmp_path / f"{name}_20261201.json").write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("KPIF_OFFLINE", "1")
    out = elmix.build(today=TODAY, fx=11.0)
    assert set(out) == set(elmix.DATASETS)
    land = out["el_land"].set_index("cc")
    assert land.loc["se", "co2"] < 30 and land.loc["de", "co2"] == pytest.approx((10000 * 1050 + 15000 * 490 + 20000 * 11 + 5000 * 45 + 500 * 650) / 50500)
    assert land.loc["se", "price_eur"] == pytest.approx(60) and land.loc["se", "price_ore"] == pytest.approx(66)
    assert land.loc["se", "net_import_gwh"] == pytest.approx(-2.0 * 7 * 24)
    assert land.loc["de", "largest"] == "Vind" and land.loc["de", "fossil_pct"] > 50
    assert set(out["el_mix"]["cat"]) <= set(elmix.DISPLAY) and "Olja" not in set(out["el_mix"]["cat"])
    assert out["el_pris"]["zone"].nunique() == 4 and len(out["el_pris"]) == 4 * 7 * 24
    assert {(r["from"], r["to"]) for r in out["el_floden"].to_dict("records")} == {("no", "se"), ("se", "de"), ("fr", "de")}
    t = out["el_text"].set_index("key")
    assert t.loc["coupling_se4_de", "value"] == pytest.approx(100)
    assert "exporterade" in t.loc["se_net", "text"]


def test_offline_without_raw_file_fails_per_call_not_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(ec, "RAW_DIR", tmp_path)
    monkeypatch.setenv("KPIF_OFFLINE", "1")
    res = ec.fetch_all(today=TODAY)
    assert not res["mix"] and len(res["failed"]) == len(ec.COUNTRIES) + len(ec.ZONES) + len(ec.FLOW_COUNTRIES)


def test_window_and_params():
    assert ec.window(7, TODAY) == (date(2026, 11, 27), date(2026, 12, 3))
    assert ec._params("se", date(2026, 11, 27), date(2026, 12, 3), "country") == {
        "country": "se", "start": "2026-11-27", "end": "2026-12-04"}
    assert ec._name("price", "DE-LU") == "price_delu"


def test_sign_check_uses_generation_minus_load():
    res = {"mix": {"se": ec.parse_public_power(_power_payload({"Nuclear": 6000, "Wind onshore": 4000, "Load": 7000}))},
           "flows": {"se": ec.parse_cbet(_cbet_payload({"sum": -3.0}))}}
    assert "consistent with" in ec.sign_check(res) and "+3.0 GW" in ec.sign_check(res)
    res["flows"]["se"] = ec.parse_cbet(_cbet_payload({"sum": 3.0}))
    assert "CONTRADICTS" in ec.sign_check(res)
    assert ec.sign_check({"mix": {}, "flows": {}}) is None


def test_get_retries_dropped_connections(tmp_path, monkeypatch):
    import requests

    monkeypatch.setattr(ec, "RAW_DIR", tmp_path)
    monkeypatch.setattr(ec, "PAUSE", 0)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    calls = {"n": 0}

    class Resp:
        status_code = 200
        headers = {}

        def raise_for_status(self):
            pass

        def json(self):
            return _price_payload(10)

    def get(*a, **k):
        calls["n"] += 1
        if calls["n"] < 3:
            raise requests.ConnectionError("Remote end closed connection without response")
        return Resp()

    session = requests.Session()
    monkeypatch.setattr(session, "get", get)
    out = ec._get("price", "SE3", {"bzn": "SE3"}, session, TODAY)
    assert calls["n"] == 3 and len(out["price"]) > 0 and (tmp_path / "price_se3_20261204.json").exists()
