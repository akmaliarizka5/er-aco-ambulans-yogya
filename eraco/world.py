"""Loads the processed dataset written by scripts/generate_data.py."""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

import networkx as nx
import numpy as np
import pandas as pd

from .aco import Amb, Call

ROOT = Path(__file__).resolve().parents[1]
PROCESSED = Path(os.environ.get("ERACO_DATA_DIR", ROOT / "data" / "processed"))


class World:
    def __init__(self, folder: Path | str = PROCESSED):
        f = Path(folder)
        if not (f / "D.npy").exists():
            raise FileNotFoundError(
                f"No dataset in {f}. Run: python scripts/generate_data.py  "
                "(needs internet for OpenStreetMap)")
        self.folder = f
        self.meta = json.loads((f / "meta.json").read_text())
        self.points = pd.read_csv(f / "points.csv")
        self.D = np.load(f / "D.npy")
        self.bases = pd.read_csv(f / "bases.csv")
        self.calls = pd.read_csv(f / "calls.csv")
        self.snapshots = json.loads((f / "snapshots.json").read_text())
        self._graph = None

    # ---------------- facilities / TSP ----------------
    @property
    def facilities(self) -> pd.DataFrame:
        return self.points[self.points.kind.isin(["psc", "hospital", "puskesmas"])]

    def tsp_indices(self, which: str = "all") -> list[int]:
        """'all' = every facility; 'puskesmas' = PSC + RSUD + puskesmas (the original 20-node set)."""
        fac = self.facilities
        psc = fac[fac.kind == "psc"].idx.tolist()
        if which == "puskesmas":
            rsud = fac[fac.name.str.contains("RSUD Kota", case=False, na=False)].idx.tolist()[:1]
            pk = fac[fac.kind == "puskesmas"].idx.tolist()
            return psc + rsud + pk
        rest = fac[fac.kind != "psc"].idx.tolist()
        return psc + rest                           # PSC 119 first: tour start/end

    # ---------------- dispatch ----------------
    def base_list(self) -> list[tuple[str, int]]:
        return [(r.amb_id, int(r.point_idx)) for r in self.bases.itertuples()]

    def _row_to_call(self, r, t0=0.0) -> Call:
        return Call(id=r.id, node=int(r.point_idx), t_call=float(r.t_min) - t0, w=float(r.w),
                    hosp=int(r.hosp_idx), post=float(r.post_min), urgency=r.urgency)

    def calls_window(self, day: int, start_hour: float, hours: float) -> list[Call]:
        lo, hi = start_hour * 60, (start_hour + hours) * 60
        df = self.calls[(self.calls.day == day) & (self.calls.t_min >= lo) & (self.calls.t_min < hi)]
        return [self._row_to_call(r, t0=lo) for r in df.itertuples()]

    def snapshot(self, sid: int):
        s = self.snapshots[sid]
        ambs = [Amb(a["id"], a["node"], a["ready"]) for a in s["ambulances"]]
        calls = [Call(c["id"], c["node"], c["t_call"], c["w"], c["hosp"], c["post"], c["urgency"])
                 for c in s["calls"]]
        return ambs, calls, s["now"]

    # ---------------- geometry for the map ----------------
    def latlon(self, idx: int) -> list[float]:
        r = self.points.iloc[idx]
        return [float(r.lat), float(r.lon)]

    @property
    def graph(self):
        if self._graph is None:
            nodes = pd.read_csv(self.folder / "graph_nodes.csv")
            edges = pd.read_csv(self.folder / "graph_edges.csv")
            G = nx.DiGraph()
            for r in nodes.itertuples():
                G.add_node(int(r.node), lat=r.lat, lon=r.lon)
            for r in edges.itertuples():
                G.add_edge(int(r.u), int(r.v), w=float(r.travel_time))
            self._graph = G
        return self._graph

    @lru_cache(maxsize=4096)
    def road_path(self, i: int, j: int) -> list[list[float]]:
        """Road polyline between two points (lat, lon list). Falls back to a straight line."""
        G = self.graph
        u = int(self.points.iloc[i].graph_node)
        v = int(self.points.iloc[j].graph_node)
        try:
            nodes = nx.shortest_path(G, u, v, weight="w")
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            return [self.latlon(i), self.latlon(j)]
        pts = [[G.nodes[n]["lat"], G.nodes[n]["lon"]] for n in nodes]
        return [self.latlon(i)] + pts + [self.latlon(j)]
