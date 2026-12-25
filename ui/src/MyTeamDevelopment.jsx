import { useMemo, useState } from "react";
import { ArrowRight, Search, X } from "lucide-react";
import { RatingHistory, useRatingHistory } from "./RatingHistory.jsx";
import { activeLocale, tr, useI18n } from "./i18n.js";

function signed(n) {
  if (n === null || n === undefined || n === 0) return "0";
  return n > 0 ? `+${n}` : `${n}`;
}

function tier(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "mid";
  if (n >= 85) return "elite";
  if (n >= 75) return "high";
  if (n >= 65) return "mid";
  if (n >= 50) return "low";
  return "sub";
}

export function MyTeamDevelopment({
  currentPlayers,
  ratingContext,
  displayPlayerName,
  onOpenPlayer,
}) {
  const { t } = useI18n();
  const [filter, setFilter] = useState("ALL");
  const [query, setQuery] = useState("");
  const [sortKey, setSortKey] = useState("dOvr");
  const [selectedId, setSelectedId] = useState(null);

  const ids = useMemo(
    () => currentPlayers.map((p) => p.player_id).filter((id) => Number.isInteger(id)).slice(0, 120),
    [currentPlayers],
  );
  const { status, players: historyMap } = useRatingHistory(ids, ratingContext);

  const rows = useMemo(() => {
    return currentPlayers.map((p) => {
      const pts = historyMap[String(p.player_id)] || [];
      const withOvr = pts.filter((x) => Number.isFinite(Number(x.ovr)));
      const withPot = pts.filter((x) => Number.isFinite(Number(x.pot)));
      const firstOvr = withOvr.length >= 2 ? Number(withOvr[0].ovr) : null;
      const lastOvr = withOvr.length ? Number(withOvr[withOvr.length - 1].ovr) : (Number.isFinite(Number(p.overall)) ? Number(p.overall) : null);
      const dOvr = firstOvr !== null && lastOvr !== null ? lastOvr - firstOvr : (Number.isFinite(Number(p.ovr_delta)) ? Number(p.ovr_delta) : 0);

      const firstPot = withPot.length >= 2 ? Number(withPot[0].pot) : null;
      const lastPot = withPot.length ? Number(withPot[withPot.length - 1].pot) : (Number.isFinite(Number(p.potential)) ? Number(p.potential) : null);
      const dPot = firstPot !== null && lastPot !== null ? lastPot - firstPot : (Number.isFinite(Number(p.pot_delta)) ? Number(p.pot_delta) : 0);

      const ovr = Number.isFinite(Number(p.overall)) ? Number(p.overall) : lastOvr;
      const pot = Number.isFinite(Number(p.potential)) ? Number(p.potential) : lastPot;
      const age = Number.isFinite(Number(p.age)) ? Number(p.age) : null;
      const growth = ovr !== null && pot !== null ? Math.max(0, pot - ovr) : null;

      let chipTone = "";
      let tagLabel = tr("STEADY");
      if (dPot > 0) { chipTone = "gold"; tagLabel = `POT +${dPot}`; }
      else if (dOvr >= 2) { chipTone = "green"; tagLabel = tr("SURGE +{dOvr}", { dOvr }); }
      else if (dOvr > 0) { chipTone = "green"; tagLabel = `OVR +${dOvr}`; }
      else if (dOvr < 0) { chipTone = "red"; tagLabel = `OVR ${dOvr}`; }
      else if (age !== null && age <= 23 && growth !== null && growth >= 6) { chipTone = "blue"; tagLabel = tr("+{growth} ROOM", { growth }); }
      else if (age !== null && age >= 30) { chipTone = "red"; tagLabel = tr("30+ WATCH"); }

      return {
        player: p,
        playerId: p.player_id,
        name: displayPlayerName(p),
        pos: p.position || "—",
        age,
        ovr,
        pot,
        firstOvr,
        firstPot,
        dOvr,
        dPot,
        growth,
        pointsCount: pts.length,
        chipTone,
        tagLabel,
      };
    });
  }, [currentPlayers, historyMap, displayPlayerName]);

  const counts = useMemo(() => ({
    ALL: rows.length,
    RISING: rows.filter((r) => r.dOvr > 0).length,
    FALLING: rows.filter((r) => r.dOvr < 0).length,
    POT: rows.filter((r) => r.dPot !== 0).length,
    U23: rows.filter((r) => r.age !== null && r.age <= 23 && (r.growth ?? 0) >= 4).length,
    AGING: rows.filter((r) => r.age !== null && r.age >= 30).length,
  }), [rows]);

  const needle = query.trim().toLowerCase();

  const filtered = useMemo(() => {
    const base = rows.filter((r) => {
      if (filter === "RISING" && !(r.dOvr > 0)) return false;
      if (filter === "FALLING" && !(r.dOvr < 0)) return false;
      if (filter === "POT" && r.dPot === 0) return false;
      if (filter === "U23" && !(r.age !== null && r.age <= 23 && (r.growth ?? 0) >= 4)) return false;
      if (filter === "AGING" && !(r.age !== null && r.age >= 30)) return false;
      if (needle && !r.name.toLowerCase().includes(needle) && !String(r.pos).toLowerCase().includes(needle)) return false;
      return true;
    });
    return [...base].sort((a, b) => {
      if (sortKey === "name") return a.name.localeCompare(b.name);
      if (sortKey === "age") return (a.age ?? 99) - (b.age ?? 99) || (b.growth ?? -1) - (a.growth ?? -1);
      if (sortKey === "ovr") return (b.ovr ?? -1) - (a.ovr ?? -1) || (b.pot ?? -1) - (a.pot ?? -1);
      if (sortKey === "pot") return (b.pot ?? -1) - (a.pot ?? -1) || (b.growth ?? -1) - (a.growth ?? -1);
      if (sortKey === "growth") return (b.growth ?? -1) - (a.growth ?? -1) || (a.age ?? 99) - (b.age ?? 99);
      if (sortKey === "dPot") return b.dPot - a.dPot || b.dOvr - a.dOvr || (b.growth ?? -1) - (a.growth ?? -1);
      return b.dOvr - a.dOvr || (b.growth ?? -1) - (a.growth ?? -1) || (b.ovr ?? -1) - (a.ovr ?? -1);
    });
  }, [rows, filter, needle, sortKey]);

  const hasMultiSnap = useMemo(() => rows.some((r) => r.pointsCount >= 2), [rows]);
  const activeRow = filtered.find((r) => r.playerId === selectedId) || filtered[0] || null;

  const filterTabs = [
    ["ALL", t("dev.all"), counts.ALL],
    ["RISING", t("dev.rising"), counts.RISING],
    ["FALLING", t("dev.falling"), counts.FALLING],
    ["POT", t("dev.potChanges"), counts.POT],
    ["U23", t("dev.u23Growth"), counts.U23],
    ["AGING", t("dev.aging"), counts.AGING],
  ];

  return (
    <div className="mt-stage">
      <section className="mt-squad">
        <div className="mt-squad-bar">
          <strong>{t("dev.title").toLocaleUpperCase(activeLocale())}</strong>
          <small>{tr("{count} PLAYERS", { count: filtered.length })}{!hasMultiSnap && status === "ready" ? tr(" · BASELINE SNAPSHOT") : ""}</small>
          <label className="mt-search">
            <Search size={14} />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={tr("Filter squad")} />
            {query && <button type="button" onClick={() => setQuery("")} aria-label={tr("Clear search")}><X size={12} /></button>}
          </label>
          <label className="mt-sort">
            <span>{tr("SORT")}</span>
            <select value={sortKey} onChange={(e) => setSortKey(e.target.value)}>
              <option value="dOvr">OVR Δ</option>
              <option value="growth">{tr("Growth room")}</option>
              <option value="ovr">{tr("Overall")}</option>
              <option value="pot">{tr("Potential")}</option>
              <option value="dPot">POT Δ</option>
              <option value="age">{tr("Youngest")}</option>
              <option value="name">{tr("Name")}</option>
            </select>
          </label>
        </div>

        <div className="mt-views">
          {filterTabs.map(([id, label, count]) => (
            <button key={id} type="button" className={filter === id ? "active" : ""} onClick={() => setFilter(id)}>
              {label}<b>{count}</b>
            </button>
          ))}
        </div>

        <div className="mt-scroll">
          <div className="mt-cols mt-dev-cols">
            <span>POS</span>
            <span>{tr("PLAYER")}</span>
            <span>{tr("AGE")}</span>
            <span>OVR</span>
            <span>Δ OVR</span>
            <span>POT</span>
            <span>Δ POT</span>
            <span>{tr("ROOM")}</span>
            <span>{tr("TRAJECTORY")}</span>
          </div>

          {filtered.map((r, idx) => {
            const selected = activeRow?.playerId === r.playerId;
            const roomPct = Math.min(100, Math.round(((r.growth ?? 0) / 22) * 100));
            return (
              <button
                type="button"
                key={r.playerId}
                className={`mt-row mt-dev-row ${selected ? "selected" : ""}`}
                style={{ "--d": `${Math.min(idx * 12, 240)}ms` }}
                onClick={() => setSelectedId(r.playerId)}
                onDoubleClick={() => onOpenPlayer(r.player)}
              >
                <span className="pos">{r.pos}</span>
                <span className="nm"><strong lang="en">{r.name}</strong></span>
                <span className="num dim">{r.age ?? "—"}</span>
                <span className={`num ovr tier-${tier(r.ovr)}`}>{r.ovr ?? "—"}</span>
                <span className={`num ${r.dOvr > 0 ? "up" : r.dOvr < 0 ? "down" : "dim"}`}>
                  {r.dOvr !== 0 ? signed(r.dOvr) : "—"}
                </span>
                <span className={`num tier-${tier(r.pot)}`}>{r.pot ?? "—"}</span>
                <span className={`num ${r.dPot > 0 ? "up" : r.dPot < 0 ? "down" : "dim"}`}>
                  {r.dPot !== 0 ? signed(r.dPot) : "—"}
                </span>
                <span className="mt-dev-room">
                  <b>{r.growth !== null ? `+${r.growth}` : "—"}</b>
                  <i><u style={{ width: `${roomPct}%` }} /></i>
                </span>
                <span className="tr">
                  <em className={`mt-chip ${r.chipTone}`}>{r.tagLabel}</em>
                </span>
              </button>
            );
          })}

          {!filtered.length && <div className="mt-none">{tr("No squad players match this development filter.")}</div>}
        </div>
      </section>

      {activeRow ? (
        <aside className="mt-dossier mt-dev-dossier">
          <div className="mt-dossier-top">
            <span className="mt-kicker">{tr("{pos} · {value} · DEVELOPMENT FILE", { pos: activeRow.pos, value: activeRow.age !== null ? tr("{age} YRS", { age: activeRow.age }) : tr("AGE UNKNOWN") })}</span>
            <h2 lang="en">{activeRow.name}</h2>
            <p>{!hasMultiSnap && status === "ready" ? t("dev.singleSnap") : tr("{count} recorded progression points across this branch.", { count: activeRow.pointsCount })}</p>
          </div>

          <div className="mt-ratings">
            <div className="mt-rating main">
              <small>OVR</small>
              <b>{activeRow.ovr ?? "—"}</b>
              {activeRow.dOvr !== 0 && <em className={activeRow.dOvr > 0 ? "up" : "down"}>{signed(activeRow.dOvr)}</em>}
            </div>
            <div className="mt-rating">
              <small>POT</small>
              <b>{activeRow.pot ?? "—"}</b>
              {activeRow.dPot !== 0 && <em className={activeRow.dPot > 0 ? "up" : "down"}>{signed(activeRow.dPot)}</em>}
            </div>
          </div>

          <dl className="mt-facts">
            <div><dt>{tr("Growth ceiling")}</dt><dd>{activeRow.growth !== null ? `+${activeRow.growth} OVR` : "—"}</dd></div>
            <div><dt>{tr("Status")}</dt><dd>{activeRow.tagLabel}</dd></div>
            <div><dt>{tr("OVR trajectory")}</dt><dd>{activeRow.firstOvr !== null ? `${activeRow.firstOvr} → ${activeRow.ovr}` : tr("{value} (base)", { value: activeRow.ovr ?? "—" })}</dd></div>
            <div><dt>{tr("POT trajectory")}</dt><dd>{activeRow.firstPot !== null ? `${activeRow.firstPot} → ${activeRow.pot}` : tr("{value} (base)", { value: activeRow.pot ?? "—" })}</dd></div>
          </dl>

          <div className="mt-dev-chart">
            <RatingHistory playerId={activeRow.playerId} context={ratingContext} />
          </div>

          <button type="button" className="mt-open" onClick={() => onOpenPlayer(activeRow.player)}>
            {tr("OPEN FULL PLAYER PROFILE")}<ArrowRight size={17} />
          </button>
        </aside>
      ) : (
        <aside className="mt-dossier mt-none">{tr("Select a player to inspect development.")}</aside>
      )}
    </div>
  );
}
