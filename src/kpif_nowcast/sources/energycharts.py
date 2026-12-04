"""Electricity generation mix, day-ahead prices and cross-border flows from Fraunhofer ISE's Energy-Charts API.

Used for the "Elen i Europa" section of Sverigeläget (descriptive: why the Swedish spot price moves).
Not used by any forecast model.

- API: https://api.energy-charts.info (no key). Endpoints used:
    /public_power?country=<cc>&start=&end=   {"unix_seconds": [...], "production_types": [{"name", "data"}]}  MW
    /price?bzn=<zone>&start=&end=            {"unix_seconds": [...], "price": [...], "unit": "EUR / MWh"}
    /cbet?country=<cc>&start=&end=           {"unix_seconds": [...], "countries": [{"name", "data"}]}  GW
- Licence: CC BY 4.0 for most series ("Quelle: Energy-Charts.info / Fraunhofer ISE"); each response carries
  its own `license_info`, which we keep in the raw file.
- Underlying data: ENTSO-E Transparency and national TSOs. The latest days are preliminary and can be revised.
- Resolution is 15 minutes for most countries, hourly for some. We aggregate to hourly means downstream.

Raw responses are saved as data/raw/energycharts/<endpoint>_<key>_<YYYYMMDD>.json with the requested window
inside the file (`_request`), so offline mode (rawcache) replays the latest fetch without knowing its dates.

Run: python -m kpif_nowcast.sources.energycharts [days]
"""

from __future__ import annotations

import json
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import requests

from kpif_nowcast.sources import rawcache

BASE = "https://api.energy-charts.info"
RAW_DIR = Path(__file__).resolve().parents[3] / "data" / "raw" / "energycharts"
SOURCE_NOTE = "Energy-Charts.info (Fraunhofer ISE), CC BY 4.0; underlying data ENTSO-E and TSOs"

# Countries shown on the map (Energy-Charts country codes, lower case). The UK and Ireland have no
# public_power data on Energy-Charts for every period; a failing country is skipped, not fatal.
COUNTRIES = ("se", "no", "fi", "dk", "de", "pl", "nl", "be", "fr", "at", "ch", "cz", "sk", "hu", "si", "hr",
             "it", "es", "pt", "ee", "lv", "lt", "ro", "bg", "gr", "lu", "uk", "ie")
# Bidding zones with a day-ahead price. One zone per country on the map (PRICE_ZONE), plus all Swedish zones.
PRICE_ZONE = {"se": "SE3", "no": "NO1", "fi": "FI", "dk": "DK1", "de": "DE-LU", "pl": "PL", "nl": "NL", "be": "BE",
              "fr": "FR", "at": "AT", "ch": "CH", "cz": "CZ", "sk": "SK", "hu": "HU", "si": "SI", "hr": "HR",
              "it": "IT-North", "es": "ES", "pt": "PT", "ee": "EE", "lv": "LV", "lt": "LT", "ro": "RO", "bg": "BG",
              "gr": "GR"}
ZONES = ("SE1", "SE2", "SE3", "SE4", "NO1", "NO2", "NO3", "NO4", "NO5", "DK2", *sorted(set(PRICE_ZONE.values())))
ZONES = tuple(dict.fromkeys(ZONES))  # keep order, drop duplicates
FLOW_COUNTRIES = ("se", "no", "fi", "dk", "de", "pl", "nl", "fr", "ee", "lt")  # cbet: flows of these countries

PAUSE = 1.0  # seconds between calls: a free service, and the weekly run is not in a hurry
MAX_RETRIES = 4


def window(days: int = 7, today: date | None = None) -> tuple[date, date]:
    """The last `days` full days before today: (first day, last day), both inclusive."""
    today = today or date.today()
    return today - timedelta(days=days), today - timedelta(days=1)


def _name(endpoint: str, key: str) -> str:
    return f"{endpoint}_{key.lower().replace('-', '')}"


def _get(endpoint: str, key: str, params: dict, session: requests.Session, today: date | None = None) -> dict:
    """One API call, saved raw. Offline: the latest saved response for (endpoint, key)."""
    name = _name(endpoint, key)
    if rawcache.offline():
        return json.loads(rawcache.require(RAW_DIR, name).read_text(encoding="utf-8"))
    for attempt in range(MAX_RETRIES):
        try:
            resp = session.get(f"{BASE}/{endpoint}", params=params, timeout=60, headers={"accept": "application/json"})
        except (requests.ConnectionError, requests.Timeout):  # the API drops connections now and then
            time.sleep(5 * (attempt + 1))
            continue
        if resp.status_code in (429, 502, 503, 504):
            wait = int(resp.headers.get("Retry-After", 10 * (attempt + 1)))
            time.sleep(min(wait, 120))
            continue
        resp.raise_for_status()
        payload = resp.json()
        payload["_request"] = {"endpoint": endpoint, "params": params}
        RAW_DIR.mkdir(parents=True, exist_ok=True)
        (RAW_DIR / f"{name}_{(today or date.today()):%Y%m%d}.json").write_text(json.dumps(payload), encoding="utf-8")
        time.sleep(PAUSE)
        return payload
    raise RuntimeError(f"Energy-Charts {endpoint} {key}: still failing after {MAX_RETRIES} attempts")


def _index(payload: dict) -> pd.DatetimeIndex:
    """UTC timestamps of a response."""
    return pd.to_datetime(payload.get("unix_seconds") or [], unit="s", utc=True)


