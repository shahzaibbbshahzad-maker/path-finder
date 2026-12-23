import heapq
import json
import math
import time

import firebase_admin
from firebase_admin import credentials, firestore
import osmnx as ox
ox.settings.overpass_url = "https://overpass.private.coffee/api"
ox.settings.requests_timeout = 180
import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(page_title="Path Finder Visualizer", layout="wide")


@st.cache_resource
def init_firebase():
    if not firebase_admin._apps:
        cred = credentials.Certificate(json.loads(st.secrets["firebase"]["json"]))
        firebase_admin.initialize_app(cred)
    return firestore.client()


db = init_firebase()

PLACES = {
    "dha phase 6": (31.5104, 74.3436),
    "Gaddafi Stadium": (31.5133, 74.3330),
    "Packages Mall": (31.4710, 74.3563),
    "Lahore Railway Station": (31.5775, 74.3358),
    "Anarkali Bazaar": (31.5663, 74.3112),
    "Lahore Fort": (31.5888, 74.3147),
    "Badshahi Mosque": (31.5883, 74.3100),
    "Minar-e-Pakistan": (31.5925, 74.3095),
    "Model Town": (31.4829, 74.3234),
    "Lahore Airport": (31.5216, 74.4036),
}

COLORS = {"Dijkstra": "#38bdf8", "A*": "#fb923c"}


@st.cache_resource(show_spinner="Lahore ka road network load ho raha hai (pehli baar 1-3 minute)...")
def load_graph():
    G = ox.graph_from_point((31.54, 74.33), dist=8000, network_type="drive")
    G = ox.truncate.largest_component(G, strongly=True)
    return G


def coords(G, node):
    return (G.nodes[node]["y"], G.nodes[node]["x"])


def heuristic(G, a, b):
    lat1, lon1 = coords(G, a)
    lat2, lon2 = coords(G, b)
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 0.9 * 6371000 * math.hypot(x, y)


def find_path(G, start, end, algo):
    inf = float("inf")
    pq = [(0.0, 0.0, start)]
    dist = {start: 0.0}
    prev = {}
    seen = set()
    order = []

    while pq:
        f, g, node = heapq.heappop(pq)
        if g > dist.get(node, inf):
            continue
        if node not in seen:
            seen.add(node)
            order.append(node)
        if node == end:
            break
        for nb, edges in G[node].items():
            w = min(d.get("length", 1.0) for d in edges.values())
            ng = g + w
            if ng < dist.get(nb, inf):
                dist[nb] = ng
                prev[nb] = node
                h = heuristic(G, nb, end) if algo == "A*" else 0.0
                heapq.heappush(pq, (ng + h, ng, nb))

    if end not in dist:
        return [], order, None
    path, cur = [end], end
    while cur != start:
        cur = prev[cur]
        path.append(cur)
    path.reverse()
    return path, order, dist[end]


