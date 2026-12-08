/*
 * Frontline Suite - Tactical Operations Center (TOC) web map.
 *
 * The map uses Leaflet's CRS.Simple: no globe, no latitude/longitude, just a
 * flat sheet where one map unit is one game metre. A point the game calls
 * [x, y] is given to Leaflet as [y, x] (Leaflet always wants "up" first).
 *
 * Every 5 seconds the page asks the backend for the intelligence picture
 * and redraws: suspected AOs, the FLOT, hot zones and sector flags.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import L from "leaflet";
import {
  CircleMarker,
  ImageOverlay,
  MapContainer,
  Marker,
  Polygon,
  Polyline,
  Popup,
  Tooltip,
  useMap,
  useMapEvents,
} from "react-leaflet";

const API = import.meta.env.VITE_API_BASE || "";
const COLORS = { BLUFOR: "#1f6fd6", OPFOR: "#d62a2a", INDEP: "#2e9b47" };
const LAYERS = [
  ["terrain", "Terrain"],
  ["grid", "1 km grid"],
  ["aos", "Suspected AOs"],
  ["flot", "FLOT"],
  ["hot", "Hot zones"],
  ["sectors", "Sectors"],
];

// ---- small helpers ---------------------------------------------------------
const ll = ([x, y]) => [y, x];
const pad = (n, width) => String(Math.max(0, Math.floor(n))).padStart(width, "0");
const toGrid = (x, y) => `${pad((x / 10) % 10000, 4)} ${pad((y / 10) % 10000, 4)}`;

/** Shift a line sideways by d map units (positive = to its left). */
function offsetLine(coords, d) {
  const n = coords.length;
  if (n < 2) return coords;
  const closed = coords[0][0] === coords[n - 1][0] && coords[0][1] === coords[n - 1][1];
  const dir = (a, b) => {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    return [dx / len, dy / len];
  };
  return coords.map((p, i) => {
    let prev = i > 0 ? dir(coords[i - 1], p) : closed ? dir(coords[n - 2], coords[0]) : null;
    let next = i < n - 1 ? dir(p, coords[i + 1]) : closed ? dir(coords[0], coords[1]) : null;
    prev = prev || next;
    next = next || prev;
    const n1 = [-prev[1], prev[0]];
    const n2 = [-next[1], next[0]];
    let mx = n1[0] + n2[0];
    let my = n1[1] + n2[1];
    const len = Math.hypot(mx, my);
    if (len < 1e-6) [mx, my] = n1;
    else [mx, my] = [mx / len, my / len];
    const k = d / Math.max(mx * n1[0] + my * n1[1], 0.35);
    return [p[0] + mx * k, p[1] + my * k];
  });
}

