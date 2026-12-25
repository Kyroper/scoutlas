import { useEffect, useMemo, useState } from "react";
import { activeLocale, tr } from "./i18n.js";

export function formatShortDate(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
  if (!m) return "?";
  return new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]))).toLocaleDateString(activeLocale(), { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

/** Fetches OVR/POT series for the given player ids (one request) and keeps it for the caller. */
export function useRatingHistory(ids, context) {
  const [state, setState] = useState({ status: "idle", players: {} });
  const key = (ids || []).join(",");
  const careerId = context?.careerId;
  const branchId = context?.branchId;
  useEffect(() => {
    if (!key || !Number.isInteger(careerId) || !Number.isInteger(branchId)) { setState({ status: "idle", players: {} }); return undefined; }
    const controller = new AbortController();
    setState((s) => ({ ...s, status: "loading" }));
    fetch(`/api/rating-history?ids=${key}&career_id=${careerId}&branch_id=${branchId}`, { signal: controller.signal })
      .then(async (r) => { const p = await r.json(); if (!r.ok) throw new Error(p.message || p.error || tr("HTTP {status}", { status: r.status })); return p; })
      .then((p) => { if (!controller.signal.aborted) setState({ status: "ready", players: p.players || {} }); })
      .catch((e) => { if (e.name !== "AbortError") setState({ status: "error", players: {}, error: e.message }); });
    return () => controller.abort();
  }, [key, careerId, branchId]);
  return state;
}

function signed(n) { return n > 0 ? `+${n}` : `${n}`; }

export function deltaOf(points, field) {
  const vals = (points || []).map((p) => p[field]).filter((v) => Number.isFinite(Number(v))).map(Number);
  if (vals.length < 2) return null;
  return vals[vals.length - 1] - vals[0];
}

function Chart({ points }) {
  const W = 560, H = 190, PL = 34, PR = 14, PT = 14, PB = 28;
  const vals = points.flatMap((p) => [p.ovr, p.pot]).filter((v) => Number.isFinite(Number(v))).map(Number);
  let lo = Math.min(...vals) - 2, hi = Math.max(...vals) + 2;
  if (hi - lo < 6) { lo -= 2; hi += 2; }
  const n = points.length;
  const x = (i) => PL + (n === 1 ? (W - PL - PR) / 2 : (i * (W - PL - PR)) / (n - 1));
  const y = (v) => PT + ((hi - v) / (hi - lo)) * (H - PT - PB);
  const line = (field) => points.map((p, i) => (Number.isFinite(Number(p[field])) ? `${x(i).toFixed(1)},${y(Number(p[field])).toFixed(1)}` : null)).filter(Boolean).join(" ");
  const ticks = [];
  const step = Math.max(1, Math.ceil((hi - lo) / 4));
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(v);
  const labelEvery = Math.max(1, Math.ceil(n / 6));
  return <svg className="rh-chart" viewBox={`0 0 ${W} ${H}`} role="img" aria-label={tr("OVR and POT history across snapshots")}>
    {ticks.map((v) => <g key={v}><line x1={PL} x2={W - PR} y1={y(v)} y2={y(v)} className="rh-grid" /><text x={PL - 6} y={y(v) + 4} className="rh-axis" textAnchor="end">{v}</text></g>)}
    <polyline points={line("pot")} className="rh-line pot" />
    <polyline points={line("ovr")} className="rh-line ovr" />
    {points.map((p, i) => <g key={`${p.date}-${i}`}>
      {Number.isFinite(Number(p.pot)) && <circle cx={x(i)} cy={y(Number(p.pot))} r="3" className={`rh-dot pot ${p.source}`}><title>{`${formatShortDate(p.date)} · POT ${p.pot}`}</title></circle>}
      {Number.isFinite(Number(p.ovr)) && <circle cx={x(i)} cy={y(Number(p.ovr))} r="4" className={`rh-dot ovr ${p.source}`}><title>{`${formatShortDate(p.date)} · OVR ${p.ovr}`}</title></circle>}
      {(i % labelEvery === 0 || i === n - 1) && <text x={x(i)} y={H - 8} className="rh-axis" textAnchor={i === 0 && n > 1 ? "start" : i === n - 1 && n > 1 ? "end" : "middle"}>{formatShortDate(p.date)}</text>}
    </g>)}
  </svg>;
}

function compactHistoryPoints(points) {
  if (!points || points.length <= 2) return points || [];
  const out = [];
  for (let i = 0; i < points.length; i += 1) {
    const p = points[i];
    const isEdge = i === 0 || i === points.length - 1;
    const isSnapshot = p.source !== "mini";
    const prev = out[out.length - 1];
    const changed = !prev || prev.ovr !== p.ovr || prev.pot !== p.pot;
    if (isEdge || isSnapshot || changed) out.push(p);
  }
  return out;
}

export function RatingHistory({ playerId, context }) {
  const ids = useMemo(() => [playerId], [playerId]);
  const { status, players, error } = useRatingHistory(ids, context);
  const [showAll, setShowAll] = useState(false);
  const allPoints = players[String(playerId)] || [];
  const compactPoints = useMemo(() => compactHistoryPoints(allPoints), [allPoints]);
  const hasCollapsed = compactPoints.length < allPoints.length;
  const points = showAll || !hasCollapsed ? allPoints : compactPoints;
  if (status === "loading" || status === "idle") return null;
  if (status === "error") return <section className="rh-card"><header><h2>{tr("Rating history")}</h2></header><p className="rh-note">{tr("Could not load history: {error}", { error })}</p></section>;
  if (!allPoints.length) return null;
  const dOvr = deltaOf(allPoints, "ovr"), dPot = deltaOf(allPoints, "pot");
  const rows = [...points].reverse();
  return <section className="rh-card">
    <header>
      <h2>{tr("Rating history")}</h2>
      <span className="rh-legend"><i className="ovr" />OVR<i className="pot" />POT</span>
      {dOvr !== null && <span className={`rh-chip ${dOvr > 0 ? "up" : dOvr < 0 ? "down" : ""}`}>OVR {signed(dOvr)}</span>}
      {dPot !== null && <span className={`rh-chip ${dPot > 0 ? "up" : dPot < 0 ? "down" : ""}`}>POT {signed(dPot)}</span>}
      {hasCollapsed && (
        <button
          type="button"
          className="rh-chip"
          style={{ cursor: "pointer", background: "transparent" }}
          onClick={() => setShowAll((v) => !v)}
          title={tr("Toggle unchanged intermediate mini-update points")}
        >
          {showAll ? tr("Changes only ({count})", { count: compactPoints.length }) : tr("Show all ({count})", { count: allPoints.length })}
        </button>
      )}
      <small>{tr("{count} points", { count: points.length })}</small>
    </header>
    <div className="rh-body">
    {points.length === 1 ? <p className="rh-note">{tr("Only one snapshot contains this player so far. Load another save of this career to start a history.")}</p> : <Chart points={points} />}
    <div className="rh-rows">
      {rows.map((p, i) => {
        const prev = rows[i + 1];
        const o = prev && Number.isFinite(Number(p.ovr)) && Number.isFinite(Number(prev.ovr)) ? Number(p.ovr) - Number(prev.ovr) : null;
        const q = prev && Number.isFinite(Number(p.pot)) && Number.isFinite(Number(prev.pot)) ? Number(p.pot) - Number(prev.pot) : null;
        return <div className="rh-row" key={`${p.date}-${i}`}>
          <span>{formatShortDate(p.date)}{p.source === "mini" ? <em>{tr("mini update")}</em> : null}</span>
          <span>{tr("Age {value}", { value: p.age ?? "-" })}</span>
          <b>OVR {p.ovr ?? "-"}{o ? <u className={o > 0 ? "up" : "down"}>{signed(o)}</u> : null}</b>
          <b>POT {p.pot ?? "-"}{q ? <u className={q > 0 ? "up" : "down"}>{signed(q)}</u> : null}</b>
        </div>;
      })}
    </div>
    </div>
  </section>;
}
