# ER-ACO for Ambulance Dispatching · Kota Yogyakarta

KKPM project: validating **ER-ACO** (Métwalli, Fathy, Khatab & Shalash, 2026, *Algorithms* 19(2):102) on a real
emergency-medical-services setting in Kota Yogyakarta, and extending it from one static snapshot to a
**dynamic** dispatcher.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python dashboard/app.py              # open http://127.0.0.1:5000
python scripts/run_experiments.py    # E1–E6 tables in results/ (add --quick for a smoke test)
```

The dataset used for the results is included in `data/processed/`. Run `python scripts/generate_data.py`
(internet, 2–5 min) only after changing `config.yaml` or `data/manual/`, because it overwrites that dataset.

## Data

| Item | Source |
|---|---|
| Road network | OpenStreetMap via OSMnx (`network_type="drive"`, largest strongly connected component) |
| Travel time | edge length ÷ speed of its road type (`config.yaml → speed_by_road_type`), shortest paths with Dijkstra (networkx). OSM `maxspeed` tags are ignored so every speed is a stated assumption. Asymmetric: one-way streets respected |
| Facilities | `data/manual/facilities_manual.csv` (PSC 119, 11 general hospitals, 18 puskesmas; blank coordinates are geocoded with Nominatim). OSM `amenity=hospital` can be added with `include_osm_hospitals: true` |
| Call locations | 400 demand points on the road network, placed per kelurahan and weighted by kemantren population (Disdukcapil data in BPS, *Kota Yogyakarta Dalam Angka 2026*; split over its kelurahan by road-node count) if `data/manual/kelurahan_population.csv` is filled, otherwise by road density |
| Calls | synthetic stream: 30 normal days, plus 30 test and 10 tuning days at each peak level (150 / 200 / 250 calls per day), hourly profile, urgency shares, on-scene and handover times (all in `config.yaml`, marked ASSUMPTION) |
| Snapshots | 160 static Dispatch-Yogya instances: 3×5, 5×10, 6×15, 8×20 (30 test + 10 tuning each) |

## Final design

**Transition rule** (paper Eq. 5): `score = τ^α · η^β + λ(t)·U(0,1)`, with `λ(t) = λ₀·e^(−γt/T)`.
Option `normalize` scales τ and η to [0, 1] per step so the noise has the same scale as the τ·η term.

**Static dispatch snapshot**: k ambulances (busy ones carry a ready time and location) × m waiting calls.
An ant repeatedly picks an (ambulance, call) pair; cost = Σ urgency weight × response time.
Pheromone lives on (ambulance, call) pairs. Brute force gives the optimum for 3×5.

**Dynamic dispatch**: an event is a call arriving or an ambulance becoming free (events within 1 minute are
batched). At every event with waiting calls, the plan is re-optimised over *all* ambulances; only the first
call of ambulances that are free now is committed.

| Method | Pheromone between events | λ at each event |
|---|---|---|
| Nearest available | – | – |
| ACO cold start | reset to τ₀ | none |
| ACO warm start | carried over | none |
| ER-ACO cold start | reset to τ₀ | restarted |
| **ER-ACO warm start** (proposed) | carried over: served pairs dropped, new pairs τ₀, others `carry·τ + (1−carry)·τ₀` | restarted (t = 0, λ = λ₀) |

## Repository

```
config.yaml                 all settings and assumptions
data/manual/                facility list, optional population table (you edit these)
data/processed/             generated dataset used for the results
eraco/aco.py                ACO / ER-ACO, TSP, dispatch snapshot, brute force
eraco/sim.py                dynamic event simulation
eraco/stats.py              Wilcoxon, Mann-Whitney U, Holm correction
eraco/world.py              dataset loader + road-path geometry
scripts/generate_data.py    OSM download, travel-time matrix, calls, snapshots
scripts/run_experiments.py  E1–E6 → results/*.csv
dashboard/                  Flask app (Leaflet map, Chart.js charts; libraries bundled)
tests/                      pytest checks on small instances
```

## Experiments

| ID | What | Test |
|---|---|---|
| E1 | Choose γ from 1, 5, 10 for each problem, on tuning seeds / instances / days only | – |
| E2 | TSP: ACO vs ER-ACO γ=1 vs best γ, 30 seeds | Mann-Whitney U |
| E3 | Dispatch snapshots, 4 sizes, 30 instances × 5 seeds, gap to optimum on 3×5 | Wilcoxon signed-rank, paired by instance |
| E4 | Iteration budget T = 25 / 50 / 100 | – |
| E5 | Dynamic simulation, 3 demand levels, 5 methods, 30 days × 5 seeds. Main comparison: ER-ACO warm vs ACO warm | Wilcoxon signed-rank, paired by day |
| E6 | Computation time, brute force included (estimated for sizes above 3×5) | – |

All tests are two-sided with Holm correction. Seeds of one instance or day are reduced to their median first.
Each experiment writes `*_summary.csv`, `*_runs.csv` and, where tested, `*_tests.csv`.

Map data © OpenStreetMap contributors (ODbL). Leaflet (BSD-2) and Chart.js (MIT) are bundled in `dashboard/static/vendor`.
