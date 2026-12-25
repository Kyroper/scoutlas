import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowRight, ArrowUp, Copy, Download, GitCompareArrows, Search, Star, X } from "lucide-react";
import { useVirtualizer } from "@tanstack/react-virtual";
import { perWeek, tr, useI18n } from "./i18n.js";
import { CANDIDATE_DISCLAIMER, formatBirthdate } from "./candidateEngine.js";
import { WatchlistCompare } from "./WatchlistCompare.jsx";
import { downloadCsv, formatWatchlistMarkdown, isPreContractEligible } from "./playerAnalytics.js";
import { PlayerFlag, PlayerMonogram, TeamMark } from "./PlayerMarks.jsx";
import { POSITIONS, cardStats, compareNullable, displayPlayerName, estimateMarketValue, formatEuroShort, normalizeText, playerPositions, presentationTeam, teamLabel } from "./playerHelpers.js";
import "./flat.css";
import "./watchlist.css";

function StarBtn({ on, onToggle }) {
  const label = on ? tr("Remove from watchlist") : tr("Add to watchlist");
  return <button type="button" className={`wb-act ${on ? "is-on" : ""}`} onClick={onToggle} title={label} aria-label={label} aria-pressed={on}><Star size={17} fill={on ? "currentColor" : "none"} /></button>;
}

function CompareBtn({ on, onToggle }) {
  const { t } = useI18n();
  const label = on ? t("cmp.added") : t("cmp.add");
  return <button type="button" className={`wb-act is-compare ${on ? "is-on" : ""}`} onClick={onToggle} title={label} aria-label={label} aria-pressed={on}><GitCompareArrows size={16} /></button>;
}

/** Portrait, name, flag and one line under it. The button makes the row reachable with the keyboard. */
function PlayerCell({ player, name, detail, onOpen, extra = null }) {
  return <button type="button" className="wb-player" onClick={(e) => { e.stopPropagation(); onOpen(); }}>
    <PlayerMonogram player={player} />
    <span>
      <b><span lang="en" className="fl-ellipsis">{name}</span><PlayerFlag iso={player.nationality_iso} name={player.nationality_name || player.nationality} />{extra}</b>
      <small className="fl-ellipsis">{detail}</small>
    </span>
  </button>;
}

function Rating({ value, delta = 0 }) {
  return <span className="wb-num"><b>{value ?? "—"}</b>{delta !== 0 && <em className={delta > 0 ? "is-up" : "is-down"}>{delta > 0 ? `+${delta}` : delta}</em>}</span>;
}

function SearchBox({ value, onChange, placeholder }) {
  return <label className="wb-search">
    <Search size={17} />
    <input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} aria-label={placeholder} />
    {value && <button type="button" onClick={() => onChange("")} aria-label={tr("Clear")}><X size={15} /></button>}
  </label>;
}

function Empty({ title, text, children = null }) {
  return <div className="wb-empty"><h2>{title}</h2><p>{text}</p>{children && <div>{children}</div>}</div>;
}

function candidateKind(candidate) {
  return candidate.candidate_type === "REGEN_CANDIDATE" ? tr("Regen") : candidate.candidate_type === "PREGEN_CANDIDATE" ? tr("Pre-gen") : tr("Elite Gen");
}

/** Right side of the radar: who the candidate is, who it was matched with, and the evidence for it. */
function CandidateDetail({ candidate, watched, onToggleWatchlist, onOpen }) {
  const { player, target_player: target } = candidate;
  const kind = candidate.candidate_type === "REGEN_CANDIDATE" ? tr("Retired Star Regen") : candidate.candidate_type === "PREGEN_CANDIDATE" ? tr("Same-Club Pre-gen") : tr("Career-Generated Wonderkid");
  return <aside className="wb-detail fl-scroll">
    <div className="wb-detail-top">
      <PlayerMonogram player={player} />
      <div>
        <small>{target ? kind : tr("Career-Generated Wonderkid")}</small>
        <h2 lang="en">{displayPlayerName(player)}</h2>
        <small className="fl-ellipsis">{[player.position, player.age ? tr("{value} yrs", { value: player.age }) : null, teamLabel(player)].filter(Boolean).join(" · ")}</small>
      </div>
    </div>
    <div className="wb-lineage">
      {target
        ? <p><span><b lang="en">{target.display_name}</b><small>{tr("Born {birthdate} · Pos: {value}", { birthdate: formatBirthdate(target.birthdate), value: target.positions?.join(", ") || target.position || "—" })}</small></span><strong>{target.potential ?? "—"}</strong></p>
        : <p><span>{tr("No retired/same-club parent matched")}</span></p>}
      <p className="is-now"><span><b lang="en">{displayPlayerName(player)}</b><small>{tr("Born {birthdate} · Pos: {value}", { birthdate: formatBirthdate(player.birthdate), value: player.positions?.join(", ") || player.position || "—" })}</small></span><strong>{player.potential ?? "—"}</strong></p>
    </div>
    <div className="wb-detail-actions">
      <button type="button" className={`fl-btn ${watched ? "" : "is-primary"}`} onClick={onToggleWatchlist}><Star size={16} fill={watched ? "currentColor" : "none"} />{watched ? tr("In Watchlist") : tr("Add to Watchlist")}</button>
      <button type="button" className="fl-btn" onClick={onOpen}>{tr("Profile")}<ArrowRight size={16} /></button>
    </div>
    <h3>{tr("Matched Evidence Criteria")}<small>{candidate.confidence}</small></h3>
    <dl className="wb-evidence">{candidate.matched_criteria.map((item, index) => <div key={index}><dt>{item.field}</dt><dd>{item.detail}</dd></div>)}</dl>
    {candidate.unmatched_randomized_fields.length > 0 && <>
      <h3>{tr("Randomized / Non-Inherited Attributes")}</h3>
      <p className="wb-note">{tr("The game engine rerolls these fields randomly upon candidate creation:")}{" "}{candidate.unmatched_randomized_fields.map((field) => tr(RANDOMIZED_FIELD_LABELS[field] || field)).join(", ")}</p>
    </>}
  </aside>;
}