async function getJson(path) {
  const res = await fetch(`${API}${path}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ---- map pieces --------------------------------------------------------------
function FitWorld({ size }) {
  const map = useMap();
  useEffect(() => {
    map.setMaxBounds([
      [-size * 0.25, -size * 0.25],
      [size * 1.25, size * 1.25],
    ]);
    map.fitBounds([
      [0, 0],
      [size, size],
    ]);
  }, [map, size]);
  return null;
}

/** Cursor grid read-out. Lives inside the map so mouse moves do not re-render the page. */
function CursorReadout({ size, onZoom, onPick }) {
  const [pos, setPos] = useState(null);
  const map = useMapEvents({
    mousemove: (e) => setPos([e.latlng.lng, e.latlng.lat]),
    mouseout: () => setPos(null),
    zoomend: () => onZoom(map.getZoom()),
    click: (e) => onPick([e.latlng.lng, e.latlng.lat]),
  });
  useEffect(() => onZoom(map.getZoom()), [map, onZoom]);
  const inside = pos && pos[0] >= 0 && pos[1] >= 0 && pos[0] <= size && pos[1] <= size;
  return (
    <div className="leaflet-bottom leaflet-left">
      <div className="leaflet-control readout">
        {inside ? (
          <>
            <b>GRID {toGrid(pos[0], pos[1])}</b>
            <span>click for S-2 assessment</span>
          </>
        ) : (
          <span>move the cursor over the map</span>
        )}
      </div>
    </div>
  );
}

function GridLayer({ size }) {
  const { lines, labels } = useMemo(() => {
    const lines = [];
    const labels = [];
    const kmCount = Math.floor(size / 1000);
    const labelStep = kmCount > 20 ? 2 : 1;
    for (let km = 0; km <= kmCount; km += 1) {
      const v = km * 1000;
      const major = km % 5 === 0;
      lines.push({ key: `v${km}`, major, pts: [[0, v], [size, v]] });
      lines.push({ key: `h${km}`, major, pts: [[v, 0], [v, size]] });
      if (km % labelStep === 0) {
        const text = pad(km % 100, 2);
        // anchor = which point of the little label box sits on the map edge
        labels.push({ key: `lx${km}`, at: [0, v], anchor: [12, -4], text });
        labels.push({ key: `ly${km}`, at: [v, 0], anchor: [30, 7], text });
      }
    }
    return { lines, labels };
  }, [size]);
  return (
    <>
      {lines.map((l) => (
        <Polyline
          key={l.key}
          positions={l.pts}
          interactive={false}
          pathOptions={{ color: "#10180f", weight: l.major ? 1.4 : 0.7, opacity: l.major ? 0.55 : 0.3 }}
        />
      ))}
      {labels.map((l) => (
        <Marker
          key={l.key}
          position={l.at}
          interactive={false}
          icon={L.divIcon({ className: "grid-label", html: l.text, iconSize: [24, 14], iconAnchor: l.anchor })}
        />
      ))}
    </>
  );
}

function AoLayer({ features }) {
  const ordered = [...features].sort((a, b) => a.properties.confidence - b.properties.confidence);
  return ordered.map((f) => {
    const p = f.properties;
    const color = COLORS[p.faction] || "#666";
    return (
      <Polygon
        key={f.id}
        positions={f.geometry.coordinates[0].map(ll)}
        pathOptions={{
          color,
          weight: p.confidence_label === "CONFIRMED" ? 2.5 : 1.8,
          opacity: 0.55 + 0.45 * p.confidence,
          dashArray: p.confidence_label === "CONFIRMED" ? null : "8 6",
          fillColor: color,
          fillOpacity: 0.1 + 0.34 * p.confidence,
        }}
      >
        <Tooltip sticky>
          <b>{f.id}</b> · {p.faction}
          <br />
          {p.confidence_label} ({Math.round(p.confidence * 100)}%) · centre {p.mgrs}
          <br />
          {p.reports} reports · newest {p.freshest_report_min.toFixed(0)} min ago
        </Tooltip>
      </Polygon>
    );
  });
}

function FlotLayer({ features, zoom }) {
  const metresPerPixel = 1 / 2 ** zoom;
  return features.map((f) => {
    const p = f.properties;
    const coords = f.geometry.coordinates;
    const stripe = (side, faction) =>
      COLORS[faction] ? (
        <Polyline
          key={`${f.id}-${side}`}
          positions={offsetLine(coords, side * 5 * metresPerPixel).map(ll)}
          interactive={false}
          pathOptions={{ color: COLORS[faction], weight: 3.5, opacity: 0.95, lineJoin: "miter" }}
        />
      ) : null;
    return (
      <span key={f.id}>
        {stripe(1, p.left_faction)}
        {stripe(-1, p.right_faction)}
        <Polyline positions={coords.map(ll)} interactive={false}
          pathOptions={{ color: "#ffffff", weight: 6, opacity: 1, lineJoin: "miter" }} />
        <Polyline positions={coords.map(ll)}
          pathOptions={{ color: "#11150f", weight: 3.2, opacity: 1, lineJoin: "miter" }}>
          <Tooltip sticky>
            <b>{p.encirclement ? `POCKET · ${p.enclosed_faction} ENCIRCLED` : "FLOT"}</b>
            <br />
            {p.between.join(" / ")} · {(p.length_m / 1000).toFixed(1)} km
            {p.encirclement ? ` · ${p.pocket_area_km2} km²` : ` · ${p.start_mgrs} → ${p.end_mgrs}`}
          </Tooltip>
        </Polyline>
      </span>
    );
  });
}

function HotLayer({ features }) {
  return features.map((f) => {
    const p = f.properties;
    const r = p.level === "CRITICAL" ? 17 : p.level === "HIGH" ? 14 : 11;
    return (
      <span key={f.id}>
        <CircleMarker center={ll(f.geometry.coordinates)} radius={r} className="hz-ring"
          pathOptions={{ color: "#ffb000", weight: 3, fillColor: "#ffb000", fillOpacity: 0.18 }}>
          <Tooltip direction="right" offset={[r, 0]}>
            <b>{f.id} · {p.level}</b>
            <br />
            GRID {p.mgrs} · intensity {p.intensity.toFixed(1)}
            <br />
            {Object.keys(p.factions_engaged).join(" vs ")} · newest {p.freshest_report_min.toFixed(0)} min
          </Tooltip>
        </CircleMarker>
        <CircleMarker center={ll(f.geometry.coordinates)} radius={3.5} interactive={false}
          pathOptions={{ color: "#fff", weight: 1, fillColor: "#d62a2a", fillOpacity: 1 }} />
      </span>
    );
  });
}

function SectorLayer({ features }) {
  return features.map((f) => (
    <Marker
      key={f.id}
      position={ll(f.geometry.coordinates)}
      icon={L.divIcon({
        className: "sector-flag",
        html: `<i style="background:${COLORS[f.properties.faction] || "#666"}"></i>`,
        iconSize: [14, 14],
      })}
    >
      <Tooltip>
        <b>Sector · {f.properties.faction}</b>
        <br />
        GRID {f.properties.mgrs} · held {f.properties.held_min.toFixed(0)} min
      </Tooltip>
    </Marker>
  ));
}

