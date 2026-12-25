import StoragePanel from "./StoragePanel.jsx";
import GameNamesPanel from "./GameNames.jsx";
import { activeLocale, num, tr } from "./i18n.js";
import { genderScopeLabel, snapshotDateLabel, snapshotName } from "./playerHelpers.js";
import "./flat.css";
import "./watchlist.css";
import "./datahealth.css";

const DH_FIELDS = [
  { label: "Name", special: "name" },
  { label: "Age", keys: ["age"] },
  { label: "Nationality", keys: ["nationality"] },
  { label: "Position", keys: ["preferred_position_1"] },
  { label: "Overall", keys: ["overall"] },
  { label: "Potential", keys: ["potential"] },
  { label: "Club", keys: ["team"] },
  { label: "League", keys: ["league"] },
  { label: "Contract end", keys: ["contract_year"] },
  { label: "Join date", keys: ["join_date"] },
  { label: "Weekly wage", keys: ["weekly_wage"] },
  { label: "Release clause", keys: ["release_clause"] },
  { label: "PlayStyles", keys: ["playstyles"] },
  { label: "Attributes", keys: ["acceleration", "finishing", "short_passing", "standing_tackle", "strength", "gk_diving"] },
  { label: "Skill moves", keys: ["skill_moves"] },
  { label: "Weak foot", keys: ["weak_foot"] },
  { label: "Preferred foot", keys: ["preferred_foot"] },
  { label: "Height", keys: ["height_cm"] },
  { label: "Weight", keys: ["weight_kg"] },
  { label: "Reputation", keys: ["international_reputation"] },
  { label: "Traits", keys: ["is_injury_prone", "is_one_club_player"] },
  { label: "Market value", keys: ["market_value"] },
];

const DH_TIERS = [
  { id: "read", title: "Read from save", note: "Exactly what the game stores." },
  { id: "calc", title: "Calculated", note: "Worked out from save data." },
  { id: "missing", title: "Not in this save", note: "The game does not store it." },
];

function dhFieldState(entry, coverage, health, playerCount) {
  if (entry.special === "name") { const gap = health.unresolved_names || 0; return { tier: gap && gap >= playerCount ? "missing" : "read", gap }; }
  let verified = 0; let computed = 0; let gap = 0; let found = false;
  for (const key of entry.keys) {
    const item = coverage[key];
    if (!item) continue;
    found = true; verified += item.verified_count ?? 0; computed += item.computed_count ?? 0; gap = Math.max(gap, item.unknown_count ?? 0);
  }
  if (!found) return null;
  if (verified + computed === 0) return { tier: "missing", gap: 0 };
  return { tier: computed > verified ? "calc" : "read", gap };
}