function SortHead({ sortKey, label, sort, onSort }) {
  const active = sort.key === sortKey;
  return <button type="button" className={active ? "is-sorted" : ""} onClick={() => onSort(sortKey)} aria-sort={active ? (sort.dir === "asc" ? "ascending" : "descending") : "none"} title={tr("Sort by {label}", { label })}>
    {label}{active && (sort.dir === "asc" ? <ArrowUp size={13} /> : <ArrowDown size={13} />)}
  </button>;
}

const PRIORITY_ORDER = { PRIMARY: 1, JANUARY: 2, FREE: 3, LOAN: 4, BACKUP: 5 };

const PRIORITY_OPTIONS = ["NONE", "PRIMARY", "BACKUP", "JANUARY", "FREE", "LOAN"];

export default function WatchlistPage({
  catalog, watchlist, candidates, scope, onPlayer, onToggleWatchlist, onUpdateWatchlist = () => {},
  isWatched, isCompared = () => false, onToggleCompare = () => {}, onAddManyCompare = () => {},
  comparePlayers = [], onRemoveCompare = () => {}, onClearCompare = () => {}, tabTrigger = null,
  onNavigate, activeSnapshot, clubTenure = null, myTeam = null,
}) {
  const { t } = useI18n();
  const [subTab, setSubTab] = useState("saved");
  useEffect(() => {
    if (tabTrigger?.tab) setSubTab(tabTrigger.tab);
  }, [tabTrigger]);
  const [candidateFilter, setCandidateFilter] = useState("ALL");
  const [search, setSearch] = useState("");
  const [pickedCandidate, setPickedCandidate] = useState(null);
  const [tbPriority, setTbPriority] = useState("ALL");
  const [tbPosition, setTbPosition] = useState("ALL");
  const [tbSort, setTbSort] = useState("added");
  const [copiedMd, setCopiedMd] = useState(false);

  const [expiringRange, setExpiringRange] = useState({ ovrMin: "", ovrMax: "", potMin: "80", potMax: "", ageMin: "", ageMax: "" });
  const [expPos, setExpPos] = useState("ALL");
  const [expPreContract, setExpPreContract] = useState(false);
  const [expSort, setExpSort] = useState({ key: "potential", dir: "desc" });
  const expScrollRef = useRef(null);

  const catalogById = useMemo(() => new Map(catalog.map((p) => [p.player_id, p])), [catalog]);

  const toggleExpSort = (key) => setExpSort((cur) => (cur.key === key ? { key, dir: cur.dir === "desc" ? "asc" : "desc" } : { key, dir: key === "name" || key === "team" ? "asc" : "desc" }));
  const setExpiringField = (key, value) => setExpiringRange((cur) => ({ ...cur, [key]: value.replace(/[^0-9]/g, "").slice(0, 2) }));
  const expiringManagedId = myTeam?.managed_club_id ?? clubTenure?.club_id;

  const expiringAll = useMemo(() => catalog.filter((p) => (
    p.contract_years_remaining === 0 && p.contract_years_remaining_status === "COMPUTED"
    && Number(p.potential) >= 50
    && ![111591, 131367, 112263].includes(p.team_id)
    && !(expiringManagedId != null && String(p.team_id) === String(expiringManagedId))
  )).sort((a, b) => (Number(b.potential) - Number(a.potential)) || (Number(b.overall) - Number(a.overall))), [catalog, expiringManagedId]);

  const expiringList = useMemo(() => {
    const query = normalizeText(search);
    const inRange = (value, lo, hi) => { const n = Number(value); return Number.isFinite(n) && (lo === "" || n >= Number(lo)) && (hi === "" || n <= Number(hi)); };
    const filtered = expiringAll.filter((p) => (
      (!expPreContract || isPreContractEligible(p, expiringManagedId))
      && (expPos === "ALL" || String(p.position || "").toUpperCase() === expPos)
      && inRange(p.overall, expiringRange.ovrMin, expiringRange.ovrMax)
      && inRange(p.potential, expiringRange.potMin, expiringRange.potMax)
      && inRange(p.age, expiringRange.ageMin, expiringRange.ageMax)
      && (!query || [p.display_name, p.team, p.league, p.nationality_name, p.position].filter(Boolean).some((v) => normalizeText(v).includes(query)))
    ));
    const number = (value) => (value == null ? NaN : Number(value)); // an unknown value sorts last, not as 0
    const accessors = {
      name: (p) => normalizeText(p.display_name || ""),
      overall: (p) => number(p.overall),
      potential: (p) => number(p.potential),
      age: (p) => number(p.age),
      team: (p) => normalizeText(p.team || ""),
      wage: (p) => number(p.weekly_wage),
      value: (p) => { const e = estimateMarketValue(p); return e ? e.mid : NaN; },
      clause: (p) => number(p.release_clause),
    };
    const read = accessors[expSort.key] || accessors.potential;
    const sign = expSort.dir === "asc" ? 1 : -1;
    return [...filtered].sort((a, b) => {
      const va = read(a); const vb = read(b);
      const missingA = va === "" || Number.isNaN(va); const missingB = vb === "" || Number.isNaN(vb);
      if (missingA !== missingB) return missingA ? 1 : -1;
      if (!missingA && va !== vb) return (va < vb ? -1 : 1) * sign;
      return (Number(b.overall) - Number(a.overall)) || (Number(b.potential) - Number(a.potential)) || String(a.display_name).localeCompare(String(b.display_name));
    });
  }, [expiringAll, expiringRange, expPreContract, expPos, expiringManagedId, search, expSort]);

  const expVirtualizer = useVirtualizer({
    count: expiringList.length,
    getScrollElement: () => expScrollRef.current,
    estimateSize: () => 62,
    overscan: 8,
  });

  const [candMinPot, setCandMinPot] = useState(80);
  const regens = useMemo(() => candidates.filter((c) => c.candidate_type === "REGEN_CANDIDATE" && Number(c.player?.potential || 0) >= candMinPot), [candidates, candMinPot]);
  const pregens = useMemo(() => candidates.filter((c) => c.candidate_type === "PREGEN_CANDIDATE" && Number(c.player?.potential || 0) >= candMinPot), [candidates, candMinPot]);
  const unmatchedGens = useMemo(() => candidates.filter((c) => c.candidate_type === "GENERATED_WONDERKID" && Number(c.player?.potential || 0) >= candMinPot), [candidates, candMinPot]);
  const highConf = useMemo(() => candidates.filter((c) => c.confidence === "HIGH HEURISTIC" && Number(c.player?.potential || 0) >= candMinPot), [candidates, candMinPot]);

  const spotlightCandidates = useMemo(() => {
    const strong = candidates.filter((c) => Number(c.player?.potential) >= 85);
    const regenList = strong.filter((c) => c.candidate_type === "REGEN_CANDIDATE");
    const pregenList = strong.filter((c) => c.candidate_type === "PREGEN_CANDIDATE" && c.is_same_club && c.confidence === "HIGH HEURISTIC");
    return [...regenList.slice(0, 4), ...pregenList.slice(0, 2)];
  }, [candidates]);

  const filteredCandidates = useMemo(() => {
    const query = normalizeText(search);
    return candidates.filter((c) => {
      if (c.player?.potential === null || c.player?.potential === undefined || c.player.potential < candMinPot) return false;
      if (candidateFilter === "ALL" && c.candidate_type === "GENERATED_WONDERKID") return false;
      if (candidateFilter === "REGEN" && c.candidate_type !== "REGEN_CANDIDATE") return false;
      if (candidateFilter === "PREGEN" && c.candidate_type !== "PREGEN_CANDIDATE") return false;
      if (candidateFilter === "GEN" && c.candidate_type !== "GENERATED_WONDERKID") return false;
      if (candidateFilter === "HIGH" && c.confidence !== "HIGH HEURISTIC") return false;
      if (!query) return true;
      const cName = normalizeText(displayPlayerName(c.player));
      const tName = normalizeText(c.target_player?.display_name || "");
      const nat = normalizeText(c.player.nationality || c.player.nationality_name || "");
      const team = normalizeText(teamLabel(c.player));
      return cName.includes(query) || tName.includes(query) || nat.includes(query) || team.includes(query);
    }).sort((left, right) => compareNullable(right.player?.potential, left.player?.potential) || compareNullable(right.player?.overall, left.player?.overall));
  }, [candidates, candidateFilter, candMinPot, search]);

  // Live-join watchlist targets with active catalog so OVR/POT/Age/Club/Contract stay current + track deltas since pinning
  const liveWatchlist = useMemo(() => {
    return watchlist.map((item) => {
      const live = catalogById.get(item.player_id);
      const baseOvr = item.added_overall ?? item.overall;
      const basePot = item.added_potential ?? item.potential;
      if (!live) {
        return { ...item, _live: null, _gone: catalog.length > 0, _dOvr: 0, _dPot: 0, _baseOvr: baseOvr, _basePot: basePot };
      }
      const dOvr = Number.isFinite(Number(live.overall)) && Number.isFinite(Number(baseOvr)) ? Number(live.overall) - Number(baseOvr) : 0;
      const dPot = Number.isFinite(Number(live.potential)) && Number.isFinite(Number(basePot)) ? Number(live.potential) - Number(basePot) : 0;
      return {
        ...live,
        note: item.note ?? "",
        priority: item.priority || null,
        target_position: item.target_position || live.position,
        added_at: item.added_at,
        added_snapshot_id: item.added_snapshot_id,
        candidate_type: item.candidate_type,
        candidate_confidence: item.candidate_confidence,
        candidate_target_name: item.candidate_target_name,
        candidate_target_id: item.candidate_target_id,
        _live: live,
        _gone: false,
        _dOvr: dOvr,
        _dPot: dPot,
        _baseOvr: baseOvr,
        _basePot: basePot,
      };
    });
  }, [watchlist, catalogById, catalog.length]);

  const filteredWatchlist = useMemo(() => {
    const query = normalizeText(search);
    const list = liveWatchlist.filter((p) => {
      if (tbPriority !== "ALL" && (p.priority || "NONE") !== tbPriority) return false;
      if (tbPosition !== "ALL" && String(p.position || "").toUpperCase() !== tbPosition) return false;
      if (!query) return true;
      const name = normalizeText(p.display_name || "");
      const team = normalizeText(p.team || "");
      const nat = normalizeText(p.nationality || p.nationality_name || "");
      const note = normalizeText(p.note || "");
      return name.includes(query) || team.includes(query) || nat.includes(query) || note.includes(query);
    });
    if (tbSort === "added") return list;
    return [...list].sort((a, b) => {
      if (tbSort === "ovr") return (Number(b.overall) || 0) - (Number(a.overall) || 0);
      if (tbSort === "pot") return (Number(b.potential) || 0) - (Number(a.potential) || 0);
      if (tbSort === "age") return (Number(a.age) || 99) - (Number(b.age) || 99);
      if (tbSort === "wage") return (Number(a.weekly_wage) || 1e9) - (Number(b.weekly_wage) || 1e9);
      if (tbSort === "value") {
        const va = estimateMarketValue(a)?.mid ?? 1e12;
        const vb = estimateMarketValue(b)?.mid ?? 1e12;
        return va - vb;
      }
      if (tbSort === "priority") return (PRIORITY_ORDER[a.priority] || 99) - (PRIORITY_ORDER[b.priority] || 99) || (Number(b.potential) || 0) - (Number(a.potential) || 0);
      return 0;
    });
  }, [liveWatchlist, search, tbPriority, tbPosition, tbSort]);

  const handleExportCsv = () => {
    downloadCsv(`scoutlas-transfer-board-${activeSnapshot?.career_date || "export"}.csv`, filteredWatchlist, [
      { label: tr("Player"), get: (r) => r.display_name },
      { label: "ID", get: (r) => r.player_id },
      { label: tr("Pos"), get: (r) => r.position },
      { label: tr("Age"), get: (r) => r.age },
      { label: "OVR", get: (r) => r.overall },
      { label: "POT", get: (r) => r.potential },
      { label: tr("OVR Delta Since Pinned"), get: (r) => r._dOvr },
      { label: tr("Club"), get: (r) => r.team },
      { label: tr("League"), get: (r) => r.league },
      { label: tr("Contract"), get: (r) => r.contract_year || "" },
      { label: tr("Weekly Wage (EUR)"), get: (r) => r.weekly_wage || "" },
      { label: tr("Release Clause (EUR)"), get: (r) => r.release_clause || "" },
      { label: tr("Est. Value Mid (HEURISTIC)"), get: (r) => { const e = estimateMarketValue(r); return e ? Math.round(e.mid) : ""; } },
      { label: tr("Tag"), get: (r) => r.priority || "" },
      { label: tr("Note"), get: (r) => r.note || "" },
    ]);
  };

  const handleCopyMarkdown = () => {
    const md = formatWatchlistMarkdown(filteredWatchlist, estimateMarketValue, formatEuroShort);
    navigator.clipboard?.writeText(md).then(() => {
      setCopiedMd(true);
      window.setTimeout(() => setCopiedMd(false), 2000);
    }).catch(() => {});
  };

  const avgOvr = liveWatchlist.length ? Math.round(liveWatchlist.reduce((sum, p) => sum + (Number(p.overall) || 0), 0) / liveWatchlist.length) : 0;
  const avgPot = liveWatchlist.length ? Math.round(liveWatchlist.reduce((sum, p) => sum + (Number(p.potential) || 0), 0) / liveWatchlist.length) : 0;
  const savedCandidatesCount = liveWatchlist.filter((p) => p.candidate_type).length;
  const risersSincePinned = liveWatchlist.filter((p) => p._dOvr > 0).length;

  const showView = (view) => { setSubTab(view); setSearch(""); };
  const views = [
    ["saved", tr("Saved targets"), watchlist.length],
    ["compare", tr("Compare"), comparePlayers.length],
    ["candidates", tr("Regen / Pre-gen radar"), candidates.length],
    ["expiring", tr("Contracts ending"), expiringAll.filter((p) => Number(p.potential) >= 80).length],
  ];
  const facts = subTab === "saved" && liveWatchlist.length > 0 ? [
    [tr("Live Avg OVR"), avgOvr || "—"],
    [tr("Live Avg POT"), avgPot || "—"],
    [tr("Improved since pinned"), risersSincePinned],
    [tr("Candidates pinned"), savedCandidatesCount],
  ] : subTab === "expiring" ? [
    [tr("Shown"), expiringList.length],
    [tr("Pre-contract (23+)"), expiringList.filter((p) => Number(p.age) >= 23).length],
    ["POT 85+", expiringList.filter((p) => Number(p.potential) >= 85).length],
    [tr("Age 23 or under"), expiringList.filter((p) => Number(p.age) <= 23).length],
  ] : null;
  const candidateFilters = [
    ["ALL", tr("All Matched ({value})", { value: regens.length + pregens.length })],
    ["REGEN", tr("Regens ({count})", { count: regens.length })],
    ["PREGEN", tr("Pre-gens ({count})", { count: pregens.length })],
    ["HIGH", tr("High Confidence ({count})", { count: highConf.length })],
    ["GEN", tr("Elite Gens ({count})", { count: unmatchedGens.length }), tr("Career-generated players (ID > 280k, Age ≤ 22, POT 83+) without a matched parent")],
  ];
  const shownSpotlight = !search && candidateFilter === "ALL" ? spotlightCandidates : [];
  const selected = filteredCandidates.find((c) => c.candidate_id === pickedCandidate) || shownSpotlight.find((c) => c.candidate_id === pickedCandidate) || filteredCandidates[0] || null;
  const openCandidate = (c) => onPlayer(catalogById.get(c.player.player_id) || c.player);
  const comparable = filteredWatchlist.map((p) => p._live).filter(Boolean).slice(0, 4);
  const savedFiltered = Boolean(search) || tbPriority !== "ALL" || tbPosition !== "ALL";

  return (
    <div className={`page wb-page flat-ui ${comparePlayers.length ? "has-dock" : ""}`}>
      <aside className="wb-rail fl-scroll">
        <h1>{t("tb.title")}</h1>
        <nav role="tablist" aria-orientation="vertical" aria-label={tr("Scout board views")}>
          {views.map(([key, label, count]) => <button type="button" key={key} role="tab" aria-selected={subTab === key} onClick={() => showView(key)}><span>{label}</span><b>{count}</b></button>)}
        </nav>
        {facts && <dl className="wb-facts">{facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
        {subTab === "candidates" && <p className="wb-note is-foot">{`${tr(CANDIDATE_DISCLAIMER)} ${tr("Candidates are evaluated against strict deterministic signals: exact nationality, exact birth day/month, position archetype, young generated ID, and potential bounds.")}`}</p>}
        {subTab === "expiring" && <p className="wb-note is-foot">{tr("The contract end year is read from the save and compared with the end year of this season (COMPUTED).")}</p>}
      </aside>

      {subTab === "compare" && (
        <div className="wb-main wb-compare fl-scroll">
          <WatchlistCompare
            players={comparePlayers}
            watchlist={watchlist}
            catalog={catalog}
            onToggleCompare={onToggleCompare}
            onRemoveCompare={onRemoveCompare}
            onClearCompare={onClearCompare}
            onOpenPlayer={onPlayer}
            isWatched={isWatched}
            onToggleWatchlist={onToggleWatchlist}
            cardStats={cardStats}
            estimateMarketValue={estimateMarketValue}
            formatEuroShort={formatEuroShort}
            displayPlayerName={displayPlayerName}
            presentationTeam={presentationTeam}
            playerPositions={playerPositions}
            PlayerMonogram={PlayerMonogram}
            PlayerFlag={PlayerFlag}
            onNavigate={onNavigate}
          />
        </div>
      )}

      {subTab === "saved" && (
        <section className="wb-main">
          {liveWatchlist.length > 0 && <div className="wb-tools">
            <SearchBox value={search} onChange={setSearch} placeholder={tr("Search name, club, nation or note…")} />
            <select value={tbPosition} onChange={(e) => setTbPosition(e.target.value)} aria-label={tr("Filter by position")}>
              <option value="ALL">{t("tb.allPositions")}</option>
              {POSITIONS.map((pos) => <option key={pos} value={pos}>{pos}</option>)}
            </select>
            <select value={tbPriority} onChange={(e) => setTbPriority(e.target.value)} aria-label={tr("Filter by tag")}>
              <option value="ALL">{t("tb.allPriorities")}</option>
              {PRIORITY_OPTIONS.map((key) => <option key={key} value={key}>{t(`prio.${key}`)}</option>)}
            </select>
            <select value={tbSort} onChange={(e) => setTbSort(e.target.value)} aria-label={tr("Sort targets")}>
              <option value="added">{tr("Sort: Recently added")}</option>
              <option value="priority">{tr("Sort: Priority tag")}</option>
              <option value="ovr">{tr("Sort: OVR")}</option>
              <option value="pot">{tr("Sort: POT")}</option>
              <option value="age">{tr("Sort: Youngest")}</option>
              <option value="wage">{tr("Sort: Lowest wage")}</option>
              <option value="value">{tr("Sort: Lowest est. value")}</option>
            </select>
            {filteredWatchlist.length > 0 && <div className="wb-exports">
              {comparable.length >= 2 && <button type="button" onClick={() => onAddManyCompare(comparable, true)}><GitCompareArrows size={16} />{t("tb.compareSelected")} ({comparable.length})</button>}
              <button type="button" onClick={handleExportCsv}><Download size={16} />{t("tb.exportCsv")}</button>
              <button type="button" onClick={handleCopyMarkdown}><Copy size={16} />{copiedMd ? t("tb.copied") : t("tb.copyMd")}</button>
            </div>}
          </div>}

          {filteredWatchlist.length > 0 ? <>
            <div className="wb-row wb-head is-saved" aria-hidden="true">
              <span /><span>{tr("Player")}</span><span>OVR</span><span>POT</span><span>{tr("Age")}</span><span>{tr("Pos")}</span>
              <span>{tr("Team / Contract")}</span><span>{tr("Wage / Est.")}</span><span>{tr("Tag")}</span><span>{tr("Note")}</span>
            </div>
            <div className="wb-rows fl-scroll">
              {filteredWatchlist.map((p) => {
                const est = estimateMarketValue(p);
                const open = () => onPlayer(p._live || p);
                return <div key={p.player_id} className={`wb-row is-saved ${p._gone ? "is-gone" : ""}`} onClick={open}>
                  <span className="wb-acts" onClick={(e) => e.stopPropagation()}>
                    <StarBtn on onToggle={() => onToggleWatchlist(p._live || p)} />
                    {p._live && <CompareBtn on={isCompared(p.player_id)} onToggle={() => onToggleCompare(p._live)} />}
                  </span>
                  <PlayerCell player={p} name={p.display_name} onOpen={open} extra={p._gone && <i>{t("tb.notVisible")}</i>}
                    detail={p.candidate_type ? `${p.candidate_type === "REGEN_CANDIDATE" ? tr("Regen") : tr("Pre-gen")}: ${p.candidate_target_name || tr("Star")}` : tr("ID {player_id} · Snap #{value}", { player_id: p.player_id, value: p.added_snapshot_id ?? "—" })} />
                  <Rating value={p.overall} delta={p._dOvr} />
                  <Rating value={p.potential} delta={p._dPot} />
                  <span>{p.age ?? "—"}</span>
                  <span className="wb-pos">{p.position || "—"}</span>
                  <span className="wb-two"><b lang="en" className="fl-ellipsis">{p.team || tr("Team not resolved")}</b><small>{p.contract_year ? tr("Contract {contract_year}", { contract_year: p.contract_year }) : (p.league || "—")}</small></span>
                  <span className="wb-two"><b>{Number(p.weekly_wage) > 0 ? perWeek(formatEuroShort(Number(p.weekly_wage))) : "—"}</b><small>{est ? `≈ ${formatEuroShort(est.mid)}` : (Number(p.release_clause) > 0 ? tr("Cl. {value}", { value: formatEuroShort(Number(p.release_clause)) }) : "—")}</small></span>
                  <span onClick={(e) => e.stopPropagation()}>
                    <select className={`wb-tag is-${p.priority || "NONE"}`} value={p.priority || "NONE"} onChange={(e) => onUpdateWatchlist(p.player_id, { priority: e.target.value === "NONE" ? null : e.target.value })} aria-label={tr("Target priority tag")}>
                      {PRIORITY_OPTIONS.map((key) => <option key={key} value={key}>{t(`prio.${key}`)}</option>)}
                    </select>
                  </span>
                  <span onClick={(e) => e.stopPropagation()}>
                    <input key={`${scope?.career_id}-${scope?.branch_id}`} type="text" className="wb-note-input" defaultValue={p.note || ""} maxLength={240} placeholder={t("tb.notePlaceholder")} aria-label={tr("Note")}
                      onBlur={(e) => { if (e.target.value !== (p.note || "")) onUpdateWatchlist(p.player_id, { note: e.target.value }); }}
                      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} />
                  </span>
                </div>;
              })}
            </div>
          </> : <Empty title={savedFiltered ? tr("No saved players match this filter") : tr("Start your shortlist")} text={savedFiltered ? tr("Try another player, club, nation or note.") : tr("Explore the database or open the candidate radar, then pin players you want to monitor.")}>
            {!savedFiltered && <>
              <button type="button" className="fl-btn is-primary" onClick={() => onNavigate("players")}>{tr("Open player database")}<ArrowRight size={16} /></button>
              <button type="button" className="fl-btn" onClick={() => showView("candidates")}>{tr("Open candidate radar")}</button>
            </>}
          </Empty>}
        </section>
      )}

      {subTab === "expiring" && (
        <section className="wb-main">
          <div className="wb-tools">
            <SearchBox value={search} onChange={setSearch} placeholder={tr("Search name, club, league or nation...")} />
            <select value={expPos} onChange={(e) => setExpPos(e.target.value)} aria-label={tr("Filter expiring by position")}>
              <option value="ALL">{t("tb.allPositions")}</option>
              {POSITIONS.map((pos) => <option key={pos} value={pos}>{pos}</option>)}
            </select>
            {[["OVR", "ovrMin", "ovrMax"], ["POT", "potMin", "potMax"], [tr("Age"), "ageMin", "ageMax"]].map(([label, lo, hi]) => <div key={label} className="wb-range"><span>{label}</span>
              <input inputMode="numeric" placeholder={tr("min")} value={expiringRange[lo]} onChange={(e) => setExpiringField(lo, e.target.value)} aria-label={tr("{label} minimum", { label })} />
              <i>–</i>
              <input inputMode="numeric" placeholder={tr("max")} value={expiringRange[hi]} onChange={(e) => setExpiringField(hi, e.target.value)} aria-label={tr("{label} maximum", { label })} />
            </div>)}
            <button type="button" className="wb-toggle" aria-pressed={expPreContract} onClick={() => setExpPreContract((v) => !v)}>{t("opp.preContract")}</button>
            <div className="wb-exports"><button type="button" onClick={() => { setExpiringRange({ ovrMin: "", ovrMax: "", potMin: "", potMax: "", ageMin: "", ageMax: "" }); setExpPos("ALL"); setExpPreContract(false); }}><X size={16} />{tr("Clear")}</button></div>
          </div>
          {expiringList.length > 0 ? <>
            <div className="wb-row wb-head is-expiring">
              <span />
              {[["name", tr("Player")], ["overall", "OVR"], ["potential", "POT"], ["age", tr("Age")]].map(([key, label]) => <SortHead key={key} sortKey={key} label={label} sort={expSort} onSort={toggleExpSort} />)}
              <span>{tr("Pos")}</span>
              {[["team", tr("Team / League")], ["wage", tr("Wage")], ["value", tr("Est. val")], ["clause", tr("Clause")]].map(([key, label]) => <SortHead key={key} sortKey={key} label={label} sort={expSort} onSort={toggleExpSort} />)}
            </div>
            <div className="wb-rows fl-scroll" ref={expScrollRef}>
              <div style={{ height: `${expVirtualizer.getTotalSize()}px`, position: "relative" }}>
                {expVirtualizer.getVirtualItems().map((vRow) => {
                  const p = expiringList[vRow.index];
                  if (!p) return null;
                  const est = estimateMarketValue(p);
                  return <div key={p.player_id} className="wb-row is-expiring" style={{ position: "absolute", top: 0, left: 0, transform: `translateY(${vRow.start}px)`, height: `${vRow.size}px` }} onClick={() => onPlayer(p)}>
                    <span className="wb-acts" onClick={(e) => e.stopPropagation()}>
                      <StarBtn on={isWatched(p.player_id)} onToggle={() => onToggleWatchlist(p)} />
                      <CompareBtn on={isCompared(p.player_id)} onToggle={() => onToggleCompare(p)} />
                    </span>
                    <PlayerCell player={p} name={p.display_name} onOpen={() => onPlayer(p)} detail={p.is_one_club_player ? tr("One Club Player") : p.is_injury_prone ? tr("Injury prone") : `ID ${p.player_id}`} />
                    <Rating value={p.overall} />
                    <Rating value={p.potential} />
                    <span>{p.age ?? "—"}</span>
                    <span className="wb-pos">{p.position || "—"}</span>
                    <span className="wb-club"><TeamMark player={p} /><span className="wb-two"><b lang="en" className="fl-ellipsis">{p.team || tr("Team not resolved")}</b><small lang="en" className="fl-ellipsis">{p.league || tr("League not resolved")}</small></span></span>
                    <span>{Number(p.weekly_wage) > 0 ? formatEuroShort(Number(p.weekly_wage)) : "—"}</span>
                    <span title={tr("Heuristic estimate")}>{est ? `≈ ${formatEuroShort(est.mid)}` : "—"}</span>
                    <span>{p.release_clause == null ? "—" : Number(p.release_clause) > 0 ? formatEuroShort(Number(p.release_clause)) : tr("None")}</span>
                  </div>;
                })}
              </div>
            </div>
          </> : <Empty title={tr("No players with an expiring contract at this level")} text={tr("Try a lower rating or another search.")} />}
        </section>
      )}

      {subTab === "candidates" && <>
        <section className="wb-main">
          {shownSpotlight.length > 0 && <div className="wb-spotlight">
            <h2>{tr("Spotlight Candidates")}</h2>
            <div>{shownSpotlight.map((c) => <button type="button" key={c.candidate_id} className={selected?.candidate_id === c.candidate_id ? "is-picked" : ""} aria-pressed={selected?.candidate_id === c.candidate_id} onClick={() => setPickedCandidate(c.candidate_id)}>
              <span><small>{candidateKind(c)}</small><b lang="en">{displayPlayerName(c.player)}</b><small lang="en" className="fl-ellipsis">{c.target_player.display_name}</small></span>
              <strong>{c.player.potential ?? "—"}<small>POT</small></strong>
            </button>)}</div>
          </div>}
          <div className="wb-tools">
            <div className="wb-tabs">{candidateFilters.map(([key, label, help]) => <button type="button" key={key} aria-pressed={candidateFilter === key} title={help} onClick={() => setCandidateFilter(key)}>{label}</button>)}</div>
            <button type="button" className="wb-toggle" aria-pressed={candMinPot === 85} onClick={() => setCandMinPot((v) => (v === 85 ? 80 : 85))} title={tr("Toggle minimum potential threshold (80+ vs 85+)")}>{tr("POT 85+ Only")}</button>
            <SearchBox value={search} onChange={setSearch} placeholder={tr("Search candidate, target, nation or club...")} />
          </div>
          {filteredCandidates.length > 0 ? <>
            <div className="wb-row wb-head is-candidate" aria-hidden="true"><span /><span>{tr("Player")}</span><span>OVR</span><span>POT</span><span>{tr("Age")}</span><span>{tr("Matched with")}</span><span>{tr("Type")}</span></div>
            <div className="wb-rows fl-scroll">
              {filteredCandidates.map((c) => {
                const pick = () => setPickedCandidate(c.candidate_id);
                return <div key={c.candidate_id} className={`wb-row is-candidate ${selected?.candidate_id === c.candidate_id ? "is-picked" : ""}`} onClick={pick}>
                  <span className="wb-acts" onClick={(e) => e.stopPropagation()}><StarBtn on={isWatched(c.player.player_id)} onToggle={() => onToggleWatchlist(c.player, c)} /></span>
                  <PlayerCell player={c.player} name={displayPlayerName(c.player)} onOpen={pick} detail={`${tr("Born {birthdate}", { birthdate: formatBirthdate(c.player.birthdate) })} · ${teamLabel(c.player)}`} />
                  <Rating value={c.player.overall} />
                  <Rating value={c.player.potential} delta={typeof c.pot_delta === "number" ? c.pot_delta : 0} />
                  <span>{c.player.age ?? "—"}</span>
                  {c.target_player
                    ? <span className="wb-two"><b lang="en" className="fl-ellipsis">{c.target_player.display_name}</b><small>{tr("Born {birthdate}", { birthdate: formatBirthdate(c.target_player.birthdate) })}</small></span>
                    : <span className="wb-two"><small>{tr("No retired/same-club parent matched")}</small></span>}
                  <span className="wb-two"><b className={`wb-kind is-${c.candidate_type}`}>{candidateKind(c)}</b><small>{c.is_same_club ? tr("Same club") : c.is_same_league ? tr("Same league") : c.confidence}</small></span>
                </div>;
              })}
            </div>
          </> : <Empty title={candidates.length === 0 ? tr("No regens or pre-gens in this season yet") : tr("No candidates match this filter")} text={candidates.length === 0 ? tr("EA FC spawns regens after the first end-of-season retirement cycle (June/July). The radar stays armed and scans every future snapshot automatically.") : tr("Try switching candidate type, lowering POT to 80+, or clearing your search term.")} />}
        </section>
        {selected && <CandidateDetail candidate={selected} watched={isWatched(selected.player.player_id)} onToggleWatchlist={() => onToggleWatchlist(selected.player, selected)} onOpen={() => openCandidate(selected)} />}
      </>}
    </div>
  );
}

const RANDOMIZED_FIELD_LABELS = { preferred_foot: "Preferred foot", height_cm: "Height", weight_kg: "Weight", skill_moves: "Skill moves", weak_foot: "Weak foot", display_name: "Name" };
