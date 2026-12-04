"""Electricity in Europe for Sverigeläget: generation mix, carbon intensity, prices and flows (descriptive).

Shows why the Swedish spot price moves: German coal and gas, wind, the coupling of SE3/SE4 to the continent
and how much Sweden exports. Built from Energy-Charts (sources/energycharts.py), last 7 full days, hourly.
No model, no forecast test, nothing here enters the nowcast.

Modelling choices (all descriptive, stated on the page):
- Hourly means of the 15-minute values, local time (Europe/Stockholm), only full days before the build day.
  The latest days are preliminary in Energy-Charts and can be revised.
- Carbon intensity = generation-weighted mean of fixed life-cycle factors per production type (IPCC AR5,
  WG3 Annex III medians; lignite and oil from the same annex's ranges). Production-based: imports are not
  traced (Electricity Maps does flow tracing; we do not). Storage discharge counts as 0, pumping is excluded.
- One bidding zone per country for the map price (SE3 for Sweden, DE-LU for Germany, ...); all Swedish zones
  in the price chart.

Datasets (file name = dataset id): el_mix, el_land, el_pris, el_floden, el_geo, el_text.

Geometry: Natural Earth 1:50m admin-0 (public domain) via the world-atlas npm package (ISC), cut to Europe and
rounded, committed as static/europe_50m.geo.json. Rebuild: python -m kpif_nowcast.elmix --geo <countries-50m.json>
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from kpif_nowcast.sources import energycharts as ec

TZ = "Europe/Stockholm"
GEO_PATH = Path(__file__).with_name("static") / "europe_50m.geo.json"

# Category, colour role and order on the page. Order = stacking order (baseload at the bottom).
CATEGORIES = ["Kärnkraft", "Vatten", "Vind", "Sol", "Bio", "Övrigt", "Gas", "Kol", "Olja", "Lagring"]
# Shown on the page: eight groups (oil and storage are small and fold into Övrigt; shares and carbon intensity use the
# fine categories). Order = stacking order = the validated categorical palette order (CVD-safe adjacent pairs).
DISPLAY = ["Vatten", "Gas", "Vind", "Sol", "Övrigt", "Bio", "Kärnkraft", "Kol"]
FOLD = {"Olja": "Övrigt", "Lagring": "Övrigt"}
RENEWABLE = {"Vatten", "Vind", "Sol", "Bio"}
FOSSIL = {"Gas", "Kol", "Olja"}

# (substring in lower-case Energy-Charts name, category, gCO2eq/kWh). First match wins, so specific before generic.
# None as category = not generation (load, shares, trade, pumping): dropped from the mix.
RULES: list[tuple[str, str | None, float]] = [
    ("residual load", None, 0), ("load", None, 0), ("share", None, 0), ("cross border", None, 0),
    ("consumption", None, 0),  # "Hydro pumped storage consumption", battery charging
    ("import", None, 0), ("export", None, 0),
    ("nuclear", "Kärnkraft", 12),
    ("brown coal", "Kol", 1050), ("lignite", "Kol", 1050), ("coal-derived gas", "Kol", 820), ("coal", "Kol", 820),
    ("gas", "Gas", 490),
    ("oil", "Olja", 650),
    ("pumped storage", "Lagring", 0), ("battery", "Lagring", 0), ("storage", "Lagring", 0),
    ("hydro", "Vatten", 24),
    ("wind", "Vind", 11),
    ("solar", "Sol", 45),
    ("biomass", "Bio", 230), ("biogas", "Bio", 230),
    ("geothermal", "Övrigt", 38), ("waste", "Övrigt", 400), ("other", "Övrigt", 700),
]
UNKNOWN = ("Övrigt", 700.0)

NAMES_SV = {"se": "Sverige", "no": "Norge", "fi": "Finland", "dk": "Danmark", "de": "Tyskland", "pl": "Polen",
            "nl": "Nederländerna", "be": "Belgien", "fr": "Frankrike", "at": "Österrike", "ch": "Schweiz",
            "cz": "Tjeckien", "sk": "Slovakien", "hu": "Ungern", "si": "Slovenien", "hr": "Kroatien", "it": "Italien",
            "es": "Spanien", "pt": "Portugal", "ee": "Estland", "lv": "Lettland", "lt": "Litauen", "ro": "Rumänien",
            "bg": "Bulgarien", "gr": "Grekland", "lu": "Luxemburg", "uk": "Storbritannien", "ie": "Irland"}
# Energy-Charts cbet neighbour names -> country code (English names as the API gives them)
NEIGHBOURS = {"austria": "at", "belgium": "be", "czech republic": "cz", "czechia": "cz", "denmark": "dk",
              "estonia": "ee", "finland": "fi", "france": "fr", "germany": "de", "italy": "it", "lithuania": "lt",
              "latvia": "lv", "luxembourg": "lu", "netherlands": "nl", "norway": "no", "poland": "pl", "sweden": "se",
              "switzerland": "ch", "slovakia": "sk", "slovenia": "si", "hungary": "hu", "croatia": "hr",
              "spain": "es", "portugal": "pt", "great britain": "uk", "united kingdom": "uk", "ireland": "ie",
              "russia": "ru", "belarus": "by", "ukraine": "ua", "romania": "ro", "bulgaria": "bg", "greece": "gr"}
CBET_POSITIVE_IS_IMPORT = True  # Energy-Charts convention; checked against Sweden's known net export in the run log
MIX_COUNTRIES = ec.FLOW_COUNTRIES  # hourly mix kept only for these (size); the map uses every country

DATASETS = {
    "el_mix": ("Elen i Europa: elmix per timme",
               "Elproduktion per kraftslag och timme (MW), senaste sju hela dagarna, för Sverige och grannländer. "
               "Energy-Charts (Fraunhofer ISE), preliminära värden."),
    "el_land": ("Elen i Europa: läget per land",
                "Per land: koldioxidintensitet (schablon, produktionsbaserad), andel förnybart och fossilt, "
                "medelpris (ett elområde per land) och nettoimport, senaste sju dagarna och senaste timmen."),
    "el_pris": ("Elen i Europa: spotpris per timme", "Day-ahead-pris per elområde och timme (EUR/MWh), senaste sju dagarna."),
    "el_floden": ("Elen i Europa: flöden mellan länder",
                  "Fysiska nettoflöden mellan grannländer (GW), medel senaste sju dagarna och senaste timmen."),
    "el_geo": ("Elen i Europa: karta", "Landsgränser (Natural Earth 1:50m, public domain), förenklade, för kartan."),
    "el_text": ("Elen i Europa: sammanfattning", "Automatiska nyckeltal om veckan: priskoppling SE4–Tyskland, "
                                                 "svensk nettoexport, fossilandel i Tyskland."),
}


# ------------------------------------------------------------------ classification
def classify(name: str) -> tuple[str | None, float]:
    n = name.lower()
    for key, cat, co2 in RULES:
        if key in n:
            return cat, float(co2)
    return UNKNOWN


def _local_hour(ts: pd.Series) -> pd.Series:
    return pd.to_datetime(ts, utc=True).dt.tz_convert(TZ).dt.floor("h").dt.tz_localize(None)


def _in_window(df: pd.DataFrame, window, col: str = "t") -> pd.DataFrame:
    start, end = (pd.Timestamp(d) for d in window)
    return df[(df[col] >= start) & (df[col] < end + pd.Timedelta(days=1))]


def hourly_mix(raw: pd.DataFrame, window) -> pd.DataFrame:
    """Energy-Charts public_power (long) -> hourly MW per category, plus hourly gCO2/kWh and load.

    Returns columns t, cat, mw, co2_t (tonnes CO2 that hour from this category). Negative values clipped to 0.
    """
    if raw.empty:
        return pd.DataFrame(columns=["t", "cat", "mw", "co2_t"])
    df = raw.copy()
    cls = {n: classify(n) for n in df["name"].unique()}
    df["cat"] = df["name"].map(lambda n: cls[n][0])
    df["f"] = df["name"].map(lambda n: cls[n][1])
    df = df.dropna(subset=["cat"])
    df["t"] = _local_hour(df["ts"])
    per_name = df.groupby(["t", "name", "cat", "f"], as_index=False)["mw"].mean()  # quarters -> hourly mean
    per_name["mw"] = per_name["mw"].clip(lower=0)
    per_name["co2_t"] = per_name["mw"] * per_name["f"] / 1000  # MWh in the hour * kg/MWh (= g/kWh) -> tonnes
    out = per_name.groupby(["t", "cat"], as_index=False)[["mw", "co2_t"]].sum()
    return _in_window(out, window)


def hourly_load(raw: pd.DataFrame, window) -> pd.Series:
    if raw.empty:
        return pd.Series(dtype=float)
    df = raw[raw["name"].str.lower() == "load"].copy()
    if df.empty:
        return pd.Series(dtype=float)
    df["t"] = _local_hour(df["ts"])
    s = df.groupby("t")["mw"].mean()
    s = s[(s.index >= pd.Timestamp(window[0])) & (s.index < pd.Timestamp(window[1]) + pd.Timedelta(days=1))]
    return s


def hourly_price(raw: pd.Series, window) -> pd.Series:
    if raw.empty:
        return raw
    s = pd.Series(raw.to_numpy(), index=_local_hour(pd.Series(raw.index)).to_numpy()).groupby(level=0).mean()
    return s[(s.index >= pd.Timestamp(window[0])) & (s.index < pd.Timestamp(window[1]) + pd.Timedelta(days=1))]


def hourly_flows(raw: pd.DataFrame, cc: str, window) -> pd.DataFrame:
    """cbet of country cc -> columns t, src, dst, gw (gw >= 0 means flow src -> dst). 'sum' rows: neighbour 'sum'."""
    if raw.empty:
        return pd.DataFrame(columns=["t", "src", "dst", "gw"])
    df = raw.copy()
    df["t"] = _local_hour(df["ts"])
    df = df.groupby(["t", "neighbour"], as_index=False)["gw"].mean()
    sign = 1.0 if CBET_POSITIVE_IS_IMPORT else -1.0
    df["imp"] = df["gw"] * sign  # flow neighbour -> cc
    df["src"] = df["neighbour"].map(lambda n: "sum" if n == "sum" else NEIGHBOURS.get(n.lower().strip()))
    df = df.dropna(subset=["src"])
    out = pd.DataFrame({"t": df["t"], "src": df["src"], "dst": cc, "gw": df["imp"]})
    return _in_window(out, window)


# ------------------------------------------------------------------ datasets
def mix_rows(mix: dict[str, pd.DataFrame], countries=MIX_COUNTRIES) -> pd.DataFrame:
    """Hourly MW per display group (DISPLAY) for the mix chart."""
    rows = []
    for cc in countries:
        df = mix.get(cc)
        if df is None or df.empty:
            continue
        d = df.assign(cat=df["cat"].replace(FOLD)).groupby(["t", "cat"], as_index=False)["mw"].sum()
        for r in d.itertuples(index=False):
            rows.append({"cc": cc, "t": r.t.strftime("%Y-%m-%dT%H:%M"), "cat": r.cat, "mw": round(float(r.mw))})
    return pd.DataFrame(rows, columns=["cc", "t", "cat", "mw"])


def _intensity(df: pd.DataFrame) -> float | None:
    mwh = df["mw"].sum()
    return None if mwh <= 0 else float(df["co2_t"].sum() / mwh * 1000)  # t/MWh -> g/kWh


def _share(df: pd.DataFrame, cats: set[str]) -> float | None:
    gen = df.loc[df["cat"] != "Lagring", "mw"].sum()
    return None if gen <= 0 else float(df.loc[df["cat"].isin(cats), "mw"].sum() / gen * 100)


def land_rows(mix: dict, load: dict, price: dict, net_import: dict, window, fx: float | None = None) -> pd.DataFrame:
    """One row per country with data: week and last-hour carbon intensity, shares, price and net import."""
    rows = []
    for cc in ec.COUNTRIES:
        df = mix.get(cc)
        if df is None or df.empty:
            continue
        last_t = df["t"].max()
        last = df[df["t"] == last_t]
        hours = df["t"].nunique()
        zone = ec.PRICE_ZONE.get(cc)
        p = price.get(zone) if zone else None
        ni = net_import.get(cc)
        top = df.groupby("cat")["mw"].sum().drop("Lagring", errors="ignore").sort_values(ascending=False)
        rows.append({
            "cc": cc, "name": NAMES_SV.get(cc, cc.upper()), "zone": zone,
            "co2": _intensity(df), "co2_last": _intensity(last),
            "renewable_pct": _share(df, RENEWABLE), "fossil_pct": _share(df, FOSSIL),
            "nuclear_pct": _share(df, {"Kärnkraft"}),
            "largest": top.index[0] if len(top) else None,
            "gen_gw": float(df["mw"].sum() / hours / 1000) if hours else None,
            "load_gw": float(load[cc].mean() / 1000) if cc in load and len(load[cc]) else None,
            "net_import_gw": None if ni is None or not len(ni) else float(ni.mean()),
            "net_import_gwh": None if ni is None or not len(ni) else float(ni.sum()),
            "price_eur": None if p is None or not len(p) else float(p.mean()),
            "price_last_eur": None if p is None or not len(p) else float(p.iloc[-1]),
            "price_ore": None if p is None or not len(p) or fx is None else float(p.mean() * fx / 10),
            "hours": int(hours), "last_hour": last_t.strftime("%Y-%m-%dT%H:%M"),
            "window_start": str(window[0]), "window_end": str(window[1]),
        })
    return pd.DataFrame(rows)


def price_rows(price: dict) -> pd.DataFrame:
    rows = [{"zone": z, "t": t.strftime("%Y-%m-%dT%H:%M"), "eur": float(v)}
            for z, s in price.items() for t, v in s.items()]
    return pd.DataFrame(rows, columns=["zone", "t", "eur"])


def flow_rows(flows: list[pd.DataFrame]) -> tuple[pd.DataFrame, dict[str, pd.Series]]:
    """Net flow per unordered pair (first reporter wins) and each reporter's hourly net import ('sum')."""
    pairs, seen, net_import = [], set(), {}
    for df in flows:
        if df.empty:
            continue
        cc = df["dst"].iloc[0]
        s = df[df["src"] == "sum"].set_index("t")["gw"]
        if len(s):
            net_import[cc] = s
        for src, g in df[df["src"] != "sum"].groupby("src"):
            key = frozenset((src, cc))
            if key in seen or src == cc:
                continue
            seen.add(key)
            g = g.sort_values("t")
            mean, last = float(g["gw"].mean()), float(g["gw"].iloc[-1])
            a, b = (src, cc) if mean >= 0 else (cc, src)  # direction of the week's net flow
            pairs.append({"from": a, "to": b, "gw": abs(mean), "gw_last": last if a == src else -last,
                          "gwh": abs(float(g["gw"].sum())), "hours": int(len(g)), "reporter": cc})
    return pd.DataFrame(pairs, columns=["from", "to", "gw", "gw_last", "gwh", "hours", "reporter"]), net_import


