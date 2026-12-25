import { useMemo, useState } from "react";
import { footLabel, perWeek, tr } from "./i18n.js";
import {
  ArrowRight,
  Eye,
  EyeOff,
  GitCompareArrows,
  Plus,
  Search,
  Sparkles,
  Star,
  Trash2,
  X,
} from "lucide-react";

const LANE_COLORS = [
  { hex: "#ff5a1f", bg: "rgba(255, 90, 31, 0.16)", stroke: "#ff5a1f", name: "ember" },
  { hex: "#38bdf8", bg: "rgba(56, 189, 248, 0.16)", stroke: "#38bdf8", name: "sky" },
  { hex: "#34d399", bg: "rgba(52, 211, 153, 0.16)", stroke: "#34d399", name: "mint" },
  { hex: "#facc15", bg: "rgba(250, 204, 21, 0.16)", stroke: "#facc15", name: "gold" },
];

const POSITION_KEY_ATTRS = {
  GK: [
    ["gk_diving", "GK Diving"],
    ["gk_reflexes", "GK Reflexes"],
    ["gk_positioning", "GK Positioning"],
    ["gk_handling", "GK Handling"],
    ["gk_kicking", "GK Kicking"],
    ["reactions", "Reactions"],
    ["jumping", "Jumping"],
    ["composure", "Composure"],
  ],
  DEF: [
    ["defensive_awareness", "Def. Awareness"],
    ["standing_tackle", "Standing Tackle"],
    ["interceptions", "Interceptions"],
    ["sliding_tackle", "Sliding Tackle"],
    ["strength", "Strength"],
    ["jumping", "Jumping"],
    ["sprint_speed", "Sprint Speed"],
    ["acceleration", "Acceleration"],
    ["composure", "Composure"],
    ["short_passing", "Short Passing"],
  ],
  MID: [
    ["short_passing", "Short Passing"],
    ["vision", "Vision"],
    ["long_passing", "Long Passing"],
    ["ball_control", "Ball Control"],
    ["dribbling", "Dribbling"],
    ["stamina", "Stamina"],
    ["composure", "Composure"],
    ["reactions", "Reactions"],
    ["interceptions", "Interceptions"],
    ["defensive_awareness", "Def. Awareness"],
  ],
  WING: [
    ["acceleration", "Acceleration"],
    ["sprint_speed", "Sprint Speed"],
    ["dribbling", "Dribbling"],
    ["agility", "Agility"],
    ["ball_control", "Ball Control"],
    ["crossing", "Crossing"],
    ["finishing", "Finishing"],
    ["attacking_position", "Positioning"],
    ["stamina", "Stamina"],
    ["curve", "Curve"],
  ],
  FWD: [
    ["finishing", "Finishing"],
    ["attacking_position", "Positioning"],
    ["shot_power", "Shot Power"],
    ["composure", "Composure"],
    ["sprint_speed", "Sprint Speed"],
    ["acceleration", "Acceleration"],
    ["dribbling", "Dribbling"],
    ["ball_control", "Ball Control"],
    ["heading_accuracy", "Heading"],
    ["reactions", "Reactions"],
  ],
};

const DUEL_GROUPS = {
  physical: [
    ["acceleration", "Acceleration"],
    ["sprint_speed", "Sprint Speed"],
    ["agility", "Agility"],
    ["balance", "Balance"],
    ["stamina", "Stamina"],
    ["strength", "Strength"],
    ["jumping", "Jumping"],
    ["reactions", "Reactions"],
  ],
  technical: [
    ["ball_control", "Ball Control"],
    ["dribbling", "Dribbling"],
    ["short_passing", "Short Passing"],
    ["long_passing", "Long Passing"],
    ["crossing", "Crossing"],
    ["finishing", "Finishing"],
    ["shot_power", "Shot Power"],
    ["long_shots", "Long Shots"],
    ["heading_accuracy", "Heading"],
    ["curve", "Curve"],
  ],
  mental: [
    ["composure", "Composure"],
    ["vision", "Vision"],
    ["attacking_position", "Positioning"],
    ["interceptions", "Interceptions"],
    ["defensive_awareness", "Def. Awareness"],
    ["aggression", "Aggression"],
    ["standing_tackle", "Standing Tackle"],
    ["sliding_tackle", "Sliding Tackle"],
  ],
};

