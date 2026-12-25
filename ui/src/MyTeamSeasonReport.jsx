import { useEffect, useMemo, useState } from "react";
import { Search, X } from "lucide-react";
import { useRatingHistory } from "./RatingHistory.jsx";
import { activeLocale, tr, useI18n } from "./i18n.js";

function ovrTier(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "mid";
  if (n >= 85) return "elite";
  if (n >= 75) return "high";
  if (n >= 65) return "mid";
  if (n >= 50) return "low";
  return "sub";
}

function ratingTier(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "mid";
  if (n >= 7.5) return "elite";
  if (n >= 7.0) return "high";
  if (n >= 6.5) return "mid";
  return "low";
}

export function MyTeamSeasonReport({
  clubName,
  currentPlayers,
  timelineModel,
  ratingContext,
  displayPlayerName,
  formatEuroShort,
  mtContract,
  onOpenPlayer,
}) {
  const { t } = useI18n();
  const [usage, setUsage] = useState(null);
  const [view, setView] = useState("ALL");
  const [query, setQuery] = useState("");
  const [sortBy, setSortBy] = useState("minutes");

  const ids = useMemo(
    () => currentPlayers.map((p) => p.player_id).filter((id) => Number.isInteger(id)).slice(0, 120),
    [currentPlayers],
  );
  const { players: historyMap } = useRatingHistory(ids, ratingContext);

  useEffect(() => {
    setUsage(null); // never show the previous career's minutes while the new ones load
    const cid = ratingContext?.careerId ?? ratingContext?.career_id;
    const bid = ratingContext?.branchId ?? ratingContext?.branch_id;
    const sid = ratingContext?.snapshotId ?? ratingContext?.snapshot_id;
    if (!cid || !bid) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ career_id: String(cid), branch_id: String(bid) });
    if (sid) params.set("snapshot_id", String(sid));
    fetch(`/api/my-team/match-usage?${params.toString()}`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => { if (!controller.signal.aborted && payload) setUsage(payload); })
      .catch(() => {});
    return () => controller.abort();
  }, [ratingContext?.careerId, ratingContext?.career_id, ratingContext?.branchId, ratingContext?.branch_id, ratingContext?.snapshotId, ratingContext?.snapshot_id]);

  const metrics = useMemo(() => {
    const wages = currentPlayers.reduce((s, p) => s + (Number(p.weekly_wage) || 0), 0);
    const ages = currentPlayers.map((p) => Number(p.age)).filter(Number.isFinite);
    const ovrs = currentPlayers.map((p) => Number(p.overall)).filter(Number.isFinite);
    const avgAge = ages.length ? (ages.reduce((a, b) => a + b, 0) / ages.length).toFixed(1) : "—";
    const avgOvr = ovrs.length ? (ovrs.reduce((a, b) => a + b, 0) / ovrs.length).toFixed(1) : "—";
    const expiring = currentPlayers
      .filter((p) => mtContract(p).tone === "expiring")
      .sort((a, b) => (Number(b.overall) || 0) - (Number(a.overall) || 0));
    const nextSeasonExpiring = currentPlayers
      .filter((p) => mtContract(p).tone === "warn")
      .sort((a, b) => (Number(b.overall) || 0) - (Number(a.overall) || 0));

    const movers = currentPlayers.map((p) => {
      const pts = historyMap[String(p.player_id)] || [];
      const withOvr = pts.filter((x) => Number.isFinite(Number(x.ovr)));
      const dOvr = withOvr.length >= 2
        ? Number(withOvr[withOvr.length - 1].ovr) - Number(withOvr[0].ovr)
        : (Number.isFinite(Number(p.ovr_delta)) ? Number(p.ovr_delta) : 0);
      return { player: p, dOvr };
    });
    const topRisers = movers.filter((m) => m.dOvr > 0).sort((a, b) => b.dOvr - a.dOvr).slice(0, 4);
    const topFallers = movers.filter((m) => m.dOvr < 0).sort((a, b) => a.dOvr - b.dOvr).slice(0, 4);
    const u21 = currentPlayers.filter((p) => Number.isFinite(Number(p.age)) && Number(p.age) <= 21);
    const core = currentPlayers.filter((p) => Number.isFinite(Number(p.age)) && Number(p.age) >= 22 && Number(p.age) <= 28);
    const vets = currentPlayers.filter((p) => Number.isFinite(Number(p.age)) && Number(p.age) >= 29);

    return { wages, avgAge, avgOvr, expiring, nextSeasonExpiring, topRisers, topFallers, u21, core, vets };
  }, [currentPlayers, historyMap, mtContract]);

  const hasUsage = Boolean(usage && usage.status === "VERIFIED" && usage.match_count > 0);
  const cappedWindow = Boolean(usage?.capped_window);
  const effectiveMatches = cappedWindow ? Math.min(usage?.match_count || 15, 15) : (usage?.match_count || 1);
  const maxMins = Math.max(90, effectiveMatches * 90);
  const needle = query.trim().toLowerCase();

  const ledger = useMemo(() => {
    const byId = hasUsage ? (usage.players || {}) : {};
    const all = currentPlayers.map((p) => {
      const rec = byId[String(p.player_id)] || null;
      const contract = mtContract(p);
      return {
        player: p,
        name: displayPlayerName(p),
        pos: p.position || "—",
        age: Number.isFinite(Number(p.age)) ? Number(p.age) : null,
        ovr: Number.isFinite(Number(p.overall)) ? Number(p.overall) : null,
        wage: Number(p.weekly_wage) || 0,
        contract,
        appearances: rec?.appearances || 0,
        starts: rec?.starts || 0,
        subs: rec?.sub_appearances || 0,
        minutes: rec?.minutes || 0,
        avgRating: rec?.avg_rating ?? null,
        played: Boolean(rec && rec.appearances > 0),
      };
    });

    const counts = {
      ALL: all.length,
      PLAYED: all.filter((r) => r.played).length,
      UNUSED: all.filter((r) => !r.played).length,
      EXPIRING: all.filter((r) => r.contract.tone === "expiring").length,
    };

    const filtered = all.filter((r) => {
      if (view === "PLAYED" && !r.played) return false;
      if (view === "UNUSED" && r.played) return false;
      if (view === "EXPIRING" && r.contract.tone !== "expiring") return false;
      if (needle && !r.name.toLowerCase().includes(needle) && !String(r.pos).toLowerCase().includes(needle)) return false;
      return true;
    });

    const sortFn = (a, b) => {
      if (sortBy === "rating") return (b.avgRating || 0) - (a.avgRating || 0) || b.minutes - a.minutes || (b.ovr || 0) - (a.ovr || 0);
      if (sortBy === "apps") return b.appearances - a.appearances || b.minutes - a.minutes || (b.ovr || 0) - (a.ovr || 0);
      if (sortBy === "ovr") return (b.ovr || 0) - (a.ovr || 0) || b.minutes - a.minutes;
      if (sortBy === "wage") return b.wage - a.wage || (b.ovr || 0) - (a.ovr || 0);
      return b.minutes - a.minutes || (b.avgRating || 0) - (a.avgRating || 0) || (b.ovr || 0) - (a.ovr || 0);
    };

    const playedRows = filtered.filter((r) => r.played).sort(sortFn);
    const unusedRows = filtered.filter((r) => !r.played).sort((a, b) => (b.ovr || 0) - (a.ovr || 0) || b.wage - a.wage);
    return { counts, playedRows, unusedRows, totalShown: filtered.length };
  }, [currentPlayers, hasUsage, usage, mtContract, displayPlayerName, view, needle, sortBy]);

  const totals = timelineModel?.totals || { arrivals: 0, promotions: 0, departures: 0 };
  const net = totals.arrivals + totals.promotions - totals.departures;

  const viewTabs = hasUsage
    ? [
        ["ALL", tr("ALL SQUAD"), ledger.counts.ALL],
        ["PLAYED", tr("FEATURED"), ledger.counts.PLAYED],
        ["UNUSED", tr("UNUSED"), ledger.counts.UNUSED],
        ["EXPIRING", tr("EXPIRING"), ledger.counts.EXPIRING],
      ]
    : [
        ["ALL", tr("ALL SQUAD"), ledger.counts.ALL],
        ["EXPIRING", tr("EXPIRING"), ledger.counts.EXPIRING],
      ];

  const renderRow = (row, idx) => {
    // Without match data the figures are unknown, not zero.
    const none = (zero) => (hasUsage ? zero : "—");
    const pct = hasUsage ? Math.min(100, Math.round((row.minutes / maxMins) * 100)) : 0;
    const barTone = pct >= 70 ? "tier-elite" : pct >= 35 ? "tier-mid" : "tier-low";
    return (
      <button
        type="button"
        key={row.player.player_id}
        className="mt-row mt-sea-row"
        style={{ "--d": `${Math.min(idx * 12, 240)}ms` }}
        onClick={() => onOpenPlayer(row.player)}
      >
        <span className="pos">{row.pos}</span>
        <span className="nm"><strong lang="en">{row.name}</strong></span>
        <span className="num dim">{row.age ?? "—"}</span>
        <span className={`num ovr tier-${ovrTier(row.ovr)}`}>{row.ovr ?? "—"}</span>
        <span className="num">{row.played ? row.appearances : none("0")}</span>
        <span className="num dim">{row.played ? `${row.starts}/${row.subs}` : "—"}</span>
        <span className="num">{row.played ? `${row.minutes}'` : none("0'")}</span>
        <span className={`mt-sea-meter ${barTone}`}>
          <i><u style={{ width: `${pct}%` }} /></i>
          <b>{hasUsage ? `${pct}%` : "—"}</b>
        </span>
        <span className={`num ovr ${row.avgRating ? `tier-${ratingTier(row.avgRating)}` : "dim"}`}>
          {row.avgRating ? row.avgRating.toFixed(2) : "—"}
        </span>
      </button>
    );
  };

  return (
    <div className="mt-stage">
      <section className="mt-squad">
        <div className="mt-squad-bar">
          <strong>{hasUsage ? t("usage.title").toLocaleUpperCase(activeLocale()) : t("sea.title").toLocaleUpperCase(activeLocale())}</strong>
          <small>
            {hasUsage
              ? cappedWindow
                ? tr("LAST 15 PER PLAYER (EA CAP) · {date_from} → {date_to} · VERIFIED", { date_from: usage.date_from, date_to: usage.date_to })
                : `${usage.match_count} ${t("usage.matches").toLocaleUpperCase(activeLocale())}${usage.source_count > 1 ? tr(" · {count} SAVES MERGED", { count: usage.source_count }) : ""} · ${usage.date_from} → ${usage.date_to} · VERIFIED`
              : `${clubName.toUpperCase()} · ${tr("{count} PLAYERS", { count: ledger.totalShown })}`}
          </small>
          <label className="mt-search">
            <Search size={14} />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={tr("Filter squad")} />
            {query && <button type="button" onClick={() => setQuery("")} aria-label={tr("Clear search")}><X size={12} /></button>}
          </label>
          <label className="mt-sort">
            <span>{tr("SORT")}</span>
            <select value={sortBy} onChange={(e) => setSortBy(e.target.value)}>
              <option value="minutes">{t("usage.minutes")}</option>
              <option value="rating">{t("usage.avgRating")}</option>
              <option value="apps">{t("usage.apps")}</option>
              <option value="ovr">{tr("Overall")}</option>
              <option value="wage">{tr("Wage")}</option>
            </select>
          </label>
        </div>

        <div className="mt-views">
          {viewTabs.map(([id, label, count]) => (
            <button key={id} type="button" className={view === id ? "active" : ""} onClick={() => setView(id)}>
              {label}<b>{count}</b>
            </button>
          ))}
        </div>

        <div className="mt-scroll">
          <div className="mt-cols mt-sea-cols">
            <span>POS</span>
            <span>{tr("PLAYER")}</span>
            <span>{tr("AGE")}</span>
            <span>OVR</span>
            <span>{tr("APPS")}</span>
            <span>{tr("11/SUB")}</span>
            <span>{tr("MINS")}</span>
            <span>{tr("SHARE")}</span>
            <span>{tr("AVG RTG")}</span>
          </div>

          {ledger.playedRows.length > 0 && (
            <div className="mt-group">
              {view === "ALL" && ledger.unusedRows.length > 0 && (
                <h3>{tr("FEATURED IN LAST {count} MATCHES", { count: usage?.match_count })}<b>{ledger.playedRows.length}</b></h3>
              )}
              {ledger.playedRows.map((row, i) => renderRow(row, i))}
            </div>
          )}

          {ledger.unusedRows.length > 0 && (
            <div className="mt-group">
              {hasUsage && <h3>{t("usage.unused").toLocaleUpperCase(activeLocale())}<b>{ledger.unusedRows.length}</b></h3>}
              {ledger.unusedRows.map((row, i) => renderRow(row, i))}
            </div>
          )}

          {!ledger.totalShown && <div className="mt-none">{tr("No squad players match this view.")}</div>}
        </div>
      </section>

      <aside className="mt-tl-side">
        <div className="mt-tl-card mt-tl-lead">
          <h3>{t("sea.title")}</h3>
          <div className="flow">
            <div className="k-ARRIVAL"><b>{totals.arrivals}</b><span>{t("sea.arrivals")}</span></div>
            <div className="k-PROMOTION"><b>{totals.promotions}</b><span>{t("sea.promotions")}</span></div>
            <div className="k-DEPARTURE"><b>{totals.departures}</b><span>{t("sea.departures")}</span></div>
            <div className="net"><b>{net > 0 ? `+${net}` : net}</b><span>{t("sea.netFlow")}</span></div>
          </div>
          <dl className="mt-facts mt-side-facts">
            <div><dt>{t("sea.wageBill")}</dt><dd>{metrics.wages ? formatEuroShort(metrics.wages) : "—"}</dd></div>
            <div><dt>{t("sea.avgAge")}</dt><dd>{metrics.avgAge}</dd></div>
            <div><dt>{tr("Average OVR")}</dt><dd>{metrics.avgOvr}</dd></div>
            <div><dt>{tr("Match window")}</dt><dd>{hasUsage ? tr("{count} games", { count: usage.match_count }) : "—"}</dd></div>
          </dl>
        </div>

        <div className="mt-tl-card mt-tl-alert">
          <h3>{t("sea.expiringTitle")} · {metrics.expiring.length}</h3>
          {metrics.expiring.length > 0 ? (
            metrics.expiring.map((p) => (
              <button type="button" className="hl" key={p.player_id} onClick={() => onOpenPlayer(p)}>
                <small>{tr("{value} · AGE {value2} · {value3}", { value: p.position || "—", value2: p.age ?? "—", value3: Number(p.weekly_wage) > 0 ? `${formatEuroShort(Number(p.weekly_wage))}/W` : tr("WAGE —") })}</small>
                <strong lang="en">{displayPlayerName(p)}</strong>
                <span>OVR {p.overall ?? "—"} · POT {p.potential ?? "—"}</span>
              </button>
            ))
          ) : (
            <p className="mt-muted">{t("sea.noExpiring")}</p>
          )}
          {metrics.nextSeasonExpiring.length > 0 && (
            <p className="rm-foot">{tr("Next season ({count}): {value}{value2}", { count: metrics.nextSeasonExpiring.length, value: metrics.nextSeasonExpiring.slice(0, 4).map((p) => displayPlayerName(p)).join(", "), value2: metrics.nextSeasonExpiring.length > 4 ? "…" : "" })}</p>
          )}
        </div>

        <div className="mt-tl-card">
          <h3>{tr("Age structure")}</h3>
          <div className="mt-bars mt-age-bars">
            {[
              ["U21", metrics.u21.length, "tier-elite"],
              ["22–28", metrics.core.length, "tier-mid"],
              ["29+", metrics.vets.length, "tier-low"],
            ].map(([label, count, cls]) => {
              const pct = currentPlayers.length ? Math.round((count / currentPlayers.length) * 100) : 0;
              return (
                <div key={label} className={`mt-bar ${cls}`}>
                  <span>{label}</span>
                  <i><u style={{ width: `${pct}%` }} /></i>
                  <b>{count}</b>
                </div>
              );
            })}
          </div>
        </div>

        {(metrics.topRisers.length > 0 || metrics.topFallers.length > 0) && (
          <div className="mt-tl-card">
            <h3>{t("ov.topRisers")}</h3>
            {metrics.topRisers.map(({ player: p, dOvr }) => (
              <button type="button" className="hl" key={p.player_id} onClick={() => onOpenPlayer(p)}>
                <small>{p.position || "—"} · OVR {p.overall ?? "—"} / POT {p.potential ?? "—"}</small>
                <strong lang="en">{displayPlayerName(p)}</strong>
                <span className="up">+{dOvr} OVR</span>
              </button>
            ))}
            {metrics.topFallers.map(({ player: p, dOvr }) => (
              <button type="button" className="hl" key={p.player_id} onClick={() => onOpenPlayer(p)}>
                <small>{tr("{value} · AGE {value2} · OVR {value3}", { value: p.position || "—", value2: p.age ?? "—", value3: p.overall ?? "—" })}</small>
                <strong lang="en">{displayPlayerName(p)}</strong>
                <span className="down">{dOvr} OVR</span>
              </button>
            ))}
          </div>
        )}

        <p className="mt-tl-tip">{hasUsage ? t("usage.verifiedNote") : t("sea.matchNote")}</p>
      </aside>
    </div>
  );
}