def run_algo(G, s, t, algo):
    t0 = time.time()
    path, order, total = find_path(G, s, t, algo)
    ms = (time.time() - t0) * 1000
    step = max(1, len(order) // 3000)
    visited = [[round(c[0], 5), round(c[1], 5)] for c in (coords(G, n) for n in order[::step])]
    pts = [[round(c[0], 5), round(c[1], 5)] for c in (coords(G, n) for n in path)]
    return {
        "name": algo, "color": COLORS[algo], "visited": visited, "step": step,
        "nvis": len(order), "path": pts, "dist": total, "ms": ms,
    }


def save_to_cloud(start_name, end_name, algos):
    # Dono algorithms ka result Firestore mein save karo
    try:
        db.collection("routes").add({
            "start": start_name,
            "end": end_name,
            "dijkstra_nodes": algos[0]["nvis"],
            "dijkstra_ms": round(algos[0]["ms"], 1),
            "astar_nodes": algos[1]["nvis"],
            "astar_ms": round(algos[1]["ms"], 1),
            "distance_km": round(algos[0]["dist"] / 1000, 2),
            "time": firestore.SERVER_TIMESTAMP,
        })
        return True
    except Exception as e:
        st.sidebar.error("Cloud save nahi hua: " + str(e))
        return False


def load_history():
    docs = (
        db.collection("routes")
        .order_by("time", direction=firestore.Query.DESCENDING)
        .limit(10)
        .stream()
    )
    rows = []
    for d in docs:
        r = d.to_dict()
        rows.append({
            "From": r.get("start"),
            "To": r.get("end"),
            "KM": r.get("distance_km"),
            "Dijkstra nodes": r.get("dijkstra_nodes"),
            "A* nodes": r.get("astar_nodes"),
        })
    return rows


HTML = """
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
 body{margin:0;background:#0b0f1a;color:#e5e7eb;font-family:Segoe UI,Arial,sans-serif}
 .top{display:flex;align-items:center;gap:16px;padding:10px 6px}
 .top h1{font-size:22px;margin:0}
 .sub{color:#94a3b8;flex:1}
 button{background:#7c3aed;color:#fff;border:0;border-radius:8px;padding:8px 16px;font-size:14px;cursor:pointer}
 .grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
 .card{background:#111827;border:1px solid #1f2937;border-radius:12px;padding:10px}
 .hd{font-size:20px;font-weight:700;margin-bottom:4px}
 .stats{display:flex;gap:18px;font-size:14px;color:#cbd5e1;margin-bottom:8px}
 .stats b{color:#fff}
 .map{height:520px;border-radius:10px}
 #win{margin-top:10px;font-size:18px;text-align:center;color:#facc15;min-height:26px}
</style>
<div class="top"><h1>Path Finder Visualizer</h1><div class="sub" id="sub"></div>
<button id="go">Replay Race</button></div>
<div class="grid">
 <div class="card"><div class="hd" style="color:#38bdf8">Dijkstra</div>
  <div class="stats"><​span>Nodes: <b id="n0">0</b><​/span><​span>Distance: <b id="d0">-</b><​/span><​span>Compute: <b id="t0">-</b><​/span></div>
  <div id="m0" class="map"></div></div>
 <div class="card"><div class="hd" style="color:#fb923c">A*</div>
  <div class="stats"><​span>Nodes: <b id="n1">0</b><​/span><​span>Distance: <b id="d1">-</b><​/span><​span>Compute: <b id="t1">-</b><​/span></div>
  <div id="m1" class="map"></div></div>
</div>
<div id="win"></div>
<script>
const D = _DATA_;
document.getElementById('sub').textContent = D.sn + '  ->  ' + D.en;
const RATE = Math.max(...D.algos.map(a => a.nvis)) / 9;

const S = D.algos.map((a, k) => {
  const map = L.map('m' + k, {preferCanvas: true});
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    {attribution: '&copy; OpenStreetMap &copy; CARTO', maxZoom: 19}).addTo(map);
  map.createPane('top'); map.getPane('top').style.zIndex = 650;
  map.fitBounds(L.latLngBounds([D.start, D.end]).pad(0.5));
  const layer = L.layerGroup().addTo(map);
  const top = L.layerGroup().addTo(map);
  document.getElementById('d' + k).textContent = (a.dist / 1000).toFixed(2) + ' km';
  document.getElementById('t' + k).textContent = a.ms.toFixed(0) + ' ms';
  return {a: a, k: k, map: map, layer: layer, top: top, i: 0, done: false};
});

function reset(s) {
  s.layer.clearLayers(); s.top.clearLayers(); s.i = 0; s.done = false;
  document.getElementById('n' + s.k).textContent = '0';
  s.map.fitBounds(L.latLngBounds([D.start, D.end]).pad(0.5));
  L.circleMarker(D.start, {pane: 'top', radius: 8, color: '#fff', weight: 2, fillColor: '#22c55e', fillOpacity: 1}).addTo(s.top);
  L.circleMarker(D.end, {pane: 'top', radius: 8, color: '#fff', weight: 2, fillColor: '#ef4444', fillOpacity: 1}).addTo(s.top);
}

function finish(s) {
  while (s.i < s.a.visited.length) {
    L.circleMarker(s.a.visited[s.i], {radius: 2, stroke: false, fillColor: s.a.color, fillOpacity: 0.75}).addTo(s.layer);
    s.i++;
  }
  L.polyline(s.a.path, {pane: 'top', color: '#ffffff', weight: 12, opacity: 0.18}).addTo(s.top);
  const line = L.polyline(s.a.path, {pane: 'top', color: '#facc15', weight: 5, opacity: 1}).addTo(s.top);
  s.map.fitBounds(line.getBounds().pad(0.25));
}

function announce() {
  const d = D.algos[0], a = D.algos[1];
  const less = (1 - a.nvis / d.nvis) * 100;
  document.getElementById('win').textContent =
    'Winner: A* - Dijkstra se ' + less.toFixed(0) + '% kam nodes dekhe (' + a.nvis.toLocaleString() + ' vs ' + d.nvis.toLocaleString() + ')';
}

let token = 0;
function run() {
  token++; const my = token;
  S.forEach(reset);
  document.getElementById('win').textContent = '';
  const t0 = performance.now();
  function frame(now) {
    if (my !== token) return;
    const el = (now - t0) / 1000;
    let alive = false;
    S.forEach(s => {
      if (s.done) return;
      const real = Math.min(s.a.nvis, Math.floor(el * RATE));
      const target = Math.min(s.a.visited.length, Math.floor(real / s.a.step));
      while (s.i < target) {
        L.circleMarker(s.a.visited[s.i], {radius: 2, stroke: false, fillColor: s.a.color, fillOpacity: 0.75}).addTo(s.layer);
        s.i++;
      }
      document.getElementById('n' + s.k).textContent = real.toLocaleString();
      if (real >= s.a.nvis) { s.done = true; finish(s); } else { alive = true; }
    });
    if (alive) { requestAnimationFrame(frame); } else { announce(); }
  }
  requestAnimationFrame(frame);
}
document.getElementById('go').onclick = run;
setTimeout(run, 600);
</script>
"""

st.title("Path Finder Visualizer")
st.caption("Data Structures: Graph + Priority Queue  |  Algorithms: Dijkstra vs A*  |  Cloud: Firebase Firestore")

G = load_graph()

with st.sidebar:
    st.header("Controls")
    names = list(PLACES.keys())
    start_name = st.selectbox("Start", names, index=0)
    end_name = st.selectbox("Destination", names, index=3)
    run = st.button("Start Race", type="primary")

if run:
    if start_name == end_name:
        st.session_state.pop("data", None)
        st.warning("Start aur Destination alag chuniye.")
    else:
        s = ox.distance.nearest_nodes(G, PLACES[start_name][1], PLACES[start_name][0])
        t = ox.distance.nearest_nodes(G, PLACES[end_name][1], PLACES[end_name][0])
        algos = [run_algo(G, s, t, "Dijkstra"), run_algo(G, s, t, "A*")]
        if not algos[0]["path"]:
            st.session_state.pop("data", None)
            st.error("Koi raasta nahi mila.")
        else:
            st.session_state["data"] = {
                "sn": start_name, "en": end_name,
                "start": list(coords(G, s)), "end": list(coords(G, t)),
                "algos": algos,
            }
            if save_to_cloud(start_name, end_name, algos):
                st.sidebar.success("Result cloud (Firestore) par save ho gaya")

data = st.session_state.get("data")
if data is None:
    st.info("Left side se Start aur Destination chuniye, phir Start Race dabaiye.")
else:
    components.html(HTML.replace("_DATA_", json.dumps(data)), height=760, scrolling=False)

st.subheader("Search History (Cloud se)")
try:
    history = load_history()
    if history:
        st.table(history)
    else:
        st.write("Abhi koi history nahi.")
except Exception as e:
    st.write("History load nahi hui: " + str(e))
