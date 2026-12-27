"""
Build the Yogyakarta dataset.

    python scripts/generate_data.py        # downloads real OpenStreetMap data (needs internet)

Outputs in data/processed/:
    points.csv        every location used by the solvers (facilities + call demand points)
    D.npy             travel-time matrix in minutes between points (asymmetric, road network)
    graph_nodes.csv   road network nodes (for drawing routes on the map)
    graph_edges.csv   road network edges with travel_time (seconds)
    bases.csv         ambulance id -> starting point
    calls.csv         synthetic call stream: normal days (0..) and peak days per demand level
                      (1000/2000/3000.. = test days, 1500/2500/3500.. = tuning days)
    snapshots.json    static Dispatch-Yogya instances (sizes x per_size)
    meta.json         source, counts and all assumptions used
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "processed"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# =====================================================================================
# road network
# =====================================================================================
def load_osm_graph(cfg):
    import osmnx as ox
    ox.settings.use_cache = True
    ox.settings.cache_folder = str(ROOT / "data" / "osm_cache")
    log(f"Downloading road network for '{cfg['area']['place']}' ...")
    try:
        G = ox.graph_from_place(cfg["area"]["place"], network_type=cfg["area"]["network_type"])
    except Exception as ex:
        s, w, n, e = cfg["area"]["bbox"]
        log(f"  ! place lookup failed ({ex}); using the bbox from config.yaml instead")
        G = ox.graph_from_bbox((w, s, e, n), network_type=cfg["area"]["network_type"])
    G = ox.truncate.largest_component(G, strongly=True)
    speeds = cfg["area"]["speed_by_road_type"]
    default = float(cfg["area"]["default_speed"])
    for u, v, k, d in G.edges(keys=True, data=True):
        hw = d.get("highway", "")
        hw = hw[0] if isinstance(hw, list) else hw
        hw = str(hw).replace("_link", "")
        kmh = float(speeds.get(hw, default))
        d["road_type"] = hw
        d["speed_kph"] = kmh
        d["travel_time"] = float(d["length"]) / (kmh / 3.6)     # seconds
    log(f"Road network: {G.number_of_nodes():,} nodes, {G.number_of_edges():,} edges")
    nodes = pd.DataFrame([{"node": n, "lat": d["y"], "lon": d["x"]} for n, d in G.nodes(data=True)])
    edges = {}
    for u, v, d in G.edges(data=True):            # collapse parallel edges, keep fastest
        tt = float(d["travel_time"])
        if (u, v) not in edges or tt < edges[(u, v)][0]:
            edges[(u, v)] = (tt, float(d["length"]), d["road_type"], d["speed_kph"])
    edges = pd.DataFrame([{"u": u, "v": v, "travel_time": t, "length": l, "road_type": r,
                           "speed_kph": s} for (u, v), (t, l, r, s) in edges.items()])
    share = edges.groupby("road_type").length.sum() / edges.length.sum() * 100
    log("Road length share by type (%): " + ", ".join(f"{k} {v:.0f}" for k, v in
                                                      share.sort_values(ascending=False).items()))
    return nodes, edges


def haversine(lat1, lon1, lat2, lon2):
    r = 6_371_000
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(lon2 - lon1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * r * np.arcsin(np.sqrt(a))


def nearest_node(nodes: pd.DataFrame, lat, lon):
    d = (nodes.lat.values - lat) ** 2 + ((nodes.lon.values - lon) * np.cos(np.radians(lat))) ** 2
    return int(nodes.node.values[np.argmin(d)])


# =====================================================================================
# facilities
# =====================================================================================
def load_facilities(cfg, rng):
    man = pd.read_csv(ROOT / cfg["facilities"]["manual_csv"])
    rows = []
    s, w, n, e = cfg["area"]["bbox"]
    for r in man.itertuples():
        lat, lon = r.lat, r.lon
        if pd.isna(lat) or pd.isna(lon):
            lat, lon = geocode(r.name)
            if lat is None:
                log(f"  ! could not geocode '{r.name}', skipped. Add lat/lon to the CSV.")
                continue
        rows.append({"name": r.name, "kind": r.kind, "lat": float(lat), "lon": float(lon), "source": "manual"})
    fac = pd.DataFrame(rows)

    if cfg["facilities"]["include_osm_hospitals"]:
        extra = osm_hospitals(cfg)
        known = set(fac.name.str.lower())
        extra = [x for x in extra if x["name"].lower() not in known]
        fac = pd.concat([fac, pd.DataFrame(extra)], ignore_index=True)
    fac = fac[(fac.lat.between(s - 0.02, n + 0.02)) & (fac.lon.between(w - 0.02, e + 0.02))]
    log(f"Facilities: {fac.kind.value_counts().to_dict()}")
    return fac.reset_index(drop=True)


def geocode(name):
    import osmnx as ox
    for q in (f"{name}, Kota Yogyakarta, Indonesia", f"{name}, Yogyakarta"):
        try:
            lat, lon = ox.geocode(q)
            log(f"  geocoded {name}: {lat:.5f}, {lon:.5f}")
            return lat, lon
        except Exception:
            time.sleep(1.1)                      # Nominatim: max 1 request per second
    return None, None


def osm_hospitals(cfg):
    import osmnx as ox
    try:
        gdf = ox.features_from_place(cfg["area"]["place"], tags={"amenity": "hospital"})
    except Exception as ex:
        log(f"  ! OSM hospital query failed ({ex}); continuing with manual list only")
        return []
    out = []
    for _, r in gdf.iterrows():
        name = r.get("name")
        if not isinstance(name, str):
            continue
        c = r.geometry.centroid
        out.append({"name": name, "kind": "hospital", "lat": c.y, "lon": c.x, "source": "osm"})
    log(f"  OSM hospitals found: {len(out)}")
    return out


# =====================================================================================
# demand points (call locations)
# =====================================================================================
def demand_points(cfg, rng, nodes):
    n_pts = cfg["demand"]["n_points"]
    pop_path = ROOT / cfg["demand"]["population_csv"]
    pop = pd.read_csv(pop_path) if pop_path.exists() else pd.DataFrame()
    if len(pop) > 0:
        try:
            return demand_by_kelurahan(cfg, rng, nodes, pop, n_pts)
        except Exception as ex:
            log(f"  ! kelurahan weighting failed ({ex}); falling back to road-density weighting")
    # fallback: sample road nodes uniformly -> denser street areas get more points
    pick = nodes.sample(n_pts, random_state=int(rng.integers(1e9)))
    log(f"Demand points: {n_pts} road nodes, weighted by road density (no population file)")
    return pd.DataFrame({"name": [f"D{i:03d}" for i in range(n_pts)], "kind": "demand",
                         "lat": pick.lat.values, "lon": pick.lon.values,
                         "kelurahan": "", "weight": 1.0})


def demand_by_kelurahan(cfg, rng, nodes, pop, n_pts):
    import geopandas as gpd
    import osmnx as ox
    from shapely.geometry import Point
    b = ox.features_from_place(cfg["area"]["place"],
                               tags={"boundary": "administrative",
                                     "admin_level": cfg["demand"]["kelurahan_admin_level"]})
    # OSMnx ORs the tags, so keep only the requested level (some kemantren and kelurahan share names)
    b = b[b.admin_level == cfg["demand"]["kelurahan_admin_level"]]
    b = b[b.geometry.type.isin(["Polygon", "MultiPolygon"])][["name", "geometry"]].dropna()
    def key(col):                                # ignore case, spaces and a "Kelurahan " prefix
        return col.str.lower().str.replace("kelurahan ", "", regex=False).str.replace(" ", "", regex=False)

    b["key"], pop["key"] = key(b.name), key(pop.kelurahan)
    missing = pop.kelurahan[~pop.key.isin(b.key)].tolist()
    if missing:
        raise ValueError(f"kelurahan in the CSV without an OSM boundary: {missing}")
    if (pop.groupby("kemantren").kemantren_population.nunique() != 1).any():
        raise ValueError("kemantren_population must be the same on every row of a kemantren")
    b = b[["key", "geometry"]].merge(pop, on="key", how="inner")
    gn = gpd.GeoDataFrame(nodes, geometry=[Point(x, y) for x, y in zip(nodes.lon, nodes.lat)], crs="EPSG:4326")
    joined = gpd.sjoin(gn, b.set_crs("EPSG:4326", allow_override=True), predicate="within")

    # Population is known per kemantren. Each kemantren's share of the city is divided over its
    # kelurahan in proportion to their number of road nodes (ASSUMPTION).
    kel_nodes = joined.groupby(["kemantren", "kelurahan"]).size()
    kem_pop = pop.groupby("kemantren").kemantren_population.first()
    kem = kel_nodes.index.get_level_values("kemantren")
    share = (kel_nodes / kel_nodes.groupby(level="kemantren").transform("sum")
             * kem_pop.loc[kem].values / kem_pop.sum()).droplevel("kemantren")
    # whole number of points per kelurahan (largest remainder), at least one each
    quota = share * n_pts
    k_pts = np.floor(quota).astype(int)
    k_pts[(quota - k_pts).nlargest(n_pts - int(k_pts.sum())).index] += 1
    k_pts = k_pts.clip(lower=1)
    rows = []
    for kel, s_ in share.items():
        cand = joined[joined.kelurahan == kel]
        pick = cand.sample(min(k_pts[kel], len(cand)), random_state=int(rng.integers(1e9)))
        for p in pick.itertuples():
            rows.append({"kind": "demand", "lat": p.lat, "lon": p.lon, "kelurahan": kel,
                         "weight": float(s_ / len(pick))})
    df = pd.DataFrame(rows)
    df.insert(0, "name", [f"D{i:03d}" for i in range(len(df))])
    df["weight"] /= df.weight.sum()
    log(f"Demand points: {len(df)} across {df.kelurahan.nunique()} kelurahan, weighted by kemantren population")
    return df


# =====================================================================================
# travel-time matrix
# =====================================================================================
def travel_matrix(points, nodes, edges, traffic_factor):
    G = nx.DiGraph()
    G.add_weighted_edges_from(edges[["u", "v", "travel_time"]].itertuples(index=False))
    targets = points.graph_node.values
    n = len(points)
    D = np.zeros((n, n))
    t0 = time.time()
    for i, src in enumerate(targets):
        lens = nx.single_source_dijkstra_path_length(G, int(src), weight="weight")
        D[i] = [lens.get(int(v), np.inf) for v in targets]
        if i % 50 == 0:
            log(f"  Dijkstra {i}/{n}")
    D = D / 60.0 * traffic_factor
    np.fill_diagonal(D, 0.0)
    if not np.isfinite(D).all():
        bad = (~np.isfinite(D)).sum()
        log(f"  ! {bad} unreachable pairs, set to 2x max")
        D[~np.isfinite(D)] = np.nanmax(D[np.isfinite(D)]) * 2
    log(f"Travel-time matrix {n}x{n} in {time.time() - t0:.0f}s "
        f"(median {np.median(D[D > 0]):.1f} min, max {D.max():.1f} min)")
    return D


# =====================================================================================
# fleet, calls, snapshots
# =====================================================================================
def place_fleet(cfg, points, D):
    fac = points[points.kind.isin(["psc", "hospital", "puskesmas"])]
    bases = []
    for f in cfg["fleet"]["fixed"]:
        hit = fac[fac.name.str.contains(f["name_contains"], case=False, na=False)]
        if hit.empty:
            log(f"  ! no facility matches '{f['name_contains']}'")
            continue
        bases += [int(hit.idx.iloc[0])] * f["count"]
    pk = points[points.kind == "puskesmas"].idx.tolist()
    while len(bases) < cfg["fleet"]["n_ambulances"] and pk:
        # farthest-point: puskesmas whose nearest existing base is farthest away
        best = max(pk, key=lambda c: min(D[b, c] for b in bases) if bases else 0)
        bases.append(best)
        pk.remove(best)
    return pd.DataFrame({"amb_id": [f"A{i + 1}" for i in range(len(bases))], "point_idx": bases})


def gen_calls(cfg, points, D, rng):
    c = cfg["calls"]
    dem = points[points.kind == "demand"]
    probs = dem.weight.values / dem.weight.sum()
    hosp = points[points.kind == "hospital"].idx.values
    prof = np.array(c["hourly_profile"], float)
    prof /= prof.sum()
    urg = list(c["urgency_share"].keys())
    up = np.array(list(c["urgency_share"].values()), float)
    up /= up.sum()
    mu, sd = c["on_scene_mean_min"], c["on_scene_sd_min"]
    s2 = np.log(1 + (sd / mu) ** 2)                # lognormal with given mean / sd
    rows = []
    days = [(d, "normal", "test", c["calls_per_day"]) for d in range(c["normal_days"])]
    for lv, rate in enumerate(c["peak_levels"], start=1):
        days += [(1000 * lv + d, "peak", "test", rate) for d in range(c["test_days"])]
        days += [(1000 * lv + 500 + d, "peak", "tune", rate) for d in range(c["tune_days"])]
    for day, scen, split, rate in days:
        n = rng.poisson(rate)
        hrs = rng.choice(24, size=n, p=prof)
        tmin = np.sort(hrs * 60 + rng.random(n) * 60)
        for t in tmin:
            p_idx = int(rng.choice(dem.idx.values, p=probs))
            u = str(rng.choice(urg, p=up))
            h = int(hosp[np.argmin(D[p_idx, hosp])])
            on_scene = float(rng.lognormal(np.log(mu) - s2 / 2, np.sqrt(s2)))
            post = on_scene + D[p_idx, h] + c["handover_min"]
            rows.append({"day": day, "scenario": scen, "level": rate, "split": split, "t_min": round(float(t), 2),
                         "point_idx": p_idx, "urgency": u, "w": c["urgency_weight"][u],
                         "hosp_idx": h, "post_min": round(post, 2)})
    df = pd.DataFrame(rows)
    df.insert(0, "id", [f"R{i:05d}" for i in range(len(df))])
    log(f"Calls: {len(df):,} total ({(df.scenario == 'normal').sum():,} normal over "
        f"{c['normal_days']} days, {(df.scenario == 'peak').sum():,} peak at {c['peak_levels']} calls/day)")
    return df


def gen_snapshots(cfg, points, D, rng):
    sc, cc = cfg["snapshots"], cfg["calls"]
    dem = points[points.kind == "demand"]
    probs = dem.weight.values / dem.weight.sum()
    fac_idx = points[points.kind.isin(["psc", "hospital", "puskesmas"])].idx.values
    hosp = points[points.kind == "hospital"].idx.values
    urg = list(cc["urgency_share"].keys())
    up = np.array(list(cc["urgency_share"].values()), float)
    up /= up.sum()
    snaps = []
    for k, m in sc["sizes"]:
        for rep in range(sc["per_size"] + sc["tune_per_size"]):
            ambs = []
            for a in range(k):
                busy = rng.random() < sc["busy_share"] and a > 0     # keep at least one free
                node = int(rng.choice(hosp if busy else fac_idx))
                ambs.append({"id": f"A{a + 1}", "node": node,
                             "ready": round(float(rng.uniform(5, 30)), 2) if busy else 0.0})
            calls = []
            for r in range(m):
                p_idx = int(rng.choice(dem.idx.values, p=probs))
                u = str(rng.choice(urg, p=up))
                h = int(hosp[np.argmin(D[p_idx, hosp])])
                post = cc["on_scene_mean_min"] + D[p_idx, h] + cc["handover_min"]
                calls.append({"id": f"R{r + 1}", "node": p_idx, "urgency": u,
                              "w": cc["urgency_weight"][u], "hosp": h, "post": round(float(post), 2),
                              "t_call": -round(float(rng.uniform(0, sc["max_wait_min"])), 2)})
            snaps.append({"id": len(snaps), "size": f"{k}x{m}", "k": k, "m": m, "rep": rep,
                          "split": "test" if rep < sc["per_size"] else "tune",
                          "now": 0.0, "ambulances": ambs, "calls": calls})
    log(f"Snapshots: {len(snaps)} ({', '.join(f'{k}x{m}' for k, m in sc['sizes'])}, "
        f"{sc['per_size']} test + {sc['tune_per_size']} tuning each)")
    return snaps


# =====================================================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    args = ap.parse_args()
    cfg = yaml.safe_load(Path(args.config).read_text())
    rng = np.random.default_rng(cfg["seed"])
    OUT.mkdir(parents=True, exist_ok=True)

    try:
        import osmnx  # noqa: F401
    except ImportError:
        sys.exit("osmnx is not installed: pip install -r requirements.txt")
    nodes, edges = load_osm_graph(cfg)

    fac = load_facilities(cfg, rng)
    dem = demand_points(cfg, rng, nodes)
    points = pd.concat([fac.assign(kelurahan="", weight=0.0), dem], ignore_index=True)
    order = {"psc": 0, "hospital": 1, "puskesmas": 2, "demand": 3}
    points = points.sort_values("kind", key=lambda s: s.map(order), kind="stable").reset_index(drop=True)
    points.insert(0, "idx", range(len(points)))
    points["graph_node"] = [nearest_node(nodes, la, lo) for la, lo in zip(points.lat, points.lon)]

    D = travel_matrix(points, nodes, edges, cfg["area"]["traffic_factor"])
    bases = place_fleet(cfg, points, D)
    calls = gen_calls(cfg, points, D, rng)
    snaps = gen_snapshots(cfg, points, D, rng)

    points.drop(columns=["source"], errors="ignore").to_csv(OUT / "points.csv", index=False)
    np.save(OUT / "D.npy", D)
    nodes.to_csv(OUT / "graph_nodes.csv", index=False)
    edges.to_csv(OUT / "graph_edges.csv", index=False)
    bases.to_csv(OUT / "bases.csv", index=False)
    calls.to_csv(OUT / "calls.csv", index=False)
    (OUT / "snapshots.json").write_text(json.dumps(snaps))
    meta = {
        "source": "OpenStreetMap via OSMnx",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "place": cfg["area"]["place"],
        "counts": {"road_nodes": len(nodes), "road_edges": len(edges),
                   **points.kind.value_counts().to_dict(),
                   "ambulances": len(bases), "calls": len(calls), "snapshots": len(snaps)},
        "travel_time_method": "OSMnx graph, speed per road type (config), Dijkstra (networkx)",
        "assumptions": {"speed_by_road_type": cfg["area"]["speed_by_road_type"],
                        "default_speed": cfg["area"]["default_speed"],
                        "traffic_factor": cfg["area"]["traffic_factor"],
                        "fleet": cfg["fleet"], "calls": cfg["calls"], "snapshots": cfg["snapshots"]},
    }
    (OUT / "meta.json").write_text(json.dumps(meta, indent=2))
    log(f"Done. Files written to {OUT}")


if __name__ == "__main__":
    main()
