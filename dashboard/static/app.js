/* ER-ACO dashboard front-end */
const C = { navy: "#0F2A43", teal: "#14A39A", amber: "#F2A33A", red: "#D64545", grey: "#8A99A8", slate: "#4A6B8A" };
const URG = { Kritis: C.red, Tinggi: C.amber, Sedang: "#6b8aa6" };
const KIND = { psc: C.navy, hospital: "#7B4FA0", puskesmas: C.teal };
const METHOD_COLOR = { nearest: C.grey, cold_aco: "#7B4FA0", cold: C.amber, warm_aco: C.slate, warm_er: C.teal };
const CFG_COLOR = { aco: C.grey, er1: C.amber, best: C.teal };
/* one-line explanations shown under the method dropdowns */
const STATIC_DESC = {
  aco: "<b>ACO standard.</b> Ants choose using pheromone (what worked before) and the heuristic (what is close or urgent). No added noise. This is the baseline.",
  er1: "<b>ER-ACO, γ = 1.</b> Adds random noise that fades slowly: about 37% is still left at the last iteration, so the search keeps exploring until the end.",
  best: "<b>ER-ACO, optimal γ.</b> The same noise, but fading at the γ that scored best on separate tuning data: explore early, then settle on good solutions.",
};
const SIM_DESC = {
  nearest: "<b>Nearest available.</b> A simple rule without optimisation: the most urgent (then oldest) call gets the nearest free ambulance.",
  cold_aco: "<b>ACO cold start.</b> Standard ACO without noise. It forgets everything and starts again at each event.",
  cold: "<b>ER-ACO cold start.</b> ACO with fading noise. It also forgets the pheromone at each event.",
  warm_aco: "<b>ACO warm start.</b> Standard ACO without noise, but it keeps the pheromone learned at earlier events.",
  warm_er: "<b>ER-ACO warm + re-ignite (proposed).</b> Keeps the pheromone from earlier events and restarts the fading noise at each event, so it remembers but can still explore.",
};

let W = null, map = null, layers = {}, charts = [];
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (x, d = 1) => (x === null || x === undefined || Number.isNaN(x) ? "–" : Number(x).toFixed(d));
const hhmm = (min) => { const m = Math.max(0, Math.round(min)); return `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`; };

async function api(url, body) {
  const opt = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const r = await fetch(url, opt);
  const j = await r.json().catch(() => ({ error: `HTTP ${r.status}` }));
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
async function busy(msg, fn) {
  $("#busy-msg").textContent = msg; $("#busy").classList.remove("hidden");
  try { return await fn(); }
  catch (e) { $("#output").innerHTML = `<p class="err">Error: ${esc(e.message)}</p>`; }
  finally { $("#busy").classList.add("hidden"); }
}
function params() {
  return {
    n_ants: +$("#p-ants").value, n_iter: +$("#p-iter").value, alpha: +$("#p-alpha").value,
    beta: +$("#p-beta").value, rho: +$("#p-rho").value, gamma: +$("#p-gamma").value,
    seed: +$("#p-seed").value,
    normalize: $("#p-norm").checked,
  };
}
function clearCharts() { charts.forEach((c) => c.destroy()); charts = []; }
function clearMap(keep = []) {
  Object.entries(layers).forEach(([k, l]) => { if (!keep.includes(k)) { map.removeLayer(l); delete layers[k]; } });
}
function layer(name) { if (!layers[name]) layers[name] = L.layerGroup().addTo(map); return layers[name]; }
function fitTo(latlngs) { if (latlngs.length) map.fitBounds(L.latLngBounds(latlngs).pad(0.08)); }

function lineChart(canvas, datasets, xTitle, yTitle) {
  const n = Math.max(...datasets.map((d) => d.data.length));
  charts.push(new Chart(canvas, {
    type: "line",
    data: { labels: [...Array(n).keys()], datasets: datasets.map((d) => ({ ...d, borderWidth: 2, pointRadius: 0, tension: 0 })) },
    options: { maintainAspectRatio: false, animation: false, interaction: { mode: "index", intersect: false },
      scales: { x: { title: { display: true, text: xTitle }, ticks: { maxTicksLimit: 10 } }, y: { title: { display: true, text: yTitle } } },
      plugins: { legend: { position: "bottom", labels: { boxWidth: 12 } } } },
  }));
}
function barChart(canvas, labels, datasets, yTitle) {
  charts.push(new Chart(canvas, {
    type: "bar", data: { labels, datasets },
    options: { maintainAspectRatio: false, animation: false, scales: { y: { beginAtZero: true, title: { display: !!yTitle, text: yTitle } } },
      plugins: { legend: { display: datasets.length > 1, position: "bottom", labels: { boxWidth: 12 } } } },
  }));
}

/* ---------------------------------------------------------------- base map */
function initMap() {
  map = L.map("map", { preferCanvas: true });
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  }).addTo(map);
  const legend = L.control({ position: "bottomright" });
  legend.onAdd = () => {
    const d = L.DomUtil.create("div", "legend");
    d.innerHTML = `<i style="background:${C.navy}"></i>PSC 119<br><i style="background:#7B4FA0"></i>Hospital<br>
      <i style="background:${C.teal}"></i>Puskesmas<br><i style="background:${C.amber}"></i>Ambulance<br>
      <i style="background:#9fb3c4"></i>Call demand point<br>
      <span style="color:${C.red}">●</span> Kritis <span style="color:${C.amber}">●</span> Tinggi <span style="color:#6b8aa6">●</span> Sedang`;
    return d;
  };
  legend.addTo(map);
}
function drawFacilities(target) {
  W.facilities.forEach((f) => {
    L.circleMarker([f.lat, f.lon], { radius: f.kind === "puskesmas" ? 6 : 8, color: "#fff", weight: 1.5, fillColor: KIND[f.kind], fillOpacity: 1 })
      .bindTooltip(`<b>${esc(f.name)}</b><br>${esc(f.kind)}`).addTo(target);
  });
}
function ambIcon(color, label) {
  return L.divIcon({ className: "", iconSize: [26, 26], iconAnchor: [13, 13],
    html: `<div style="width:26px;height:26px;border-radius:6px;background:${color};color:#fff;font:700 11px Calibri,sans-serif;display:grid;place-items:center;border:2px solid #fff;box-shadow:0 1px 3px rgba(0,0,0,.4)">${esc(label)}</div>` });
}

