import { useMemo, useState } from "react";
import { Search, X, ChevronDown, ChevronRight } from "lucide-react";
import { formatDay } from "./mtTimeline.js";
import { useRatingHistory } from "./RatingHistory.jsx";
import { tr } from "./i18n.js";

function RatingMovers({ model, onOpen }) {
  const { status, players } = useRatingHistory(model.moverIds, model.ratingContext);
  const rows = useMemo(() => {
    const out = [];
    for (const [id, pts] of Object.entries(players)) {
      const withOvr = pts.filter((p) => Number.isFinite(Number(p.ovr)));
      if (withOvr.length < 2) continue;
      const a = withOvr[0], b = withOvr[withOvr.length - 1];
      const dOvr = Number(b.ovr) - Number(a.ovr);
      const dPot = Number.isFinite(Number(a.pot)) && Number.isFinite(Number(b.pot)) ? Number(b.pot) - Number(a.pot) : 0;
      if (dOvr === 0 && dPot === 0) continue;
      out.push({ id: Number(id), name: model.moverNames?.[id] || tr("Player {value}", { value: id }), from: Number(a.ovr), to: Number(b.ovr), dOvr, dPot, potTo: b.pot });
    }
    const up = out.filter((r) => r.dOvr > 0).sort((x, y) => y.dOvr - x.dOvr || y.dPot - x.dPot).slice(0, 3);
    const down = out.filter((r) => r.dOvr < 0).sort((x, y) => x.dOvr - y.dOvr).slice(0, 3);
    const potOnly = out.filter((r) => r.dOvr === 0).sort((x, y) => Math.abs(y.dPot) - Math.abs(x.dPot)).slice(0, 2);
    return { up, down, potOnly };
  }, [players, model.moverNames]);
  if (status !== "ready" || (!rows.up.length && !rows.down.length && !rows.potOnly.length)) return null;
  const line = (r) => <button type="button" className="hl" key={r.id} onClick={() => onOpen(r.id)}>
    <strong lang="en">{r.name}</strong>
    <span>OVR {r.from} → {r.to} ({r.dOvr > 0 ? "+" : ""}{r.dOvr}){r.dPot ? ` · POT ${r.dPot > 0 ? "+" : ""}${r.dPot}` : ""}</span>
  </button>;
  return <div className="mt-tl-card">
    <h3>{tr("Rating movers")}</h3>
    {rows.up.length > 0 && <><small className="rm-label up">{tr("Rising")}</small>{rows.up.map(line)}</>}
    {rows.down.length > 0 && <><small className="rm-label down">{tr("Falling")}</small>{rows.down.map(line)}</>}
    {rows.potOnly.length > 0 && <><small className="rm-label">{tr("Potential changed")}</small>{rows.potOnly.map(line)}</>}
    <p className="rm-foot">{tr("Current squad, from the first snapshot that contains each player to the latest.")}</p>
  </div>;
}

const FILTERS = [["ALL", "All"], ["ARRIVAL", "Arrivals"], ["PROMOTION", "Academy"], ["DEPARTURE", "Departures"]];
const BASELINE_STATUS = { ACTIVE: "Current squad", CURRENT_SQUAD: "Current squad", LOANED_IN: "Loaned in", LOANED_OUT: "Loaned out", RETURNED_TO_PARENT: "Returned to parent", TRANSFERRED: "Transferred", OTHER_CLUB: "At another club", NOT_VISIBLE: "Not visible", CONFLICTING_EVIDENCE: "Conflicting evidence" };
const KIND_LABEL = { ARRIVAL: "IN", PROMOTION: "ACAD", DEPARTURE: "OUT" };

function tier(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "none";
  if (n >= 85) return "elite"; if (n >= 75) return "high"; if (n >= 65) return "mid"; if (n >= 50) return "low"; return "sub";
}

function Rating({ value, kind }) {
  return <span className={`num ${kind} tier-${tier(value)}`}>{Number.isFinite(Number(value)) ? value : "-"}</span>;
}