def _sv(x: float, digits: int = 0) -> str:
    """Swedish number format: decimal comma, space as thousands separator."""
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


def text_rows(land: pd.DataFrame, price: dict) -> pd.DataFrame:
    """A few computed facts for the week, each with the numbers behind it. Empty facts are left out."""
    out = []

    def add(key, text, value=None):
        out.append({"order": len(out) + 1, "key": key, "text": text, "value": value})

    se4, de = price.get("SE4"), price.get("DE-LU")
    if se4 is not None and de is not None and len(se4) and len(de):
        both = pd.concat([se4.rename("se4"), de.rename("de")], axis=1).dropna()
        if len(both):
            share = float(((both["se4"] - both["de"]).abs() < 1.0).mean() * 100)
            add("coupling_se4_de", f"SE4 hade samma pris som Tyskland (inom 1 EUR/MWh) {_sv(share)} % av timmarna. "
                                   "Då sätts det sydsvenska priset i praktiken av kontinenten.", share)
    se1, se3 = price.get("SE1"), price.get("SE3")
    if se1 is not None and se3 is not None and len(se1) and len(se3):
        diff = float(se3.mean() - se1.mean())
        add("spread_se3_se1", f"SE3 låg i snitt {_sv(diff)} EUR/MWh över SE1: överföringen norr–söder var "
                              + ("en flaskhals." if diff > 5 else "ingen större flaskhals."), diff)
    lr = land.set_index("cc") if len(land) else pd.DataFrame()
    if "se" in lr.index and pd.notna(lr.loc["se", "net_import_gwh"]):
        gwh = float(lr.loc["se", "net_import_gwh"])
        add("se_net", f"Sverige {'exporterade' if gwh < 0 else 'importerade'} netto {_sv(abs(gwh) / 1000, 2)} TWh "
                      "under veckan.", gwh)
    if "de" in lr.index and pd.notna(lr.loc["de", "fossil_pct"]):
        f = float(lr.loc["de", "fossil_pct"])
        add("de_fossil", f"Tyskland: {_sv(f)} % fossilt (kol, gas och olja) av elproduktionen, ca "
                         f"{_sv(lr.loc['de', 'co2'])} g CO₂/kWh. Sverige: ca {_sv(lr.loc['se', 'co2'])} g CO₂/kWh."
            if "se" in lr.index and pd.notna(lr.loc["se", "co2"]) else
            f"Tyskland: {_sv(f)} % fossilt av elproduktionen.", f)
    return pd.DataFrame(out, columns=["order", "key", "text", "value"])