// ---- page ----------------------------------------------------------------------
export default function App() {
  const [theaters, setTheaters] = useState([]);
  const [serverId, setServerId] = useState(
    () => new URLSearchParams(window.location.search).get("server") || ""
  );
  const [state, setState] = useState(null);
  const [error, setError] = useState(null);
  const [rewind, setRewind] = useState(0); // minutes into the past; 0 = live
  const [zoom, setZoom] = useState(-4);
  const [pick, setPick] = useState(null);
  const [show, setShow] = useState(() => Object.fromEntries(LAYERS.map(([k]) => [k, true])));
  const mapRef = useRef(null);

  // Which game servers does the backend know about?
  useEffect(() => {
    let stop = false;
    const load = () =>
      getJson("/api/v1/theaters")
        .then((list) => {
          if (stop) return;
          setTheaters(list);
          setServerId((current) => current || (list[0] ? list[0].server_id : ""));
        })
        .catch(() => {});
    load();
    const timer = setInterval(load, 10000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, []);

  // The intelligence picture, refreshed every 5 seconds.
  useEffect(() => {
    if (!serverId) return undefined;
    let stop = false;
    const load = async () => {
      const at = rewind > 0 ? new Date(Date.now() - rewind * 60000).toISOString() : null;
      try {
        const next = await getJson(
          `/api/v1/theater/${encodeURIComponent(serverId)}/state${at ? `?at=${encodeURIComponent(at)}` : ""}`
        );
        if (!stop) {
          setState(next);
          setError(null);
        }
      } catch (e) {
        if (!stop) setError(e.message || String(e));
      }
    };
    load();
    const timer = setInterval(load, 5000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [serverId, rewind]);

  // Click on the map -> ask the S-2 about that grid square.
  const onPick = useMemo(
    () => (xy) => {
      if (!serverId) return;
      const grid = toGrid(xy[0], xy[1]).replace(" ", "");
      setPick({ xy, grid, data: null });
      getJson(`/api/v1/theater/${encodeURIComponent(serverId)}/grid/${grid}`)
        .then((data) => setPick((cur) => (cur && cur.grid === grid ? { ...cur, data } : cur)))
        .catch(() => setPick(null));
    },
    [serverId]
  );

  const theater = theaters.find((t) => t.server_id === serverId);
  const size = state ? state.world_size_meters : theater ? theater.world_size_meters : 0;
  const ready = Boolean(state && state.server_id === serverId && size > 0);
  const flyTo = ([x, y]) => {
    const map = mapRef.current;
    if (map) map.flyTo([y, x], Math.max(map.getZoom(), -2), { duration: 0.6 });
  };

  const aos = ready ? state.suspected_aos.features : [];
  const flot = ready ? state.flot_vectors.features : [];
  const hot = ready ? state.hot_zones.features : [];
  const sectors = ready ? state.sectors.features : [];
  const combatAos = aos
    .filter((f) => f.properties.report_mix.CONTACT_FIRE + f.properties.report_mix.CASUALTY > 0)
    .sort((a, b) => b.properties.intensity - a.properties.intensity);

  return (
    <div className="toc">
      <aside className="panel">
        <header>
          <h1>FRONTLINE SUITE</h1>
          <p>S-2 tactical operations center</p>
        </header>

        <section>
          <label className="field">
            <span>Theater</span>
            <select value={serverId} onChange={(e) => { setServerId(e.target.value); setState(null); setPick(null); }}>
              {theaters.length === 0 && <option value="">waiting for a game server…</option>}
              {theaters.map((t) => (
                <option key={t.server_id} value={t.server_id}>
                  {t.theater} · {t.server_id}
                </option>
              ))}
            </select>
          </label>
          <div className="clock">
            <span className={`dot ${error ? "bad" : rewind ? "past" : "live"}`} />
            <b>{ready ? `DTG ${state.dtg}` : "DTG ------Z------"}</b>
            <em>{error ? `link down (${error})` : rewind ? `rewound ${rewind} min` : "live"}</em>
          </div>
        </section>

        <section className="tally">
          <div><b>{aos.length}</b><span>AOs</span></div>
          <div><b>{flot.filter((f) => !f.properties.encirclement).length}</b><span>FLOT</span></div>
          <div><b>{flot.filter((f) => f.properties.encirclement).length}</b><span>Pockets</span></div>
          <div><b>{hot.length}</b><span>Hot</span></div>
        </section>

        <section>
          <h2>Layers</h2>
          <div className="chips">
            {LAYERS.map(([key, label]) => (
              <button key={key} type="button" aria-pressed={show[key]}
                onClick={() => setShow((s) => ({ ...s, [key]: !s[key] }))}>
                {label}
              </button>
            ))}
          </div>
        </section>

        <section>
          <h2>Timeline</h2>
          <input type="range" min="0" max="120" step="5" value={rewind}
            aria-label="Rewind minutes" onChange={(e) => setRewind(Number(e.target.value))} />
          <div className="range-labels">
            <span>now</span>
            <span>{rewind ? `${rewind} min ago` : "drag to rewind"}</span>
            <span>-2 h</span>
          </div>
        </section>

        <section className="scroll">
          <h2>Hot zones</h2>
          {hot.length === 0 && <p className="empty">No active fighting reported.</p>}
          {hot.map((f) => (
            <button key={f.id} type="button" className="row" onClick={() => flyTo(f.geometry.coordinates)}>
              <span className={`badge ${f.properties.level.toLowerCase()}`}>{f.properties.level}</span>
              <b>{f.properties.mgrs}</b>
              <em>{Object.keys(f.properties.factions_engaged).join(" vs ")}</em>
            </button>
          ))}

          <h2>Suspected AOs</h2>
          {combatAos.length === 0 && <p className="empty">No contact reports on file.</p>}
          {combatAos.map((f) => (
            <button key={f.id} type="button" className="row" onClick={() => flyTo(f.properties.centroid)}>
              <i style={{ background: COLORS[f.properties.faction] }} />
              <b>{f.properties.mgrs}</b>
              <em>
                {f.properties.confidence_label.toLowerCase()} · {f.properties.freshest_report_min.toFixed(0)} min
              </em>
            </button>
          ))}

          {flot.filter((f) => f.properties.encirclement).map((f) => (
            <button key={f.id} type="button" className="row pocket"
              onClick={() => flyTo(f.geometry.coordinates[0])}>
              <span className="badge">POCKET</span>
              <b>{f.properties.pocket_mgrs}</b>
              <em>{f.properties.enclosed_faction} encircled</em>
            </button>
          ))}
        </section>

        <footer>
          <span><i style={{ background: COLORS.BLUFOR }} />BLUFOR</span>
          <span><i style={{ background: COLORS.OPFOR }} />OPFOR</span>
          <span><i style={{ background: COLORS.INDEP }} />INDEP</span>
          {serverId && (
            <a href={`${API}/api/v1/theater/${encodeURIComponent(serverId)}/map.png`} target="_blank" rel="noreferrer">
              PNG map ↗
            </a>
          )}
          <small>Reports are rounded to 25 m and fade with age. No live unit positions, ever.</small>
        </footer>
      </aside>

      <main>
        {size > 0 ? (
          <MapContainer
            key={serverId}
            ref={mapRef}
            crs={L.CRS.Simple}
            bounds={[[0, 0], [size, size]]}
            minZoom={-7}
            maxZoom={1}
            zoomSnap={0.25}
            zoomDelta={0.5}
            attributionControl={false}
          >
            <FitWorld size={size} />
            {show.terrain && theater && (
              <ImageOverlay
                url={`${API}/api/v1/theater/${encodeURIComponent(serverId)}/basemap.png?v=${encodeURIComponent(theater.initialized_at_utc)}`}
                bounds={[[0, 0], [size, size]]}
              />
            )}
            {show.grid && <GridLayer size={size} />}
            {show.aos && <AoLayer features={aos} />}
            {show.flot && <FlotLayer features={flot} zoom={zoom} />}
            {show.sectors && <SectorLayer features={sectors} />}
            {show.hot && <HotLayer features={hot} />}
            {pick && (
              <Popup position={ll(pick.xy)} eventHandlers={{ remove: () => setPick(null) }}>
                <b>GRID {pick.grid.slice(0, 4)} {pick.grid.slice(4)}</b>
                {pick.data ? (
                  <>
                    <p>{pick.data.assessment}</p>
                    <small>
                      {pick.data.elevation_m != null && `Elevation ${pick.data.elevation_m.toFixed(0)} m · `}
                      {pick.data.nearest_flot_m != null
                        ? `FLOT ${(pick.data.nearest_flot_m / 1000).toFixed(1)} km away`
                        : "no FLOT established"}
                    </small>
                  </>
                ) : (
                  <p>asking the S-2…</p>
                )}
              </Popup>
            )}
            <CursorReadout size={size} onZoom={setZoom} onPick={onPick} />
          </MapContainer>
        ) : (
          <div className="waiting">
            <h2>No theater on file yet</h2>
            <p>
              Start a mission on a game server with the Frontline plugin, or run the replay simulator:
            </p>
            <code>docker compose exec backend python tests/replay_simulator.py</code>
          </div>
        )}
      </main>
    </div>
  );
}