function Row({ item, onOpen }) {
  const route = item.kind === "DEPARTURE"
    ? [item.from, item.to]
    : [item.from, item.to];
  return <button type="button" className={`mt-tl-row k-${item.kind}`} onClick={() => onOpen(item.playerId)} title={item.provenance === "HEURISTIC" ? tr("Destination inferred from the player's previous-club field") : undefined}>
    <span className={`tag k-${item.kind}`}>{tr(KIND_LABEL[item.kind])}</span>
    <span className="who"><strong lang="en">{item.name}</strong><small>{[item.position, item.age !== null ? tr("{age} yrs", { age: item.age }) : null].filter(Boolean).join(" · ") || "-"}</small></span>
    <Rating value={item.ovr} kind="ovr" />
    <Rating value={item.pot} kind="pot" />
    <span className="route"><b>{item.label}{item.provenance === "HEURISTIC" && <u>{" "}{tr("est.")}</u>}</b>
      {(route[0] || route[1]) && <em>{route[0] || "?"}<i>{" → "}</i>{route[1] || "?"}</em>}
    </span>
  </button>;
}

export default function MtTimeline({ model, clubName, onOpenPlayer }) {
  const [filter, setFilter] = useState("ALL");
  const [query, setQuery] = useState("");
  const [baselineOpen, setBaselineOpen] = useState(false);
  const needle = query.trim().toLowerCase();

  const counts = useMemo(() => ({
    ALL: model.totals.arrivals + model.totals.promotions + model.totals.departures,
    ARRIVAL: model.totals.arrivals, PROMOTION: model.totals.promotions, DEPARTURE: model.totals.departures,
  }), [model]);

  const periods = useMemo(() => model.periods.map((period) => ({
    ...period,
    shown: period.items.filter((item) => (filter === "ALL" || item.kind === filter) && (!needle || String(item.name).toLowerCase().includes(needle) || String(item.from || "").toLowerCase().includes(needle) || String(item.to || "").toLowerCase().includes(needle))),
  })).filter((period) => period.shown.length), [model, filter, needle]);

  const baselinePlayers = model.baseline?.players || [];
  const showBaseline = model.baseline && baselinePlayers.length > 0 && filter === "ALL" && !needle;
  const net = model.totals.arrivals + model.totals.promotions - model.totals.departures;
  const { arrival, departure } = model.highlights;

  return <div className="mt-tl">
    <section className="mt-tl-main">
      <div className="mt-squad-bar">
        <strong>{tr("TIMELINE")}</strong><small>{tr("{count} movements", { count: counts.ALL })}</small>
        <label className="mt-search"><Search size={14} /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={tr("Search player or club")} />{query && <button type="button" onClick={() => setQuery("")} aria-label={tr("Clear search")}><X size={12} /></button>}</label>
      </div>
      <div className="mt-views">{FILTERS.map(([id, label]) => <button type="button" key={id} className={filter === id ? "active" : ""} onClick={() => setFilter(id)}>{tr(label)}<b>{counts[id]}</b></button>)}</div>
      <div className="mt-tl-scroll">
        {periods.map((period) => <article key={period.snapshotId} className="mt-tl-period">
          <header>
            <div className="when"><strong>{formatDay(period.date)}</strong><span>{tr("Snapshot {value}", { value: String(period.snapshotId).padStart(2, "0") })}</span></div>
            <p>{period.prevDate ? tr("Changes detected since {prevDate}. Exact dates are not stored in the save.", { prevDate: formatDay(period.prevDate) + (period.spanDays ? tr(" ({count} days)", { count: period.spanDays }) : "") }) : tr("First recorded snapshot.")}</p>
            <div className="sum">
              {period.counts.ARRIVAL > 0 && <span className="k-ARRIVAL">{tr("+{ARRIVAL} in", { ARRIVAL: period.counts.ARRIVAL })}</span>}
              {period.counts.PROMOTION > 0 && <span className="k-PROMOTION">{tr("{PROMOTION} academy", { PROMOTION: period.counts.PROMOTION })}</span>}
              {period.counts.DEPARTURE > 0 && <span className="k-DEPARTURE">{tr("-{DEPARTURE} out", { DEPARTURE: period.counts.DEPARTURE })}</span>}
            </div>
          </header>
          <div className="mt-tl-cols"><span /><span>{tr("Player")}</span><span>OVR</span><span>POT</span><span>{tr("Movement")}</span></div>
          {period.shown.map((item) => <Row key={item.eventId} item={item} onOpen={onOpenPlayer} />)}
        </article>)}

        {showBaseline && <article className="mt-tl-period baseline">
          <header>
            <div className="when"><strong>{tr("Starting point")}</strong><span>{tr("Snapshot {value}", { value: String(model.baseline.snapshotId).padStart(2, "0") })}</span></div>
            <p>{tr("{count} players were already at {clubName} on {date}, when Scoutlas first read this club.", { count: baselinePlayers.length, clubName, date: formatDay(model.baseline.date) })}</p>
            <button type="button" className="toggle" onClick={() => setBaselineOpen((v) => !v)}>{baselineOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{baselineOpen ? tr("Hide squad") : tr("Show squad")}</button>
          </header>
          {baselineOpen && <>
            <div className="mt-tl-cols"><span /><span>{tr("Player")}</span><span>OVR</span><span>POT</span><span>{tr("Status")}</span></div>
            {baselinePlayers.map((player) => <button type="button" key={player.playerId} className="mt-tl-row k-BASE" onClick={() => onOpenPlayer(player.playerId)}>
              <span className="tag k-BASE">{tr("SQUAD")}</span>
              <span className="who"><strong lang="en">{player.name}</strong><small>{[player.position, player.age !== null ? tr("{age} yrs", { age: player.age }) : null].filter(Boolean).join(" · ") || "-"}</small></span>
              <Rating value={player.ovr} kind="ovr" /><Rating value={player.pot} kind="pot" />
              <span className="route"><b>{tr(BASELINE_STATUS[player.status] || "Unknown")}</b></span>
            </button>)}
          </>}
        </article>}

        {!periods.length && !showBaseline && <div className="mt-none">{model.hasEvents ? tr("No movements match this filter.") : tr("No movements recorded yet. Import a later snapshot of this career to see who joined and left.")}</div>}
      </div>
    </section>

    <aside className="mt-tl-side">
      <div className="mt-tl-card mt-tl-lead">
        <h3>{tr("Squad flow")}</h3>
        <div className="flow">
          <div className="k-ARRIVAL"><b>{model.totals.arrivals}</b><span>{tr("Signed / joined")}</span></div>
          <div className="k-PROMOTION"><b>{model.totals.promotions}</b><span>{tr("Academy / youth")}</span></div>
          <div className="k-DEPARTURE"><b>{model.totals.departures}</b><span>{tr("Departures")}</span></div>
          <div className="net"><b>{net > 0 ? `+${net}` : net}</b><span>{tr("Net")}</span></div>
        </div>
        <dl className="mt-facts mt-side-facts">
          <div><dt>{tr("First snapshot")}</dt><dd>{formatDay(model.firstDate)}</dd></div>
          <div><dt>{tr("Latest snapshot")}</dt><dd>{formatDay(model.lastDate)}</dd></div>
          <div><dt>{tr("Snapshots")}</dt><dd>{model.snapshotCount}</dd></div>
          <div><dt>{tr("Movements")}</dt><dd>{counts.ALL}</dd></div>
        </dl>
      </div>
      {(arrival || departure) && <div className="mt-tl-card">
        <h3>{tr("Highlights")}</h3>
        {arrival && <button type="button" className="hl" onClick={() => onOpenPlayer(arrival.playerId)}><small>{tr("Best arrival")}</small><strong lang="en">{arrival.name}</strong><span>OVR {arrival.ovr}{arrival.pot !== null ? ` · POT ${arrival.pot}` : ""}</span></button>}
        {departure && <button type="button" className="hl" onClick={() => onOpenPlayer(departure.playerId)}><small>{tr("Highest-rated departure")}</small><strong lang="en">{departure.name}</strong><span>OVR {departure.ovr}{departure.pot !== null ? ` · POT ${departure.pot}` : ""}{departure.to ? tr(" · to {to}", { to: departure.to }) : ""}</span></button>}
      </div>}
      <RatingMovers model={model} onOpen={onOpenPlayer} />
      <p className="mt-tl-tip">{tr("Scoutlas only sees what changed between two saves. A snapshot at the end of June and another at the end of July make the next season summary far more accurate. They are optional.")}</p>
    </aside>
  </div>;
}