def geo_rows(path: Path = GEO_PATH) -> pd.DataFrame:
    feats = json.loads(path.read_text(encoding="utf-8"))["features"]
    return pd.DataFrame([{"cc": f["properties"]["cc"], "name": f["properties"]["name"],
                          "has_data": f["properties"]["cc"] in ec.COUNTRIES, "polygons": f["geometry"]["coordinates"]}
                         for f in feats])


def build(days: int = 7, today=None, fx: float | None = None) -> dict[str, pd.DataFrame]:
    """Fetch (or replay offline) and return every dataset. Failed calls are listed in the 'failed' key."""
    res = ec.fetch_all(days, today)
    w = res["window"]
    mix = {cc: hourly_mix(df, w) for cc, df in res["mix"].items()}
    load = {cc: hourly_load(df, w) for cc, df in res["mix"].items()}
    price = {z: hourly_price(s, w) for z, s in res["price"].items()}
    flows_df, net_import = flow_rows([hourly_flows(df, cc, w) for cc, df in res["flows"].items()])
    land = land_rows(mix, load, price, net_import, w, fx)
    out = {"el_mix": mix_rows(mix), "el_land": land, "el_pris": price_rows(price), "el_floden": flows_df,
           "el_geo": geo_rows(), "el_text": text_rows(land, price)}
    if res["failed"]:
        print("  Energy-Charts calls that failed:", *res["failed"], sep="\n    ")
    se = land[land["cc"] == "se"] if len(land) else land
    if len(se) and pd.notna(se["net_import_gwh"].iloc[0]):  # sign check: Sweden is a net exporter most weeks
        print(f"  sign check: Sweden net import {se['net_import_gwh'].iloc[0]:.0f} GWh this week "
              "(negative = export, expected most weeks)")
    return out