/* ---------------------------------------------------------------- 1 overview */
function renderOverview() {
  clearMap(); clearCharts();
  const fac = layer("fac"), bas = layer("bases"), dem = layer("demand");
  drawFacilities(fac);
  const maxW = Math.max(...W.demand.map((d) => d.weight || 0), 1e-9);
  W.demand.forEach((d) => L.circleMarker([d.lat, d.lon], { radius: 2 + 3 * (d.weight || 0) / maxW, stroke: false, fillColor: "#7f97ad", fillOpacity: 0.55 })
    .bindTooltip(d.kelurahan ? esc(d.kelurahan) : "demand point").addTo(dem));
  const perBase = {};
  W.bases.forEach((b) => (perBase[b.idx] = perBase[b.idx] || { ...b, ids: [] }).ids.push(b.amb_id));
  Object.values(perBase).forEach((b) => L.marker([b.lat, b.lon], { icon: ambIcon(C.amber, b.ids.length) })
    .bindTooltip(`<b>${esc(b.name)}</b><br>${b.ids.map(esc).join(", ")}`).addTo(bas));
  ["fac", "bases", "demand"].forEach((k) => { const cb = $(`#ly-${k}`); cb.onchange = () => cb.checked ? layers[k].addTo(map) : map.removeLayer(layers[k]); cb.checked = true; });
  fitTo(W.facilities.map((f) => [f.lat, f.lon]).concat(W.demand.map((d) => [d.lat, d.lon])));

  const m = W.meta.counts, s = W.stats;
  $("#ov-kpis").innerHTML = [
    [m.road_nodes?.toLocaleString(), "road nodes (OSM)"], [W.facilities.length, "facilities"],
    [W.bases.length, "ambulances"], [W.demand.length, "demand points"],
    [s.calls_total.toLocaleString(), "synthetic calls"], [`${fmt(s.median_tt)} min`, "median travel time"],
  ].map(([v, l]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
  const a = W.meta.assumptions || {}, c = a.calls || {};
  const sp = a.speed_by_road_type || {};
  $("#ov-sources").innerHTML = [
    ["Road network", "OpenStreetMap, downloaded with OSMnx (roads inside Kota Yogyakarta)"],
    ["Health facilities", "Listed by hand in facilities_manual.csv. PSC 119, RSUD Kota and puskesmas: Google Maps coordinates; other hospitals: OpenStreetMap"],
    ["Population", "Disdukcapil Kota Yogyakarta 2026, per kemantren"],
    ["Travel times", "Calculated: road length ÷ assumed speed, fastest route by Dijkstra"],
    ["Emergency calls", "Simulated. No public PSC 119 call records were available"],
  ].map(([k, v]) => `<div><b>${esc(k)}</b><span>${esc(v)}</span></div>`).join("");
  $("#ov-assump").innerHTML = [
    ["Speeds (km/h)", Object.entries(sp).sort((x, y) => y[1] - x[1]).map(([k, v]) => `${k} ${v}`).join(", "), "Assumed driving speed for each road type. Traffic jams are not modelled."],
    ["Fleet", `${(a.fleet || {}).n_ambulances} ambulances`, "Ambulances on duty all day: 2 at PSC 119, 1 at RSUD Kota, the rest spread over puskesmas."],
    ["Calls / day (normal)", c.calls_per_day, "Average on an ordinary day. Calls rarely overlap, so any method does well."],
    ["Calls / day (peak)", (c.peak_levels || []).join(" / "), "Busy-day stress levels, used to create queues and compare the methods."],
    ["Urgency share", Object.entries(c.urgency_share || {}).map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(", "), "How often each urgency occurs. Weights are Kritis 3, Tinggi 2, Sedang 1: a minute of delay counts three times as much for a Kritis call."],
    ["On-scene (mean)", `${c.on_scene_mean_min} min`, "Average time the crew treats the patient at the call location before driving to hospital."],
    ["Handover", `${c.handover_min} min`, "Time to hand the patient over at the hospital. Only after this is the ambulance free again."],
  ].map(([k, v, d]) => `<div class="item"><div class="top"><span>${esc(k)}</span><b>${esc(v)}</b></div><p>${esc(d)}</p></div>`).join("");

  $("#output").innerHTML = `<h3>Simulated emergency calls</h3>
    <p class="note">One ambulance job = drive to the call → on-scene care → drive to the nearest hospital → handover → free again. <b>Response time</b> is only the first part: from the call until the ambulance arrives.</p>
    <div class="grid2">
      <div class="card"><h4>Calls per hour of day (all days)</h4><div class="chartbox"><canvas id="ov-hour"></canvas></div></div>
      <div class="card"><h4>Urgency mix</h4><div class="chartbox"><canvas id="ov-urg"></canvas></div></div>
    </div>
    <p class="note">Source: ${esc(W.meta.source)} · generated ${esc(W.meta.created_utc)}. The roads and facilities are real. Calls are simulated, and travel times are estimates from assumed speeds.</p>`;
  barChart($("#ov-hour"), [...Array(24).keys()].map((h) => `${h}`),
    [{ label: "Normal days", data: s.by_hour_normal, backgroundColor: C.teal }, { label: "Peak days", data: s.by_hour_peak, backgroundColor: C.amber }], "calls");
  const u = Object.keys(URG);
  barChart($("#ov-urg"), u, [{ label: "calls", data: u.map((k) => s.by_urgency[k] || 0), backgroundColor: u.map((k) => URG[k]) }], "calls");
}

/* ---------------------------------------------------------------- 2 TSP */
let tspRes = null;
async function runTSP() {
  const body = { ...params(), set: $("#tsp-set").value, method: $("#tsp-method").value };
  const r = await busy("Solving the TSP…", () => api("/api/tsp", body));
  if (!r) return;
  tspRes = r; renderTSP(r.results.length - 1);
}
function renderTSP(sel) {
  const r = tspRes; clearMap(); clearCharts();
  drawFacilities(layer("fac"));
  const best = Math.min(...r.results.map((x) => x.length));
  const route = r.results[sel];
  L.polyline(route.path, { color: CFG_COLOR[route.key], weight: 4, opacity: 0.85 }).addTo(layer("route"));
  route.tour.forEach((idx, k) => {
    const f = W.facilities.find((x) => x.idx === idx);
    if (f) L.marker([f.lat, f.lon], { icon: L.divIcon({ className: "", html: `<div style="font:700 11px Calibri;color:${C.navy};background:#fff;border-radius:8px;padding:0 4px;border:1px solid ${C.navy}">${k}</div>`, iconAnchor: [-6, 8] }) }).addTo(layer("route"));
  });
  fitTo(route.path);
  const many = r.results.length > 1;
  const winners = r.results.filter((x) => x.length <= best + 1e-9).map((x) => x.name);
  $("#output").innerHTML = `<h3>${many ? `Shortest tour: ${esc(winners.join(" and "))} (${fmt(best)} min)` : `${esc(route.name)}: ${fmt(route.length)} min`}</h3>
    <div class="grid2"><div class="card"><table><tr><th>Method</th><th>Tour (min)</th>${many ? "<th>Compared with ACO</th>" : ""}<th>Best found at iteration</th><th>Computation time</th><th>Map</th></tr>
    ${r.results.map((x, i) => `<tr class="${many && x.length <= best + 1e-9 ? "best" : ""}"><td><span style="color:${CFG_COLOR[x.key]}">■</span> ${esc(x.name)}</td><td>${fmt(x.length)}</td>${many ? `<td>${x.key === "aco" ? "baseline" : Math.abs(x.vs_std_pct) < 0.05 ? "same" : `${fmt(Math.abs(x.vs_std_pct))}% ${x.vs_std_pct > 0 ? "shorter" : "longer"}`}</td>` : ""}<td>${x.stable_iter + 1}</td><td>${fmt(x.ms / 1000, 2)} s</td>
      <td><button class="show-tour" data-i="${i}">${i === sel ? "shown" : "show"}</button></td></tr>`).join("")}</table>
    <p class="note">The map shows <b>${esc(route.name)}</b> on ${r.n_nodes} facilities. This is one run with one seed; see <b>Experiment results</b> for averages. Order: ${route.tour_names.map(esc).join(" → ")} → back to start.</p></div>
    <div class="card"><h4>Best tour found so far, per iteration</h4><div class="chartbox"><canvas id="tsp-conv"></canvas></div></div></div>`;
  lineChart($("#tsp-conv"), r.results.map((x) => ({ label: x.name, data: x.history, borderColor: CFG_COLOR[x.key] })), "iteration", "minutes");
  document.querySelectorAll(".show-tour").forEach((b) => (b.onclick = () => renderTSP(+b.dataset.i)));
}

/* ---------------------------------------------------------------- 3 dispatch */
function fillSnapshots() {
  const sizes = [...new Set(W.snapshots.map((s) => s.size))];
  $("#dp-size").innerHTML = sizes.map((s) => `<option>${esc(s)}</option>`).join("");
  const fill = () => { $("#dp-inst").innerHTML = W.snapshots.filter((s) => s.size === $("#dp-size").value).map((s) => `<option value="${s.id}">#${s.rep + 1}${s.split === "tune" ? " (tuning)" : ""}</option>`).join(""); };
  $("#dp-size").onchange = fill; fill();
}
async function runDispatch() {
  const body = { ...params(), snapshot_id: +$("#dp-inst").value, method: $("#dp-method").value };
  const r = await busy("Solving the snapshot…", () => api("/api/dispatch", body));
  if (!r) return;
  clearMap(); clearCharts();
  drawFacilities(layer("fac"));
  const g = layer("plan"), pts = [];
  const ambColor = {};
  r.ambulances.forEach((a, i) => { ambColor[a.id] = [C.teal, C.amber, C.navy, "#8e44ad", "#2e86c1", "#c0392b", "#16a085", "#7f8c8d"][i % 8]; });
  r.routes.forEach((rt) => { L.polyline(rt.path, { color: ambColor[rt.amb], weight: 4, opacity: 0.8 }).bindTooltip(`${esc(rt.amb)} → ${esc(rt.call)}`).addTo(g); pts.push(...rt.path); });
  r.ambulances.forEach((a) => { L.marker([a.lat, a.lon], { icon: ambIcon(a.ready > 0 ? C.grey : ambColor[a.id], a.id) })
    .bindTooltip(`<b>${esc(a.id)}</b> at ${esc(a.name)}<br>${a.ready > 0 ? `busy, free in ${fmt(a.ready)} min` : "free now"}`).addTo(g); pts.push([a.lat, a.lon]); });
  r.calls.forEach((c) => { L.circleMarker([c.lat, c.lon], { radius: 8, color: "#fff", weight: 2, fillColor: URG[c.urgency], fillOpacity: 1 })
    .bindTooltip(`<b>${esc(c.id)}</b> ${esc(c.urgency)} (w=${c.w})<br>waiting ${fmt(c.wait)} min`, { permanent: false }).addTo(g); pts.push([c.lat, c.lon]); });
  fitTo(pts);
  const best = Math.min(...r.results.map((x) => x.cost));
  const plan = r.results.find((x) => x.name === r.best_name).plan;
  $("#output").innerHTML = `<h3>Snapshot ${esc(r.snapshot.size)} #${r.snapshot.rep + 1}: ${r.results.length > 1 ? `lowest cost ${fmt(best)} by ${esc(r.results.filter((x) => x.cost <= best + 1e-6).map((x) => x.name).join(" and "))}` : `${esc(r.best_name)}, cost ${fmt(best)}`}${r.optimum !== null ? `, true optimum ${fmt(r.optimum)}` : ""}</h3>
    <div class="grid2"><div class="card"><table><tr><th>Method</th><th>Cost (weight × min)</th>${r.optimum !== null ? "<th>Gap to optimum</th>" : ""}<th>Best found at iteration</th><th>Computation time</th></tr>
    ${r.results.map((x) => `<tr class="${r.results.length > 1 && x.cost <= best + 1e-6 ? "best" : ""}"><td><span style="color:${CFG_COLOR[x.key]}">■</span> ${esc(x.name)}</td><td>${fmt(x.cost)}</td>${r.optimum !== null ? `<td>${fmt(x.gap_pct, 2)}%</td>` : ""}<td>${x.stable_iter + 1}</td><td>${fmt(x.ms / 1000, 2)} s</td></tr>`).join("")}</table>
    <h4 style="margin-top:12px">Plan shown on the map (${esc(r.best_name)})</h4>
    ${Object.entries(plan).map(([a, seq]) => `<div><b style="color:${ambColor[a]}">${esc(a)}</b>: ${seq.length ? seq.map((cid) => { const c = r.calls.find((x) => x.id === cid); return `<span class="pill u-${esc(c.urgency)}">${esc(cid)}</span>`; }).join(" → ") : "<i>idle</i>"}</div>`).join("")}
    <p class="note">Grey ambulances are still busy; they join the plan once their ready time has passed. Map lines show each ambulance's next legs on the road network.</p></div>
    <div class="card"><h4>Convergence (best cost so far)</h4><div class="chartbox"><canvas id="dp-conv"></canvas></div></div></div>`;
  const ds = r.results.map((x) => ({ label: x.name, data: x.history, borderColor: CFG_COLOR[x.key] }));
  if (r.optimum !== null) ds.push({ label: "optimum (brute force)", data: r.results[0].history.map(() => r.optimum), borderColor: C.red, borderDash: [5, 4] });
  lineChart($("#dp-conv"), ds, "iteration", "Σ w × response (min)");
}

/* ---------------------------------------------------------------- 4 simulation */
function dayName(d) {
  if (d.scenario !== "peak") return `Normal day ${d.day + 1}`;
  return `${d.level}/day, ${d.split === "tune" ? `tuning day ${(d.day % 500) + 1}` : `day ${(d.day % 1000) + 1}`}`;
}
function fillDays() {
  const groups = {};
  W.days.forEach((d) => { const k = d.scenario === "peak" ? `Peak, about ${d.level} calls/day` : `Normal, about ${d.level} calls/day`; (groups[k] = groups[k] || []).push(d); });
  const first = W.days.find((d) => d.scenario === "peak" && d.split === "test");
  $("#sim-day").innerHTML = Object.entries(groups).map(([k, ds]) => `<optgroup label="${esc(k)}">${ds.map((d) =>
    `<option value="${d.day}" ${first && d.day === first.day ? "selected" : ""}>${esc(dayName(d))} (${d.n} calls)</option>`).join("")}</optgroup>`).join("");
}
let SIM = null;
async function runSim() {
  const pick = $("#sim-method").value;
  const methods = pick === "all" ? Object.keys(SIM_DESC) : [pick];
  const replay = pick === "all" ? $("#sim-replay").value : pick;
  const body = { ...params(), n_iter: +$("#sim-iter").value, day: +$("#sim-day").value, start_hour: +$("#sim-start").value,
    hours: +$("#sim-hours").value, carry: +$("#sim-carry").value, methods, replay_method: replay };
  const r = await busy("Simulating… (re-optimising at every event)", () => api("/api/simulate", body));
  if (!r) return;
  SIM = r; renderSim();
}
function renderSim() {
  const r = SIM; clearMap(); clearCharts();
  drawFacilities(layer("fac"));
  const res = r.results;
  const best = Math.min(...res.map((x) => x.weighted_cost));
  $("#output").innerHTML = `<h3>${esc(r.window.n_calls)} calls between ${hhmm(r.window.start_hour * 60)} and ${hhmm((r.window.start_hour + r.window.hours) * 60)}: ${res.length > 1 ? `lowest weighted cost by ${esc(res.filter((x) => x.weighted_cost <= best + 1e-6).map((x) => x.label).join(" and "))}` : esc(res[0].label)}</h3>
    <div class="grid2"><div class="card"><table><tr><th>Method</th><th>Mean response</th><th>P90 response</th><th>Kritis response</th><th>≤15 min</th><th>Weighted cost</th><th>Time per decision</th></tr>
      ${res.map((x) => `<tr class="${res.length > 1 && x.weighted_cost <= best + 1e-6 ? "best" : ""}"><td><span style="color:${METHOD_COLOR[x.method]}">■</span> ${esc(x.label)}</td><td>${fmt(x.mean_rt)}</td><td>${fmt(x.p90_rt)}</td><td>${fmt(x.mean_rt_kritis)}</td><td>${fmt(x.pct_within_15, 0)}%</td><td>${fmt(x.weighted_cost, 0)}</td><td>${x.method === "nearest" ? "under 1 ms" : `${fmt(x.solve_ms_per_event, 0)} ms`}</td></tr>`).join("")}
    </table><p class="note">Response = minutes from the call until the ambulance arrives. P90 = 9 of 10 calls are faster than this. Weighted cost = Σ urgency weight × response. This is one period and one seed; see <b>Experiment results</b> for averages over many days.</p></div>
    <div class="card"><h4>Response time by method (mean and P90)</h4><div class="chartbox"><canvas id="sim-bar"></canvas></div></div></div>
    <h3 style="margin-top:16px">Decisions step by step: ${esc(res.find((x) => x.method === r.replay_method)?.label || "")}</h3>
    <div class="replay"><button id="rp-prev">◀</button><input type="range" id="rp-slider" min="0" value="0"><button id="rp-next">▶</button><button id="rp-play">Play</button></div>
    <div id="rp-info" class="card evinfo"></div>
    <div id="rp-calc"></div>`;
  barChart($("#sim-bar"), res.map((x) => x.label), [
    { label: "Mean", data: res.map((x) => x.mean_rt), backgroundColor: res.map((x) => METHOD_COLOR[x.method]) },
    { label: "P90", data: res.map((x) => x.p90_rt), backgroundColor: res.map((x) => METHOD_COLOR[x.method] + "88") },
  ], "minutes");
  const rep = res.find((x) => x.method === r.replay_method);
  const log = (rep && rep.log) || [];
  const sl = $("#rp-slider"); sl.max = Math.max(0, log.length - 1);
  const show = (i) => renderEvent(log, i, rep);
  sl.oninput = () => show(+sl.value);
  $("#rp-prev").onclick = () => { sl.value = Math.max(0, +sl.value - 1); show(+sl.value); };
  $("#rp-next").onclick = () => { sl.value = Math.min(+sl.max, +sl.value + 1); show(+sl.value); };
  let timer = null;
  $("#rp-play").onclick = () => {
    if (timer) { clearInterval(timer); timer = null; $("#rp-play").textContent = "Play"; return; }
    $("#rp-play").textContent = "Pause";
    timer = setInterval(() => { if (+sl.value >= +sl.max) { clearInterval(timer); timer = null; $("#rp-play").textContent = "Play"; return; } sl.value = +sl.value + 1; show(+sl.value); }, 900);
  };
  const all = r.calls.map((c) => c.ll).concat(W.bases.map((b) => [b.lat, b.lon]));
  fitTo(all);
  if (log.length) show(0);
}
function renderEvent(log, i, rep) {
  const ev = log[i]; const g = layer("event"); g.clearLayers();
  const startMin = SIM.window.start_hour * 60;
  const callById = Object.fromEntries(SIM.calls.map((c) => [c.id, c]));
  const served = new Set(ev.dispatch.map((d) => d.call));
  ev.queue.forEach((cid) => { const c = callById[cid]; if (!c) return;
    L.circleMarker(c.ll, { radius: served.has(cid) ? 9 : 7, color: served.has(cid) ? C.navy : "#fff", weight: 2, fillColor: URG[c.urgency], fillOpacity: 1 })
      .bindTooltip(`<b>${esc(cid)}</b> ${esc(c.urgency)}<br>called ${hhmm(startMin + c.t)} · waiting ${fmt(ev.t - c.t)} min`).addTo(g); });
  ev.dispatch.forEach((d) => L.polyline(d.path, { color: C.amber, weight: 5, opacity: 0.9 }).bindTooltip(`${esc(d.amb)} → ${esc(d.call)}: arrives in ${fmt(d.arrive - ev.t)} min`).addTo(g));
  ev.ambulances.forEach((a) => L.marker(a.ll, { icon: ambIcon(a.free ? C.teal : C.grey, a.id) })
    .bindTooltip(`<b>${esc(a.id)}</b> ${a.free ? "free" : `busy until ${hhmm(startMin + a.ready)}`}`).addTo(g));
  const nFree = ev.ambulances.filter((a) => a.free).length;
  $("#rp-info").innerHTML = `<span class="t">Event ${i + 1}/${log.length} · ${hhmm(startMin + ev.t)}</span>
    &nbsp; ${nFree} of ${ev.ambulances.length} ambulances free · queue ${ev.queue.length} · solve ${fmt(ev.solve_ms, 0)} ms<br>
    Waiting: ${ev.queue.map((cid) => `<span class="pill u-${esc(callById[cid]?.urgency)}">${esc(cid)}</span>`).join(" ") || "–"}<br>
    Dispatched now: ${ev.dispatch.map((d) => `<b>${esc(d.amb)}</b> → ${esc(d.call)} (response ${fmt(d.response)} min)`).join(", ") || "<i>none: no free ambulance, or the plan waits for a better-placed one</i>"}`;
  renderCalc(ev, callById, startMin);
}

/* the numbers behind the decision at one event */
const ACTION = { now: "Dispatch now", later: "Planned, can still change" };
function renderCalc(ev, callById, startMin, showAll = false) {
  const k = ev.calc, box = $("#rp-calc");
  if (!k) { box.innerHTML = ""; return; }
  const pill = (id) => `<span class="pill u-${esc(callById[id]?.urgency)}">${esc(id)}</span>`;
  if (k.kind === "nearest") {
    box.innerHTML = `<div class="card step"><h4>How this decision was made</h4>
      <p class="note">Calls are handled from most urgent to least urgent, oldest first. Each takes the free ambulance with the shortest travel time, which is then no longer available for the next call.</p>
      <div class="scroll"><table><tr><th>Order and call</th><th>Weight</th><th>Waited (min)</th><th>Free ambulances (travel, min)</th><th>Decision</th></tr>
      ${k.rows.map((x, i) => `<tr class="${x.chosen ? "now" : ""}"><td>${i + 1}. ${pill(x.call)}</td><td>${x.w}</td><td>${fmt(x.wait)}</td>
        <td>${x.options.map((o) => (o.amb === x.chosen ? `<b>${esc(o.amb)} ${fmt(o.travel)}</b>` : `${esc(o.amb)} ${fmt(o.travel)}`)).join(", ") || "none free"}</td>
        <td>${x.chosen ? `Send ${esc(x.chosen)}` : "Keep waiting"}</td></tr>`).join("")}</table></div></div>`;
    return;
  }
  const first = {}; k.plan.forEach((l) => { if (!(l.amb in first)) first[l.amb] = l; });
  const inPlan = (x) => first[x.amb] && first[x.amb].call === x.call;
  const sorted = [...k.pairs].sort((x, y) => y.prob - x.prob);
  const rows = showAll ? sorted : sorted.filter((x, i) => i < 10 || inPlan(x));
  box.innerHTML = `<div class="card step"><h4>Step 1: score every ambulance and call pair</h4>
      <p class="note"><b>η (heuristic)</b> = weight ÷ (ready in + travel + 1): higher when the call is urgent and quick to reach. <b>τ (pheromone)</b> starts at the first value and grows for pairs used in low-cost plans. <b>Probability</b> combines the final τ and η, without noise: how likely an ant would pick this pair first.</p>
      <div class="scroll"><table><tr><th>Pair</th><th>Weight</th><th>Ready in (min)</th><th>Travel (min)</th><th>Response (min)</th><th>η</th><th>τ start → end</th><th>Probability</th><th>In best plan</th></tr>
      ${rows.map((x) => { const l = inPlan(x) ? first[x.amb] : null;
        return `<tr class="${l && l.now ? "now" : ""}"><td><b>${esc(x.amb)}</b> → ${pill(x.call)}</td><td>${x.w}</td><td>${fmt(x.ready_in)}</td><td>${fmt(x.travel)}</td><td>${fmt(x.response)}</td><td>${fmt(x.eta, 3)}</td><td>${fmt(x.tau_start, 4)} → ${fmt(x.tau_end, 4)}</td><td>${fmt(x.prob * 100)}%</td><td>${l ? (l.now ? ACTION.now : "Yes, first job later") : "–"}</td></tr>`; }).join("")}</table></div>
      ${sorted.length > rows.length || showAll ? `<button class="linkbtn" id="calc-all">${showAll ? "Show fewer pairs" : `Show all ${sorted.length} pairs`}</button>` : ""}</div>
    <div class="card step"><h4>Step 2: keep the lowest-cost full plan</h4>
      <p class="note">Every ant builds a complete plan for all waiting calls. The cheapest plan found by any ant is used, so the pair with the highest probability is not always the one sent. Only the first job of an ambulance that is free now is carried out (highlighted).</p>
      <div class="scroll"><table><tr><th>Job</th><th>Starts</th><th>Travel (min)</th><th>Arrives</th><th>Response (min)</th><th>Weight</th><th>Cost = weight × response</th><th>Action</th></tr>
      ${k.plan.map((l) => `<tr class="${l.now ? "now" : ""}"><td><b>${esc(l.amb)}</b> → ${pill(l.call)}</td><td>${hhmm(startMin + l.start)}</td><td>${fmt(l.travel)}</td><td>${hhmm(startMin + l.arrive)}</td><td>${fmt(l.response)}</td><td>${l.w}</td><td>${fmt(l.cost)}</td><td>${l.now ? ACTION.now : ACTION.later}</td></tr>`).join("")}
      <tr><td><b>Total plan cost</b></td><td colspan="5"></td><td><b>${fmt(k.plan_cost)}</b></td><td></td></tr></table></div></div>`;
  const b = $("#calc-all"); if (b) b.onclick = () => renderCalc(ev, callById, startMin, !showAll);
}

/* ---------------------------------------------------------------- 5 results */
const EXP = {
  E1_gamma: ["E1 · Choosing the optimal γ", "Tries γ = 1, 5 and 10 on tuning data that is not used in any comparison below. Relative cost below 1 is better than the average of the three. The lowest one becomes the “optimal γ” for that problem."],
  E2_tsp: ["E2 · TSP routing", "Tour length in minutes over 30 seeds. Lower is better. In the “Lower than ACO” column, a negative value means worse than ACO."],
  E3_dispatch: ["E3 · Static dispatch snapshots", "Weighted response cost over 30 different snapshots per size, using the median of 5 seeds for each. Gap to optimum is only available for 3×5, where brute force is possible."],
  E4_budget: ["E4 · Iteration budget", "The same methods with fewer or more iterations (T). Shows which method is better when there is little time to compute."],
  E5_dynamic: ["E5 · Dynamic dispatch (main experiment)", "Average over 30 full days per demand level, using the median of 5 seeds for each day. Weighted cost = Σ urgency weight × response time. Response times are in minutes."],
  E6_time: ["E6 · Computation time", "Median time for one solution or one decision, measured with nothing else from the experiments running. Brute force on larger sizes is estimated from the 3×5 speed."],
};
const TEST_NOTE = {
  E2_tsp: "Mann-Whitney U test, two-sided, Holm-corrected. Each value comes from a separate seed.",
  E3_dispatch: "Wilcoxon signed-rank test, two-sided, paired by snapshot, Holm-corrected within each size.",
  E5_dynamic: "Wilcoxon signed-rank test on weighted cost, two-sided, paired by day. “Main” compares the proposed method with standard ACO; “secondary” compares it with the others. Holm correction is applied within each group.",
};
const COL = { problem: "Problem", gamma: "γ", mean_cost: "Mean cost", relative_cost: "Relative cost", chosen: "Chosen", config: "Method", method: "Method", size: "Size", level: "Calls/day",
  mean_tour_min: "Mean tour (min)", best_tour_min: "Best tour (min)", std: "Std. dev.", stable_iter: "Best found at iteration", reduction_vs_aco_pct: "Lower than ACO (%)", gap_to_optimum_pct: "Gap to optimum (%)",
  T: "Iterations", weighted_cost: "Weighted cost", mean_rt: "Mean response", p90_rt: "P90 response", kritis_rt: "Kritis response", pct_within_15: "Within 15 min (%)", reduction_vs_nearest_pct: "Lower than nearest (%)",
  median_ms: "Time", note: "Note", time_vs_aco_pct: "Extra time vs ACO (%)" };
const niceName = (v) => String(v ?? "–").replace("ER-ACO best g=", "ER-ACO optimal γ = ").replace("ER-ACO g=1", "ER-ACO γ = 1").replace(/^tsp$/, "TSP").replace(/^dispatch$/, "Static dispatch").replace(/^dynamic$/, "Dynamic dispatch");
function niceTime(ms) {
  if (ms < 1000) return `${fmt(ms, ms < 10 ? 1 : 0)} ms`;
  const s = ms / 1000, y = s / 31557600;
  if (s < 120) return `${fmt(s)} s`;
  if (s < 172800) return `${fmt(s / 3600)} hours`;
  if (y < 1) return `${fmt(s / 86400, 0)} days`;
  return y < 1e6 ? `${Math.round(y).toLocaleString("en-US")} years` : `${y.toExponential(0).replace("e+", " × 10^")} years`;
}
function cell(col, v) {
  if (v === null || v === undefined || v === "") return "–";
  if (col === "median_ms") return niceTime(v);
  if (["level", "gamma", "T"].includes(col)) return esc(v);
  if (col === "relative_cost") return fmt(v, 4);
  return typeof v === "number" ? fmt(v, 2).replace(/^-0\.00$/, "0.00") : esc(niceName(v));
}
const pfmt = (p) => (p < 0.001 ? "< 0.001" : fmt(p, 3));
function testTable(key, rows) {
  if (!rows.length) return "";
  const group = key === "E3_dispatch" ? "Size" : key === "E5_dynamic" ? "Group" : null, lv = "level" in rows[0], paired = "wins" in rows[0];
  const verdict = (x) => { const A = esc(niceName(x.A)), B = esc(niceName(x.B));
    return x.result === "A better" ? `<span class="sig">${A} is better</span>` : x.result === "B better" ? `<span class="worse">${B} is better</span>` : "No significant difference"; };
  return `<h4 style="margin-top:14px">Statistical test</h4><p class="note">${TEST_NOTE[key] || ""}</p>
    <div class="scroll"><table><tr>${group ? `<th>${group}</th>` : ""}${lv ? "<th>Calls/day</th>" : ""}<th>A vs B</th>${paired ? "<th>A wins / ties / loses</th>" : "<th>Runs each</th>"}<th>A lower by (%)</th><th>Effect</th><th>p (Holm)</th><th>Result</th></tr>
    ${rows.map((x) => `<tr>${group ? `<td>${esc(x.family)}</td>` : ""}${lv ? `<td>${esc(x.level)}</td>` : ""}<td>${esc(niceName(x.A))} vs ${esc(niceName(x.B))}</td><td>${paired ? `${x.wins} / ${x.ties} / ${x.losses}` : x.n}</td><td>${cell("", x.mean_reduction_pct)}</td><td>${cell("", x.effect)}</td><td>${pfmt(x.p_holm)}</td><td>${verdict(x)}</td></tr>`).join("")}</table></div>`;
}
async function runResults() {
  clearMap(); clearCharts(); drawFacilities(layer("fac"));
  const r = await busy("Loading results…", () => api("/api/results"));
  if (!r) return;
  const E = r.experiments, names = Object.keys(E);
  if (!names.length) { $("#output").innerHTML = `<h3>No results yet</h3><p>Run <code>python scripts/run_experiments.py</code>, then press <b>Refresh results</b>.</p>`; return; }
  // main experiment first
  names.sort((x, y) => (y === "E5_dynamic") - (x === "E5_dynamic") || x.localeCompare(y));
  $("#output").innerHTML = names.map((n) => { const rows = E[n].summary, cols = Object.keys(rows[0] || {}), [title, desc] = EXP[n] || [n, ""];
    return `<div class="card resblock"><h4>${esc(title)}</h4><p class="note">${esc(desc)}</p>
      <div class="scroll"><table><tr>${cols.map((c) => `<th>${esc(COL[c] || c)}</th>`).join("")}</tr>
      ${rows.map((row) => `<tr class="${row.chosen === "best" ? "best" : ""}">${cols.map((c) => `<td>${cell(c, row[c])}</td>`).join("")}</tr>`).join("")}</table></div>
      ${testTable(n, E[n].tests)}</div>`; }).join("");
}

/* ---------------------------------------------------------------- tabs / boot */
const RENDER = { overview: renderOverview, tsp: () => (tspRes ? renderTSP(tspRes.results.length - 1) : (clearMap(), clearCharts(), drawFacilities(layer("fac")), $("#output").innerHTML = "<p class='note'>Choose a method, then press <b>Run TSP</b>.</p>")),
  dispatch: () => { clearMap(); clearCharts(); drawFacilities(layer("fac")); $("#output").innerHTML = "<p class='note'>Choose a method and a snapshot, then press <b>Solve snapshot</b>.</p>"; },
  sim: () => (SIM ? renderSim() : (clearMap(), clearCharts(), drawFacilities(layer("fac")), $("#output").innerHTML = "<p class='note'>Choose a method and a day, then press <b>Run simulation</b>. Busier days have more waiting calls, so the methods differ more.</p>")),
  results: runResults };
const GAMMA_KEY = { tsp: "tsp", dispatch: "dispatch", sim: "dynamic" };
let TAB = "overview";
function updateMethodUI() {
  [["#tsp-method", "#tsp-mdesc"], ["#dp-method", "#dp-mdesc"]].forEach(([s, d]) => { const v = $(s).value;
    $(d).innerHTML = v === "all" ? Object.values(STATIC_DESC).map((x) => `<div>${x}</div>`).join("") : STATIC_DESC[v]; });
  const m = $("#sim-method").value;
  $("#sim-mdesc").innerHTML = m === "all" ? Object.values(SIM_DESC).map((x) => `<div>${x}</div>`).join("") : SIM_DESC[m];
  $("#sim-replay-row").classList.toggle("hidden", m !== "all");
  const uses = { tsp: ["all", "best"].includes($("#tsp-method").value), dispatch: ["all", "best"].includes($("#dp-method").value), sim: ["all", "cold", "warm_er"].includes(m) }[TAB];
  $("#gamma-row").classList.toggle("hidden", !uses); $("#gamma-note").classList.toggle("hidden", !uses);
}
function setGamma() {
  const g = W.best_gamma[GAMMA_KEY[TAB]];
  if (g) $("#p-gamma").value = g;
  $("#gamma-note").textContent = g ? `Experiment E1 chose γ = ${g} for this problem. You can try another value.` : "Default value. Experiment E1 has not chosen the optimal γ yet.";
}
function switchTab(t) {
  TAB = t; if (GAMMA_KEY[t]) setGamma();
  $("#iter-row").classList.toggle("hidden", t === "sim");
  updateMethodUI();
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === t));
  document.querySelectorAll("[data-panel]").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== t));
  $("#params").classList.toggle("hidden", t === "overview" || t === "results");
  RENDER[t]();
  setTimeout(() => map.invalidateSize(), 50);
}
(async function boot() {
  initMap();
  W = await api("/api/world");
  $("#source").innerHTML = `${esc(W.meta.source)}<br>${W.stats.matrix_size} × ${W.stats.matrix_size} travel-time matrix`;
  fillSnapshots(); fillDays();
  const opts = Object.keys(SIM_DESC).map((k) => `<option value="${k}" ${k === "warm_er" ? "selected" : ""}>${esc(W.labels[k])}${k === "warm_er" ? " (proposed)" : ""}</option>`).join("");
  $("#sim-replay").innerHTML = opts;
  $("#sim-method").innerHTML = `<option value="all">Compare all five</option>` + opts.replace(" selected", "");
  ["#tsp-method", "#dp-method", "#sim-method"].forEach((q) => ($(q).onchange = updateMethodUI));
  document.querySelectorAll("#tabs button").forEach((b) => (b.onclick = () => switchTab(b.dataset.tab)));
  $("#tsp-run").onclick = runTSP; $("#dp-run").onclick = runDispatch; $("#sim-run").onclick = runSim; $("#res-run").onclick = runResults;
  switchTab("overview");
})();