function numOf(value) {
  const n = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(n) ? n : null;
}

function positionGroup(pos) {
  const p = String(pos || "").toUpperCase();
  if (p === "GK") return "GK";
  if (["CB", "LB", "RB", "LWB", "RWB"].includes(p)) return "DEF";
  if (["LW", "RW", "LM", "RM"].includes(p)) return "WING";
  if (["ST", "CF"].includes(p)) return "FWD";
  return "MID";
}

function statTier(val) {
  if (val === null) return "dim";
  if (val >= 85) return "elite";
  if (val >= 75) return "high";
  if (val >= 65) return "mid";
  if (val >= 50) return "low";
  return "sub";
}

function bestIndexes(values, mode = "max") {
  const nums = values.map(numOf);
  const valid = nums.filter((v) => v !== null);
  if (valid.length < 2) return new Set();
  const target = mode === "min" ? Math.min(...valid) : Math.max(...valid);
  if (valid.every((v) => v === target)) return new Set();
  const out = new Set();
  nums.forEach((v, idx) => { if (v === target) out.add(idx); });
  return out;
}

function HexagonRadar({ players, cardStats, mutedSet, hoveredAxis, onHoverAxis, displayPlayerName }) {
  const size = 276;
  const cx = size / 2;
  const cy = size / 2;
  const radius = 94;
  const axes = useMemo(() => {
    if (!players.length) return [];
    const base = cardStats(players[0]) || [];
    return base.slice(0, 6).map((c, idx) => ({
      idx,
      key: c.key,
      label: c.short,
      values: players.map((p) => {
        const s = (cardStats(p) || [])[idx];
        return numOf(s?.value) ?? 0;
      }),
    }));
  }, [players, cardStats]);

  if (axes.length < 3) return null;

  const angleFor = (i) => (-Math.PI / 2) + (i * 2 * Math.PI) / axes.length;
  const pointFor = (i, pct) => {
    const a = angleFor(i);
    return [cx + Math.cos(a) * radius * pct, cy + Math.sin(a) * radius * pct];
  };

  const rings = [0.25, 0.5, 0.75, 1];

  return (
    <div className="cw-radar-wrap">
      <svg viewBox={`0 0 ${size} ${size}`} className="cw-radar-svg" role="img" aria-label={tr("6-axis attribute comparison radar")}>
        {rings.map((r) => (
          <polygon
            key={r}
            points={axes.map((_, i) => pointFor(i, r).join(",")).join(" ")}
            className={`cw-radar-ring ${r === 1 ? "outer" : ""}`}
          />
        ))}
        {axes.map((ax, i) => {
          const [x2, y2] = pointFor(i, 1);
          const [lx, ly] = pointFor(i, 1.22);
          const active = hoveredAxis === i;
          return (
            <g
              key={ax.key}
              className={`cw-radar-axis ${active ? "is-active" : ""}`}
              onMouseEnter={() => onHoverAxis(i)}
              onMouseLeave={() => onHoverAxis(null)}
            >
              <line x1={cx} y1={cy} x2={x2} y2={y2} />
              <text x={lx} y={ly} textAnchor="middle" dominantBaseline="central">
                {ax.label}
              </text>
            </g>
          );
        })}

        {players.map((p, pIdx) => {
          if (mutedSet.has(p.player_id)) return null;
          const color = LANE_COLORS[pIdx % LANE_COLORS.length];
          const pts = axes.map((ax, i) => {
            const v = Math.max(10, Math.min(99, ax.values[pIdx] || 0));
            return pointFor(i, v / 99).join(",");
          }).join(" ");
          return (
            <g key={p.player_id} className="cw-radar-poly">
              <polygon
                points={pts}
                fill={color.bg}
                stroke={color.stroke}
                strokeWidth="2.1"
                strokeLinejoin="round"
              />
              {axes.map((ax, i) => {
                const v = Math.max(10, Math.min(99, ax.values[pIdx] || 0));
                const [px, py] = pointFor(i, v / 99);
                return (
                  <circle
                    key={ax.key}
                    cx={px}
                    cy={py}
                    r={hoveredAxis === i ? 4.4 : 2.8}
                    fill={color.hex}
                    stroke="#0b0e14"
                    strokeWidth="1.2"
                  />
                );
              })}
            </g>
          );
        })}
      </svg>

      {hoveredAxis !== null && axes[hoveredAxis] && (
        <div className="cw-radar-readout">
          <span className="cw-rr-axis">{axes[hoveredAxis].label}</span>
          <div className="cw-rr-vals">
            {players.map((p, i) => (
              <span key={p.player_id} style={{ "--lane": LANE_COLORS[i % LANE_COLORS.length].hex }}>
                <i />
                <b>{axes[hoveredAxis].values[i]}</b>
                <small>{displayPlayerName(p).split(" ").slice(-1)[0]}</small>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function WatchlistCompare({
  players,
  watchlist,
  catalog,
  onToggleCompare,
  onRemoveCompare,
  onClearCompare,
  onOpenPlayer,
  isWatched,
  onToggleWatchlist,
  cardStats,
  estimateMarketValue,
  formatEuroShort,
  displayPlayerName,
  presentationTeam,
  playerPositions,
  PlayerMonogram,
  PlayerFlag,
  onNavigate,
}) {
  const [duelMode, setDuelMode] = useState("key");
  const [onlyDiff, setOnlyDiff] = useState(false);
  const [mutedIds, setMutedIds] = useState([]);
  const [hoveredAxis, setHoveredAxis] = useState(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerQuery, setPickerQuery] = useState("");

  const mutedSet = useMemo(() => new Set(mutedIds), [mutedIds]);
  const toggleMute = (pid) => {
    setMutedIds((cur) => (cur.includes(pid) ? cur.filter((id) => id !== pid) : [...cur, pid]));
  };

  const comparedSet = useMemo(() => new Set(players.map((p) => p.player_id)), [players]);

  const primaryGroup = useMemo(() => {
    if (!players.length) return "MID";
    const counts = {};
    players.forEach((p) => {
      const g = positionGroup(p.position);
      counts[g] = (counts[g] || 0) + 1;
    });
    return Object.entries(counts).sort((a, b) => b[1] - a[1])[0]?.[0] || "MID";
  }, [players]);

  const duelRows = useMemo(() => {
    const base = duelMode === "key" ? (POSITION_KEY_ATTRS[primaryGroup] || POSITION_KEY_ATTRS.MID) : (DUEL_GROUPS[duelMode] || DUEL_GROUPS.physical);
    return base
      .map(([field, label]) => {
        const vals = players.map((p) => numOf(p[field]));
        const valid = vals.filter((v) => v !== null);
        const spread = valid.length >= 2 ? Math.max(...valid) - Math.min(...valid) : 0;
        return { field, label: tr(label), vals, spread, best: bestIndexes(vals, "max") };
      })
      .filter((row) => !onlyDiff || row.spread >= 5);
  }, [duelMode, primaryGroup, players, onlyDiff]);

  const catalogById = useMemo(() => new Map((catalog || []).map((p) => [p.player_id, p])), [catalog]);

  const pickerResults = useMemo(() => {
    const q = pickerQuery.trim().toLowerCase();
    const watchedLive = (watchlist || [])
      .map((w) => catalogById.get(w.player_id))
      .filter((p) => p && !comparedSet.has(p.player_id));
    if (!q) return { watched: watchedLive.slice(0, 10), search: [] };
    const watchedMatches = watchedLive.filter((p) =>
      `${displayPlayerName(p)} ${presentationTeam(p)} ${p.position || ""}`.toLowerCase().includes(q)
    ).slice(0, 6);
    const watchedIds = new Set(watchedMatches.map((p) => p.player_id));
    const searchMatches = (catalog || [])
      .filter((p) => !comparedSet.has(p.player_id) && !watchedIds.has(p.player_id))
      .filter((p) => `${displayPlayerName(p)} ${presentationTeam(p)} ${p.position || ""}`.toLowerCase().includes(q))
      .sort((a, b) => (Number(b.overall) || 0) - (Number(a.overall) || 0))
      .slice(0, 10);
    return { watched: watchedMatches, search: searchMatches };
  }, [pickerQuery, watchlist, catalog, catalogById, comparedSet, displayPlayerName, presentationTeam]);

  const heightRange = useMemo(() => {
    const hs = players.map((p) => numOf(p.height_cm)).filter((v) => v !== null);
    return { min: Math.min(165, ...hs), max: Math.max(198, ...hs) };
  }, [players]);

  if (!players.length) {
    return (
      <section className="cw-empty">
        <div className="cw-empty-card">
          <div className="cw-empty-icon"><GitCompareArrows size={24} /></div>
          <h2>{tr("Compare workbench is empty")}</h2>
          <p>
            {tr("Pin players from Players or Saved targets to compare their radar profile, physical frame, tactical roles, and contract value side by side. Your compare list is saved in SQLite and persists across restarts.")}
          </p>
          <div className="cw-empty-actions">
            {watchlist.length > 0 && (
              <button type="button" className="tb-btn primary" onClick={() => setPickerOpen(true)}>
                <Plus size={15} /><span>{tr("Pick from Watchlist ({count})", { count: watchlist.length })}</span>
              </button>
            )}
            <button type="button" className="tb-btn" onClick={() => onNavigate("players")}>
              <span>{tr("Browse Players")}</span><ArrowRight size={14} />
            </button>
          </div>
          {pickerOpen && (
            <div className="cw-inline-picker">
              <div className="cw-picker-search">
                <Search size={14} />
                <input
                  value={pickerQuery}
                  onChange={(e) => setPickerQuery(e.target.value)}
                  placeholder={tr("Search watchlist or any player in save…")}
                  autoFocus
                />
                {pickerQuery && <button type="button" onClick={() => setPickerQuery("")}><X size={13} /></button>}
              </div>
              <div className="cw-picker-list">
                {pickerResults.watched.map((p) => (
                  <button key={p.player_id} type="button" className="cw-picker-row" onClick={() => onToggleCompare(p)}>
                    <span className="position-pill">{p.position || "—"}</span>
                    <strong lang="en">{displayPlayerName(p)}</strong>
                    <small>{presentationTeam(p)}</small>
                    <b>{p.overall ?? "—"}/{p.potential ?? "—"}</b>
                    <Plus size={14} />
                  </button>
                ))}
                {pickerResults.search.map((p) => (
                  <button key={p.player_id} type="button" className="cw-picker-row" onClick={() => onToggleCompare(p)}>
                    <span className="position-pill">{p.position || "—"}</span>
                    <strong lang="en">{displayPlayerName(p)}</strong>
                    <small>{presentationTeam(p)}</small>
                    <b>{p.overall ?? "—"}/{p.potential ?? "—"}</b>
                    <Plus size={14} />
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </section>
    );
  }

  const bestOvr = bestIndexes(players.map((p) => p.overall), "max");
  const bestPot = bestIndexes(players.map((p) => p.potential), "max");
  const bestAge = bestIndexes(players.map((p) => p.age), "min");
  const bestWage = bestIndexes(players.map((p) => { const w = numOf(p.weekly_wage); return w && w > 0 ? w : null; }), "min");
  const bestVal = bestIndexes(players.map((p) => estimateMarketValue(p)?.mid ?? null), "min");
  const bestHeight = bestIndexes(players.map((p) => p.height_cm), "max");
  const bestPace = bestIndexes(players.map((p) => p.pace), "max");
  const bestStamina = bestIndexes(players.map((p) => p.stamina), "max");
  const bestStrength = bestIndexes(players.map((p) => p.strength), "max");

  return (
    <section className="cw-shell">
      <div className="cw-bar">
        <div className="cw-bar-left">
          <strong>{tr("{count} / 4 PLAYERS", { count: players.length })}</strong>
        </div>
        <div className="cw-bar-actions">
          {players.length < 4 && (
            <button type="button" className={`tb-btn ${pickerOpen ? "primary" : ""}`} onClick={() => setPickerOpen((v) => !v)}>
              <Plus size={14} /><span>{tr("Add player")}</span>
            </button>
          )}
          <button type="button" className="tb-btn" onClick={onClearCompare}>
            <Trash2 size={14} /><span>{tr("Clear list")}</span>
          </button>
        </div>
      </div>

      {pickerOpen && players.length < 4 && (
        <div className="cw-picker-drawer">
          <div className="cw-picker-search">
            <Search size={14} />
            <input
              value={pickerQuery}
              onChange={(e) => setPickerQuery(e.target.value)}
              placeholder={tr("Pick from your Watchlist or search any player by name, club, position…")}
              autoFocus
            />
            {pickerQuery && <button type="button" onClick={() => setPickerQuery("")}><X size={13} /></button>}
            <button type="button" className="cw-picker-close" onClick={() => setPickerOpen(false)}><X size={14} /></button>
          </div>
          <div className="cw-picker-cols">
            {pickerResults.watched.length > 0 && (
              <div>
                <div className="cw-picker-label"><Star size={12} />{" "}{tr("Watchlist targets")}</div>
                <div className="cw-picker-list">
                  {pickerResults.watched.map((p) => (
                    <button key={p.player_id} type="button" className="cw-picker-row" onClick={() => onToggleCompare(p)}>
                      <span className="position-pill">{p.position || "—"}</span>
                      <strong lang="en">{displayPlayerName(p)}</strong>
                      <small>{presentationTeam(p)}</small>
                      <b>{p.overall ?? "—"}/{p.potential ?? "—"}</b>
                      <Plus size={14} />
                    </button>
                  ))}
                </div>
              </div>
            )}
            {pickerResults.search.length > 0 && (
              <div>
                <div className="cw-picker-label"><Search size={12} />{" "}{tr("Save database")}</div>
                <div className="cw-picker-list">
                  {pickerResults.search.map((p) => (
                    <button key={p.player_id} type="button" className="cw-picker-row" onClick={() => onToggleCompare(p)}>
                      <span className="position-pill">{p.position || "—"}</span>
                      <strong lang="en">{displayPlayerName(p)}</strong>
                      <small>{presentationTeam(p)}</small>
                      <b>{p.overall ?? "—"}/{p.potential ?? "—"}</b>
                      <Plus size={14} />
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* ZONE 1: STICKY PLAYER LANES */}
      <div className="cw-lanes" style={{ "--lanes": players.length }}>
        {players.map((p, idx) => {
          const color = LANE_COLORS[idx % LANE_COLORS.length];
          const watched = isWatched(p.player_id);
          const muted = mutedSet.has(p.player_id);
          const primaryPos = String(p.position || "").toUpperCase();
          const secPos = (playerPositions ? playerPositions(p) : []).filter((pos) => pos !== primaryPos).slice(0, 3);
          const growth = numOf(p.potential) !== null && numOf(p.overall) !== null ? Math.max(0, Number(p.potential) - Number(p.overall)) : null;
          const roles = Array.isArray(p.player_roles) ? p.player_roles.slice(0, 3) : [];
          return (
            <article key={p.player_id} className={`cw-lane ${muted ? "is-muted" : ""}`} style={{ "--lane": color.hex }}>
              <div className="cw-lane-top">
                <div className="cw-lane-id">
                  <span className="cw-lane-dot" />
                  <span className="position-pill">{primaryPos || "—"}</span>
                  {secPos.map((sp) => <span key={sp} className="cw-sec-pos">{sp}</span>)}
                </div>
                <div className="cw-lane-btns">
                  {players.length >= 3 && (
                    <button
                      type="button"
                      className="cw-icon-btn"
                      onClick={() => toggleMute(p.player_id)}
                      title={muted ? tr("Show on radar") : tr("Hide on radar")}
                    >
                      {muted ? <EyeOff size={13} /> : <Eye size={13} />}
                    </button>
                  )}
                  <button
                    type="button"
                    className={`cw-icon-btn ${watched ? "is-star" : ""}`}
                    onClick={() => onToggleWatchlist(p)}
                    title={watched ? tr("Remove from watchlist") : tr("Add to watchlist")}
                  >
                    <Star size={13} fill={watched ? "currentColor" : "none"} />
                  </button>
                  <button
                    type="button"
                    className="cw-icon-btn"
                    onClick={() => onOpenPlayer(p)}
                    title={tr("Open full player profile")}
                  >
                    <ArrowRight size={13} />
                  </button>
                  <button
                    type="button"
                    className="cw-icon-btn"
                    onClick={() => onRemoveCompare(p.player_id)}
                    title={tr("Remove from compare")}
                  >
                    <X size={13} />
                  </button>
                </div>
              </div>

              <div className="cw-lane-hero" onClick={() => onOpenPlayer(p)}>
                <PlayerMonogram player={p} />
                <div className="cw-lane-meta">
                  <h3>
                    {displayPlayerName(p)}
                    <PlayerFlag iso={p.nationality_iso} name={p.nationality_name || p.nationality} />
                  </h3>
                  <p>{presentationTeam(p)}</p>
                  <div className="cw-lane-ratings">
                    <span className={`cw-pill-ovr ${bestOvr.has(idx) ? "is-lead" : ""}`}>
                      <small>OVR</small><b>{p.overall ?? "—"}</b>
                    </span>
                    <span className={`cw-pill-pot ${bestPot.has(idx) ? "is-lead" : ""}`}>
                      <small>POT</small><b>{p.potential ?? "—"}</b>
                      {growth > 0 && <em>+{growth}</em>}
                    </span>
                    <span className={`cw-pill-age ${bestAge.has(idx) ? "is-lead" : ""}`}>
                      <small>{tr("AGE")}</small><b>{p.age ?? "—"}</b>
                    </span>
                  </div>
                </div>
              </div>

              {roles.length > 0 && (
                <div className="cw-lane-roles">
                  {roles.map((r) => (
                    <span key={`${r.position}-${r.name}`} className={`role-chip ${r.tier === "++" ? "role-pp" : "role-p"}`}>
                      {r.position} · {r.name}{r.tier}
                    </span>
                  ))}
                </div>
              )}
            </article>
          );
        })}
      </div>

      {/* ZONE 2: RADAR + PHYSICALS & CONTRACT VITALS */}
      <div className="cw-core-grid">
        <div className="cw-panel cw-radar-panel">
          <header className="cw-panel-head">
            <h3>{primaryGroup === "GK" ? tr("Goalkeeper Profile") : tr("6-Axis Profile")}</h3>
            <span>{players.length >= 3 ? tr("Click eye to isolate") : tr("Hover axis for values")}</span>
          </header>
          <HexagonRadar
            players={players}
            cardStats={cardStats}
            mutedSet={mutedSet}
            hoveredAxis={hoveredAxis}
            onHoverAxis={setHoveredAxis}
            displayPlayerName={displayPlayerName}
          />
          <div className="cw-radar-legend">
            {players.map((p, idx) => {
              const color = LANE_COLORS[idx % LANE_COLORS.length];
              const muted = mutedSet.has(p.player_id);
              return (
                <button
                  key={p.player_id}
                  type="button"
                  className={`cw-leg-pill ${muted ? "is-muted" : ""}`}
                  style={{ "--lane": color.hex }}
                  onClick={() => players.length >= 3 && toggleMute(p.player_id)}
                >
                  <i /><span lang="en">{displayPlayerName(p)}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="cw-panel cw-vitals-panel">
          <header className="cw-panel-head">
            <h3>{tr("Physical Frame & Deal Vitals")}</h3>
          </header>

          <div className="cw-vitals-table" style={{ "--lanes": players.length }}>
            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Height & Foot")}</span>
              {players.map((p, idx) => {
                const h = numOf(p.height_cm);
                const pct = h ? Math.max(18, Math.min(100, Math.round(((h - heightRange.min + 8) / (heightRange.max - heightRange.min + 12)) * 100))) : 0;
                const foot = p.preferred_foot ? footLabel(p.preferred_foot) : "—";
                return (
                  <span key={p.player_id} className={`cw-vcell ${bestHeight.has(idx) ? "is-lead" : ""}`} style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                    <div className="cw-height-cell">
                      <b>{h ? `${h} cm` : "—"}</b>
                      <small>{tr("Foot: {foot}", { foot })}</small>
                    </div>
                    {h && <div className="cw-mini-bar"><i style={{ width: `${pct}%` }} /></div>}
                  </span>
                );
              })}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Weak Foot / Skills")}</span>
              {players.map((p, idx) => (
                <span key={p.player_id} className="cw-vcell" style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                  <b>{p.weak_foot ?? "—"}★ / {p.skill_moves ?? "—"}★</b>
                </span>
              ))}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Pace · Stam · Str")}</span>
              {players.map((p, idx) => (
                <span key={p.player_id} className="cw-vcell cw-phys-trio" style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                  <em className={`tier-${statTier(numOf(p.pace))} ${bestPace.has(idx) ? "is-lead" : ""}`} title={tr("Pace")}>{p.pace ?? "—"}</em>
                  <em className={`tier-${statTier(numOf(p.stamina))} ${bestStamina.has(idx) ? "is-lead" : ""}`} title={tr("Stamina")}>{p.stamina ?? "—"}</em>
                  <em className={`tier-${statTier(numOf(p.strength))} ${bestStrength.has(idx) ? "is-lead" : ""}`} title={tr("Strength")}>{p.strength ?? "—"}</em>
                </span>
              ))}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Weekly Wage")}</span>
              {players.map((p, idx) => {
                const w = numOf(p.weekly_wage);
                return (
                  <span key={p.player_id} className={`cw-vcell ${bestWage.has(idx) ? "is-lead" : ""}`} style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                    <b>{w && w > 0 ? perWeek(formatEuroShort(w)) : "—"}</b>
                  </span>
                );
              })}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Contract & Clause")}</span>
              {players.map((p, idx) => {
                const clause = numOf(p.release_clause);
                return (
                  <span key={p.player_id} className="cw-vcell cw-contract-cell" style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                    <b>{p.contract_year ? `${p.contract_year}${p.contract_years_remaining === 0 ? tr(" (Ends)") : ""}` : "—"}</b>
                    {clause && clause > 0 ? <small>{tr("Clause {clause}", { clause: formatEuroShort(clause) })}</small> : <small className="dim">{tr("No clause")}</small>}
                  </span>
                );
              })}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("Est. Value")}{" "}<i className="cw-heur">HEURISTIC</i></span>
              {players.map((p, idx) => {
                const est = estimateMarketValue(p);
                return (
                  <span key={p.player_id} className={`cw-vcell ${bestVal.has(idx) ? "is-lead" : ""}`} style={{ "--lane": LANE_COLORS[idx % LANE_COLORS.length].hex }}>
                    <b>{est ? `≈ ${formatEuroShort(est.mid)}` : "—"}</b>
                  </span>
                );
              })}
            </div>

            <div className="cw-vrow">
              <span className="cw-vlabel">{tr("PlayStyles+ & Traits")}</span>
              {players.map((p) => {
                const psPlus = (p.playstyles_plus || []).slice(0, 3);
                return (
                  <span key={p.player_id} className="cw-vcell cw-traits-cell">
                    {psPlus.map((ps) => (
                      <span key={ps.name || ps} className="cw-ps-chip"><Sparkles size={10} />{ps.name || ps}</span>
                    ))}
                    {p.is_one_club_player === true && <span className="trait-badge one-club">{tr("1 CLUB")}</span>}
                    {p.is_injury_prone === true && <span className="trait-badge injury">{tr("INJURY PRONE")}</span>}
                    {!psPlus.length && p.is_one_club_player !== true && p.is_injury_prone !== true && <small className="dim">—</small>}
                  </span>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      {/* ZONE 3: FOCUSED ATTRIBUTE DUEL */}
      <div className="cw-panel cw-duel-panel">
        <header className="cw-duel-head">
          <div>
            <h3>{tr("Attribute Duel")}</h3>
            <span>
              {duelMode === "key"
                ? tr("Auto-selected key {primaryGroup} attributes", { primaryGroup })
                : { physical: tr("Physical"), technical: tr("Technical"), mental: tr("Mental") }[duelMode]}
            </span>
          </div>
          <div className="cw-duel-controls">
            <div className="cw-seg">
              {[
                ["key", tr("Key ({primaryGroup})", { primaryGroup })],
                ["physical", tr("Physical")],
                ["technical", tr("Technical")],
                ["mental", tr("Mental")],
              ].map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  className={duelMode === id ? "active" : ""}
                  onClick={() => setDuelMode(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            <label className="cw-diff-toggle">
              <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} />
              <span>{tr("Diffs ≥ 5")}</span>
            </label>
          </div>
        </header>

        {players.length === 2 ? (
          /* SOFASCORE-INSPIRED BUTTERFLY SPLIT-BAR FOR 2 PLAYERS */
          <div className="cw-butterfly">
            <div className="cw-bf-header">
              <span style={{ "--lane": LANE_COLORS[0].hex }}><i />{displayPlayerName(players[0])}</span>
              <span className="cw-bf-center-lbl">{tr("ATTRIBUTE")}</span>
              <span style={{ "--lane": LANE_COLORS[1].hex }}>{displayPlayerName(players[1])}<i /></span>
            </div>
            {duelRows.map((row) => {
              const v0 = row.vals[0];
              const v1 = row.vals[1];
              const delta = v0 !== null && v1 !== null ? v0 - v1 : 0;
              return (
                <div key={row.field} className="cw-bf-row">
                  <div className="cw-bf-side left">
                    {delta > 0 && <em className="cw-bf-delta">+{delta}</em>}
                    <b className={`cw-bf-val tier-${statTier(v0)} ${row.best.has(0) ? "is-lead" : ""}`}>{v0 ?? "—"}</b>
                    <div className="cw-bf-track">
                      <i style={{ width: `${v0 ?? 0}%`, background: LANE_COLORS[0].hex, opacity: row.best.has(0) ? 1 : 0.45 }} />
                    </div>
                  </div>
                  <div className="cw-bf-attr">{row.label}</div>
                  <div className="cw-bf-side right">
                    <div className="cw-bf-track">
                      <i style={{ width: `${v1 ?? 0}%`, background: LANE_COLORS[1].hex, opacity: row.best.has(1) ? 1 : 0.45 }} />
                    </div>
                    <b className={`cw-bf-val tier-${statTier(v1)} ${row.best.has(1) ? "is-lead" : ""}`}>{v1 ?? "—"}</b>
                    {delta < 0 && <em className="cw-bf-delta">+{Math.abs(delta)}</em>}
                  </div>
                </div>
              );
            })}
            {!duelRows.length && <p className="cw-duel-empty">{tr("No attributes differ by 5 or more in this group.")}</p>}
          </div>
        ) : (
          /* MULTI-LANE RANKED BARS FOR 1, 3 OR 4 PLAYERS */
          <div className="cw-multiduel">
            {duelRows.map((row) => (
              <div key={row.field} className="cw-md-row">
                <span className="cw-md-label">{row.label}</span>
                <div className="cw-md-bars" style={{ "--lanes": players.length }}>
                  {players.map((p, idx) => {
                    const v = row.vals[idx];
                    const lead = row.best.has(idx);
                    const color = LANE_COLORS[idx % LANE_COLORS.length];
                    return (
                      <div key={p.player_id} className={`cw-md-cell ${lead ? "is-lead" : ""}`} style={{ "--lane": color.hex }}>
                        <div className="cw-md-top">
                          <small>{displayPlayerName(p).split(" ").slice(-1)[0]}</small>
                          <b className={`tier-${statTier(v)}`}>{v ?? "—"}</b>
                        </div>
                        <div className="cw-md-track">
                          <i style={{ width: `${v ?? 0}%`, background: color.hex, opacity: lead ? 1 : 0.48 }} />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
            {!duelRows.length && <p className="cw-duel-empty">{tr("No attributes differ by 5 or more in this group.")}</p>}
          </div>
        )}
      </div>
    </section>
  );
}