# ------------------------------------------------------------------ geometry (one-off build of the static file)
GEO_ISO = {"752": "se", "578": "no", "246": "fi", "208": "dk", "276": "de", "616": "pl", "528": "nl", "056": "be",
           "250": "fr", "040": "at", "756": "ch", "203": "cz", "703": "sk", "348": "hu", "705": "si", "191": "hr",
           "380": "it", "724": "es", "620": "pt", "233": "ee", "428": "lv", "440": "lt", "642": "ro", "100": "bg",
           "300": "gr", "442": "lu", "826": "uk", "372": "ie", "688": "rs", "070": "ba", "499": "me", "807": "mk",
           "008": "al", "112": "by", "804": "ua", "498": "md", "643": "ru", "352": "is", "792": "tr", "196": "cy",
           "470": "mt", "020": "ad", "438": "li", "492": "mc", "674": "sm"}
BBOX = (-25.0, 34.0, 45.0, 72.0)  # lon_min, lat_min, lon_max, lat_max: polygons with their centre outside are dropped


def _decode_arcs(topo: dict) -> list[list[tuple[float, float]]]:
    sx, sy = topo["transform"]["scale"]
    tx, ty = topo["transform"]["translate"]
    arcs = []
    for arc in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in arc:
            x += dx
            y += dy
            pts.append((x * sx + tx, y * sy + ty))
        arcs.append(pts)
    return arcs