export default function DataHealth({ data, onNamesRead }) {
  const meta = data.meta || {}; const health = data.data_health || meta; const coverage = data.field_availability || health.field_availability || {};
  const scope = data.scope || meta.scope || health.scope || {}; const workspace = data.workspace || {};
  const activeSnapshot = data.snapshots?.find((snapshot) => snapshot.snapshot_id === meta.active_snapshot_id) || data.snapshots?.[0];
  const calendarReady = Boolean(activeSnapshot?.career_date);
  const youthCount = (Array.isArray(data.my_team?.players) ? data.my_team.players : []).filter((p) => p.status === "YOUTH_SQUAD").length;
  const playerCount = meta.save_player_count ?? health.save_player_count ?? activeSnapshot?.player_count ?? 0;
  const states = DH_FIELDS.map((entry) => ({ entry, state: dhFieldState(entry, coverage, health, playerCount) })).filter((item) => item.state);
  const tiers = DH_TIERS.map((tier) => ({ ...tier, fields: states.filter((item) => item.state.tier === tier.id) })).filter((tier) => tier.fields.length > 0);
  const fieldTotal = states.length;
  const partialNames = (health.common_name_only || 0) + (health.first_name_only || 0) + (health.last_name_only || 0);
  const unresolvedNames = health.unresolved_names || 0;
  const gaps = [];
  if (!calendarReady) gaps.push({ key: "calendar", warn: true, text: tr("The career date is missing, so age and contract timing are unavailable.") });
  if (partialNames > 0) gaps.push({ key: "names", count: partialNames, text: tr("players have a short or incomplete name. Their ratings and clubs are not affected.", { count: partialNames }) });
  if (unresolvedNames > 0) gaps.push({ key: "unresolved", count: unresolvedNames, text: tr("players have no name and are shown by ID.", { count: unresolvedNames }) });
  const fieldGaps = states.filter(({ entry, state }) => state.gap > 0 && state.tier !== "missing" && entry.special !== "name").map(({ entry, state }) => ({ field: entry.label, count: state.gap }));
  const clubGap = fieldGaps.find((item) => item.field === "Club"); const leagueGap = fieldGaps.find((item) => item.field === "League");
  const merged = clubGap && leagueGap && clubGap.count === leagueGap.count;
  for (const item of fieldGaps) {
    if (merged && item.field === "League") continue;
    const label = merged && item.field === "Club" ? tr("club or league") : tr(item.field).toLocaleLowerCase(activeLocale());
    gaps.push({ key: item.field, count: item.count, text: tr("players have no {label}.", { count: item.count, label }) });
  }
  const facts = [
    [tr("Career"), scope.career_name || null],
    [tr("Snapshot"), activeSnapshot ? snapshotName(activeSnapshot) : tr("No snapshot")],
    [tr("Date"), calendarReady ? snapshotDateLabel(activeSnapshot) : null],
    [tr("Players"), num(playerCount)],
  ].filter(([, value]) => value);
  const scopeSource = { SAVE_DERIVED: tr("derived from the save"), USER_SELECTED: tr("chosen by you") }[scope.scope_source] || (scope.scope_source ? String(scope.scope_source).toLowerCase().replace(/_/g, " ") : null);
  const scopeLine = [scope.gender_scope && genderScopeLabel(scope.gender_scope), scope.competition_scope && scope.competition_scope !== scope.gender_scope ? scope.competition_scope : null, scopeSource].filter(Boolean).join(", ");
  const technical = [
    [tr("Unique player IDs"), num(meta.unique_player_id_count || 0)],
    [tr("Scope"), scopeLine],
    [tr("My academy"), scope.youth_scope_status === "VERIFIED" ? tr("Available") : youthCount > 0 ? tr("{count} players detected", { count: youthCount }) : null],
    [tr("Parser and schema"), [meta.parser_version, meta.schema_version].filter(Boolean).join(", ")],
    [tr("Database"), workspace.active_database_path],
    [tr("Save SHA-256"), meta.save_hash],
    [tr("Game data SHA-256"), meta.game_data_hash],
  ];
  return <div className="page wb-page dh-page flat-ui">
    <aside className="wb-rail fl-scroll">
      <h1>{tr("Data health")}</h1>
      <dl className="wb-facts dh-facts">{facts.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="fl-ellipsis" title={value}>{value}</dd></div>)}</dl>
    </aside>

    <div className="wb-main dh-main fl-scroll">
      <section className="dh-block">
        <h2>{tr("Where the values come from")}<small>{tr("{count} fields", { count: fieldTotal })}</small></h2>
        <div className="dh-bar" role="img" aria-label={tiers.map((tier) => `${tr(tier.title)}: ${tier.fields.length}`).join(", ")}>{tiers.map((tier) => <i key={tier.id} className={tier.id} style={{ flexGrow: tier.fields.length }} />)}</div>
        <div className="dh-tiers">{tiers.map((tier) => <div key={tier.id}>
          <div className="dh-tier-head"><b>{tier.fields.length}</b><span><h3><i className={tier.id} />{tr(tier.title)}</h3><small>{tr(tier.note)}</small></span></div>
          <ul>{tier.fields.map(({ entry }) => <li key={entry.label}>{tr(entry.label)}</li>)}</ul>
        </div>)}</div>
      </section>

      {gaps.length > 0 && <section className="dh-block dh-gaps">
        <h2>{tr("Gaps")}</h2>
        <ul>{gaps.map((gap) => <li key={gap.key} className={gap.warn ? "is-warn" : ""}>{gap.count !== undefined && <b>{num(gap.count)}</b>}<span>{gap.text}</span></li>)}</ul>
      </section>}

      <section className="dh-block dh-rules">
        <h2>{tr("Estimates & rules")}</h2>
        <dl>
          <div><dt>{tr("DIRECT SAVE")}</dt><dd>{tr("Ratings, attributes, weekly wage (CZUM.cmGX), release clause (CZUM.pSzm), tactical Role+/++ (CZUM.role1..9), and match usage (db0.TtHG) are read directly from your verified save copy.")}</dd></div>
          <div><dt>HEURISTIC</dt><dd>{tr("Market value, position fit ratings, similar players, and regen/pre-gen radar matches are calculated estimates, always badged and never mixed with save facts.")}</dd></div>
          <div><dt>UNKNOWN</dt><dd>{tr("Missing values stay blank instead of being guessed, and heuristic/unknown fields are excluded from verified filter criteria.")}</dd></div>
        </dl>
      </section>
    </div>

    <aside className="dh-side fl-scroll">
      <GameNamesPanel refreshKey={meta.active_snapshot_id} onRead={onNamesRead} />
      <StoragePanel refreshKey={meta.active_snapshot_id} />
      <section className="dh-block dh-tech">
        <h2>{tr("Technical details")}</h2>
        <dl>{technical.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value || tr("Not available")}</dd></div>)}</dl>
      </section>
    </aside>
  </div>;
}