def parse_public_power(payload: dict) -> pd.DataFrame:
    """Long frame: ts (UTC), name (Energy-Charts production type), mw. Missing values dropped."""
    ts = _index(payload)
    frames = []
    for p in payload.get("production_types") or []:
        data = p.get("data") or []
        if len(data) != len(ts):
            continue
        frames.append(pd.DataFrame({"ts": ts, "name": p.get("name", ""), "mw": pd.to_numeric(pd.Series(data), errors="coerce")}))
    if not frames:
        return pd.DataFrame(columns=["ts", "name", "mw"])
    return pd.concat(frames, ignore_index=True).dropna(subset=["mw"])


def parse_price(payload: dict) -> pd.Series:
    """Day-ahead price, EUR/MWh, UTC index."""
    ts = _index(payload)
    price = payload.get("price") or []
    if len(price) != len(ts):
        return pd.Series(dtype=float)
    return pd.Series(pd.to_numeric(pd.Series(price), errors="coerce").to_numpy(), index=ts).dropna()


def parse_cbet(payload: dict) -> pd.DataFrame:
    """Long frame: ts (UTC), neighbour (Energy-Charts name), gw. Energy-Charts' sign: positive = import.

    The "sum" row (net position) is kept under neighbour "sum".
    """
    ts = _index(payload)
    frames = []
    for c in payload.get("countries") or []:
        data = c.get("data") or []
        if len(data) != len(ts):
            continue
        frames.append(pd.DataFrame({"ts": ts, "neighbour": c.get("name", ""),
                                    "gw": pd.to_numeric(pd.Series(data), errors="coerce")}))
    if not frames:
        return pd.DataFrame(columns=["ts", "neighbour", "gw"])
    out = pd.concat(frames, ignore_index=True).dropna(subset=["gw"])
    out.loc[out["neighbour"].str.lower() == "sum", "neighbour"] = "sum"
    return out


def sign_check(res: dict) -> str | None:
    """Is positive cbet = import? Compare Sweden's generation minus load (public_power) with its cbet net sum.

    Independent of the flow sign: if Sweden produced more than it used, the net flow must be an export.
    """
    mix, flows = res["mix"].get("se"), res["flows"].get("se")
    if mix is None or flows is None or mix.empty or flows.empty:
        return None
    from kpif_nowcast import elmix

    cat = mix["name"].map(lambda n: elmix.classify(n)[0])
    gen = mix[cat.notna()].groupby("ts")["mw"].sum().clip(lower=0).mean() / 1000
    load = mix[mix["name"].str.lower() == "load"]["mw"].mean() / 1000
    net = flows.loc[flows["neighbour"] == "sum", "gw"].mean()
    agree = (gen - load < 0) == (net > 0)  # positive = import <=> Sweden short of power
    return (f"Sweden: generation {gen:.1f} GW - load {load:.1f} GW = {gen - load:+.1f} GW; cbet sum {net:+.1f} GW -> "
            f"{'consistent with' if agree else 'CONTRADICTS'} 'positive = import'")


def _params(key: str, start: date, end: date, field: str) -> dict:
    # end is inclusive in our window; the API's `end` date covers that day when given as the next day
    return {field: key, "start": f"{start:%Y-%m-%d}", "end": f"{end + timedelta(days=1):%Y-%m-%d}"}


def fetch_all(days: int = 7, today: date | None = None) -> dict:
    """Fetch (or replay offline) every country's mix, every zone's price and the flows.

    Returns {"mix": {cc: frame}, "price": {zone: series}, "flows": {cc: frame}, "failed": [...], "window": (start, end)}.
    One failing call is recorded in "failed" and does not stop the rest.
    """
    start, end = window(days, today)
    out: dict = {"mix": {}, "price": {}, "flows": {}, "failed": [], "window": (start, end)}
    with requests.Session() as session:
        for cc in COUNTRIES:
            try:
                out["mix"][cc] = parse_public_power(_get("public_power", cc, _params(cc, start, end, "country"), session, today))
            except Exception as exc:  # noqa: BLE001
                out["failed"].append(f"public_power {cc}: {type(exc).__name__}: {exc}")
        for z in ZONES:
            try:
                out["price"][z] = parse_price(_get("price", z, _params(z, start, end, "bzn"), session, today))
            except Exception as exc:  # noqa: BLE001
                out["failed"].append(f"price {z}: {type(exc).__name__}: {exc}")
        for cc in FLOW_COUNTRIES:
            try:
                out["flows"][cc] = parse_cbet(_get("cbet", cc, _params(cc, start, end, "country"), session, today))
            except Exception as exc:  # noqa: BLE001
                out["failed"].append(f"cbet {cc}: {type(exc).__name__}: {exc}")
    return out


if __name__ == "__main__":
    import sys

    res = fetch_all(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
    print(f"window {res['window'][0]}..{res['window'][1]}")
    for cc, df in res["mix"].items():
        print(f"  mix {cc}: {len(df)} rows, types: {sorted(df['name'].unique())}")
    for z, s in res["price"].items():
        print(f"  price {z}: {len(s)} points, mean {s.mean():.1f} EUR/MWh" if len(s) else f"  price {z}: empty")
    for cc, df in res["flows"].items():
        print(f"  flows {cc}: neighbours {sorted(df['neighbour'].unique())}")
    if res["failed"]:
        print("FAILED:", *res["failed"], sep="\n  ")