def _ring(arcs, idx: list[int]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in idx:
        a = arcs[i] if i >= 0 else arcs[~i][::-1]
        pts.extend(a if not pts else a[1:])
    return pts


def build_geo(topo_path: Path, out: Path = GEO_PATH, digits: int = 2) -> Path:
    topo = json.loads(Path(topo_path).read_text(encoding="utf-8"))
    arcs = _decode_arcs(topo)
    feats = []
    for g in topo["objects"]["countries"]["geometries"]:
        name = g["properties"]["name"]
        cc = GEO_ISO.get(g.get("id")) or ("xk" if name == "Kosovo" else None)
        if cc is None or g["type"] not in ("Polygon", "MultiPolygon"):
            continue
        polys = [g["arcs"]] if g["type"] == "Polygon" else g["arcs"]
        kept = []
        for poly in polys:
            rings = []
            for ring in poly:
                pts = _ring(arcs, ring)
                r = [[round(x, digits), round(y, digits)] for x, y in pts]
                r = [p for i, p in enumerate(r) if i == 0 or p != r[i - 1]]
                if len(r) >= 4:
                    rings.append(r)
            if not rings:
                continue
            cx, cy = np.mean([p[0] for p in rings[0]]), np.mean([p[1] for p in rings[0]])
            if BBOX[0] <= cx <= BBOX[2] and BBOX[1] <= cy <= BBOX[3]:
                kept.append(rings)
        if kept:
            feats.append({"type": "Feature", "properties": {"cc": cc, "name": NAMES_SV.get(cc, name)},
                          "geometry": {"type": "MultiPolygon", "coordinates": kept}})
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"type": "FeatureCollection",
               "source": "Natural Earth 1:50m admin-0 v4.1.0 (public domain) via world-atlas 2 (ISC), cut to Europe",
               "features": feats}
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{out}: {len(feats)} countries, {out.stat().st_size // 1024} KB")
    return out


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 2 and sys.argv[1] == "--geo":
        build_geo(Path(sys.argv[2]))
    else:
        for name, df in build().items():
            print(f"{name}: {len(df)} rows")
