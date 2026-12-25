import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, memo, Component } from "react";
import StartScreen from "./StartScreen";
import SavePicker from "./SavePicker.jsx";
import { ClubCrest, clubTitle, isCustomClub } from "./ClubCrest.jsx";
import { MiniCandidateReview, MiniUpdatePreview, SavePreflight, ImportAssignmentPicker } from "./Dialogs";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  ArrowDown, ArrowLeft, ArrowRight, ArrowUp, Bookmark, CalendarDays, Check, ChevronDown,
  CircleAlert, Database, Filter, Gauge, GitCompareArrows, Globe,
  HeartPulse, Info, Keyboard, LayoutDashboard, Menu, Minus,
  Plus, Power, Search, ShieldCheck, Sparkles, Star, Upload, Users, X,
} from "lucide-react";
import DataHealth from "./DataHealth.jsx";
import Snapshots from "./Snapshots.jsx";
import { GameNamesDialog } from "./GameNames.jsx";
import playstyleIcons from "./assets/playstyle_icons.json";
import mtStadium from "./assets/mt_header_1.jpg";
import MtTimeline from "./MtTimeline.jsx";
import { buildTimeline } from "./mtTimeline.js";
import { RatingHistory } from "./RatingHistory.jsx";
import { detectCandidates, formatBirthdate, loadStarBaseline } from "./candidateEngine.js";
import { I18nContext, LANGUAGES, activeLocale, apiText, dayLabel, footLabel, isLanguage, num, perWeek, setActiveLanguage, systemLanguage, tr, useI18n } from "./i18n.js";
import { CompareDock } from "./CompareDock.jsx";
import WatchlistPage from "./WatchlistPage.jsx";
import { SimilarPlayersPanel } from "./SimilarPlayersPanel.jsx";
import { MyTeamDevelopment } from "./MyTeamDevelopment.jsx";
import { MyTeamSeasonReport } from "./MyTeamSeasonReport.jsx";
import { ShortcutHelp } from "./ShortcutHelp.jsx";
import { computePositionFits, isPreContractEligible, isClauseBargain } from "./playerAnalytics.js";
import {
  BenchFact, BlankCrest, EvidenceMark, LeagueMark, PlayerFlag, PlayerMonogram, TeamMark,
} from "./PlayerMarks.jsx";
import {
  POSITIONS, cardStats, compareNullable, displayPlayerName, estimateMarketValue, formatDate, formatEuroShort,
  genderScopeLabel, hasReferencePresentation, initials, known, normalizeText, playerPositions, presentationTeam,
  snapshotName, teamDisplayName, teamLabel, valueOrDash,
} from "./playerHelpers.js";
import "./neon.css";
import "./compare-workbench.css";

const EMPTY_ARRAY = [];
const EMPTY_OBJECT = {};
const PLAYER_CATALOG_SCHEMA = "scoutlas.player-catalog";
const PLAYER_CATALOG_VERSION = 3;
const PLAYER_CATALOG_FINGERPRINT = "52d4cb004c9715095866378648df5e1c74bdaa5bff6d8bbe2d4de160b35879b6";
let catalogStatusFieldIndex = new Map();
let catalogStatusEncoding = {};

function computePrimaryAttributes(p) {
  const isGK = String(p.position || p.preferred_position_1_label || "").toUpperCase() === "GK";
  const sprint = Number(p.sprint_speed ?? p.pace ?? 50);
  const accel = Number(p.acceleration ?? sprint);
  const pac = Math.round(sprint * 0.55 + accel * 0.45);

  const finishing = Number(p.finishing ?? 50);
  const shotPower = Number(p.shot_power ?? 50);
  const longShots = Number(p.long_shots ?? 50);
  const volleys = Number(p.volleys ?? 50);
  const penalties = Number(p.penalties ?? 50);
  const atkPos = Number(p.attacking_position ?? finishing);
  const sho = isGK ? Number(p.gk_diving ?? 50) : Math.round(finishing * 0.45 + shotPower * 0.20 + longShots * 0.20 + atkPos * 0.05 + penalties * 0.05 + volleys * 0.05);

  const shortPass = Number(p.short_passing ?? 50);
  const vision = Number(p.vision ?? shortPass);
  const crossing = Number(p.crossing ?? 50);
  const longPass = Number(p.long_passing ?? shortPass);
  const curve = Number(p.curve ?? 50);
  const fk = Number(p.free_kick_accuracy ?? 50);
  const pas = isGK ? Number(p.gk_kicking ?? 50) : Math.round(shortPass * 0.35 + vision * 0.20 + crossing * 0.20 + longPass * 0.15 + curve * 0.05 + fk * 0.05);

  const dribbling = Number(p.dribbling ?? 50);
  const ballControl = Number(p.ball_control ?? dribbling);
  const agility = Number(p.agility ?? dribbling);
  const balance = Number(p.balance ?? dribbling);
  const dri = isGK ? Number(p.gk_handling ?? 50) : Math.round(dribbling * 0.50 + ballControl * 0.35 + agility * 0.10 + balance * 0.05);

  const interceptions = Number(p.interceptions ?? 50);
  const defAwareness = Number(p.defensive_awareness ?? interceptions);
  const standTackle = Number(p.standing_tackle ?? 50);
  const slideTackle = Number(p.sliding_tackle ?? 50);
  const heading = Number(p.heading_accuracy ?? 50);
  const def = isGK ? Number(p.gk_positioning ?? 50) : Math.round(defAwareness * 0.30 + standTackle * 0.30 + interceptions * 0.20 + heading * 0.10 + slideTackle * 0.10);

  const strength = Number(p.strength ?? 50);
  const stamina = Number(p.stamina ?? 50);
  const aggression = Number(p.aggression ?? strength);
  const jumping = Number(p.jumping ?? 50);
  const phy = isGK ? Number(p.gk_handling ?? 50) : Math.round(strength * 0.50 + stamina * 0.25 + aggression * 0.20 + jumping * 0.05);

  return {
    pac: Math.min(99, Math.max(1, pac || 50)),
    sho: Math.min(99, Math.max(1, sho || 50)),
    pas: Math.min(99, Math.max(1, pas || 50)),
    dri: Math.min(99, Math.max(1, dri || 50)),
    def: Math.min(99, Math.max(1, def || 50)),
    phy: Math.min(99, Math.max(1, phy || 50)),
  };
}


function statTierClass(val) {
  if (val === null || val === undefined || val === "") return "";
  const num = Number(val);
  if (!Number.isFinite(num)) return "";
  if (num >= 80) return "stat-tier-top";
  if (num >= 75) return "stat-tier-high";
  if (num >= 65) return "stat-tier-mid";
  if (num >= 50) return "stat-tier-low";
  return "stat-tier-sub";
}

/** A player who only joined or left an all-star or classic side has "None" on one end: that is not a transfer. */
function isClubMove(event) { return event.kind === "TEAM_CHANGE" && event.before !== "None" && event.after !== "None"; }

/** Club changes are listed in the snapshot comparison, not in the player rows. Returns whether any row changed. */
function markClubChanges(players, events) {
  const moved = new Set((events || []).filter(isClubMove).map((event) => event.player_id));
  let changed = false;
  for (const player of players) {
    if (Boolean(player.team_changed) !== moved.has(player.player_id)) { player.team_changed = moved.has(player.player_id); changed = true; }
  }
  return changed;
}

function hydratePlayerCatalog(payload, expectedCount) {
  const startedAt = performance.now();
  const schema = payload?.schema;
  if (payload?.status !== "ready" || schema?.name !== PLAYER_CATALOG_SCHEMA || schema?.version !== PLAYER_CATALOG_VERSION || schema?.fingerprint !== PLAYER_CATALOG_FINGERPRINT) {
    throw new Error(tr("Player catalog schema is not compatible with this Scoutlas UI."));
  }
  if (!Array.isArray(schema.fields) || !Array.isArray(payload.rows) || payload.rows.some((row) => !Array.isArray(row) || row.length !== schema.fields.length)) {
    throw new Error(tr("Player catalog rows do not match the declared schema."));
  }
  if (payload.count !== payload.rows.length || (Number.isInteger(expectedCount) && payload.count !== expectedCount)) {
    throw new Error(tr("Player catalog parity failed: expected {count}, received {count2}.", { count: expectedCount, count2: payload.count }));
  }
  catalogStatusFieldIndex = new Map((schema.status_fields || []).map((field, index) => [field, index]));
  catalogStatusEncoding = schema.status_encoding || {};
  const playstyleFields = schema.playstyle_fields || [];
  const allPlayers = payload.rows.map((row) => {
    const player = {};
    for (let index = 0; index < schema.fields.length; index += 1) player[schema.fields[index]] = row[index];
    player.snapshot_id = payload.snapshot_id;
    player.nationality_name = player.nationality;
    // Save stores the contract end year in short form (28 = 2028); normalise once so profile, filters and badges agree.
    if (Number.isFinite(Number(player.contract_year)) && player.contract_year !== null && player.contract_year !== "" && Number(player.contract_year) > 0 && Number(player.contract_year) < 100) player.contract_year = 2000 + Number(player.contract_year);
    const prim = computePrimaryAttributes(player);
    player.pac = prim.pac;
    player.sho = prim.sho;
    player.pas = prim.pas;
    player.dri = prim.dri;
    player.def = prim.def;
    player.phy = prim.phy;
    player.pace = prim.pac;
    player.portrait_url = Number.isInteger(player.player_id) && player.player_id < 280000 ? `/api/assets/players/${player.player_id}.png` : null;
    player.team_logo_url = Number.isInteger(player.team_id) && player.team_id >= 1 ? `/api/assets/clubs/${player.team_id - 1}.png` : null;
    if (player.team_id === 111591 || player.team_id === 131367 || player.team_id === 112263) {
      // Free-agent and youth pools are not real clubs: no club crest, readable label.
      player.team_logo_url = null;
      if (player.team_id === 111591) player.team = "Free agents";
      else if (player.team_id === 131367) player.team = "Free agents (women)";
    }
    player.league_logo_url = Number.isInteger(player.league_logo_asset_id) ? `/api/assets/leagues/${player.league_logo_asset_id}.png` : null;
    player.reference_team_logo_url = Number.isInteger(player.reference_team_id) && player.reference_team_id >= 1 ? `/api/assets/clubs/${player.reference_team_id - 1}.png` : null;
    player.reference_league_logo_url = Number.isInteger(player.reference_league_key) && player.reference_league_key >= 1 ? `/api/assets/leagues/${player.reference_league_key - 1}.png` : null;
    for (const field of ["playstyles", "playstyles_plus"]) {
      player[field] = (player[field] || []).map((item) => Object.fromEntries(playstyleFields.map((name, index) => [name, item[index]])));
    }
    player.player_roles = (player.player_roles || []).map((item) =>
      Array.isArray(item) ? { position: item[0], name: item[1], tier: item[2] } : item
    );
    return player;
  });
  const selectedScope = String(payload.scope?.gender_scope || "UNKNOWN").toUpperCase();
  const players = allPlayers.filter((player) => selectedScope === "ALL_GENDERS" ? ["MEN", "WOMEN", "UNKNOWN"].includes(String(player.gender_scope || "UNKNOWN").toUpperCase()) : String(player.gender_scope || "UNKNOWN").toUpperCase() === selectedScope);
  if (Number.isInteger(payload.scope_count) && players.length !== payload.scope_count) throw new Error(tr("Player catalog scope parity failed: expected {count}, received {count2}.", { count: payload.scope_count, count2: players.length }));
  return { players, hydrateMs: performance.now() - startedAt };
}

const NAV = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "players", label: "Players", icon: Users },
  { id: "my-team", label: "My Team", icon: ShieldCheck },
  { id: "watchlist", label: "Watchlist", icon: Bookmark },
  { id: "snapshots", label: "Snapshots", icon: GitCompareArrows },
  { id: "health", label: "Data Health", icon: HeartPulse },
];
const POS_GROUPS = {
  ATT: ["ST", "CF", "RW", "LW", "RM", "LM"],
  MID: ["CAM", "CM", "CDM"],
  DEF: ["CB", "LB", "RB"],
  GK: ["GK"],
};
const QuickRangeInput = memo(function QuickRangeInput({ label, min = "", max = "", onChange }) {
  const handleMin = useCallback(
    (e) => {
      const val = digitsOnly(e.target.value);
      if (val === "" && (max === "" || max === undefined)) {
        onChange(undefined);
      } else {
        onChange({ min: val, max: max || "" });
      }
    },
    [max, onChange]
  );
  const handleMax = useCallback(
    (e) => {
      const val = digitsOnly(e.target.value);
      if (val === "" && (min === "" || min === undefined)) {
        onChange(undefined);
      } else {
        onChange({ min: min || "", max: val });
      }
    },
    [min, onChange]
  );

  return (
    <div className={`quick-range-row ${min !== "" && max !== "" && min != null && max != null && Number(min) > Number(max) ? "invalid" : ""}`} title={min !== "" && max !== "" && Number(min) > Number(max) ? tr("Min is higher than max") : undefined}>
      <span className="quick-range-label">{label}</span>
      <div className="quick-range-inputs">
        <input
          type="text"
          inputMode="numeric"
          placeholder={tr("Min")}
          value={min ?? ""}
          onChange={handleMin}
        />
        <i>–</i>
        <input
          type="text"
          inputMode="numeric"
          placeholder={tr("Max")}
          value={max ?? ""}
          onChange={handleMax}
        />
      </div>
    </div>
  );
});
const PLAYSTYLE_OPTIONS = [
  "Finesse Shot", "Chip Shot", "Power Shot", "Dead Ball", "Precision Header",
  "Low Driven Shot", "Acrobatic", "Gamechanger", "Incisive Pass", "Long Ball Pass",
  "Pinged Pass", "Tiki Taka", "Whipped Pass", "First Touch", "Block", "Slide Tackle",
  "Intercept", "Anticipate", "Jockey", "Aerial Fortress", "Technical", "Rapid",
  "Inventive", "Trickster", "Press Proven", "Quick Step", "Relentless", "Long Throw",
  "Bruiser", "Enforcer",
  "Far Throw", "Footwork", "Cross Claimer", "Rush Out", "Far Reach", "Deflector",
];
const FILTER_DEFINITIONS = [
  { key: "overall", label: "Overall", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "overall", availability: ["overall"] },
  { key: "potential", label: "Potential", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "potential", availability: ["potential"] },
  { key: "age", label: "Age", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "age", availability: ["age"] },
  { key: "pac", label: "Pace (PAC)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "pac", availability: ["sprint_speed", "acceleration", "pace"] },
  { key: "sho", label: "Shooting (SHO)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "sho", availability: ["finishing", "shot_power", "long_shots"] },
  { key: "pas", label: "Passing (PAS)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "pas", availability: ["short_passing", "vision", "crossing"] },
  { key: "dri", label: "Dribbling (DRI)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "dri", availability: ["dribbling", "ball_control", "agility"] },
  { key: "def", label: "Defending (DEF)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "def", availability: ["interceptions", "standing_tackle", "defensive_awareness"] },
  { key: "phy", label: "Physicality (PHY)", group: "Summary", kind: "range", min: 0, max: 99, playerKey: "phy", availability: ["strength", "stamina", "aggression"] },
  { key: "free_agent", label: "Free agent", group: "Availability", kind: "select", options: ["Yes", "No"], playerKey: "free_agent", availability: ["free_agent"] },
  { key: "is_on_loan", label: "On loan (verified evidence)", group: "Availability", kind: "select", options: ["Yes", "No"], playerKey: "is_on_loan", availability: ["is_on_loan"] },
  { key: "contract_year", label: "Contract end year", group: "Contract", kind: "range", min: 1900, max: 2200, playerKey: "contract_year", availability: ["contract_year"] },
  { key: "weekly_wage", label: "Weekly wage", group: "Contract", kind: "range", min: 0, max: 1000000, playerKey: "weekly_wage", availability: ["wage"] },
  { key: "estimated_value", label: "Est. value (EUR, HEURISTIC)", group: "Contract", kind: "range", min: 0, max: 400000000, playerKey: "estimated_value", availability: ["wage"] },
  { key: "release_clause", label: "Release clause (EUR)", group: "Contract", kind: "range", min: 0, max: 2000000000, playerKey: "release_clause", availability: ["release_clause"] },
  { key: "has_release_clause", label: "Has release clause", group: "Contract", kind: "select", options: ["Yes", "No"], playerKey: "release_clause", availability: ["release_clause"] },
  { key: "international_reputation", label: "International reputation (stars)", group: "Summary", kind: "range", min: 1, max: 5, playerKey: "international_reputation", availability: ["international_reputation"] },
  { key: "is_one_club_player", label: "Career One Club Player", group: "Hidden traits", kind: "select", options: ["Yes", "No"], playerKey: "is_one_club_player", availability: ["is_one_club_player"] },
  { key: "is_injury_prone", label: "Career Injury Prone", group: "Hidden traits", kind: "select", options: ["Yes", "No"], playerKey: "is_injury_prone", availability: ["is_injury_prone"] },
  { key: "playstyle_count", label: "PlayStyle Count", group: "PlayStyles", kind: "range", min: 0, max: 7, playerKey: "playstyle_count", availability: ["playstyle_count"] },
  { key: "playstyle_plus_count", label: "PlayStyle+ Count", group: "PlayStyles", kind: "range", min: 0, max: 7, playerKey: "playstyle_plus_count", availability: ["playstyle_plus_count", "playstyles_plus"] },
  { key: "has_playstyle_plus", label: "Has PlayStyle+", group: "PlayStyles", kind: "select", options: ["Yes", "No"], playerKey: "has_playstyle_plus", availability: ["has_playstyle_plus"] },
  { key: "playstyles", label: "PlayStyle (Standard)", group: "PlayStyles", kind: "multiselect", playerKey: "playstyles", options: PLAYSTYLE_OPTIONS, availability: ["playstyles"] },
  { key: "playstyles_plus", label: "PlayStyle+", group: "PlayStyles", kind: "multiselect", playerKey: "playstyles_plus", options: PLAYSTYLE_OPTIONS, availability: ["playstyles_plus"] },
  { key: "has_role_plus_plus", label: "Has Role++", group: "Roles", kind: "select", options: ["Yes", "No"], playerKey: "has_role_plus_plus", availability: ["has_role_plus_plus"] },
  { key: "player_roles", label: "Player Role (search)", group: "Roles", kind: "search", placeholder: "e.g. Classic 10, Inside Forward", playerKey: "player_roles", availability: ["player_roles"] },
  { key: "acceleration", label: "Acceleration", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "acceleration", availability: ["acceleration"] },
  { key: "pace", label: "Pace (PAC)", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "pace", availability: ["pace"] },
  { key: "agility", label: "Agility", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "agility", availability: ["agility"] },
  { key: "balance", label: "Balance", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "balance", availability: ["balance"] },
  { key: "jumping", label: "Jumping", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "jumping", availability: ["jumping"] },
  { key: "strength", label: "Strength", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "strength", availability: ["strength"] },
  { key: "stamina", label: "Stamina", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "stamina", availability: ["stamina"] },
  { key: "height_cm", label: "Height (cm)", group: "Physical", kind: "range", min: 120, max: 230, playerKey: "height_cm", availability: ["height_cm"] },
  { key: "weight_kg", label: "Weight", group: "Physical", kind: "range", min: 35, max: 150, playerKey: "weight_kg", availability: ["weight_kg"] },
  { key: "skill_moves", label: "Skill moves", group: "Advanced", kind: "range", min: 1, max: 5, playerKey: "skill_moves", availability: ["skill_moves"] },
  { key: "weak_foot", label: "Weak foot", group: "Advanced", kind: "range", min: 1, max: 5, playerKey: "weak_foot", availability: ["weak_foot"] },
  { key: "crossing", label: "Crossing", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "crossing", availability: ["crossing"] },
  { key: "finishing", label: "Finishing", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "finishing", availability: ["finishing"] },
  { key: "shot_power", label: "Shot power", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "shot_power", availability: ["shot_power"] },
  { key: "long_shots", label: "Long shots", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "long_shots", availability: ["long_shots"] },
  { key: "volleys", label: "Volleys", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "volleys", availability: ["volleys"] },
  { key: "short_passing", label: "Short passing", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "short_passing", availability: ["short_passing"] },
  { key: "long_passing", label: "Long passing", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "long_passing", availability: ["long_passing"] },
  { key: "vision", label: "Vision", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "vision", availability: ["vision"] },
  { key: "curve", label: "Curve", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "curve", availability: ["curve"] },
  { key: "ball_control", label: "Ball control", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "ball_control", availability: ["ball_control"] },
  { key: "dribbling", label: "Dribbling", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "dribbling", availability: ["dribbling"] },
  { key: "heading_accuracy", label: "Heading accuracy", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "heading_accuracy", availability: ["heading_accuracy"] },
  { key: "interceptions", label: "Interceptions", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "interceptions", availability: ["interceptions"] },
  { key: "standing_tackle", label: "Standing tackle", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "standing_tackle", availability: ["standing_tackle"] },
  { key: "sliding_tackle", label: "Sliding tackle", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "sliding_tackle", availability: ["sliding_tackle"] },
  { key: "position", label: "Position", group: "Position", kind: "select", playerKey: "position", options: POSITIONS, availability: ["position", "preferred_position_1_label"] },
  { key: "secondary_positions", label: "Secondary position", group: "Position", kind: "multiselect", playerKey: "secondary_positions", options: POSITIONS, availability: ["position", "preferred_position_1_label", "preferred_position_2_label", "preferred_position_3_label", "preferred_position_4_label"] },
  { key: "preferred_foot", label: "Preferred foot", group: "Position", kind: "select", playerKey: "preferred_foot", options: ["Right", "Left"], availability: ["preferred_foot"] },
  { key: "team", label: "Team", group: "Team", kind: "search", playerKey: "team", availability: ["team"] },
  { key: "league", label: "League", group: "Team", kind: "select", playerKey: "league", options: [], availability: ["league"] },
  { key: "nationality", label: "Nationality", group: "Team", kind: "search", playerKey: "nationality", availability: ["nationality", "nationality_name"] },
  { key: "birthdate", label: "Birth year", group: "Dates", kind: "date_range", dateMode: "year", playerKey: "birthdate", availability: ["birthdate"] },
  { key: "join_date", label: "Join date", group: "Dates", kind: "date", playerKey: "join_date", availability: ["join_date"] },
  { key: "sprint_speed", label: "Sprint speed", group: "Physical", kind: "range", min: 0, max: 99, playerKey: "sprint_speed", availability: ["sprint_speed"] },
  { key: "reactions", label: "Reactions", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "reactions", availability: ["reactions"] },
  { key: "composure", label: "Composure", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "composure", availability: ["composure"] },
  { key: "aggression", label: "Aggression", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "aggression", availability: ["aggression"] },
  { key: "attacking_position", label: "Positioning", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "attacking_position", availability: ["attacking_position"] },
  { key: "defensive_awareness", label: "Defensive awareness", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "defensive_awareness", availability: ["defensive_awareness"] },
  { key: "free_kick_accuracy", label: "Free kick accuracy", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "free_kick_accuracy", availability: ["free_kick_accuracy"] },
  { key: "penalties", label: "Penalties", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "penalties", availability: ["penalties"] },
  { key: "gk_diving", label: "GK diving", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "gk_diving", availability: ["gk_diving"] },
  { key: "gk_handling", label: "GK handling", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "gk_handling", availability: ["gk_handling"] },
  { key: "gk_kicking", label: "GK kicking", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "gk_kicking", availability: ["gk_kicking"] },
  { key: "gk_positioning", label: "GK positioning", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "gk_positioning", availability: ["gk_positioning"] },
  { key: "gk_reflexes", label: "GK reflexes", group: "Technical", kind: "range", min: 0, max: 99, playerKey: "gk_reflexes", availability: ["gk_reflexes"] },
  { key: "contract_years_remaining", label: "Contract years left", group: "Contract", kind: "range", min: 0, max: 10, playerKey: "contract_years_remaining", availability: ["contract_year"] },
  { key: "potential_gap", label: "Growth (POT - OVR)", group: "Scouting", kind: "range", min: 0, max: 40, playerKey: "potential_gap", availability: ["overall", "potential"] },
];
const FILTER_GROUPS = ["Scouting", "Contract", "PlayStyles", "Position", "Availability", "Team", "Advanced", "Physical", "Dates", "Technical"];
const PRIMARY_ATTRIBUTE_GROUPS = [
  { key: "attacking", label: "Attacking", fields: ["crossing", "finishing", "heading_accuracy", "short_passing", "volleys"] },
  { key: "skill", label: "Skill", fields: ["dribbling", "curve", "free_kick_accuracy", "long_passing", "ball_control"] },
  { key: "movement", label: "Movement", fields: ["acceleration", "sprint_speed", "agility", "reactions", "balance"] },
  { key: "power", label: "Power", fields: ["shot_power", "jumping", "stamina", "strength", "long_shots"] },
  { key: "mentality", label: "Mentality", fields: ["aggression", "interceptions", "attacking_position", "vision", "penalties", "composure"] },
  { key: "defending", label: "Defending", fields: ["defensive_awareness", "standing_tackle", "sliding_tackle"] },
  { key: "goalkeeping", label: "Goalkeeping", fields: ["gk_diving", "gk_handling", "gk_kicking", "gk_positioning", "gk_reflexes"] },
];
const ATTRIBUTE_FIELD_SET = new Set(PRIMARY_ATTRIBUTE_GROUPS.flatMap((group) => group.fields));
const COMBO_KEYS = new Set(["league", "team", "nationality"]);
// Alias tables for typed League / Team / Nationality search. Variants are additive: the plain typed words always still match.
const COMBO_PHRASE_ALIASES = {
  "la liga": "spain primera division", "laliga": "spain primera division", "la liga 2": "spain segunda division", "laliga 2": "spain segunda division",
  "epl": "england premier league", "mls": "usa major league soccer", "super lig": "turkey super lig", "trendyol super lig": "turkey super lig", "trendyol": "turkey super lig",
  "saudi league": "saudi pro league", "roshn": "saudi pro league", "psg": "paris saint germain", "ac milan": "milano", "inter milan": "inter",
  "south korea": "korea republic", "north korea": "korea dpr", "ivory coast": "cote d ivoire", "dr congo": "congo dr", "spurs": "tottenham hotspur", "wolves": "wolverhampton wanderers",
};
const COMBO_TOKEN_ALIASES = {
  turkiye: "turkey", netherlands: "holland", dutch: "holland", usa: "united states", us: "united states", america: "united states", uae: "united arab emirates",
  czechia: "czech republic", drc: "congo dr", man: "manchester", utd: "united", barca: "barcelona", munich: "munchen", atleti: "atletico",
  bjk: "besiktas", gs: "galatasaray", fb: "fenerbahce", ts: "trabzonspor", ireland: "ireland",
};
const IDENTITY_LABELS = {
  FULL_NAME: "Full name", COMMON_NAME_ONLY: "Common name", FIRST_NAME_ONLY: "First name only",
  LAST_NAME_ONLY: "Last name only", UNRESOLVED: "Name unresolved",
};

const UnknownValue = memo(function UnknownValue({ children = tr("Not verified"), title = tr("This value has not been verified from the save.") }) { return <span className="unknown-value" title={title}>{children}</span>; });
const Delta = memo(function Delta({ value }) {
  if (value === null || value === undefined || value === 0) return <span className="delta neutral"><Minus size={13} /><span className="sr-only">{tr("No change")}</span></span>;
  const up = value > 0;
  return <span className={`delta ${up ? "up" : "down"}`}>{up ? <ArrowUp size={13} /> : <ArrowDown size={13} />}{Math.abs(value)}</span>;
});

/**
 * ContractCountdown — Özellik 5
 * career_date mevcutsa COMPUTED badge ile "X yıl kaldı" gösterir.
 * Negatif değer: HEURISTIC + "Serbest kalmış olabilir" uyarısı.
 * career_date yoksa: UNKNOWN + açıklama.
 */
const ContractCountdown = memo(function ContractCountdown({ contractYear, contractYearsRemaining, status, careerDate, compact = false }) {
  let rem = contractYearsRemaining;
  let st = status;
  if ((rem === undefined || rem === null || st === "UNKNOWN" || !st) && contractYear && careerDate) {
    const careerYear = parseInt(String(careerDate).slice(0, 4), 10) + (parseInt(String(careerDate).slice(5, 7), 10) >= 7 ? 1 : 0); // season end year
    if (!isNaN(careerYear)) {
      rem = contractYear - careerYear;
      st = rem >= 0 ? "COMPUTED" : "HEURISTIC";
    }
  }

  if (st === "UNKNOWN" || contractYear === null || contractYear === undefined || rem === null || rem === undefined) {
    if (compact) return null;
    return (
      <span className="contract-countdown unknown" title={tr("Career date has not been entered by the user — contract countdown cannot be computed.")}>
        <CircleAlert size={13} />
        <span>{tr("Countdown UNKNOWN")}</span>
      </span>
    );
  }
  if (st === "HEURISTIC" || rem < 0) {
    return (
      <span className="contract-countdown heuristic" title={tr("Contract end year {contractYear} — behind the career year. It may have been renewed. Not confirmed (HEURISTIC).", { contractYear })}>
        <Sparkles size={compact ? 11 : 13} />
        <span>{tr("May be a free agent")}{!compact && <small>{" "}{tr("— verification needed")}</small>}</span>
      </span>
    );
  }
  const yearsText = rem === 0
    ? tr("Ends this season")
    : rem === 1
    ? tr("Ends next season")
    : tr("{rem} seasons left", { rem });
  const urgency = rem <= 1 ? "urgent" : rem <= 2 ? "warning" : "";
  return (
    <span className={`contract-countdown computed ${urgency}`} title={tr("Contract end year: {contractYear} — CZUM.qvmK (VERIFIED) minus the user-confirmed career year (COMPUTED).", { contractYear })}>
      <Gauge size={compact ? 11 : 13} />
      <span>{yearsText}{!compact && <small> ({contractYear})</small>}</span>
    </span>
  );
});



/** LoanBadge — yalnız bağımsız doğrulanmış ON_LOAN değeri gösterilir. */
const LoanBadge = memo(function LoanBadge({ isOnLoan, compact = false }) {
  if (!isOnLoan) return null;
  return (
    <span className="loan-badge" title={tr("On loan player — independently verified loan status.")}>
      <Check size={compact ? 10 : 12} />
      <span>{compact ? tr("ON LOAN") : tr("On Loan (VERIFIED)")}</span>
    </span>
  );
});

/** RetiringBadge — CZUM.kvuF == 1 VERIFIED retirement indicator */
const RetiringBadge = memo(function RetiringBadge({ isRetiring, compact = false }) {
  if (!isRetiring) return null;
  return (
    <span className="retiring-badge" title={tr("Retiring at season end — verified via save field CZUM.kvuF. A regen clone will spawn next season.")}>
      <span>{compact ? tr("RETIRING") : tr("Retiring (VERIFIED)")}</span>
    </span>
  );
});

function editDistance(left, right) {
  if (left === right) return 0;
  const previous = Array.from({ length: right.length + 1 }, (_, index) => index);
  for (let i = 1; i <= left.length; i += 1) {
    const current = [i];
    for (let j = 1; j <= right.length; j += 1) current[j] = Math.min(current[j - 1] + 1, previous[j] + 1, previous[j - 1] + (left[i - 1] === right[j - 1] ? 0 : 1));
    previous.splice(0, previous.length, ...current);
  }
  return previous[right.length];
}
function findFuzzyCorrection(query, players) {
  const normalized = normalizeText(query);
  if (normalized.length < 3) return null;
  let best = null;
  const seen = new Set();
  for (const player of players) {
    if (!player.display_name || player.name_resolution_status === "UNKNOWN") continue;
    const display = normalizeText(player.display_name);
    if (!display || seen.has(display)) continue;
    seen.add(display);
    const candidates = [display, ...display.split(" ")].filter((candidate) => Math.abs(candidate.length - normalized.length) <= 3);
    for (const candidate of candidates) {
      const distance = editDistance(normalized, candidate);
      const limit = Math.max(1, Math.floor(Math.max(candidate.length, normalized.length) * 0.24));
      if (distance <= limit && (!best || distance < best.distance || (distance === best.distance && display.length < best.display.length))) best = { display: player.display_name, distance };
    }
  }
  return best?.display || null;
}
function useDebounced(value, delay) {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => { const timeout = setTimeout(() => setDebounced(value), delay); return () => clearTimeout(timeout); }, [value, delay]);
  return debounced;
}
function useCanonicalSearch(value, limit, delay) {
  const query = useDebounced(value, delay).trim();
  const [state, setState] = useState({ query: "", results: [], totalMatches: 0, loading: false, error: null });
  useEffect(() => {
    if (!query) { setState({ query: "", results: [], totalMatches: 0, loading: false, error: null }); return undefined; }
    const controller = new AbortController();
    setState({ query, results: [], totalMatches: 0, loading: true, error: null });
    fetch(`/api/search?${new URLSearchParams({ q: query, limit: String(limit) })}`, { signal: controller.signal })
      .then((response) => { if (!response.ok) throw new Error(tr("Search API returned {status}", { status: response.status })); return response.json(); })
      .then((payload) => setState({ query, results: payload.results || [], totalMatches: payload.total_matches || 0, loading: false, error: null }))
      .catch((error) => { if (error.name !== "AbortError") setState({ query, results: [], totalMatches: 0, loading: false, error: error.message }); });
    return () => controller.abort();
  }, [query, limit]);
  return state;
}

function App() {
  const [data, setData] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [catalog, setCatalog] = useState([]);
  const [catalogState, setCatalogState] = useState({ status: "idle", error: null, metrics: null });
  const [page, setPage] = useState(() => new URLSearchParams(window.location.search).get("page") === "my-team" ? "my-team" : "overview");
  const [playerOrigin, setPlayerOrigin] = useState(null);
  const pageRef = useRef(page); pageRef.current = page;
  const alive = (id) => page === id || (page === "player-detail" && playerOrigin === id);
  const [selectedPlayer, setSelectedPlayer] = useState(null);
  const [globalSearch, setGlobalSearch] = useState("");
  const globalSearchResponse = useCanonicalSearch(globalSearch, 7, 140);
  const [searchOpen, setSearchOpen] = useState(false);
  const [mobileNav, setMobileNav] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const [importNotice, setImportNotice] = useState({ text: "", isError: false });
  const importMessage = importNotice.text;
  const setImportMessage = useCallback((text) => setImportNotice({ text, isError: false }), []);
  const setImportError = useCallback((text) => setImportNotice({ text, isError: true }), []);
  const [toastHidden, setToastHidden] = useState("");
  useEffect(() => {
    if (!importMessage) { setToastHidden(""); return undefined; }
    const timer = setTimeout(() => setToastHidden(importMessage), 10000);
    return () => clearTimeout(timer);
  }, [importMessage]);
  const [importAssignmentOpen, setImportAssignmentOpen] = useState(false);
  const [pendingImportPath, setPendingImportPath] = useState(null);
  const [savePreflight, setSavePreflight] = useState(null);
  const [namesPrompt, setNamesPrompt] = useState(null);
  // null = closed, { target: null | { career_id, branch_id, label } } = open
  const [savePicker, setSavePicker] = useState(null);
  const [pendingMini, setPendingMini] = useState(null);
  const [playersView, setPlayersView] = useState(null);
  const [miniPreview, setMiniPreview] = useState(null);
  const [miniCandidateReview, setMiniCandidateReview] = useState(null);
  const [miniPreviewBusy, setMiniPreviewBusy] = useState(false);
  const [miniApplyBusy, setMiniApplyBusy] = useState(false);
  const importInFlightRef = useRef(false);
  // A packaged launch always starts at the career picker. The last active
  // workspace is data, not navigation state, so it needs explicit selection.
  const [startupScreen, setStartupScreen] = useState(true);
  const [careerLibraryOpen, setCareerLibraryOpen] = useState(false);
  const [careersPayload, setCareersPayload] = useState(null);
  const [careerBusy, setCareerBusy] = useState(false);
  const [scopePromptOpen, setScopePromptOpen] = useState(false);
  const [scopeBusy, setScopeBusy] = useState(false);
  const [exitBusy, setExitBusy] = useState(false);
  const [selectedDiff, setSelectedDiff] = useState(null);
  const [lang, setLangState] = useState("en");
  const [autoOpenCareer, setAutoOpenCareerState] = useState(false);
  const [prefsLoaded, setPrefsLoaded] = useState(false);
  const [compareIds, setCompareIds] = useState([]);
  const [compareOpen, setCompareOpen] = useState(false);
  const [watchlistTabTrigger, setWatchlistTabTrigger] = useState(null);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [newerSave, setNewerSave] = useState(null);
  const [newerSaveDismissed, setNewerSaveDismissed] = useState(false);
  const theme = "night"; // one visual: light mode was removed
  const searchRef = useRef(null);
  const autoOpenedOnceRef = useRef(false);
  const catalogRequestRef = useRef(0);
  const catalogKeyRef = useRef(null);

  setActiveLanguage(lang);
  const t = tr;
  const saveUiPref = useCallback((prefs) => {
    fetch("/api/ui-prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prefs }),
    }).catch(() => {});
  }, []);
  const setLang = useCallback((nextLang) => {
    const clean = isLanguage(nextLang) ? nextLang : "en";
    setLangState(clean);
    saveUiPref({ lang: clean });
  }, [saveUiPref]);
  const setAutoOpenCareer = useCallback((enabled) => {
    const val = Boolean(enabled);
    setAutoOpenCareerState(val);
    saveUiPref({ auto_open_last_career: val });
  }, [saveUiPref]);
  const i18nValue = useMemo(() => ({ lang, setLang, t }), [lang, setLang, t]);

  useEffect(() => {
    fetch("/api/ui-prefs")
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        const prefs = res?.prefs || {};
        setLangState(isLanguage(prefs.lang) ? prefs.lang : systemLanguage());
        if (typeof prefs.auto_open_last_career === "boolean") setAutoOpenCareerState(prefs.auto_open_last_career);
        setPrefsLoaded(true);
      })
      .catch(() => setPrefsLoaded(true));
  }, []);

  const exitScoutlas = async () => {
    if (exitBusy || !window.confirm(tr("Exit Scoutlas? Any active import will be interrupted."))) return;
    setExitBusy(true);
    try {
      const response = await fetch("/api/shutdown", { method: "POST" });
      if (!response.ok) throw new Error(tr("Shutdown request failed."));
      setImportMessage(tr("Scoutlas is closing…"));
      window.setTimeout(() => window.close(), 120);
    } catch (error) {
      setExitBusy(false);
      setImportError(error.message || tr("Scoutlas could not close cleanly."));
    }
  };

  useEffect(() => { document.documentElement.dataset.scoutlasTheme = "night"; }, []);

  useEffect(() => {
    let favicon = document.querySelector('link[rel="icon"]');
    if (!favicon) {
      favicon = document.createElement("link");
      favicon.rel = "icon";
      document.head.appendChild(favicon);
    }
    favicon.type = "image/svg+xml";
    favicon.href = "/brand/scoutlas-symbol.svg";
  }, []);

  const loadCatalog = useCallback(async (summary) => {
    // Generated player IDs repeat between careers, so rows of another career, snapshot or Mini Update must never
    // meet the new roster: drop them before loading, and ignore a slower request that was overtaken by a newer one.
    const requestId = ++catalogRequestRef.current;
    const isCurrent = () => requestId === catalogRequestRef.current;
    const catalogKey = `${summary?.meta?.active_snapshot_id}:${summary?.meta?.last_mini_update?.mini_update_id ?? 0}`;
    if (catalogKeyRef.current !== catalogKey) { catalogKeyRef.current = catalogKey; setCatalog([]); }
    if (summary?.status !== "ready") { setCatalog([]); setCatalogState({ status: "idle", error: null, metrics: null }); return; }
    setCatalogState({ status: "loading", error: null, metrics: null });
    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 120_000);
    try {
      const response = await fetch("/api/player-catalog", { signal: controller.signal });
      if (!response.ok) throw new Error(tr("Player catalog API returned {status}", { status: response.status }));
      const rawStartedAt = performance.now();
      const text = await response.text();
      if (!isCurrent()) return;
      const parseStartedAt = performance.now();
      const payload = JSON.parse(text);
      const parseMs = performance.now() - parseStartedAt;
      const { players, hydrateMs } = hydratePlayerCatalog(payload, summary.catalog?.count);
      markClubChanges(players, summary.diff_events);
      if (payload.snapshot_id !== summary.meta?.active_snapshot_id) throw new Error(tr("Player catalog snapshot does not match the active bootstrap snapshot."));
      const metrics = { rawBytes: new Blob([text]).size, transferBytes: Number(response.headers.get("Content-Length")) || null, parseMs, hydrateMs, receiveMs: performance.now() - rawStartedAt, prepareMs: payload.metrics?.prepare_ms };
      window.__scoutlasPerformance = { ...(window.__scoutlasPerformance || {}), catalog: metrics };
      setCatalog(players);
      setCatalogState({
        status: "ready",
        error: null,
        metrics,
      });
      try {
        const preparedResponse = await fetch("/api/bootstrap");
        const preparedSummary = await preparedResponse.json();
        if (isCurrent() && preparedResponse.ok && preparedSummary.meta?.active_snapshot_id === payload.snapshot_id && preparedSummary.meta?.preparation_status === "READY") {
          if (markClubChanges(players, preparedSummary.diff_events)) setCatalog([...players]);
          setData(preparedSummary);
        }
      } catch { /* catalog remains usable if the prepared summary refresh fails */ }
    } catch (error) {
      if (!isCurrent()) return;
      setCatalog([]);
      setCatalogState({ status: "error", error: error.name === "AbortError" ? tr("Player catalog preparation timed out. Retry when the local API is responsive.") : error.message, metrics: null });
    } finally {
      window.clearTimeout(timeoutId);
    }
  }, []);
  const loadCareers = useCallback(async () => {
    const response = await fetch("/api/careers");
    const payload = await response.json();
    if (!response.ok) throw new Error(apiText(payload.message) || tr("Career library could not be loaded."));
    setCareersPayload(payload);
    return payload;
  }, []);
  const loadWorkspace = useCallback(async ({ prepareCatalog = true } = {}) => {
    setLoadError(null);
    const runtimeResponse = await fetch("/api/runtime");
    const runtime = await runtimeResponse.json();
    if (!runtimeResponse.ok || runtime.bootstrap_contract_version !== 9 || runtime.player_catalog_version !== PLAYER_CATALOG_VERSION || runtime.player_catalog_fingerprint !== PLAYER_CATALOG_FINGERPRINT) {
      throw new Error(tr("Scoutlas backend is out of date. Close the old Scoutlas terminal windows and run start.bat again."));
    }
    const response = await fetch("/api/bootstrap");
    await loadCareers();
    const payload = await response.json();
    if (!response.ok) throw new Error(apiText(payload.message) || apiText(payload.error) || tr("Scoutlas API returned {status}", { status: response.status }));
    setData(payload);
    if (payload.meta?.roster_preview?.persisted === false) {
      setStartupScreen(false);
      setPage("my-team");
    }
    if (["career_selection_required", "workspace_restore_available"].includes(payload.status)) setCareerLibraryOpen(true);
    if (!prepareCatalog) {
      setCatalog([]);
      setCatalogState({ status: "idle", error: null, metrics: null });
      return payload;
    }
    await loadCatalog(payload);
    return payload;
  }, [loadCatalog, loadCareers]);
  useEffect(() => { loadWorkspace().catch((error) => setLoadError(error.message)); }, [loadWorkspace]);
  useEffect(() => { window.scrollTo({ top: 0, behavior: "instant" }); }, [page]);
  useEffect(() => {
    if (prefsLoaded && autoOpenCareer && !autoOpenedOnceRef.current && data?.status === "ready") {
      autoOpenedOnceRef.current = true;
      setStartupScreen(false);
    }
  }, [prefsLoaded, autoOpenCareer, data?.status]);

  useEffect(() => {
    const onKeyDown = (event) => {
      const tag = document.activeElement?.tagName;
      const inInput = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);
      if ((event.key === "/" && !inInput) || ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k")) {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (event.key === "Escape") {
        setSearchOpen(false);
        setMobileNav(false);
        setCareerLibraryOpen(false);
        setCompareOpen(false);
        setShortcutsOpen(false);
        return;
      }
      if (inInput || event.ctrlKey || event.metaKey || event.altKey) return;
      if (event.key === "?") {
        event.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
      if (event.key.toLowerCase() === "c" && compareIds.length >= 2) {
        event.preventDefault();
        setCompareOpen((v) => !v);
        return;
      }
      if (/^[1-6]$/.test(event.key) && !startupScreen) {
        const target = NAV[Number(event.key) - 1];
        if (target) {
          event.preventDefault();
          setPage(target.id);
          setSelectedPlayer(null);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown);
  }, [compareIds.length, startupScreen]);

  const catalogByOccurrence = useMemo(() => new Map(catalog.map((player) => [player.occurrence_key, player])), [catalog]);
  const suggestions = useMemo(() => {
    if (!globalSearch.trim()) return catalog.slice(0, 5);
    if (globalSearchResponse.query !== globalSearch.trim()) return [];
    return globalSearchResponse.results.flatMap((hit) => { const player = catalogByOccurrence.get(hit.occurrence_key); return player ? [{ ...player, ...hit }] : []; });
  }, [catalog, catalogByOccurrence, globalSearch, globalSearchResponse.query, globalSearchResponse.results]);
  const globalCorrection = useMemo(() => {
    if (!globalSearch.trim() || globalSearchResponse.loading || globalSearchResponse.query !== globalSearch.trim() || globalSearchResponse.totalMatches) return null;
    return findFuzzyCorrection(globalSearch, catalog);
  }, [globalSearch, globalSearchResponse.loading, globalSearchResponse.query, globalSearchResponse.totalMatches, catalog]);

  const activeSnapshot = data?.snapshots?.find((item) => item.snapshot_id === data.meta.active_snapshot_id) || data?.snapshots?.[0];
  const scope = data?.scope || data?.meta?.scope || { gender_scope: "UNKNOWN", scope_source: "UNKNOWN", scope_status: "UNKNOWN" };
  const referenceMode = data?.profile === "FC27_REFERENCE" || data?.reference_scope === true || data?.meta?.profile === "FC27_REFERENCE";

  // Strict isolation of watchlist by career_id and branch_id in localStorage
  const watchlistStorageKey = `scoutlas.watchlist.${scope.career_id || "unknown"}.${scope.branch_id || "unknown"}`;
  const [watchlist, setWatchlist] = useState(() => {
    try {
      const raw = window.localStorage.getItem(watchlistStorageKey);
      return raw ? JSON.parse(raw) : [];
    } catch {
      return [];
    }
  });

  // The watchlist lives in the workspace database (survives restarts; the app port changes on every launch, so the
  // browser localStorage does not). localStorage stays as a cache and as the one-time migration source.
  const watchlistApi = (body) => {
    if (scope.career_id == null || scope.branch_id == null) return Promise.resolve();
    return fetch("/api/watchlist", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ career_id: scope.career_id, branch_id: scope.branch_id, ...body }) }).catch(() => {});
  };
  useEffect(() => {
    let cancelled = false;
    let cached = [];
    try { const raw = window.localStorage.getItem(watchlistStorageKey); cached = raw ? JSON.parse(raw) : []; } catch { cached = []; }
    setWatchlist(cached);
    if (scope.career_id == null || scope.branch_id == null) return undefined;
    fetch(`/api/watchlist?career_id=${scope.career_id}&branch_id=${scope.branch_id}`)
      .then((response) => (response.ok ? response.json() : null))
      .then(async (result) => {
        if (cancelled || !result || !Array.isArray(result.items)) return;
        if (result.items.length > 0) {
          setWatchlist(result.items);
          try { window.localStorage.setItem(watchlistStorageKey, JSON.stringify(result.items)); } catch (e) {}
        } else if (cached.length > 0) {
          for (let i = 0; i < cached.length; i += 40) await watchlistApi({ action: "add_many", items: cached.slice(i, i + 40) });
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [watchlistStorageKey]);

  const toggleWatchlist = (player, candidateInfo = null) => {
    const exists = watchlist.some((item) => item.player_id === player.player_id);
    let next;
    if (exists) {
      next = watchlist.filter((item) => item.player_id !== player.player_id);
      watchlistApi({ action: "remove", player_id: player.player_id });
    } else {
      const item = {
        player_id: player.player_id,
        occurrence_key: player.occurrence_key || `watchlist-${player.player_id}`,
        display_name: displayPlayerName(player),
        team: teamLabel(player),
        league: player.league,
        nationality: player.nationality || player.nationality_name,
        nationality_iso: player.nationality_iso,
        nationality_name: player.nationality_name || player.nationality,
        birthdate: player.birthdate,
        position: player.position,
        overall: player.overall,
        potential: player.potential,
        added_overall: player.overall,
        added_potential: player.potential,
        age: player.age,
        pace: player.pace,
        note: null,
        priority: null,
        target_position: player.position || null,
        added_snapshot_id: data?.meta?.active_snapshot_id,
        added_at: new Date().toISOString(),
        candidate_type: candidateInfo?.candidate_type || null,
        candidate_confidence: candidateInfo?.confidence || null,
        candidate_target_name: candidateInfo?.target_player?.display_name || null,
        candidate_target_id: candidateInfo?.target_player?.player_id || null,
      };
      next = [item, ...watchlist];
      watchlistApi({ action: "add", item });
    }
    setWatchlist(next);
    try { window.localStorage.setItem(watchlistStorageKey, JSON.stringify(next)); } catch (e) {}
  };

  const updateWatchlistItem = useCallback((playerId, patch) => {
    setWatchlist((current) => {
      const next = current.map((item) => (item.player_id === playerId ? { ...item, ...patch } : item));
      try { window.localStorage.setItem(watchlistStorageKey, JSON.stringify(next)); } catch (e) {}
      return next;
    });
    watchlistApi({ action: "update", player_id: playerId, patch });
  }, [watchlistStorageKey, scope.career_id, scope.branch_id]);

  const comparePrefKey = scope.career_id != null && scope.branch_id != null
    ? `compare_ids:${scope.career_id}:${scope.branch_id}`
    : null;
  const persistCompareIds = useCallback((ids) => {
    if (!comparePrefKey) return;
    fetch("/api/ui-prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key: comparePrefKey, value: ids }),
    }).catch(() => {});
  }, [comparePrefKey]);

  // Load persisted compare list from SQLite whenever the active career/branch changes (never wipe on Mini Update).
  useEffect(() => {
    let cancelled = false;
    setCompareOpen(false);
    if (!comparePrefKey) {
      setCompareIds([]);
      return undefined;
    }
    fetch(`/api/ui-prefs?keys=${encodeURIComponent(comparePrefKey)}`)
      .then((res) => (res.ok ? res.json() : null))
      .then((payload) => {
        if (cancelled) return;
        const saved = payload?.prefs?.[comparePrefKey];
        if (Array.isArray(saved)) {
          setCompareIds(saved.map((id) => Number(id)).filter((id) => Number.isInteger(id)).slice(0, 4));
        } else {
          setCompareIds([]);
        }
      })
      .catch(() => { if (!cancelled) setCompareIds([]); });
    return () => { cancelled = true; };
  }, [comparePrefKey]);

  const catalogById = useMemo(() => new Map(catalog.map((p) => [p.player_id, p])), [catalog]);
  const comparePlayers = useMemo(() => compareIds.map((id) => catalogById.get(id)).filter(Boolean), [compareIds, catalogById]);
  const isCompared = useCallback((playerId) => compareIds.includes(playerId), [compareIds]);
  const toggleCompare = useCallback((player) => {
    const pid = player?.player_id;
    if (!Number.isInteger(pid)) return;
    setCompareIds((current) => {
      let next;
      if (current.includes(pid)) {
        next = current.filter((id) => id !== pid);
      } else if (current.length >= 4) {
        setImportMessage(t("cmp.maxReached"));
        return current;
      } else {
        next = [...current, pid];
      }
      persistCompareIds(next);
      return next;
    });
  }, [t, persistCompareIds]);
  const addManyToCompare = useCallback((playersToAdd, openImmediately = true) => {
    const ids = (playersToAdd || []).map((p) => p?.player_id).filter((id) => Number.isInteger(id)).slice(0, 4);
    if (!ids.length) return;
    setCompareIds(ids);
    persistCompareIds(ids);
    if (openImmediately) {
      setCompareOpen(false);
      setPage("watchlist");
      setWatchlistTabTrigger({ tab: "compare", nonce: Date.now() });
    }
  }, [persistCompareIds]);
  const removeCompare = useCallback((pid) => {
    setCompareIds((current) => {
      const next = current.filter((id) => id !== pid);
      if (next.length < 2) setCompareOpen(false);
      persistCompareIds(next);
      return next;
    });
  }, [persistCompareIds]);
  const clearCompare = useCallback(() => {
    setCompareIds([]);
    setCompareOpen(false);
    persistCompareIds([]);
  }, [persistCompareIds]);
  const openWatchlistCompare = useCallback(() => {
    setCompareOpen(false);
    setPage("watchlist");
    setWatchlistTabTrigger({ tab: "compare", nonce: Date.now() });
  }, []);

  // Check for newer save when career/branch/snapshot changes (preserves persisted compareIds!)
  useEffect(() => {
    setNewerSave(null);
    setNewerSaveDismissed(false);
    if (referenceMode || scope.career_id == null || scope.branch_id == null || data?.status !== "ready") return undefined;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      fetch(`/api/save/latest-check?career_id=${scope.career_id}&branch_id=${scope.branch_id}`, { signal: controller.signal })
        .then((r) => (r.ok ? r.json() : null))
        .then((res) => { if (!controller.signal.aborted && res?.has_newer && res?.candidate) setNewerSave(res); })
        .catch(() => {});
    }, 1500);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [scope.career_id, scope.branch_id, data?.meta?.active_snapshot_id, data?.meta?.last_mini_update?.mini_update_id, data?.status, referenceMode]);

  const isWatched = (playerId) => watchlist.some((item) => item.player_id === playerId);
  const candidateDiffEvents = useMemo(() => selectedDiff ? [
    ...(selectedDiff.disappeared_players || []).map((player) => ({ ...player, kind: "DISAPPEARED", name: player.display_name })),
    ...(selectedDiff.diff_events || []),
  ] : (data?.diff_events || []), [data?.diff_events, selectedDiff]);
  const [starBaselineSize, setStarBaselineSize] = useState(0);
  useEffect(() => {
    let alive = true;
    if (catalog?.length) loadStarBaseline().then((size) => { if (alive) setStarBaselineSize(size); });
    return () => { alive = false; };
  }, [catalog]);
  const candidates = useMemo(() => detectCandidates(catalog, candidateDiffEvents), [catalog, candidateDiffEvents, starBaselineSize, lang]);
  const selectedNewPlayerIds = useMemo(() => {
    if (selectedDiff) return new Set((selectedDiff.new_players || []).map((player) => player.player_id).filter((id) => id != null));
    return new Set((data?.new_player_ids || []).filter((id) => id != null));
  }, [data?.new_player_ids, selectedDiff]);
  const seasonNewPlayerIds = useMemo(() => {
    return new Set((data?.season_new_player_ids || []).filter((id) => id != null));
  }, [data?.season_new_player_ids]);
  const seasonLabel = data?.season_label || null;

  const clubOverview = useMemo(() => {
    const career = careersPayload?.careers?.find((item) => item.career_id === scope.career_id);
    const branch = career?.branches?.find((item) => item.branch_id === scope.branch_id);
    return branch ? { ...branch, manager: career.fingerprint?.manager_name } : null;
  }, [careersPayload, scope.career_id, scope.branch_id]);
  const openPlayer = useCallback((player) => {
    if (pageRef.current !== "player-detail") setPlayerOrigin(pageRef.current);
    setSelectedPlayer({ ...player, profileContext: { careerId: scope.career_id, branchId: scope.branch_id, snapshotId: data?.meta?.active_snapshot_id } });
    setPage("player-detail"); setGlobalSearch(""); setSearchOpen(false);
  }, [scope.career_id, scope.branch_id, data?.meta?.active_snapshot_id]);
  const persistenceContext = useMemo(() => ({
    careerId: scope.career_id,
    branchId: scope.branch_id,
    snapshotId: data?.meta?.active_snapshot_id,
  }), [scope.career_id, scope.branch_id, data?.meta?.active_snapshot_id]);
  const openCareerWorkspace = async (careerId, branchId) => {
    setCareerBusy(true);
    setImportMessage(tr("Opening {career}. The first time can take about a minute…", { career: careersPayload?.careers?.find((career) => career.career_id === careerId)?.label || tr("Career") }));
    try {
      const response = await fetch("/api/workspace/activate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ career_id: careerId, branch_id: branchId }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.message) || tr("Career workspace could not be opened."));
      const refreshed = await loadWorkspace();
      setStartupScreen(false);
      setSelectedPlayer(null); setSelectedDiff(null); setPage("overview"); setCareerLibraryOpen(false);
      if (refreshed.status === "ready") {
        setImportMessage(tr("{workspace_name} opened.", { workspace_name: payload.scope.workspace_name }));
      } else {
        setImportMessage(tr("{workspace_name} is ready. Choose a save to import.", { workspace_name: payload.scope.workspace_name }));
        setSavePicker({ target: { career_id: careerId, branch_id: branchId, label: payload.scope.career_name || payload.scope.workspace_name } });
      }
      return refreshed.status === "ready";
    } catch (error) { setImportError(error.message); return false; } finally { setCareerBusy(false); }
  };
  const deleteCareerWorkspace = async (careerId, branchId) => {
    setCareerBusy(true); setImportMessage("");
    try {
      const response = await fetch("/api/careers/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ career_id: careerId, branch_id: branchId, confirmation: "DELETE" }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.message) || tr("Career could not be deleted."));
      await loadWorkspace({ prepareCatalog: false });
    } catch (error) { setImportError(error.message); } finally { setCareerBusy(false); }
  };
  const restoreWorkspace = async (databaseId) => {
    if (!window.confirm(tr("Restore this database into the canonical Scoutlas workspace? The current database will be backed up first, and the source will remain untouched."))) return;
    setCareerBusy(true); setImportMessage(tr("Creating a verified backup and restoring the selected database…"));
    try {
      const response = await fetch("/api/workspace/restore", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ database_id: databaseId, confirmation: "RESTORE_DATABASE" }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.message) || tr("Database restore could not be completed."));
      await loadWorkspace();
      setImportMessage(`${tr("Database restored safely.")}${payload.backup_path ? tr(" Backup: {path}", { path: payload.backup_path }) : ""}`);
    } catch (error) { setImportError(error.message); } finally { setCareerBusy(false); }
  };
  const beginImport = () => {
    if (referenceMode) {
      setImportMessage(tr("FC27 Reference is read-only until the FC27 save parser is verified. No snapshot was created."));
      return;
    }
    if (importInFlightRef.current || importBusy) return;
    const target = scope.career_id != null && scope.branch_id != null ? { career_id: scope.career_id, branch_id: scope.branch_id, label: scope.career_name || tr("Career") } : null;
    setSavePicker({ target, preferFull: true });
  };
  const browseForSave = (target) => {
    setSavePicker(null); setCareerLibraryOpen(false);
    if (target) importSave({ mode: "EXISTING", careerId: target.career_id, branchId: target.branch_id });
    else { setPendingImportPath(null); setImportAssignmentOpen(true); }
  };
  const importPickedSave = (save, assignment, destination, matchCertain) => {
    setSavePicker(null); setCareerLibraryOpen(false);
    // A save that provably belongs to this career and has a verified date needs no second review.
    if (matchCertain && save.calendar_date_status === "VERIFIED" && save.valid_in_game_date) importSave({ ...assignment, path: save.path, careerDate: save.valid_in_game_date, preflightConfirmed: true });
    else setSavePreflight({ candidates: [save], assignment: { ...assignment, path: save.path }, destination });
  };
  // On the first run the club, date and name were just read and confirmed on the start screen.
  const startFirstCareer = (save, label) => importPickedSave(save, { mode: "NEW_CAREER", careerLabel: label }, label, true);
  const miniFromPickedSave = async (save, career) => {
    setSavePicker(null); setCareerLibraryOpen(false);
    const isOpen = !startupScreen && data?.status === "ready" && scope.career_id === career.career_id && scope.branch_id === career.branch_id;
    if (isOpen || await openCareerWorkspace(career.career_id, career.branch_id)) setPendingMini({ path: save.path, careerId: career.career_id, branchId: career.branch_id });
  };
  const previewMiniPath = async (savePath) => {
    const response = await fetch("/api/save/mini-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: savePath, career_id: scope.career_id, branch_id: scope.branch_id, limit: 100 }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(apiText(payload.message) || apiText(payload.error) || tr("Mini Update preview could not be built."));
    setMiniCandidateReview(null);
    setMiniPreview(payload);
    setImportMessage(payload.action === "patch_candidate" ? (payload.rating_change_count
          ? tr("Verified roster changes: {roster}, rating changes: {ratings}. Nothing was written.", { roster: num(payload.change_count), ratings: num(payload.rating_change_count) })
          : tr("Verified roster changes: {roster}. Nothing was written.", { roster: num(payload.change_count) })) : (apiText(payload.reason) || payload.action || tr("Mini Update preview ready.")));
    return payload;
  };
  const runMiniPreview = async (savePath) => {
    if (miniPreviewBusy || importInFlightRef.current) return;
    setMiniPreviewBusy(true); setMiniPreview(null);
    setImportMessage(tr("Comparing the save with your career. Nothing is written yet…"));
    try { await previewMiniPath(savePath); }
    catch (error) { setImportError(error.message || tr("Mini Update preview failed; no data was changed.")); }
    finally { setMiniPreviewBusy(false); }
  };
  // A Mini Update chosen for another career runs once that career is the open one.
  useEffect(() => {
    if (!pendingMini || startupScreen || data?.status !== "ready" || scope.career_id !== pendingMini.careerId || scope.branch_id !== pendingMini.branchId) return;
    setPendingMini(null);
    runMiniPreview(pendingMini.path);
  }, [pendingMini, startupScreen, data?.status, scope.career_id, scope.branch_id]);
  const runNewerSave = () => {
    setNewerSaveDismissed(true);
    if (newerSave?.status === "SINGLE_MATCH" && newerSave.candidate?.path) runMiniPreview(newerSave.candidate.path);
    else beginMiniPreview();
  };
  const openPlayersView = (view) => { setPlayersView({ view, nonce: Date.now() }); setSelectedPlayer(null); setPage("players"); };
  const chooseMiniFallback = async () => {
    try {
      const selected = await fetch("/api/select-file", { method: "POST" }).then((response) => response.json());
      if (selected.status !== "selected") {
        if (selected.status === "dialog_unavailable") throw new Error(apiText(selected.message) || tr("Windows file dialog could not open."));
        setImportMessage(tr("Mini Update preview cancelled."));
        return;
      }
      await previewMiniPath(selected.path);
    } catch (error) {
      setImportError(error.message || tr("Mini Update fallback preview failed; no data was changed."));
    }
  };
  const beginMiniPreview = async () => {
    if (referenceMode) {
      setImportMessage(tr("FC27 Reference is read-only until the FC27 save parser is verified. No Mini Update was created."));
      return;
    }
    if (miniPreviewBusy || importInFlightRef.current) return;
    if (scope.career_id == null || scope.branch_id == null) {
      setImportMessage(tr("Choose a career and branch before previewing a Mini Update."));
      return;
    }
    setMiniPreviewBusy(true);
    setMiniPreview(null);
    setMiniCandidateReview(null);
    setImportMessage(tr("Scanning settings for a matching, newer save…"));
    try {
      const response = await fetch(`/api/save/mini-detect?${new URLSearchParams({ career_id: String(scope.career_id), branch_id: String(scope.branch_id) })}`);
      const detection = await response.json();
      if (!response.ok) throw new Error(apiText(detection.message) || apiText(detection.error) || tr("Mini Update candidate scan failed."));
      if (detection.status === "SINGLE_MATCH" && detection.candidate?.path) {
        await previewMiniPath(detection.candidate.path);
      } else if (detection.status === "AMBIGUOUS_MATCHES" || (detection.status === "MANUAL_REVIEW" && (detection.blocked_candidates || []).length > 0)) {
        setMiniCandidateReview(detection);
        setImportMessage(apiText(detection.message) || tr("Review the matching save candidates before previewing."));
      } else {
        const sourceCandidate = detection.blocked_candidates?.[0] || detection.candidate || null;
        setMiniPreview({
          ...detection,
          action: detection.status,
          status: detection.status,
          scope: detection.active_scope,
          baseline: detection.baseline,
          source: sourceCandidate,
          source_date: sourceCandidate?.valid_in_game_date || detection.baseline?.career_date,
        });
        setImportMessage(apiText(detection.message) || apiText(detection.reason) || tr("Mini Update requires manual review; nothing was written."));
      }
    } catch (error) {
      setImportError(error.message || tr("Mini Update preview failed; no data was changed."));
    } finally {
      setMiniPreviewBusy(false);
    }
  };
  const applyMiniUpdate = async () => {
    if (miniApplyBusy || !miniPreview || miniPreview.action !== "patch_candidate") return;
    const sourcePath = miniPreview.source?.path;
    if (!sourcePath || !miniPreview.source?.sha256 || !miniPreview.patch_fingerprint) {
      setImportMessage(tr("Mini Update preview is incomplete; nothing was written."));
      return;
    }
    const previewChangeCount = miniPreview.change_count;
    setMiniApplyBusy(true);
    setImportMessage(tr("Saving the confirmed Mini Update. This can take up to a minute…"));
    try {
      const response = await fetch("/api/save/mini-apply", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          career_id: scope.career_id,
          branch_id: scope.branch_id,
          path: sourcePath,
          expected_sha256: miniPreview.source.sha256,
          expected_patch_fingerprint: miniPreview.patch_fingerprint,
          confirmation: "CONFIRM_MINI_UPDATE",
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.reason) || apiText(payload.message) || apiText(payload.error) || tr("Mini Update could not be written."));
      if (!payload.persisted && payload.action !== "unchanged_update" && payload.action !== "no_relevant_changes") throw new Error(apiText(payload.reason) || tr("Mini Update was not persisted."));
      const refreshed = await loadWorkspace({ prepareCatalog: true });
      if (refreshed.status !== "ready") throw new Error(apiText(refreshed.message) || apiText(refreshed.error) || tr("Mini Update saved, but the workspace could not be refreshed."));
      setMiniPreview(null);
      setPage("overview");
      const backupNote = payload.backup_path ? tr(" Backup: {path}", { path: payload.backup_path }) : "";
      setImportMessage(payload.action === "unchanged_update" ? tr("This save was already applied; no duplicate Mini Update was created.") : payload.rating_change_count
        ? tr("Mini Update saved. Roster changes: {roster}, rating changes: {ratings}.{backupNote}", { roster: num(previewChangeCount ?? payload.change_count ?? 0), ratings: num(payload.rating_change_count), backupNote })
        : tr("Mini Update saved. Roster changes: {roster}.{backupNote}", { roster: num(previewChangeCount ?? payload.change_count ?? 0), backupNote }));
    } catch (error) {
      setImportError(error.message || tr("Mini Update failed; the previous workspace view was kept."));
    } finally { setMiniApplyBusy(false); }
  };
  const importSave = async (assignment) => {
    if (!assignment) { setImportMessage(tr("Choose a career and branch before importing the save.")); return; }
    if (importInFlightRef.current) return;
    const previousUiState = { data, catalog, catalogState, page, selectedDiff };
    let committedResult = null;
    importInFlightRef.current = true;
    setImportBusy(true); setImportMessage(tr("Verifying the save and building its snapshot… This may take a minute for a large career."));
    try {
      const selected = assignment.path ? { status: "selected", path: assignment.path } : await fetch("/api/select-file", { method: "POST" }).then((response) => response.json());
      if (selected.status !== "selected") { if (selected.status === "dialog_unavailable") throw new Error(apiText(selected.message) || tr("Windows file dialog could not open.")); setImportMessage(tr("Import cancelled.")); return; }
      if (!assignment.preflightConfirmed) {
        const response = await fetch("/api/save/inspect", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: selected.path }) });
        const inspected = await response.json();
        if (!response.ok) throw new Error(apiText(inspected.message) || tr("Save preview could not be built."));
        setSavePreflight({ candidates: [inspected.candidate], assignment: { ...assignment, path: selected.path }, destination: workspaceLabel(scope) });
        setImportMessage(tr("Review the save evidence before importing."));
        return;
      }
      let target = { career_id: assignment.careerId, branch_id: assignment.branchId };
      if (assignment.mode === "NEW_CAREER") {
        const response = await fetch("/api/careers", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ label: assignment.careerLabel }) });
        const payload = await response.json();
        if (!response.ok) throw new Error(apiText(payload.message) || tr("Career could not be created."));
        target = { career_id: payload.career_id, branch_id: payload.branch_id };
      } else if (assignment.mode === "NEW_BRANCH") {
        const response = await fetch("/api/branches", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ career_id: assignment.careerId, label: assignment.branchLabel }) });
        const payload = await response.json();
        if (!response.ok) throw new Error(apiText(payload.message) || tr("Branch could not be created."));
        target = { career_id: payload.career_id, branch_id: payload.branch_id };
      }
      if (target.career_id == null || target.branch_id == null) throw new Error(tr("Choose a valid career and branch before importing."));
      const started = await fetch("/api/import/start", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: selected.path, career_date: assignment.careerDate || null, resolve_game_data: true, without_names: assignment.withoutNames === true, ...target }) }).then(async (response) => { const payload = await response.json(); if (!response.ok) throw new Error(apiText(payload.message) || apiText(payload.error) || tr("Import could not start ({status})", { status: response.status })); return payload; });
      if (!started.job_id) throw new Error(tr("Import started without a job id; the UI kept the previous workspace state."));
      let job = started;
      let shellRefreshed = false;
      while (!["READY", "FAILED"].includes(job.status)) {
        if (job.status === "DB_COMMITTED" && !shellRefreshed) {
          shellRefreshed = true;
          try { await loadWorkspace({ prepareCatalog: false }); }
          catch { /* The committed result remains authoritative; final refresh retries. */ }
          setImportMessage(apiText(job.message) || tr("Snapshot {value} saved, preparing the player catalog…", { value: job.snapshot_id ?? "" }));
        } else if (apiText(job.message)) {
          setImportMessage(apiText(job.message));
        }
        await new Promise((resolve) => window.setTimeout(resolve, 750));
        const response = await fetch(`/api/import/status?job_id=${encodeURIComponent(started.job_id)}`);
        const next = await response.json();
        if (!response.ok) throw new Error(apiText(next.message) || apiText(next.error) || tr("Import status could not be read."));
        job = next;
      }
      if (job.status === "FAILED" && job.result?.error_code === "GAME_NAMES_REQUIRED") {
        setNamesPrompt({ ...assignment, mode: "EXISTING", careerId: target.career_id, branchId: target.branch_id, path: selected.path, preflightConfirmed: true });
        setImportMessage(tr("Scoutlas needs your game to read the player names."));
        return;
      }
      if (job.status === "FAILED") throw new Error(apiText(job.error) || apiText(job.message) || tr("Import failed; the previous workspace state was kept."));
      const result = job.result || {};
      if (["SNAPSHOT_CREATED", "SNAPSHOT_CREATED_WITH_WARNINGS"].includes(result.status)) committedResult = result;
      if (result.assignment && (result.assignment.career_id !== target.career_id || result.assignment.branch_id !== target.branch_id)) throw new Error(tr("Import completed without the confirmed career assignment; Scoutlas stopped before showing it as successful."));
      if (job.status === "READY") {
        setImportMessage(apiText(job.message) || tr("Snapshot saved. Preparing the player catalog…"));
        let refreshed;
        try { refreshed = await loadWorkspace({ prepareCatalog: true }); }
        catch (error) {
          if (!committedResult) throw error;
          refreshed = await loadWorkspace({ prepareCatalog: false });
        }
        if (refreshed.status !== "ready") {
          if (!committedResult) throw new Error(apiText(refreshed.message) || apiText(refreshed.error) || tr("Snapshot imported, but the refreshed workspace could not be loaded."));
          setImportMessage(tr("Snapshot saved; some extra reports could not be prepared."));
          return;
        }
        setStartupScreen(false);
        setSelectedDiff(null);
        setPage(["snapshots", "health"].includes(previousUiState.page) ? previousUiState.page : "overview");
        setScopePromptOpen(!["USER_SELECTED", "COMPUTED"].includes(refreshed.scope?.scope_status || "UNKNOWN"));
        setImportMessage(result.status === "SNAPSHOT_CREATED_WITH_WARNINGS"
          ? (apiText(result.message) || tr("Snapshot saved; some extra reports could not be prepared."))
          : tr("{value} added to {value2}.", { value: snapshotName(refreshed.snapshots?.[0]) || tr("New snapshot"), value2: workspaceLabel(refreshed.scope) }));
      }
    } catch (error) {
      if (committedResult) {
        setImportMessage(apiText(committedResult.message) || tr("Snapshot saved; some extra reports could not be prepared."));
      } else {
        setData(previousUiState.data);
        setCatalog(previousUiState.catalog);
        setCatalogState(previousUiState.catalogState);
        setPage(previousUiState.page);
        setSelectedDiff(previousUiState.selectedDiff);
        setImportError(error.message || tr("Import failed; the previous workspace view was kept."));
      }
    } finally { importInFlightRef.current = false; setImportBusy(false); }
  };
  const confirmImport = (assignment, path = null) => {
    if (importInFlightRef.current) return;
    setImportAssignmentOpen(false);
    importSave({ ...assignment, ...(path ? { path } : {}) });
    setPendingImportPath(null);
  };
  const confirmSavePreflight = (candidate) => {
    const careerDate = candidate?.user_confirmed_date || candidate?.valid_in_game_date;
    if (!candidate?.path || !careerDate) return;
    const assignment = savePreflight?.assignment || { mode: "EXISTING", careerId: scope.career_id, branchId: scope.branch_id };
    setSavePreflight(null);
    importSave({ ...assignment, path: candidate.path, careerDate, preflightConfirmed: true });
  };

  const savePickerScreen = savePicker && <SavePicker target={savePicker.target} preferFull={savePicker.preferFull} busy={importBusy || careerBusy || miniPreviewBusy} onClose={() => setSavePicker(null)} onMini={miniFromPickedSave} onImport={importPickedSave} onBrowse={browseForSave} />;
  const addSaveTo = (careerId, branchId) => setSavePicker({ target: { career_id: careerId, branch_id: branchId, label: careersPayload?.careers?.find((career) => career.career_id === careerId)?.label || tr("Career") } });

  if (loadError) return <I18nContext.Provider value={i18nValue}><LoadState error={loadError} /></I18nContext.Provider>;
  if (!data) return <I18nContext.Provider value={i18nValue}><LoadState /></I18nContext.Provider>;
  if (startupScreen && data.status === "ready") return <I18nContext.Provider value={i18nValue}><div key={lang} className={`app-shell workspace-entry-shell theme-${theme}`}>
    <WorkspaceEntry data={data} careersPayload={careersPayload} selectionOnly busy={importBusy || careerBusy} message={importMessage} messageIsError={importNotice.isError} onImport={() => setSavePicker({ target: null })} onBrowse={() => browseForSave(null)} onOpen={openCareerWorkspace} onAddSave={addSaveTo} onStart={startFirstCareer} onDelete={deleteCareerWorkspace} onExit={exitScoutlas} />
    {importAssignmentOpen && <ImportAssignmentPicker activeScope={null} busy={importBusy} onClose={() => { if (!importInFlightRef.current) { setImportAssignmentOpen(false); setPendingImportPath(null); } }} onConfirm={(assignment) => confirmImport(assignment, pendingImportPath)} />}
    {savePreflight && <SavePreflight preflight={savePreflight} busy={importBusy} onClose={() => setSavePreflight(null)} onConfirm={confirmSavePreflight} />}
    {namesPrompt && <GameNamesDialog onClose={() => setNamesPrompt(null)} onReady={(withoutNames) => { setNamesPrompt(null); importSave({ ...namesPrompt, withoutNames }); }} />}
    {savePickerScreen}
  </div></I18nContext.Provider>;
  if (data.status !== "ready") return <I18nContext.Provider value={i18nValue}><div key={lang} className={`app-shell workspace-entry-shell theme-${theme}`}>
    <WorkspaceEntry data={data} careersPayload={careersPayload} busy={importBusy || careerBusy} message={importMessage} messageIsError={importNotice.isError} onImport={() => setSavePicker({ target: null })} onBrowse={() => browseForSave(null)} onOpen={openCareerWorkspace} onAddSave={addSaveTo} onStart={startFirstCareer} onDelete={deleteCareerWorkspace} onExit={exitScoutlas} />
    {importAssignmentOpen && <ImportAssignmentPicker activeScope={scope} busy={importBusy} onClose={() => { if (!importInFlightRef.current) { setImportAssignmentOpen(false); setPendingImportPath(null); } }} onConfirm={(assignment) => confirmImport(assignment, pendingImportPath)} />}
    {savePreflight && <SavePreflight preflight={savePreflight} busy={importBusy} onClose={() => setSavePreflight(null)} onConfirm={confirmSavePreflight} />}
    {namesPrompt && <GameNamesDialog onClose={() => setNamesPrompt(null)} onReady={(withoutNames) => { setNamesPrompt(null); importSave({ ...namesPrompt, withoutNames }); }} />}
    {savePickerScreen}
  </div></I18nContext.Provider>;

  const saveScope = async (genderScope) => {
    setScopeBusy(true);
    try {
      const response = await fetch("/api/scope", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ snapshot_id: activeSnapshot?.snapshot_id, gender_scope: genderScope }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.message) || apiText(payload.error) || tr("Scope could not be saved."));
      await loadWorkspace();
      setScopePromptOpen(false); setImportMessage(tr("Scouting scope set to {genderScope}.", { genderScope: genderScopeLabel(genderScope) }));
    } catch (error) { setImportError(error.message); } finally { setScopeBusy(false); }
  };

  return <I18nContext.Provider value={i18nValue}><div key={lang} className={`app-shell theme-${theme}`}>
    <header className="site-header">
      <div className="header-main">
        <button className="mobile-menu" onClick={() => setMobileNav((value) => !value)} aria-label={tr("Toggle navigation")}><Menu size={21} /></button>
        <button className="brand" onClick={() => { setPage("overview"); setSelectedPlayer(null); }}><BrandSymbol variant="primary" /><span><strong>Scoutlas</strong><small>{t("header.subtitle")}</small></span></button>
        <nav className={mobileNav ? "mobile-open" : ""} aria-label={tr("Primary navigation")}>{NAV.map(({ id, label, icon: Icon }) => <button key={id} className={page === id || (id === "players" && page === "player-detail") ? "active" : ""} onClick={() => { setPage(id); setSelectedPlayer(null); setMobileNav(false); }}><Icon size={16} /><span>{t(`nav.${id}`)}</span>{id === "watchlist" && watchlist.length > 0 && <span style={{ marginLeft: "4px", padding: "1px 5px", background: "var(--kit-orange)", color: "#111", borderRadius: "10px", fontSize: "10px", fontWeight: 700 }}>{watchlist.length}</span>}</button>)}</nav>
        <div className="global-search">
          <Search size={17} /><input ref={searchRef} value={globalSearch} onChange={(event) => { setGlobalSearch(event.target.value); setSearchOpen(true); }} onFocus={() => setSearchOpen(true)} placeholder={t("header.searchPlaceholder")} role="combobox" aria-expanded={searchOpen} aria-controls="global-results" onKeyDown={(event) => { if (event.key === "Enter" && suggestions[0]) openPlayer(suggestions[0]); if (event.key === "ArrowDown") { event.preventDefault(); document.querySelector("#global-results button[role='option']")?.focus(); } }} /><kbd>Ctrl K</kbd>
          {searchOpen && <div className="search-popover" id="global-results" role="listbox" onKeyDown={(event) => {
            if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
            const buttons = [...event.currentTarget.querySelectorAll("button[role='option']")];
            if (!buttons.length) return;
            const idx = buttons.indexOf(document.activeElement);
            event.preventDefault();
            if (event.key === "ArrowDown") buttons[(idx + 1) % buttons.length]?.focus();
            else if (idx <= 0) searchRef.current?.focus();
            else buttons[idx - 1]?.focus();
          }}>
            <header><strong>{globalSearch ? tr("Search results") : tr("Players in this snapshot")}</strong><span>{globalSearchResponse.loading ? tr("Searching…") : tr("{count} found", { count: globalSearchResponse.totalMatches || data.meta.filterable_player_count })}</span></header>
            {suggestions.map((player) => <button key={player.occurrence_key} role="option" onClick={() => openPlayer(player)}><PlayerMonogram player={player} /><span className="result-main"><strong lang="en">{displayPlayerName(player)}<PlayerFlag iso={player.nationality_iso} name={player.nationality_name || player.nationality} /></strong><small>{presentationTeam(player)}{hasReferencePresentation(player) ? tr(" · Reference · not career-current") : ""} · {identityLabel(player)}</small></span><span className="search-rating"><b>{player.overall ?? "—"}</b><small>OVR</small></span><span className="position-pill">{known(player.position) ? player.position : "—"}</span><ArrowRight size={15} /></button>)}
            {!suggestions.length && !globalSearchResponse.loading && <div className="no-results"><Search size={18} /><span><strong>{tr("No canonical match")}</strong><small>{tr("Verified identity, ID, team and position fields were checked.")}</small></span></div>}
            {globalCorrection && <button className="fuzzy-correction" onClick={() => setGlobalSearch(globalCorrection)}><Sparkles size={15} /><span><small>{tr("Did you mean?")}</small><strong>{globalCorrection}</strong></span><ArrowRight size={15} /></button>}
            <footer><span><kbd>↑</kbd><kbd>↓</kbd>{" "}{tr("navigate")}</span><span><kbd>Enter</kbd>{" "}{tr("open")}</span><span><kbd>Esc</kbd>{" "}{tr("close")}</span></footer>
          </div>}
        </div>
        <div className="neon-header-tools">
          <label className="neon-tool-btn neon-lang-select" title={tr("Language")}>
            <Globe size={13} /><span>{lang.toUpperCase()}</span>
            <select value={lang} onChange={(event) => setLang(event.target.value)} aria-label={tr("Language")}>{LANGUAGES.map((language) => <option key={language.code} value={language.code}>{language.label}</option>)}</select>
          </label>
          <button type="button" className="neon-tool-btn" onClick={() => setShortcutsOpen(true)} title={`${t("header.shortcuts")} (?)`} aria-label={t("header.shortcuts")}>
            <Keyboard size={13} /><span>?</span>
          </button>
        </div>
        <button className="exit-button" type="button" onClick={exitScoutlas} disabled={exitBusy} aria-label={tr("Exit Scoutlas")} title={tr("Exit Scoutlas")}><Power size={15} /><span>{exitBusy ? t("header.closing") : t("header.exit")}</span></button>
        <div className="save-action-group" aria-label={tr("Save update actions")}>
          <button className="import-button full-snapshot-action" onClick={() => beginImport()} disabled={importBusy || referenceMode} title={referenceMode ? tr("Disabled: FC27 save parser is not verified yet.") : tr("Import a complete 22,000+ player snapshot. This is the heavier operation.")}><Upload size={16} />{importBusy ? t("header.updating") : t("header.fullSnapshot")}</button>
          <button className="mini-update-action" type="button" onClick={beginMiniPreview} disabled={miniPreviewBusy || importBusy || referenceMode} title={referenceMode ? tr("Disabled: FC27 save parser is not verified yet.") : tr("Preview & apply verified team, contract, OVR and POT updates from your latest save.")}><GitCompareArrows size={15} /><span className="mini-update-copy"><strong>{miniPreviewBusy ? t("header.reading") : t("header.miniUpdate")}</strong><small>{referenceMode ? tr("FC27 parser pending") : t("header.miniSub")}</small></span></button>
        </div>
      </div>
      <div className="career-bar"><div><ShieldCheck size={14} /><span>{t("header.localReadOnly")}</span></div><button className="career-switcher" onClick={() => { setImportMessage(""); setCareerLibraryOpen(true); }} aria-label={tr("Change career workspace")}><span className="context-copy"><small>{tr("CAREER WORKSPACE")}</small><strong>{scope.career_name || tr("Career")} / {scope.branch_name || "main"}</strong></span><span className="context-divider" /><span className="context-copy"><small>{tr("SNAPSHOTS")}</small><strong>{scope.snapshot_count ?? data.snapshots.length}</strong></span><span className="context-divider" /><CalendarDays size={15} /><span className="context-copy"><small>{tr("ACTIVE SNAPSHOT")}</small><strong>{snapshotName(activeSnapshot) || tr("Snapshot")} · {formatDate(activeSnapshot?.career_date)}{data.meta?.last_mini_update?.patch_date ? tr(" + Mini {value} · {patch_date}", { value: String(data.meta.last_mini_update.mini_update_id).padStart(2, "0"), patch_date: formatDate(data.meta.last_mini_update.patch_date) }) : ""}</strong></span><ChevronDown size={14} /></button><button className="scope-switcher" onClick={() => setScopePromptOpen(true)} aria-label={tr("Change scouting scope")}><span>{genderScopeLabel(scope.gender_scope)}</span><ChevronDown size={14} /></button></div>
      {newerSave?.has_newer && !newerSaveDismissed && page !== "overview" && (
        <div className="neon-newer-banner" role="status">
          <div className="neon-newer-banner-left">
            <Sparkles size={15} />
            <span>
              <strong>{t("header.newerSave")}:</strong>{" "}
              {[newerSave.candidate?.current_club, newerSave.candidate?.valid_in_game_date ? formatDate(newerSave.candidate.valid_in_game_date) : null, newerSave.candidate?.save_slot_number != null ? tr("Save {save_slot_number}", { save_slot_number: newerSave.candidate.save_slot_number }) : newerSave.candidate?.filename].filter(Boolean).join(" · ")}
            </span>
          </div>
          <div className="neon-newer-banner-actions">
            <button type="button" className="nnb-cta" disabled={miniPreviewBusy} onClick={runNewerSave}>
              {t("header.previewMini")}
            </button>
            <button type="button" className="nnb-dismiss" onClick={() => setNewerSaveDismissed(true)}>{t("header.dismiss")}</button>
          </div>
        </div>
      )}
    </header>
    <main className="content" onClick={(event) => { if (!event.target.closest(".global-search")) setSearchOpen(false); }}>
      {alive("overview") && <KeepAlive active={page === "overview"}><Dashboard data={data} catalog={catalogState.status === "ready" ? catalog : EMPTY_ARRAY} catalogReady={catalogState.status !== "loading" && catalogState.status !== "idle"} club={clubOverview} watchlist={watchlist} candidates={candidates} myTeam={data.my_team} newerSave={newerSave?.has_newer && !newerSaveDismissed ? newerSave.candidate : null} miniBusy={miniPreviewBusy} onMini={runNewerSave} onPlayer={openPlayer} onNavigate={setPage} onPlayersView={openPlayersView} /></KeepAlive>}
      {page === "players" && catalogState.status === "loading" && <CatalogLoadState />}
      {page === "players" && catalogState.status === "error" && <CatalogLoadState error={catalogState.error} onRetry={() => loadCatalog(data)} />}
      {alive("players") && catalogState.status === "ready" && <KeepAlive active={page === "players"}><ScoutTableBench active={page === "players"} players={catalog} newPlayerIds={selectedNewPlayerIds} seasonNewPlayerIds={seasonNewPlayerIds} seasonLabel={seasonLabel} newPlayerRecords={selectedDiff?.new_players || EMPTY_ARRAY} filterableTotal={data.meta.filterable_player_count} fieldAvailability={data.field_availability || data.meta.field_availability || EMPTY_OBJECT} scope={scope} persistenceContext={persistenceContext} careerDate={data.meta?.last_mini_update?.patch_date || activeSnapshot?.career_date || null} onPlayer={openPlayer} isWatched={isWatched} onToggleWatchlist={toggleWatchlist} isCompared={isCompared} onToggleCompare={toggleCompare} watchlistCount={watchlist.length} compareCount={comparePlayers.length} onNavigate={setPage} onOpenWatchlistCompare={openWatchlistCompare} requestedView={playersView} managedClubId={data.my_team?.managed_club_id ?? data.club_tenure?.club_id} /></KeepAlive>}
      {alive("my-team") && <KeepAlive active={page === "my-team"}><MyTeamPage catalog={catalog} myTeam={data.my_team} rosterHistory={data.roster_history || []} transferHistory={data.transfer_history || []} clubTenure={data.club_tenure} ratingContext={persistenceContext} snapshots={data.snapshots || []} tenureSnapshotIds={data.tenure_snapshot_ids || null} onPlayer={openPlayer} isWatched={isWatched} onToggleWatchlist={toggleWatchlist} isCompared={isCompared} onToggleCompare={toggleCompare} /></KeepAlive>}
      {alive("watchlist") && <KeepAlive active={page === "watchlist"}><WatchlistPage catalog={catalog} watchlist={watchlist} candidates={candidates} scope={scope} onPlayer={openPlayer} onToggleWatchlist={toggleWatchlist} onUpdateWatchlist={updateWatchlistItem} isWatched={isWatched} isCompared={isCompared} onToggleCompare={toggleCompare} onAddManyCompare={addManyToCompare} comparePlayers={comparePlayers} onRemoveCompare={removeCompare} onClearCompare={clearCompare} tabTrigger={watchlistTabTrigger} onNavigate={setPage} activeSnapshot={activeSnapshot} rosterHistory={data.roster_history || []} transferHistory={data.transfer_history || []} clubTenure={data.club_tenure} myTeam={data.my_team} /></KeepAlive>}


      {page === "player-detail" && selectedPlayer && <PlayerDetail player={selectedPlayer} catalog={catalog} backLabel={tr(PLAYER_BACK_LABELS[playerOrigin] || "Back to players")} onBack={() => setPage(playerOrigin || "players")} onOpenPlayer={openPlayer} snapshots={data.snapshots} isWatched={isWatched(selectedPlayer.player_id)} onToggleWatchlist={() => toggleWatchlist(selectedPlayer)} isWatchedFn={isWatched} onToggleWatchlistPlayer={toggleWatchlist} isCompared={isCompared(selectedPlayer.player_id)} isComparedFn={isCompared} onToggleCompare={toggleCompare} />}
      {alive("snapshots") && <KeepAlive active={page === "snapshots"}><Snapshots data={data} catalog={catalog} onDiffChange={setSelectedDiff} onPlayer={(id) => { const player = catalog.find((item) => item.player_id === id); if (player) openPlayer(player); }} /></KeepAlive>}
      {alive("health") && <KeepAlive active={page === "health"}><DataHealth data={data} onNamesRead={() => loadWorkspace({ prepareCatalog: true })} /></KeepAlive>}
    </main>
    <CompareDock
      players={comparePlayers}
      open={compareOpen}
      onOpen={() => setCompareOpen(true)}
      onOpenWorkbench={openWatchlistCompare}
      onClose={() => setCompareOpen(false)}
      onRemove={removeCompare}
      onClear={clearCompare}
      onOpenPlayer={openPlayer}
      isWatched={isWatched}
      onToggleWatchlist={toggleWatchlist}
      cardStats={cardStats}
      estimateMarketValue={estimateMarketValue}
      formatEuroShort={formatEuroShort}
      displayPlayerName={displayPlayerName}
      presentationTeam={presentationTeam}
    />
    <ShortcutHelp open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} autoOpenCareer={autoOpenCareer} onToggleAutoOpen={setAutoOpenCareer} />
    {importMessage && toastHidden !== importMessage && <div className="toast" role="status">{importMessage}<button onClick={() => setToastHidden(importMessage)}><X size={14} /></button></div>}
    {careerLibraryOpen && <div className={`career-overlay theme-${theme}`}><WorkspaceEntry data={data} careersPayload={careersPayload} busy={importBusy || careerBusy} message={importMessage} messageIsError={importNotice.isError} onImport={() => setSavePicker({ target: null })} onBrowse={() => browseForSave(null)} onOpen={openCareerWorkspace} onAddSave={addSaveTo} onStart={startFirstCareer} onDelete={deleteCareerWorkspace} onExit={exitScoutlas} onClose={() => setCareerLibraryOpen(false)} /></div>}
    {importAssignmentOpen && <ImportAssignmentPicker activeScope={scope} busy={importBusy} onClose={() => { if (!importInFlightRef.current) setImportAssignmentOpen(false); }} onConfirm={(assignment) => confirmImport(assignment)} />}
    {savePreflight && <SavePreflight preflight={savePreflight} busy={importBusy} onClose={() => setSavePreflight(null)} onConfirm={confirmSavePreflight} />}
    {namesPrompt && <GameNamesDialog onClose={() => setNamesPrompt(null)} onReady={(withoutNames) => { setNamesPrompt(null); importSave({ ...namesPrompt, withoutNames }); }} />}
    {savePickerScreen}
    {miniCandidateReview && <MiniCandidateReview detection={miniCandidateReview} busy={miniPreviewBusy} onClose={() => setMiniCandidateReview(null)} onPreview={previewMiniPath} onFallback={chooseMiniFallback} />}
    {miniPreview && <MiniUpdatePreview preview={miniPreview} catalog={catalog} busy={miniApplyBusy} onClose={() => setMiniPreview(null)} onConfirm={applyMiniUpdate} onOpenPlayers={() => { setMiniPreview(null); setPage("players"); }} />}
    {scopePromptOpen && <ScopePicker scope={scope} busy={scopeBusy} onClose={() => setScopePromptOpen(false)} onSave={saveScope} />}
  </div></I18nContext.Provider>;
}


function ScopePicker({ scope, busy, onClose, onSave }) {
  const [selected, setSelected] = useState(scope.gender_scope || "UNKNOWN");
  const options = [["MEN", tr("Men"), tr("Verified MEN records only; this is a workspace preference, not save proof.")], ["WOMEN", tr("Women"), tr("Verified WOMEN records only; this is a workspace preference, not save proof.")], ["ALL_GENDERS", tr("All genders"), tr("Keep every scope visible and show UNKNOWN status explicitly.")], ["UNKNOWN", tr("Unknown"), tr("Keep the scope unresolved until you choose a workspace view.")]];
  return <div className="scope-modal-backdrop" role="presentation"><section className="scope-modal" role="dialog" aria-modal="true" aria-labelledby="scope-title"><button className="scope-modal-close" onClick={onClose} aria-label={tr("Close")}><X size={16} /></button><span className="section-kicker">{tr("WORKSPACE CONTEXT")}</span><h2 id="scope-title">{tr("Set scouting scope")}</h2><p>{tr("Scoutlas derives the scope from the managed club when the save proves it; otherwise pick it here. This choice only filters the result set; search ranking stays unchanged.")}</p><div className="scope-options">{options.map(([value, label, description]) => <label key={value} className={selected === value ? "selected" : ""}><input type="radio" name="gender-scope" value={value} checked={selected === value} onChange={() => setSelected(value)} /><span><strong>{label}</strong><small>{description}</small></span></label>)}</div><footer><span>{tr("Current:")}{" "}<b>{genderScopeLabel(scope.gender_scope)}</b> · {scope.scope_source || "UNKNOWN"}</span><button className="primary-action" disabled={busy} onClick={() => onSave(selected)}>{busy ? tr("Saving…") : tr("Save scope")}</button></footer></section></div>;
}

function BrandSymbol({ variant = "primary", className = "" }) {
  const [failed, setFailed] = useState(false);
  const src = variant === "white" ? "/brand/scoutlas-symbol-white.svg" : variant === "dark" ? "/brand/scoutlas-symbol-dark.svg" : "/brand/scoutlas-symbol.svg";
  return failed
    ? <span className={`brand-symbol brand-symbol-fallback ${className}`.trim()} aria-label="Scoutlas">S</span>
    : <img className={`brand-symbol ${className}`.trim()} src={src} alt="Scoutlas" onError={() => setFailed(true)} />;
}
function LoadState({ error }) { return <div className="load-state"><BrandSymbol variant="primary" /><h1>{error ? tr("Scoutlas could not open the database") : tr("Opening your scouting workspace")}</h1><p>{error || tr("Reading the active SQLite snapshot…")}</p></div>; }
function CatalogLoadState({ error, onRetry }) { return <section className={`catalog-load-state ${error ? "error" : ""}`} role={error ? "alert" : "status"} aria-live="polite">{error ? <CircleAlert size={25} /> : <Database size={25} />}<div><h1>{error ? tr("Player catalog could not be loaded") : tr("Loading the full player catalog")}</h1><p>{error || tr("Preparing every player for instant local filtering. Overview and workspace context remain available.")}</p>{error && <button type="button" onClick={onRetry}>{tr("Retry catalog")}</button>}</div></section>; }
function WorkspaceEntry({ data, careersPayload, selectionOnly = false, busy, message, messageIsError = false, onImport, onBrowse, onStart, onOpen, onAddSave, onDelete, onExit, onClose }) {
  const acceptedImportStatuses = ["ready", "SNAPSHOT_CREATED", "SNAPSHOT_CREATED_WITH_WARNINGS"];
  const rejected = data.last_import?.status && !acceptedImportStatuses.includes(data.last_import.status);
  const unsupportedSchema = data.status === "unsupported_schema";
  const careers = careersPayload?.careers || [];
  return <StartScreen careers={careers} activeScope={selectionOnly ? null : (data.scope || careersPayload?.active)} data={data} busy={busy} message={message} lastScope={careersPayload?.active}
    messageIsError={messageIsError} unsupportedSchema={unsupportedSchema} rejected={rejected} onImport={onImport} onBrowse={onBrowse} onStart={onStart} onOpen={onOpen} onAddSave={onAddSave} onDelete={onDelete} onExit={onExit} onClose={onClose} />;
}

/* Keeps a page mounted (hidden) while a player card is open, so filters, sort, tabs and scroll position come back exactly as left. */
function KeepAlive({ active, children }) {
  const ref = useRef(null);
  const offsets = useRef(new Map());
  const windowY = useRef(0);
  useEffect(() => {
    const root = ref.current;
    if (!root || !active) return undefined;
    const onScroll = (event) => { const target = event.target; if (target instanceof Element) offsets.current.set(target, [target.scrollLeft, target.scrollTop]); };
    const onWindowScroll = () => { windowY.current = window.scrollY; };
    root.addEventListener("scroll", onScroll, true);
    window.addEventListener("scroll", onWindowScroll, { passive: true });
    return () => { root.removeEventListener("scroll", onScroll, true); window.removeEventListener("scroll", onWindowScroll); };
  }, [active]);
  useLayoutEffect(() => {
    if (!active) return;
    offsets.current.forEach(([left, top], element) => { if (element.isConnected) { element.scrollLeft = left; element.scrollTop = top; } });
    const y = windowY.current;
    if (y > 0) requestAnimationFrame(() => window.scrollTo({ top: y, behavior: "instant" }));
  }, [active]);
  return <div ref={ref} style={{ display: active ? "contents" : "none" }}>{children}</div>;
}
const PLAYER_BACK_LABELS = { players: "Back to players", watchlist: "Back to watchlist", "my-team": "Back to My Team", overview: "Back to overview", snapshots: "Back to snapshots", health: "Back to data health" };


const FREE_AGENT_TEAM = /(^|- )FA$|^free agents?/i;
function transferTeam(name) { return !known(name) || FREE_AGENT_TEAM.test(name) ? tr("Free agent") : name; }

/** The bar runs from OVR 40 to 99: white up to today's rating, cyan up to the potential. */
function GrowthBar({ overall, potential }) {
  const at = (value) => Math.min(100, Math.max(0, ((Number(value) || 40) - 40) / 59 * 100));
  return <span className="ov-growth" aria-hidden="true"><i style={{ width: `${at(overall)}%` }} /><b style={{ left: `${at(overall)}%`, width: `${Math.max(0, at(potential) - at(overall))}%` }} /></span>;
}
function RatingStep({ value }) {
  const delta = Number(value);
  if (!delta) return null;
  return <span className={`ov-step ${delta > 0 ? "is-up" : "is-down"}`}>{delta > 0 ? <ArrowUp size={15} strokeWidth={2.4} /> : <ArrowDown size={15} strokeWidth={2.4} />}{Math.abs(delta)}</span>;
}
function OvHead({ title, action, onAction }) {
  return <div className="ov-head"><h2>{title}</h2>{action && <button type="button" onClick={onAction}>{action}<ArrowRight size={14} /></button>}</div>;
}

function Dashboard({ data, catalog, catalogReady = true, club: branch = null, watchlist = [], candidates = [], myTeam = null, newerSave = null, miniBusy = false, onMini, onPlayer, onNavigate, onPlayersView }) {
  const { t } = useI18n();
  const catalogById = useMemo(() => new Map(catalog.map((p) => [p.player_id, p])), [catalog]);
  const summary = data.summary || {};
  const hasPrevious = Boolean(summary.previous_label);
  const scope = data.scope || EMPTY_OBJECT;
  const careerName = scope.career_name || tr("Career");
  const club = branch?.club;
  const title = clubTitle(club, careerName);
  const manager = branch?.manager;
  const gameDate = data.meta?.last_mini_update?.patch_date || data.snapshots?.[0]?.career_date;

  const myCurrent = useMemo(() => {
    const raw = Array.isArray(myTeam?.players) ? myTeam.players : [];
    return raw
      .filter((p) => ["ACTIVE", "CURRENT_SQUAD"].includes(p.status) || p.roster_category === "CURRENT")
      .map((p) => ({ ...(catalogById.get(p.player_id) || {}), ...p }));
  }, [myTeam, catalogById]);
  // My Team's verified squad is the current one; the career list may still hold the last full snapshot's.
  const squadFacts = useMemo(() => {
    const rated = myCurrent.filter((p) => Number.isFinite(Number(p.overall)) && Number(p.overall) > 0);
    if (!rated.length) return branch?.squad && !branch.squad.as_of ? { size: branch.squad.size, average: branch.squad.average_overall, wages: branch.squad.weekly_wage } : null;
    return {
      size: myCurrent.length,
      average: Math.round(rated.reduce((sum, p) => sum + Number(p.overall), 0) / rated.length),
      wages: myCurrent.reduce((sum, p) => sum + (Number(p.weekly_wage) || 0), 0),
    };
  }, [myCurrent, branch?.squad]);
  // Three cards at most: players who went up, then contracts that end this season.
  const ownCards = useMemo(() => {
    const byRating = (a, b) => (Number(b.overall) || 0) - (Number(a.overall) || 0);
    const risers = myCurrent.filter((p) => Number(p.ovr_delta) > 0).sort((a, b) => Number(b.ovr_delta) - Number(a.ovr_delta) || byRating(a, b));
    const expiring = myCurrent.filter((p) => !risers.includes(p) && mtContract(p).tone === "expiring").sort(byRating);
    return { risers: risers.length, cards: [...risers, ...expiring].slice(0, 3) };
  }, [myCurrent]);
  const movers = useMemo(() => catalog
    .filter((p) => Number(p.ovr_delta))
    .sort((a, b) => (Number(b.overall) + 2 * Math.abs(b.ovr_delta)) - (Number(a.overall) + 2 * Math.abs(a.ovr_delta)))
    .slice(0, 40), [catalog]);
  const transfers = useMemo(() => (data.diff_events || EMPTY_ARRAY)
    .filter((event) => isClubMove(event) && catalogById.has(event.player_id))
    .map((event) => ({ event, player: catalogById.get(event.player_id) }))
    .sort((a, b) => (Number(b.player.overall) || 0) - (Number(a.player.overall) || 0)), [data.diff_events, catalogById]);
  const talents = useMemo(() => catalog
    .filter((p) => p.age !== null && p.potential !== null && p.age <= 21 && p.potential >= 86)
    .sort((a, b) => (Number(b.potential) - Number(a.potential)) || (Number(b.overall) - Number(a.overall))), [catalog]);
  // Counted from the player list, so the figures follow the chosen scouting scope like the lists below them.
  const totals = useMemo(() => {
    const count = (test) => catalog.reduce((sum, p) => sum + (test(p) ? 1 : 0), 0);
    return {
      up: count((p) => Number(p.ovr_delta) > 0), down: count((p) => Number(p.ovr_delta) < 0),
      potential: count((p) => Number(p.pot_delta)), potentialUp: count((p) => Number(p.pot_delta) > 0),
      wonderkids: count((p) => p.age !== null && p.age <= 21 && p.potential >= 85), free: count(isFreeAgent),
    };
  }, [catalog]);
  const board = useMemo(() => watchlist.map((item) => {
    const live = catalogById.get(item.player_id);
    const change = (now, then) => (Number.isFinite(Number(now)) && Number.isFinite(Number(then)) && now !== null && then !== null ? Number(now) - Number(then) : 0);
    return {
      item, live,
      dOvr: live ? change(live.overall, item.added_overall ?? item.overall) : 0,
      dPot: live ? change(live.potential, item.added_potential ?? item.potential) : 0,
      moved: Boolean(live && item.team && live.team && item.team !== live.team),
    };
  }).sort((a, b) => (Math.abs(b.dOvr) + Math.abs(b.dPot) + (b.moved ? 2 : 0)) - (Math.abs(a.dOvr) + Math.abs(a.dPot) + (a.moved ? 2 : 0)) || (Number(b.live?.potential) || 0) - (Number(a.live?.potential) || 0)), [watchlist, catalogById]);
  const radar = useMemo(() => candidates.filter((c) => Number(c.player?.potential) >= 85), [candidates]);
  // Every snapshot of the career with the club that was managed on that date, newest at the bottom.
  const path = useMemo(() => [...(data.snapshots || EMPTY_ARRAY)].reverse().map((snapshot) => {
    const tenure = [...(branch?.club_history || EMPTY_ARRAY)].reverse().find((entry) => entry.since && snapshot.career_date && entry.since <= snapshot.career_date);
    return { snapshot, tenure, title: clubTitle(tenure, careerName) };
  }).slice(-5), [data.snapshots, branch, careerName]);

  const figure = (value) => (catalogReady && typeof value === "number" ? num(value) : "—");
  const daysAhead = newerSave?.valid_in_game_date && gameDate ? Math.round((Date.parse(newerSave.valid_in_game_date) - Date.parse(gameDate)) / 86400000) : null;
  const searches = [
    [tr("21 and under, POT 85 or more"), "WONDERKIDS", totals.wonderkids],
    hasPrevious && [tr("Changed club in this period"), "CHANGED_TEAM", transfers.length],
    hasPrevious && [tr("Potential went up"), "POT_RISERS", totals.potentialUp],
    [tr("Free agents"), "FREE_AGENTS", totals.free],
  ].filter(Boolean).slice(0, 3);
  const waiting = <p className="ov-empty">{tr("Preparing the player list…")}</p>;

  return <div className="page ov-page flat-ui">
    <aside className="ov-club-rail fl-scroll">
      <ClubCrest clubId={club?.club_id} clubName={club?.club_name} label={title} size={132} />
      <h1 lang="en" className={title.length > 16 ? "is-long" : ""}>{title}</h1>
      <p className="ov-sub">{manager && <span lang="en">{manager}</span>}{manager && gameDate ? " · " : ""}{dayLabel(gameDate)}</p>
      {squadFacts && <dl className="ov-facts">
        <div><dt>{tr("Squad")}</dt><dd>{tr("{count} players", { count: squadFacts.size })}</dd></div>
        <div><dt>{tr("Average OVR")}</dt><dd>{squadFacts.average}</dd></div>
        {squadFacts.wages > 0 && <div><dt>{tr("Weekly wages")}</dt><dd>{formatEuroShort(squadFacts.wages)}</dd></div>}
      </dl>}
      <h2>{tr("Career path")}</h2>
      <ol className="ov-path">{path.map(({ snapshot, tenure, title: name }, index) => <li key={snapshot.snapshot_id} className={index === path.length - 1 ? "is-now" : ""}>
        <ClubCrest clubId={tenure?.club_id} clubName={tenure?.club_name} label={name} size={30} />
        <div><b lang="en">{name}</b><small>{[dayLabel(snapshot.career_date, "short"), snapshotName(snapshot)].filter(Boolean).join(" · ")}</small></div>
      </li>)}</ol>
      {newerSave && <div className="ov-newer">
        <b>{tr("There is a newer save in your game")}</b>
        <p>{dayLabel(newerSave.valid_in_game_date)}{daysAhead > 0 ? `, ${tr("{count} days ahead", { count: daysAhead })}` : ""}</p>
        <button type="button" className="fl-btn is-primary" onClick={onMini} disabled={miniBusy}>{tr("Run Mini Update")}</button>
      </div>}
    </aside>

    <div className="ov-centre">
      <section className="ov-block">
        <OvHead title={hasPrevious ? tr("Since {snapshot}", { snapshot: snapshotName({ label: summary.previous_label }) }) : tr("First snapshot")} action={hasPrevious ? t("ov.compareSnapshots") : null} onAction={() => onNavigate("snapshots")} />
        {hasPrevious ? <div className="ov-pulse">
          <div className="ov-balance">
            <p><span><b>{figure(totals.up)}</b>{tr("players went up")}</span><span>{tr("went down")}<b>{figure(totals.down)}</b></span></p>
            <div aria-hidden="true">{totals.up > 0 && <i style={{ flexGrow: totals.up }} />}{totals.down > 0 && <b style={{ flexGrow: totals.down }} />}</div>
          </div>
          {[[transfers.length, tr("changed club")], [totals.potential, tr("potential changed")], [summary.disappeared_players, tr("left the game")]].map(([value, label]) => <p key={label} className="ov-count"><b>{figure(value)}</b>{label}</p>)}
        </div> : <p className="ov-empty">{tr("{count} players were read from this save. Changes appear here after you add another save or run a Mini Update.", { count: data.meta.save_player_count ?? 0 })}</p>}
      </section>

      <section className="ov-block">
        <OvHead title={ownCards.risers || !ownCards.cards.length ? tr("On the rise in your squad") : t("ov.expiringOwn")} action={t("ov.openMyTeam")} onAction={() => onNavigate("my-team")} />
        {ownCards.cards.length > 0 ? <div className="ov-own">{ownCards.cards.map((p) => <button type="button" key={p.player_id} onClick={() => onPlayer(p)}>
          <PlayerMonogram player={p} />
          <span>
            <small>{p.position}</small>
            <strong lang="en">{displayPlayerName(p)}</strong>
            <span><b>{p.overall}</b><RatingStep value={p.ovr_delta} /><em>{Number(p.ovr_delta) > 0 ? `POT ${valueOrDash(p.potential)}` : t("ov.expiringOwn")}</em></span>
          </span>
        </button>)}</div> : <p className="ov-empty">{hasPrevious ? tr("Nobody in your squad went up in this period.") : t("ov.noMovers")}</p>}
      </section>

      {hasPrevious ? <div className="ov-lists">
        <section>
          <OvHead title={tr("Rating moves")} action={tr("See all")} onAction={() => onPlayersView({ preset: "IMPROVED", sort: { key: "overall", direction: "desc" } })} />
          <div className="ov-row ov-row-head is-move" aria-hidden="true"><span>{tr("Player")}</span><span>OVR / POT</span><span>{tr("Change")}</span></div>
          <div className="ov-rows fl-scroll">{!catalogReady ? waiting : movers.length ? movers.map((p) => <button type="button" className="ov-row is-move" key={p.occurrence_key} onClick={() => onPlayer(p)}>
            <span className="ov-player"><PlayerMonogram player={p} /><span><b lang="en" className="fl-ellipsis">{displayPlayerName(p)}</b><small lang="en" className="fl-ellipsis"><TeamMark player={p} />{teamLabel(p)}</small></span></span>
            <span className="ov-rating"><b>{valueOrDash(p.overall)}</b> / {valueOrDash(p.potential)}</span>
            <RatingStep value={p.ovr_delta} />
          </button>) : <p className="ov-empty">{tr("No rating changed in this period.")}</p>}</div>
        </section>
        <section>
          <OvHead title={tr("Transfers")} action={transfers.length ? tr("{count} moves", { count: transfers.length }) : null} onAction={() => onPlayersView({ preset: "CHANGED_TEAM", sort: { key: "overall", direction: "desc" } })} />
          <div className="ov-row ov-row-head is-transfer" aria-hidden="true"><span>{tr("Player")}</span><span>{tr("Old club")}</span><span>{tr("New club")}</span></div>
          <div className="ov-rows fl-scroll">{!catalogReady ? waiting : transfers.length ? transfers.slice(0, 40).map(({ event, player: p }) => <button type="button" className="ov-row is-transfer" key={event.event_id} onClick={() => onPlayer(p)}>
            <span className="ov-player"><PlayerMonogram player={p} /><span><b lang="en" className="fl-ellipsis">{displayPlayerName(p)}</b><small>{valueOrDash(p.overall)} OVR</small></span></span>
            <span lang="en" className="fl-ellipsis ov-from">{transferTeam(event.before)}</span>
            <span className="ov-to"><ArrowRight size={15} /><TeamMark player={p} /><span lang="en" className="fl-ellipsis">{transferTeam(event.after)}</span></span>
          </button>) : <p className="ov-empty">{tr("No club changed in this period.")}</p>}</div>
        </section>
      </div> : <section className="ov-talents">
        <OvHead title={t("ov.futureFirstTeam")} action={t("ov.allPlayers")} onAction={() => onNavigate("players")} />
        <div className="ov-row ov-row-head is-talent" aria-hidden="true"><span>{tr("Player")}</span><span>{tr("Club")}</span><span>{tr("Age")}</span><span>OVR / POT</span></div>
        <div className="ov-rows fl-scroll">{!catalogReady ? waiting : talents.length ? talents.slice(0, 40).map((p) => <button type="button" className="ov-row is-talent" key={p.occurrence_key} onClick={() => onPlayer(p)}>
          <span className="ov-player"><PlayerMonogram player={p} /><span><b lang="en" className="fl-ellipsis">{displayPlayerName(p)}</b><small>{valueOrDash(p.position)}</small></span></span>
          <span className="ov-to"><TeamMark player={p} /><span lang="en" className="fl-ellipsis">{teamLabel(p)}</span></span>
          <span>{valueOrDash(p.age)}</span>
          <span className="ov-rating"><b>{valueOrDash(p.overall)}</b> / {valueOrDash(p.potential)}</span>
        </button>) : <p className="ov-empty">{tr("No players meet this view in the active snapshot.")}</p>}</div>
      </section>}
    </div>

    <aside className="ov-side fl-scroll">
      <section>
        <OvHead title={tr("Your transfer board")} action={t("ov.openWatchlist")} onAction={() => onNavigate("watchlist")} />
        {board.length > 0 ? <ul className="ov-board">{board.slice(0, 3).map(({ item, live, dOvr, dPot, moved }) => {
          const p = live || item;
          const note = !live ? t("tb.notVisible") : dOvr ? `OVR ${dOvr > 0 ? "+" : ""}${dOvr}` : dPot ? `POT ${dPot > 0 ? "+" : ""}${dPot}` : moved ? tr("New club") : null;
          return <li key={item.player_id}><button type="button" onClick={() => onPlayer(p)}>
            <PlayerMonogram player={p} />
            <span>
              <span className="ov-line"><b lang="en" className="fl-ellipsis">{displayPlayerName(p)}</b><span className="ov-rating"><b>{valueOrDash(p.overall)}</b> / {valueOrDash(p.potential)}</span></span>
              <small className="fl-ellipsis">{[p.position, p.age ? tr("{value} yrs", { value: p.age }) : null, live ? teamLabel(p) : null].filter(Boolean).join(" · ")}{note && <em>{note}</em>}</small>
              <GrowthBar overall={p.overall} potential={p.potential} />
            </span>
          </button></li>;
        })}</ul> : <p className="ov-empty">{t("ov.noWatchlist")}</p>}
      </section>
      <section>
        <OvHead title={t("ov.regenSpotlight")} action={radar.length ? tr("{count} candidates", { count: radar.length }) : null} onAction={() => onNavigate("watchlist")} />
        {!catalogReady ? waiting : radar.length > 0 ? <ul className="ov-radar">{radar.slice(0, 4).map((c) => <li key={c.candidate_id}><button type="button" onClick={() => onPlayer(c.player)}>
          <PlayerMonogram player={c.player} />
          <span><b lang="en" className="fl-ellipsis">{displayPlayerName(c.player)}</b><small className="fl-ellipsis">{c.candidate_type === "PREGEN_CANDIDATE" ? tr("Pre-gen") : c.candidate_type === "REGEN_CANDIDATE" ? tr("Regen") : tr("Elite Gen")}{c.target_player?.display_name && <> · <span lang="en">{c.target_player.display_name}</span></>}</small></span>
          <span className="ov-rating"><b>{c.player?.potential}</b> POT</span>
        </button></li>)}</ul> : <p className="ov-empty">{tr("No regen or pre-gen candidates matched in this snapshot yet.")}</p>}
      </section>
      <section>
        <OvHead title={tr("Quick searches")} />
        <ul className="ov-search">{searches.map(([label, preset, count]) => <li key={preset}><button type="button" disabled={!catalogReady} onClick={() => onPlayersView({ preset })}>{label}<span>{catalogReady ? num(count) : "…"}<ArrowRight size={14} /></span></button></li>)}</ul>
      </section>
    </aside>
  </div>;
}



const ROSTER_STATUS_LABELS = {
  CURRENT_SQUAD: "Current squad",
  OTHER_CLUB: "At another club",
  ACTIVE: "On squad",
  LOANED_IN: "Loaned in",
  LOANED_OUT: "Loaned out",
  RETURNED_TO_PARENT: "Returned to parent",
  YOUTH_SQUAD: "Youth squad",
  SCOUTED: "Scouted prospect",
  TRANSFERRED: "Transferred",
  NOT_VISIBLE: "Not visible",
  UNKNOWN: "Unknown",
  CONFLICTING_EVIDENCE: "Conflicting evidence",
};
function rosterStatusLabel(status) { return tr(ROSTER_STATUS_LABELS[status] || "Unknown"); }

function MyTeamPage({ catalog, myTeam = null, rosterHistory = [], transferHistory = [], clubTenure = null, snapshots = [], tenureSnapshotIds = null, ratingContext = null, onPlayer, isWatched = () => false, onToggleWatchlist = () => {}, isCompared = () => false, onToggleCompare = () => {} }) {
  const [view, setView] = useState("CURRENT");
  const [query, setQuery] = useState("");
  const [sortBy, setSortBy] = useState("position");
  const [selectedId, setSelectedId] = useState(null);
  const roster = useMemo(() => Array.isArray(myTeam?.players) ? myTeam.players : [], [myTeam]);
  const catalogById = useMemo(() => new Map(catalog.map((player) => [player.player_id, player])), [catalog]);
  const managedClubId = myTeam?.managed_club_id ?? clubTenure?.club_id;
  const isPlaceholderClubName = (value) => !known(value) || /^(?:Club\s+\d+|Create Club Team)$/i.test(String(value).trim());
  const historyClubLabel = rosterHistory.find((row) => (
    managedClubId != null
    && String(row.current_team_id) === String(managedClubId)
    && !isPlaceholderClubName(row.current_team_name)
  ))?.current_team_name;
  const verifiedClubLabel = roster.find((player) => (
    managedClubId != null
    && String(player.current_team_id) === String(managedClubId)
    && !isPlaceholderClubName(player.current_team_name)
  ))?.current_team_name;
  const suppliedClubName = myTeam?.managed_club_name || clubTenure?.club_name;
  const clubName = suppliedClubName && !isPlaceholderClubName(suppliedClubName)
    ? suppliedClubName
    : (historyClubLabel || verifiedClubLabel || "My Team");
  const displayTeamName = (player) => {
    const rawName = player.current_team_name || player.current_team;
    if (managedClubId != null && String(player.current_team_id) === String(managedClubId) && isPlaceholderClubName(rawName)) {
      return historyClubLabel || verifiedClubLabel || rawName || tr("Team not resolved");
    }
    return rawName || tr("Team not resolved");
  };
  const rosterBadgeLabel = (player) => rosterStatusLabel(player.status);
  const categoryOf = (player) => player.roster_category || (["ACTIVE", "CURRENT_SQUAD"].includes(player.status) ? "CURRENT" : player.status === "CONFLICTING_EVIDENCE" ? "UNKNOWN" : player.status);
  const statuses = useMemo(() => ({
    ACTIVE: roster.filter((player) => categoryOf(player) === "CURRENT").length,
    OTHER_CLUB: roster.filter((player) => categoryOf(player) === "OTHER_CLUB").length,
    LOANED_IN: roster.filter((player) => player.status === "LOANED_IN").length,
    LOANED_OUT: roster.filter((player) => player.status === "LOANED_OUT").length,
    RETURNED_TO_PARENT: roster.filter((player) => player.status === "RETURNED_TO_PARENT").length,
    YOUTH_SQUAD: roster.filter((player) => player.status === "YOUTH_SQUAD").length,
    SCOUTED: roster.filter((player) => player.status === "SCOUTED").length,
    TRANSFERRED: roster.filter((player) => player.status === "TRANSFERRED").length,
    NOT_VISIBLE: roster.filter((player) => player.status === "NOT_VISIBLE").length,
    UNKNOWN: roster.filter((player) => ["UNKNOWN", "CONFLICTING_EVIDENCE"].includes(player.status)).length,
  }), [roster]);
  const currentSquadCount = statuses.ACTIVE;
  const views = [
    ["CURRENT", tr("Current squad"), currentSquadCount],
    ["LOANED_IN", tr("Loaned in"), statuses.LOANED_IN],
    ["YOUTH_SQUAD", tr("Youth squad"), statuses.YOUTH_SQUAD],
      ["SCOUTED", tr("Scouted"), statuses.SCOUTED],
    ["LOANED_OUT", tr("Loaned out"), statuses.LOANED_OUT],
    ["RETURNED_TO_PARENT", tr("Returned to parent"), statuses.RETURNED_TO_PARENT],
    ["TRANSFERRED", tr("Transferred"), statuses.TRANSFERRED],
    ["OTHER_CLUB", tr("Other club"), statuses.OTHER_CLUB],
    ["NOT_VISIBLE", tr("Not visible"), statuses.NOT_VISIBLE],
    ["UNKNOWN", tr("Unknown"), statuses.UNKNOWN],
    ["HISTORY", tr("All records"), roster.length],
  ];
  const filtered = useMemo(() => {
    const normalized = normalizeText(query);
    return roster.filter((player) => {
      const matchesView = view === "HISTORY" || categoryOf(player) === view;
      if (!matchesView) return false;
      if (!normalized) return true;
      return [player.display_name, player.current_team_name, player.current_team, player.position]
        .filter(Boolean).some((value) => normalizeText(value).includes(normalized));
    });
  }, [roster, query, view, managedClubId]);
  const sortedPlayers = useMemo(() => {
    const positionOrder = new Map(POSITIONS.map((position, index) => [position, index]));
    const statusOrder = new Map(["CURRENT_SQUAD", "ACTIVE", "LOANED_IN", "YOUTH_SQUAD", "SCOUTED", "LOANED_OUT", "RETURNED_TO_PARENT", "TRANSFERRED", "OTHER_CLUB", "NOT_VISIBLE", "UNKNOWN"].map((status, index) => [status, index]));
    const valueFor = (player) => {
      if (sortBy === "position") return positionOrder.get(player.position) ?? 99;
      if (sortBy === "ovr") return typeof player.overall === "number" ? -player.overall : 999;
      if (sortBy === "potential") return typeof player.potential === "number" ? -player.potential : 999;
      if (sortBy === "name") return normalizeText(player.display_name || "");
      if (sortBy === "status") return statusOrder.get(player.status) ?? 99;
      return 0;
    };
    return [...filtered].sort((a, b) => {
      const left = valueFor(a); const right = valueFor(b);
      if (typeof left === "string" || typeof right === "string") return String(left).localeCompare(String(right));
      return left - right || String(a.display_name || "").localeCompare(String(b.display_name || ""));
    });
  }, [filtered, sortBy]);
  const selected = sortedPlayers.find((player) => player.player_id === selectedId) || sortedPlayers[0] || null;
  const selectedFull = selected ? { ...(selected.identity_conflict ? {} : catalogById.get(selected.player_id)), ...selected } : null;

  const openSelected = (player, occurrenceKey = player.occurrence_key) => {
    if (player.identity_conflict && !occurrenceKey) return;
    const fullPlayer = { ...(player.identity_conflict ? {} : catalogById.get(player.player_id)), ...player,
      occurrence_key: occurrenceKey || null, team: player.current_team_name, team_id: player.current_team_id };
    onPlayer(fullPlayer);
  };

  const fullOf = (p) => ({ ...(p.identity_conflict ? {} : catalogById.get(p.player_id)), ...p });
  const timelineSnapshots = useMemo(() => Array.isArray(tenureSnapshotIds) ? snapshots.filter((s) => tenureSnapshotIds.includes(s.snapshot_id)) : snapshots, [snapshots, tenureSnapshotIds]);
  const timelineModel = useMemo(() => {
    const model = buildTimeline({ events: transferHistory, rosterHistory, snapshots: timelineSnapshots });
    if (!model) return model;
    const moverNames = {};
    for (const p of roster) moverNames[p.player_id] = displayPlayerName({ ...(p.identity_conflict ? {} : catalogById.get(p.player_id)), ...p });
    return { ...model, ratingContext, moverNames, moverIds: roster.filter((p) => categoryOf(p) === "CURRENT").map((p) => p.player_id).filter((id) => Number.isInteger(id)).slice(0, 120) };
  }, [transferHistory, rosterHistory, timelineSnapshots, roster, catalogById, ratingContext]);
  const openById = (playerId) => {
    const entry = roster.find((p) => p.player_id === playerId);
    if (entry) { openSelected(entry); return; }
    const known = catalogById.get(playerId);
    if (known) onPlayer(known);
  };
  const players = sortedPlayers.map(fullOf);
  const selectedFull2 = selected ? fullOf(selected) : null;
  const currentPlayers = roster.filter((p) => categoryOf(p) === "CURRENT").map(fullOf);
  const notices = [];
  if (myTeam && ["UNKNOWN", "AMBIGUOUS"].includes(myTeam.status)) notices.push(tr("The current managed club could not be resolved from this source. Historical records remain available; the previous club was not reused."));
  if (myTeam?.validation_limit) notices.push(tr("Club selection uses same-save team and contract evidence. Real manager job changes have not yet been verified."));
  const subtitle = myTeam?.source_preview ? tr("Unsaved source preview · {career_date} · No database changes", { career_date: formatDate(myTeam.career_date) }) : tr("Current squad and club history · {career_date}", { career_date: formatDate(myTeam?.career_date) });
  return <MyTeamStage clubName={clubName} customClub={isCustomClub(suppliedClubName) && clubName === "My Team"} clubId={managedClubId} subtitle={subtitle} notices={notices} hasRoster={roster.length > 0} preparing={myTeam?.status === "PREPARING"} views={views} view={view} setView={setView} query={query} setQuery={setQuery} sortBy={sortBy} setSortBy={setSortBy} players={players} selected={selectedFull2} setSelectedId={setSelectedId} openSelected={openSelected} displayTeamName={displayTeamName} rosterBadgeLabel={rosterBadgeLabel} currentPlayers={currentPlayers} transferHistory={transferHistory} recordCount={roster.length} timelineModel={timelineModel} ratingContext={ratingContext} openById={openById} isWatched={isWatched} onToggleWatchlist={onToggleWatchlist} isCompared={isCompared} onToggleCompare={onToggleCompare} />;
}

const MT_GROUPS = [
  ["GK", "Goalkeepers", ["GK"]],
  ["DEF", "Defenders", ["CB", "LB", "RB", "LWB", "RWB"]],
  ["MID", "Midfielders", ["CDM", "CM", "CAM", "LM", "RM"]],
  ["ATT", "Attackers", ["LW", "RW", "CF", "ST"]],
];
function mtGroupOf(position) {
  const value = String(position || "").toUpperCase();
  for (const group of MT_GROUPS) if (group[2].includes(value)) return group[0];
  return "OTHER";
}
function useCountUp(target, key) {
  const [value, setValue] = useState(target);
  useEffect(() => {
    if (!Number.isFinite(target)) { setValue(target); return undefined; }
    if (typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) { setValue(target); return undefined; }
    let raf = 0; const start = performance.now();
    const tick = (now) => {
      const t = Math.min(1, (now - start) / 520);
      setValue(Math.round(target * (1 - Math.pow(1 - t, 3))));
      if (t < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, key]);
  return value;
}
function mtTier(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "none";
  if (n >= 85) return "elite"; if (n >= 75) return "high"; if (n >= 65) return "mid"; if (n >= 50) return "low"; return "sub";
}
function mtContract(player) {
  const rawYear = Number(player.contract_year);
  if (player.contract_year !== null && player.contract_year !== undefined && player.contract_year !== "" && rawYear === 0) return { text: tr("No contract"), tone: "none" };
  const year = Number.isFinite(rawYear) ? (rawYear < 100 ? 2000 + rawYear : rawYear) : null;
  const rem = player.contract_years_remaining;
  const ok = player.contract_years_remaining_status === "COMPUTED" && Number.isFinite(rem);
  if (year === null) return { text: "—", tone: "none" };
  if (!ok) return { text: String(year), tone: "none" };
  if (rem <= 0) return { text: tr("{year} · ENDS", { year }), tone: "expiring" };
  if (rem === 1) return { text: tr("{year} · NEXT", { year }), tone: "warn" };
  return { text: String(year), tone: "ok" };
}
function MtStyles({ player, limit = 6, big = false }) {
  const plus = Array.isArray(player?.playstyles_plus) ? player.playstyles_plus : [];
  const std = Array.isArray(player?.playstyles) ? player.playstyles : [];
  const entry = (item, isPlus) => (typeof item === "string" ? { name: item, isPlus } : { ...item, isPlus });
  const all = [...plus.map((i) => entry(i, true)), ...std.map((i) => entry(i, false))].filter((i) => i?.name);
  if (!all.length) return null;
  const shown = all.slice(0, limit);
  return <span className={`mt-styles ${big ? "big" : ""}`} aria-label={`${all.length} PlayStyles`}>
    {shown.map((st, i) => <span key={`${st.name}-${i}`} className={`mt-style ${st.isPlus ? "plus" : ""}`} title={`${st.name}${st.isPlus ? "+" : ""}`}><PlayStyleMiniDiamond name={st.name} isPlus={st.isPlus} category={st.category} /></span>)}
    {all.length > shown.length && <b className="mt-more">+{all.length - shown.length}</b>}
  </span>;
}
const MT_STATS = [["pac", "PAC"], ["sho", "SHO"], ["pas", "PAS"], ["dri", "DRI"], ["def", "DEF"], ["phy", "PHY"]];
const MT_TABS = [["squad", "01", "Squad", "X OPEN DOSSIER"], ["timeline", "02", "Timeline", "Y COMPARE"], ["development", "03", "Development", ""], ["season", "04", "Season report", ""]];

function MtCrest({ clubName, clubId, custom: customClub = false }) {
  const [failed, setFailed] = useState(false);
  const custom = customClub || isCustomClub(clubName);
  const logo = !custom && !failed && Number.isInteger(Number(clubId)) && Number(clubId) >= 1 ? `/api/assets/clubs/${Number(clubId) - 1}.png` : null;
  return <div className="mt-crest" aria-hidden="true">
    <svg viewBox="0 0 100 100"><circle cx="50" cy="50" r="46" /><circle cx="50" cy="50" r="38" /></svg>
    {logo ? <img src={logo} alt="" onError={() => setFailed(true)} /> : custom ? <BlankCrest /> : <span>{initials(clubName)}</span>}
  </div>;
}

function MtDossier({ player, openSelected, displayTeamName, rosterBadgeLabel, isCompared = () => false, onToggleCompare = () => {} }) {
  const ovr = useCountUp(Number(player.overall), player.player_id);
  const pot = useCountUp(Number(player.potential), player.player_id);
  const value = estimateMarketValue(player);
  const contract = mtContract(player);
  const rep = Number(player.international_reputation);
  const delta = Number(player.ovr_delta);
  const secondary = Array.isArray(player.positions) ? player.positions.filter((pos) => known(pos) && pos !== player.position).slice(0, 3) : [];
  return <aside className="mt-dossier" key={player.player_id}>
    <div className="mt-dossier-top">
      <span className="mt-kicker">{rosterBadgeLabel(player)} · {player.position || "—"}{secondary.length ? ` · +${secondary.join(" ")}` : ""}</span>
      <h2 lang="en">{displayPlayerName(player)}</h2>
      <p>{Number.isFinite(Number(player.age)) ? tr("{age} yrs", { age: player.age }) : tr("Age n/a")} · {player.nationality || tr("Nationality n/a")} · {displayTeamName(player)}</p>
    </div>
    <div className="mt-ratings">
      <div className="mt-rating main"><small>OVR</small><b>{Number.isFinite(ovr) ? ovr : "—"}</b>{Number.isFinite(delta) && delta !== 0 && <em className={delta > 0 ? "up" : "down"}>{delta > 0 ? "▲" : "▼"} {Math.abs(delta)}</em>}</div>
      <div className="mt-rating"><small>POT</small><b>{Number.isFinite(pot) ? pot : "—"}</b></div>
      <div className="mt-rep" title={tr("International reputation (VERIFIED, CZUM.WVsa)")}><small>{tr("REPUTATION")}</small><span>{[1, 2, 3, 4, 5].map((n) => <i key={n} className={n <= rep ? "on" : ""}>★</i>)}</span></div>
    </div>
    <div className="mt-bars">
      {cardStats(player).map((c) => <div key={c.key} className={`mt-bar tier-${mtTier(c.value)}`}><span>{c.short}</span><i><u style={{ width: `${Math.min(100, Number(c.value) || 0)}%` }} /></i><b>{valueOrDash(c.value)}</b></div>)}
    </div>
    <dl className="mt-facts">
      <div><dt>{tr("Weekly wage")}</dt><dd>{Number.isFinite(Number(player.weekly_wage)) ? `€${num(Number(player.weekly_wage))}` : "—"}</dd></div>
      <div title={tr("Heuristic estimate from OVR, age and wage — not stored in the save")}><dt>{tr("Est. value")}</dt><dd>{value ? `≈ ${formatEuroShort(value.mid)}` : "—"}</dd></div>
      <div><dt>{tr("Release clause")}</dt><dd>{Number.isFinite(Number(player.release_clause)) && Number(player.release_clause) > 0 ? formatEuroShort(Number(player.release_clause)) : tr("None")}</dd></div>
      <div><dt>{tr("Contract")}</dt><dd className={`c-${contract.tone}`}>{contract.text}</dd></div>
      <div><dt>{tr("Foot · WF · SM")}</dt><dd>{player.preferred_foot ? footLabel(player.preferred_foot, true) : "—"} · {valueOrDash(player.weak_foot)}★ · {valueOrDash(player.skill_moves)}★</dd></div>
      <div><dt>{tr("Height · Weight")}</dt><dd>{Number.isFinite(Number(player.height_cm)) ? `${player.height_cm} cm` : "—"} · {Number.isFinite(Number(player.weight_kg)) ? `${player.weight_kg} kg` : "—"}</dd></div>
    </dl>
    <div className="mt-traits">
      {player.is_one_club_player === true && <span className="mt-chip gold">{tr("ONE CLUB PLAYER")}</span>}
      {player.is_injury_prone === true && <span className="mt-chip red">{tr("INJURY PRONE")}</span>}
      {player.is_on_loan === true && <span className="mt-chip blue">{tr("ON LOAN")}</span>}
      {player.is_retiring === true && <span className="mt-chip red">{tr("RETIRING")}</span>}
      {(player.player_roles || []).slice(0, 6).map((r, i) => (
        <span key={`${r.position}-${r.name}-${i}`} className={`neon-role-chip ${r.tier === "++" ? "pp" : ""}`} title={tr("Player Role (COMPUTED, CZUM.role1..9)")}>
          <b>{r.position}</b> <span lang="en">{r.name}</span><em>{r.tier}</em>
        </span>
      ))}
      <MtStyles player={player} limit={14} big />
      {!player.playstyle_count && !(player.player_roles || []).length && player.is_one_club_player !== true && player.is_injury_prone !== true && <span className="mt-muted">{tr("No traits, roles or PlayStyles recorded.")}</span>}
    </div>
    {player.identity_conflict
      ? <div className="mt-conflict"><p>{tr("Multiple save records share this ID. Choose a record to inspect its evidence.")}</p>{(player.occurrence_keys || []).map((key) => <button key={key} onClick={() => openSelected(player, key)}>{tr("Inspect record {key}", { key })}<ArrowRight size={15} /></button>)}</div>
      : <div style={{ display: "flex", gap: "8px" }}>
          <button type="button" className={`tb-btn ${isCompared(player.player_id) ? "primary" : ""}`} style={{ height: "42px" }} onClick={() => onToggleCompare(player)} title={tr("Add or remove from Compare tray")}>
            <GitCompareArrows size={15} /><span>{isCompared(player.player_id) ? tr("In compare") : tr("Compare")}</span>
          </button>
          <button className="mt-open" style={{ flex: 1 }} onClick={() => openSelected(player)}>{tr("OPEN FULL PLAYER PROFILE")}<ArrowRight size={17} /></button>
        </div>}
  </aside>;
}

function MyTeamStage({ clubName, customClub = false, clubId, subtitle, notices, hasRoster, preparing = false, views, view, setView, query, setQuery, sortBy, setSortBy, players, selected, setSelectedId, openSelected, displayTeamName, rosterBadgeLabel, currentPlayers, transferHistory, recordCount, timelineModel = null, ratingContext = null, openById = () => {}, isWatched = () => false, onToggleWatchlist = () => {}, isCompared = () => false, onToggleCompare = () => {} }) {
  const [tab, setTab] = useState("squad");
  const viewLabel = views.find(([id]) => id === view)?.[1] || tr("Squad");
  const squadWage = currentPlayers.reduce((sum, p) => sum + (Number(p.weekly_wage) || 0), 0);
  const rated = currentPlayers.filter((p) => Number.isFinite(Number(p.overall)));
  const avgOvr = rated.length ? Math.round(rated.reduce((s, p) => s + Number(p.overall), 0) / rated.length) : null;
  const expiring = currentPlayers.filter((p) => mtContract(p).tone === "expiring").length;
  const grouped = useMemo(() => {
    if (sortBy !== "position") return [[null, players]];
    const out = MT_GROUPS.map(([id, label]) => [tr(label), players.filter((p) => mtGroupOf(p.position) === id)]);
    const rest = players.filter((p) => mtGroupOf(p.position) === "OTHER");
    if (rest.length) out.push([tr("Other"), rest]);
    return out.filter(([, list]) => list.length);
  }, [players, sortBy]);
  const risers = useMemo(() => currentPlayers.filter((p) => Number(p.ovr_delta) > 0).sort((a, b) => Number(b.ovr_delta) - Number(a.ovr_delta)).slice(0, 3), [currentPlayers]);
  const lastMove = transferHistory[0];
  let rowIndex = 0;
  return <div className="page mt-page">
    <header className="mt-header" style={{ "--mt-photo": `url(${mtStadium})` }}>
      <MtCrest clubName={clubName} clubId={clubId} custom={customClub} />
      <div className="mt-title"><span>{tr("MY TEAM")}</span><h1 lang="en">{clubName}</h1><p>{subtitle}</p></div>
      <div className="mt-kpis">
        <div><b>{currentPlayers.length}</b><span>{tr("First-team squad")}</span></div>
        <div><b>{avgOvr ?? "—"}</b><span>{tr("Average OVR")}</span></div>
        <div><b>{squadWage ? formatEuroShort(squadWage) : "—"}</b><span>{tr("Weekly wages")}</span></div>
        <div className={expiring ? "alert" : ""}><b>{expiring}</b><span>{tr("Contracts ending")}</span></div>
        <div><b>{recordCount}</b><span>{tr("Career records")}</span></div>
      </div>
    </header>
    <nav className="mt-tabs" aria-label={tr("My Team sections")}>
      {MT_TABS.map(([id, no, label]) => <button key={id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}><i>{no}</i>{tr(label)}</button>)}
    </nav>
    {notices.map((text, index) => <p key={index} className="mt-notice" role="status">{text}</p>)}
    {tab === "squad" && (!hasRoster
      ? preparing
        ? <section className="mt-empty"><Database size={28} /><h2>{tr("Loading {clubName} squad…", { clubName })}</h2><p>{tr("Preparing squad records from the active snapshot.")}</p></section>
        : <section className="mt-empty"><ShieldCheck size={30} /><h2>{tr("My Team is not verified for this career yet")}</h2><p>{tr("Scoutlas will not infer a managed club or youth squad from a team name. Import a compatible save with a verified club relationship.")}</p></section>
      : <div className="mt-stage">
        <section className="mt-squad">
          <div className="mt-squad-bar">
            <strong>{viewLabel.toLocaleUpperCase(activeLocale())}</strong><small>{tr("{count} players", { count: players.length })}</small>
            <label className="mt-search"><Search size={14} /><input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={tr("Search name, team, position")} />{query && <button onClick={() => setQuery("")} aria-label={tr("Clear search")}><X size={12} /></button>}</label>
            <label className="mt-sort">{tr("Sort")}<select value={sortBy} onChange={(e) => setSortBy(e.target.value)} aria-label={tr("Sort squad")}><option value="position">{tr("Position")}</option><option value="ovr">OVR</option><option value="potential">{tr("Potential")}</option><option value="name">{tr("Name")}</option><option value="status">{tr("Status")}</option></select></label>
          </div>
          <div className="mt-views">{views.filter(([id, , count]) => count > 0 || id === view).map(([id, label, count]) => <button key={id} className={view === id ? "active" : ""} onClick={() => setView(id)}>{label}<b>{count}</b></button>)}</div>
          <div className="mt-scroll">
            <div className="mt-cols" role="row"><span>POS</span><span>{tr("Player")}</span><span>{tr("Age")}</span><span>OVR</span><span>POT</span>{MT_STATS.map(([k, l]) => <span key={k}>{l}</span>)}<span>{tr("Wage")}</span><span>{tr("Contract")}</span><span>{tr("Traits")}</span></div>
            {grouped.map(([label, list]) => <div key={label || "all"} className="mt-group">
              {label && <h3>{label}<b>{list.length}</b></h3>}
              {list.map((p) => {
                const contract = mtContract(p); const delta = Number(p.ovr_delta);
                const idx = rowIndex++;
                return <button key={p.player_id} className={`mt-row ${selected?.player_id === p.player_id ? "selected" : ""}`} style={{ "--d": `${Math.min(idx, 24) * 14}ms` }} onClick={() => setSelectedId(p.player_id)} onDoubleClick={() => openSelected(p)}>
                  <span className="pos">{p.position || "—"}</span>
                  <span className="nm"><strong lang="en">{displayPlayerName(p)}</strong>{view !== "CURRENT" && <small>{rosterBadgeLabel(p)} · {displayTeamName(p)}</small>}</span>
                  <span className="num dim">{valueOrDash(p.age)}</span>
                  <span className={`num ovr tier-${mtTier(p.overall)}`}>{valueOrDash(p.overall)}{Number.isFinite(delta) && delta !== 0 && <em className={delta > 0 ? "up" : "down"}>{delta > 0 ? "+" : ""}{delta}</em>}</span>
                  <span className="num dim">{valueOrDash(p.potential)}</span>
                  {cardStats(p).map((c) => <span key={c.key} title={c.short} className={`num st tier-${mtTier(c.value)}`}>{valueOrDash(c.value)}</span>)}
                  <span className="num wage">{Number.isFinite(Number(p.weekly_wage)) ? formatEuroShort(Number(p.weekly_wage)) : "—"}</span>
                  <span className={`ct c-${contract.tone}`}>{contract.text}</span>
                  <span className="tr">
                    {p.is_one_club_player === true && <i className="mt-chip gold">{tr("1 CLUB")}</i>}
                    {p.is_injury_prone === true && <i className="mt-chip red">{tr("INJ")}</i>}
                    <MtStyles player={p} limit={7} />
                    {p.is_on_loan === true && <i className="mt-chip blue">{tr("LOAN")}</i>}
                  </span>
                </button>;
              })}
            </div>)}
            {!players.length && <div className="mt-none">{tr("No players match this view.")}</div>}
          </div>
        </section>
        {selected ? <MtDossier player={selected} openSelected={openSelected} displayTeamName={displayTeamName} rosterBadgeLabel={rosterBadgeLabel} isCompared={isCompared} onToggleCompare={onToggleCompare} /> : <aside className="mt-dossier mt-none">{tr("Select a player to open the dossier.")}</aside>}
      </div>)}
    {tab === "timeline" && timelineModel && <MtTimeline model={timelineModel} clubName={clubName} onOpenPlayer={openById} />}
    {tab === "development" && (
      <MyTeamDevelopment
        currentPlayers={currentPlayers}
        ratingContext={ratingContext}
        displayPlayerName={displayPlayerName}
        onOpenPlayer={openSelected}
      />
    )}
    {tab === "season" && (
      <MyTeamSeasonReport
        clubName={clubName}
        currentPlayers={currentPlayers}
        timelineModel={timelineModel}
        ratingContext={ratingContext}
        displayPlayerName={displayPlayerName}
        formatEuroShort={formatEuroShort}
        mtContract={mtContract}
        onOpenPlayer={openSelected}
      />
    )}
  </div>;
}




function criterionAvailability(definition, fieldAvailability) {
  if (ATTRIBUTE_FIELD_SET.has(definition.key)) {
    // Detailed attributes are VERIFIED save fields. The API marks them coverage-only, so gate on real availability here.
    const attributeMeta = fieldAvailability?.[definition.key];
    return attributeMeta && attributeMeta.available !== false && attributeMeta.status === "VERIFIED" ? { ...attributeMeta, filterable: true, filter_type: "integer_range" } : null;
  }
  if (["playstyles", "playstyles_plus", "has_playstyle_plus", "playstyle_count", "playstyle_plus_count", "has_role_plus_plus", "player_roles", "height_cm", "weight_kg", "secondary_positions", "position", "overall", "potential", "age", "pace", "pac", "sho", "pas", "dri", "def", "phy", "preferred_foot", "team", "league", "nationality", "free_agent", "is_on_loan", "contract_year", "weekly_wage", "skill_moves", "weak_foot", "estimated_value", "release_clause", "has_release_clause", "international_reputation", "is_one_club_player", "is_injury_prone", "contract_years_remaining", "potential_gap"].includes(definition.key)) {
    const computedKeys = new Set(["age", "pac", "sho", "pas", "dri", "def", "phy", "pace", "weekly_wage", "contract_years_remaining", "potential_gap", "player_roles"]);
    const heuristicKeys = new Set(["estimated_value"]);
    return {
      status: heuristicKeys.has(definition.key) ? "HEURISTIC" : computedKeys.has(definition.key) ? "COMPUTED" : "VERIFIED",
      filterable: true,
      filter_type: definition.key === "has_playstyle_plus" || definition.key === "has_role_plus_plus" || definition.key === "free_agent" || definition.key === "is_on_loan" ? "enum" : definition.kind === "range" ? "integer_range" : definition.kind === "multiselect" ? "multiselect" : definition.kind === "search" ? "search" : "enum",
    };
  }
  if (definition.key === "age") {
    const ageMeta = fieldAvailability?.age;
    if (ageMeta && ageMeta.available !== false && ["VERIFIED", "COMPUTED"].includes(ageMeta.status)) {
      return { ...ageMeta, filterable: true, filter_type: "integer_range" };
    }
  }
  return (definition.availability || []).map((key) => fieldAvailability?.[key]).find((meta) => meta && meta.filterable === true && ["VERIFIED", "COMPUTED"].includes(meta.status)) || null;
}
function labelForField(key) {
  return String(key).replaceAll("_", " ").replace(/\b\w/g, (character) => character.toUpperCase());
}
function buildFilterDefinitions(fieldAvailability, leagues) {
  const definitions = [];
  const seen = new Set();
  const forbidden = new Set(["market_value", "gender", "gender_scope", "career_gender", "team_gender", "competition_scope", "scope_source", "scope_status"]);
  const groupFor = (key) => {
    if (["contract_year", "contract_years_remaining", "weekly_wage", "estimated_value", "release_clause", "has_release_clause"].includes(key)) return "Contract";
    if (["international_reputation", "potential_gap"].includes(key)) return "Scouting";
    if (["overall", "overall_rating", "potential", "age"].includes(key)) return "Core";
    if (["playstyle_count", "playstyle_plus_count", "playstyles", "playstyles_plus", "has_playstyle_plus"].includes(key)) return "PlayStyles";
    if (["has_role_plus_plus", "player_roles"].includes(key)) return "Roles";
    if (["skill_moves", "weak_foot"].includes(key)) return "Advanced";
    if (["team", "league", "nationality", "nationality_id"].includes(key)) return "Team";
    if (["free_agent", "is_on_loan"].includes(key)) return "Availability";
    if (["birthdate", "join_date"].includes(key)) return "Dates";
    if (["position", "secondary_positions", "preferred_position_1_label", "preferred_position_2_label", "preferred_position_3_label", "preferred_position_4_label", "preferred_foot"].includes(key)) return "Position";
    if (["acceleration", "sprint_speed", "pace", "agility", "balance", "jumping", "stamina", "strength", "height_cm", "weight_kg"].includes(key)) return "Physical";
    return "Technical";
  };
  const applyMetadata = (definition) => {
    if (["playstyles", "playstyles_plus"].includes(definition.key)) {
      return {
        ...definition,
        group: "PlayStyles",
        kind: "multiselect",
        options: PLAYSTYLE_OPTIONS,
        metadata: { status: "VERIFIED", filterable: true, filter_type: "multiselect" },
      };
    }
    if (["playstyle_count", "playstyle_plus_count"].includes(definition.key)) {
      return {
        ...definition,
        group: "PlayStyles",
        kind: "range",
        min: 0,
        max: 7,
        metadata: { status: "VERIFIED", filterable: true, filter_type: "integer_range", min: 0, max: 7 },
      };
    }
    if (definition.key === "height_cm") {
      return {
        ...definition,
        group: "Physical",
        kind: "range",
        min: 120,
        max: 230,
        metadata: { status: "VERIFIED", filterable: true, filter_type: "integer_range", min: 120, max: 230 },
      };
    }
    if (definition.key === "secondary_positions") {
      return {
        ...definition,
        group: "Position",
        kind: "multiselect",
        options: POSITIONS,
        metadata: { status: "VERIFIED", filterable: true, filter_type: "multiselect" },
      };
    }
    if (definition.key === "has_playstyle_plus") {
      return {
        ...definition,
        group: "PlayStyles",
        kind: "select",
        options: ["Yes", "No"],
        metadata: { status: "VERIFIED", filterable: true, filter_type: "enum" },
      };
    }
    if (definition.key === "free_agent") {
      return {
        ...definition,
        group: "Availability",
        kind: "select",
        options: ["Yes", "No"],
        metadata: { status: "COMPUTED", filterable: true, filter_type: "enum" },
      };
    }
    if (definition.key === "age") {
      const ageMeta = fieldAvailability?.age;
      return {
        ...definition,
        group: "Core",
        kind: "range",
        min: typeof ageMeta?.min === "number" && ageMeta.min > 0 ? ageMeta.min : 15,
        max: typeof ageMeta?.max === "number" && ageMeta.max > 0 ? ageMeta.max : 45,
        metadata: { status: "COMPUTED", filterable: true, filter_type: "integer_range" },
      };
    }
    const metadata = (definition.availability || []).map((key) => fieldAvailability?.[key]).find(Boolean);
    if (!metadata || metadata.internal || forbidden.has(definition.key)) return { ...definition, metadata };
    const filterType = metadata.filter_type;
    const kind = filterType === "multiselect" || definition.kind === "multiselect" ? "multiselect" : filterType === "date_range" ? "date_range" : filterType === "integer_range" || filterType === "decimal_range" ? "range" : filterType === "search" ? "search" : filterType === "enum" ? "select" : definition.kind;
    const options = Array.isArray(metadata.options) && metadata.options.length ? metadata.options : (definition.key === "league" ? leagues : definition.options);
    return { ...definition, group: groupFor(definition.key), kind, filterType, min: metadata.min ?? definition.min, max: metadata.max ?? definition.max, options, metadata };
  };
  for (const definition of FILTER_DEFINITIONS) {
    const built = applyMetadata(definition.key === "league" ? { ...definition, options: leagues } : definition);
    if (COMBO_KEYS.has(built.key)) built.kind = "combo";
    definitions.push(built);
    seen.add(definition.key);
    if (Array.isArray(definition.availability)) {
      definition.availability.forEach((k) => seen.add(k));
    }
  }
  ["preferred_position_1_label", "preferred_position_2_label", "preferred_position_3_label", "preferred_position_4_label", "preferred_position_1", "preferred_position_2", "preferred_position_3", "preferred_position_4", "positions"].forEach((k) => seen.add(k));
  for (const [key, meta] of Object.entries(fieldAvailability || {})) {
    if (key === "sprint_speed") { seen.add(key); continue; }
    if (seen.has(key) || !meta || meta.filterable !== true || !["VERIFIED", "COMPUTED"].includes(meta.status)) continue;
    if (meta.internal || forbidden.has(key) || !meta.filter_type || meta.filter_type === "internal") continue;
    const kind = meta.filter_type === "multiselect" ? "multiselect" : meta.filter_type === "date_range" ? "date_range" : meta.filter_type === "integer_range" || meta.filter_type === "decimal_range" ? "range" : meta.filter_type === "search" ? "search" : meta.filter_type === "enum" ? "select" : null;
    if (!kind) continue;
    if (key === "overall_rating") { seen.add(key); continue; }
    definitions.push({ key, label: labelForField(key), group: groupFor(key), kind, filterType: meta.filter_type, min: meta.min, max: meta.max, options: meta.options?.length ? meta.options : key === "league" ? leagues : undefined, playerKey: key, availability: [key], metadata: meta });
    seen.add(key);
  }
  return definitions.map((definition) => ({ ...definition, label: tr(definition.label) }));
}
/** Filter values stay in English in saved views; only their display is translated. */
function optionLabel(option) {
  return { Yes: tr("Yes"), No: tr("No"), Right: footLabel("Right"), Left: footLabel("Left") }[option] ?? option;
}
function criterionDefault(definition, options = definition.options) {
  if (definition.kind === "range" || definition.kind === "date_range") return { min: "", max: "" };
  if (definition.kind === "select") return "ALL";
  if (definition.kind === "multiselect" || definition.kind === "combo") return [];
  return "";
}
function criterionChip(definition, value) {
  if (!definition) return String(value);
  if (definition.kind === "range" || definition.kind === "date_range") {
    const min = value?.min === "" || value?.min === undefined || value?.min === null ? tr("Any") : value.min;
    const max = value?.max === "" || value?.max === undefined || value?.max === null ? tr("Any") : value.max;
    return `${definition.label} ${min}–${max}`;
  }
  if (definition.kind === "combo") {
    const picked = Array.isArray(value) ? value : [];
    if (!picked.length) return `${definition.label}: ${tr("Any")}`;
    if (picked.length === 1) return `${definition.label}: ${picked[0]}`;
    return `${definition.label} (${picked.length}): ${picked[0]} +${picked.length - 1}`;
  }
  if (definition.kind === "multiselect") {
    const list = Array.isArray(value) ? value : (value && value !== "ALL" && value !== "ANY" ? [value] : []);
    if (!list.length) return `${definition.label}: ${tr("Any")}`;
    if (list.length === 1) return `${definition.label}: ${list[0]}`;
    return `${definition.label} (${list.length}): ${list.join(", ")}`;
  }
  const anyValue = value === "" || value === null || value === undefined || value === "ALL" || value === "ANY";
  return `${definition.label}: ${anyValue ? tr("Any") : optionLabel(value)}`;
}
function playerPrimaryPosition(player) {
  return String(player.position || player.preferred_position_1_label || "").toUpperCase().trim();
}
function playerSecondaryPositions(player) {
  const primaryPos = playerPrimaryPosition(player);
  return playerPositions(player).filter((pos) => pos !== primaryPos && pos !== "");
}
function isFreeAgent(player) {
  if (!player) return false;
  // Free-agent pool identity comes from the team id (legacy 111591 men / 131367 women),
  // the roster_type or the backend flag. The display label is normalised to "Free agents"
  // in the UI, so never rely on the "NG - FA" name here.
  const teamId = player.team_id;
  if (teamId === 111591 || teamId === 131367) return true;
  if (player.roster_type === "FREE_AGENT") return true;
  if (player.free_agent === true) return true;
  return typeof player.team === "string" && player.team.startsWith("NG - FA");
}
function criterionMatches(player, definition, value) {
  const fieldValue = playerFieldValue(player, definition.playerKey);
  if (definition.kind === "range") {
    const hasMin = value?.min !== "" && value?.min !== undefined && value?.min !== null;
    const hasMax = value?.max !== "" && value?.max !== undefined && value?.max !== null;
    if (!hasMin && !hasMax) return true;
    const min = hasMin ? Number(value.min) : Number.NEGATIVE_INFINITY;
    const max = hasMax ? Number(value.max) : Number.POSITIVE_INFINITY;
    if ((hasMin && !Number.isFinite(min)) || (hasMax && !Number.isFinite(max))) return true;
    const numericValue = typeof fieldValue === "number" ? fieldValue : Number(fieldValue);
    return fieldValue !== null && fieldValue !== undefined && Number.isFinite(numericValue) && numericValue >= min && numericValue <= max;
  }
  if (definition.kind === "date_range") {
    if (!known(fieldValue)) return false;
    if (definition.dateMode === "year") {
      const year = String(fieldValue).slice(0, 4);
      const from = !value.min ? null : /^\d{4}$/.test(value.min) ? Number(value.min) : undefined;
      const to = !value.max ? null : /^\d{4}$/.test(value.max) ? Number(value.max) : undefined;
      if (from === undefined || to === undefined) return true;
      return (!from || Number(year) >= from) && (!to || Number(year) <= to);
    }
    return (!value.min || fieldValue >= value.min) && (!value.max || fieldValue <= value.max);
  }
  if (definition.key === "position") {
    if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
    return playerPrimaryPosition(player) === String(value).toUpperCase().trim();
  }
  if (definition.key === "secondary_positions") {
    const selected = Array.isArray(value) ? value : (value && value !== "ALL" && value !== "ANY" ? [value] : []);
    if (!selected.length) return true;
    const playerSec = playerSecondaryPositions(player);
    return selected.some((pos) => playerSec.includes(String(pos).toUpperCase().trim()));
  }
  if (definition.kind === "combo") {
    const picked = Array.isArray(value) ? value : [];
    if (!picked.length) return true;
    if (!known(fieldValue)) return false;
    return comboNormSet(picked).has(normalizeCached(fieldValue));
  }
  if (definition.kind === "multiselect") {
    const selected = Array.isArray(value) ? value : (value && value !== "ALL" && value !== "ANY" ? [value] : []);
    if (!selected.length) return true;
    if (!Array.isArray(fieldValue)) return false;
    const playerNames = new Set(
      fieldValue
        .map((item) => (typeof item === "string" ? item : item?.name))
        .filter(Boolean)
        .map((name) => normalizeText(name))
    );
    return selected.every((name) => playerNames.has(normalizeText(name)));
  }
  if (definition.key === "has_playstyle_plus") {
    if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
    const hasPlus = Boolean(player.has_playstyle_plus || (Array.isArray(player.playstyles_plus) && player.playstyles_plus.length > 0));
    if (value === "Yes" || value === "Has PlayStyle+" || value === "Any PlayStyle+") return hasPlus;
    if (value === "No" || value === "None") return !hasPlus;
    return true;
  }
  if (definition.key === "has_role_plus_plus") {
    if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
    const hasRpp = Boolean(player.has_role_plus_plus || (player.player_roles || []).some((r) => r?.tier === "++"));
    if (value === "Yes") return hasRpp;
    if (value === "No") return !hasRpp;
    return true;
  }
  if (definition.key === "player_roles") {
    if (!value || !String(value).trim()) return true;
    const q = normalizeText(value);
    const roles = player.player_roles || [];
    return roles.some((r) => normalizeText(`${r?.position || ""} ${r?.name || ""}${r?.tier || ""}`).includes(q));
  }
  if (definition.key === "has_release_clause" || definition.key === "is_one_club_player" || definition.key === "is_injury_prone") {
    if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
    const raw = definition.key === "has_release_clause" ? (player.release_clause === undefined ? null : Number(player.release_clause || 0) > 0) : player[definition.key];
    if (raw === null || raw === undefined) return false;
    return value === "Yes" ? raw === true : value === "No" ? raw === false : true;
  }
  if (definition.key === "free_agent") {
    if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
    const isFa = isFreeAgent(player);
    if (value === "Yes" || value === true) return isFa;
    if (value === "No" || value === false) return !isFa;
    return true;
  }
  if (value === "" || value === null || value === undefined || value === "ALL" || value === "ANY") return true;
  if (definition.kind === "search") return known(fieldValue) && normalizeText(fieldValue).includes(normalizeText(value));
  if (typeof fieldValue === "boolean" && typeof value === "boolean") return fieldValue === value;
  return known(fieldValue) && normalizeText(fieldValue) === normalizeText(value);
}
const NORMALIZE_CACHE = new Map();
function normalizeCached(value) {
  const key = String(value);
  let hit = NORMALIZE_CACHE.get(key);
  if (hit === undefined) {
    hit = normalizeText(key);
    if (NORMALIZE_CACHE.size > 6000) NORMALIZE_CACHE.clear();
    NORMALIZE_CACHE.set(key, hit);
  }
  return hit;
}
const COMBO_SET_CACHE = new WeakMap();
function comboNormSet(list) {
  let hit = COMBO_SET_CACHE.get(list);
  if (!hit) { hit = new Set(list.map(normalizeCached)); COMBO_SET_CACHE.set(list, hit); }
  return hit;
}
function playerFieldValue(player, key) {
  if (key === "potential_gap") {
    const pot = Number(player.potential), ovr = Number(player.overall);
    return Number.isFinite(pot) && Number.isFinite(ovr) && player.potential !== null && player.overall !== null ? Math.max(0, pot - ovr) : null;
  }
  if (key === "estimated_value") { const est = estimateMarketValue(player); return est ? Math.round(est.mid) : null; }
  if (key === "pac") return player.pac ?? player.pace;
  if (key === "sho") return player.sho;
  if (key === "pas") return player.pas;
  if (key === "dri") return player.dri;
  if (key === "def") return player.def;
  if (key === "phy") return player.phy;
  if (key === "pace") return player.pac ?? player.pace ?? player.sprint_speed;
  if (key === "team") return hasReferencePresentation(player) ? player.reference_team : player.team;
  if (key === "league") return hasReferencePresentation(player) ? player.reference_league : player.league;
  if (key === "height_cm" || key === "height") return player.height_cm ?? player.height;
  if (key === "playstyle_count") {
    const stdCount = Array.isArray(player.playstyles) ? player.playstyles.length : (typeof player.playstyle_count === "number" ? player.playstyle_count : 0);
    const plusCount = Array.isArray(player.playstyles_plus) ? player.playstyles_plus.length : (player.has_playstyle_plus ? 1 : 0);
    return stdCount + plusCount;
  }
  if (key === "playstyle_plus_count") {
    return Array.isArray(player.playstyles_plus) ? player.playstyles_plus.length : (player.has_playstyle_plus ? 1 : 0);
  }
  if (player[key] !== undefined && player[key] !== null) return player[key];
  const evidence = player.attributes?.[key];
  if (evidence && typeof evidence === "object" && Object.prototype.hasOwnProperty.call(evidence, "value")) return evidence.value;
  return evidence !== undefined ? evidence : player[key];
}
const digitsOnly = (value) => String(value).replace(/\D/g, "");
const COMBO_PLACEHOLDER = { league: "Type a league...", team: "Type a club...", nationality: "Type a nation..." };
function comboDisplay(value) { return /^NG - FA/i.test(String(value)) ? tr("Free agents (pool)") : teamDisplayName(String(value)); }
function comboQueryVariants(query) {
  const q = normalizeCached(query);
  if (!q) return [];
  const base = q.split(" ");
  const variants = [base];
  const phrase = COMBO_PHRASE_ALIASES[q];
  if (phrase) variants.push(phrase.split(" "));
  const swapped = base.flatMap((token) => (COMBO_TOKEN_ALIASES[token] || token).split(" "));
  if (swapped.join(" ") !== q) variants.push(swapped);
  return variants;
}
function comboOptionScore(option, variants) {
  let best = 0;
  for (const tokens of variants) {
    if (!tokens.every((token) => option.tokens.some((optionToken) => optionToken.startsWith(token)))) continue;
    const joined = tokens.join(" ");
    const score = option.norm === joined ? 4 : option.norm.startsWith(joined) ? 3 : 2;
    if (score > best) best = score;
  }
  return best;
}
function ComboField({ definition, value, onChange, options }) {
  const selected = Array.isArray(value) ? value : [];
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const prepared = useMemo(() => (options || []).map((option) => { const norm = normalizeCached(option.value); return { ...option, norm, tokens: norm.split(" ") }; }), [options]);
  const suggestions = useMemo(() => {
    const picked = new Set(selected);
    const pool = prepared.filter((option) => !picked.has(option.value));
    const variants = comboQueryVariants(query);
    if (!variants.length) return pool.slice(0, 60);
    return pool.map((option) => [comboOptionScore(option, variants), option]).filter(([score]) => score > 0).sort((a, b) => b[0] - a[0] || b[1].count - a[1].count).slice(0, 60).map(([, option]) => option);
  }, [prepared, selected, query]);
  const add = (list) => { onChange([...selected, ...list.map((option) => option.value)]); setQuery(""); setCursor(0); };
  const addAll = query.trim() !== "" && suggestions.length > 1 && suggestions.length <= 40;
  const onKeyDown = (event) => {
    if (event.key === "ArrowDown") { event.preventDefault(); setOpen(true); setCursor((current) => Math.min(suggestions.length - 1, current + 1)); }
    else if (event.key === "ArrowUp") { event.preventDefault(); setCursor((current) => Math.max(0, current - 1)); }
    else if (event.key === "Enter") { event.preventDefault(); const hit = suggestions[cursor]; if (hit) add([hit]); }
    else if (event.key === "Escape") { setOpen(false); }
    else if (event.key === "Backspace" && !query && selected.length) { onChange(selected.slice(0, -1)); }
  };
  return <div className="criterion-combo" onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false); }}>
    {selected.length > 0 && <div className="criterion-tags">{selected.map((item) => <span key={item} className="criterion-tag standard" title={comboDisplay(item)}><span>{comboDisplay(item)}</span><button type="button" onClick={() => onChange(selected.filter((entry) => entry !== item))} aria-label={tr("Remove {item}", { item: comboDisplay(item) })}><X size={10} /></button></span>)}</div>}
    <label className="criterion-input"><Search size={13} /><input value={query} onChange={(event) => { setQuery(event.target.value); setOpen(true); setCursor(0); }} onFocus={() => setOpen(true)} onKeyDown={onKeyDown} placeholder={tr(COMBO_PLACEHOLDER[definition.key] || "Type a name...")} aria-label={tr("{label} search", { label: definition.label })} role="combobox" aria-expanded={open} autoComplete="off" /></label>
    {open && <ul className="combo-list" role="listbox">
      {addAll && <li><button type="button" className="combo-all" onMouseDown={(event) => event.preventDefault()} onClick={() => add(suggestions)}>{tr("Add all {count} matches", { count: suggestions.length })}</button></li>}
      {suggestions.map((option, index) => <li key={option.value}><button type="button" role="option" aria-selected={index === cursor} className={index === cursor ? "active" : ""} onMouseDown={(event) => event.preventDefault()} onClick={() => add([option])} onMouseEnter={() => setCursor(index)}><span>{comboDisplay(option.value)}</span><small>{num(option.count)}</small></button></li>)}
      {!suggestions.length && <li className="combo-empty">{query.trim() ? tr("No match for \"{query}\"", { query: query.trim() }) : tr("Nothing left to add")}</li>}
    </ul>}
  </div>;
}
function CriterionControl({ definition, value, onChange, onRemove, comboOptions }) {
  const selectedList = Array.isArray(value) ? value : [];
  const isPlus = definition.key === "playstyles_plus";
  const rangeInvalid = definition.kind === "range" && value && value.min !== "" && value.max !== "" && value.min != null && value.max != null && Number(value.min) > Number(value.max);
  return <fieldset className={`bench-criterion ${definition.kind === "range" ? "is-range" : ""} ${rangeInvalid ? "invalid" : ""}`} title={rangeInvalid ? tr("Min is higher than max") : undefined}>
    <legend><span>{definition.label}</span><button type="button" onClick={onRemove} aria-label={tr("Remove {label} criterion", { label: definition.label })}><X size={12} /></button></legend>
    {(definition.kind === "range" || definition.kind === "date_range") && <div className="criterion-range"><label><span>{tr("From")}</span><input type={definition.kind === "date_range" && definition.dateMode !== "year" ? "date" : "text"} inputMode={definition.kind === "range" || definition.dateMode === "year" ? "numeric" : undefined} maxLength={definition.dateMode === "year" ? 4 : undefined} value={value.min} placeholder={definition.dateMode === "year" ? tr("YYYY") : tr("Min")} onChange={(event) => onChange({ ...value, min: definition.kind === "range" ? digitsOnly(event.target.value) : event.target.value })} /></label><i>–</i><label><span>{tr("To")}</span><input type={definition.kind === "date_range" && definition.dateMode !== "year" ? "date" : "text"} inputMode={definition.kind === "range" || definition.dateMode === "year" ? "numeric" : undefined} maxLength={definition.dateMode === "year" ? 4 : undefined} value={value.max} placeholder={definition.dateMode === "year" ? tr("YYYY") : tr("Max")} onChange={(event) => onChange({ ...value, max: definition.kind === "range" ? digitsOnly(event.target.value) : event.target.value })} /></label></div>}
    {definition.kind === "select" && <label className="criterion-select"><select value={value} onChange={(event) => onChange(event.target.value)}><option value="ALL">{tr("Any")}</option>{(definition.options || []).map((option) => <option key={option} value={option}>{optionLabel(option)}</option>)}</select><ChevronDown size={13} /></label>}
    {definition.kind === "multiselect" && (
      <div className="criterion-multiselect">
        {selectedList.length > 0 && (
          <div className="criterion-tags">
            {selectedList.map((item) => (
              <span key={item} className={`criterion-tag ${isPlus ? "plus" : "standard"}`}>
                <span>{item}{isPlus ? "+" : ""}</span>
                <button
                  type="button"
                  onClick={() => onChange(selectedList.filter((x) => x !== item))}
                  aria-label={tr("Remove {item}", { item })}
                >
                  <X size={10} />
                </button>
              </span>
            ))}
          </div>
        )}
        <label className="criterion-select">
          <select
            value=""
            onChange={(event) => {
              const val = event.target.value;
              if (val && !selectedList.includes(val)) {
                onChange([...selectedList, val]);
              }
            }}
          >
            <option value="">{tr("+ Add {label}...", { label: definition.label })}</option>
            {(definition.options || [])
              .filter((opt) => !selectedList.includes(opt))
              .map((option) => (
                <option key={option} value={option}>
                  {option}{isPlus ? "+" : ""}
                </option>
              ))}
          </select>
          <ChevronDown size={13} />
        </label>
      </div>
    )}
    {definition.kind === "search" && <label className="criterion-input"><Search size={13} /><input value={value} onChange={(event) => onChange(event.target.value)} placeholder={definition.key === "nationality" ? tr("Search verified nations") : tr("Search verified teams")} /></label>}
    {definition.kind === "combo" && <ComboField definition={definition} value={value} onChange={onChange} options={comboOptions} />}
  </fieldset>;
}
const PINNED_SIDEBAR_KEYS = new Set(["overall", "potential", "age", "position", "pac", "sho", "pas", "dri", "def", "phy", "pace"]);

function CriterionMenu({ definitions, fieldAvailability, activeKeys, onAdd, onClose }) {
  const [query, setQuery] = useState("");
  const menuRef = useRef(null);
  useEffect(() => { const node = menuRef.current; if (node && node.scrollIntoView) node.scrollIntoView({ block: "nearest", behavior: "auto" }); }, []);
  const [expandedGroups, setExpandedGroups] = useState(() => new Set());
  const normalizedQuery = normalizeText(query);
  const available = definitions.filter((definition) => !PINNED_SIDEBAR_KEYS.has(definition.key) && criterionAvailability(definition, fieldAvailability) && !activeKeys.has(definition.key));
  const matches = (definition) => !normalizedQuery || normalizeText(definition.label).includes(normalizedQuery);
  const directAvailable = available.filter((definition) => FILTER_GROUPS.includes(definition.group) && !ATTRIBUTE_FIELD_SET.has(definition.key) && matches(definition));
  const primaryAvailable = PRIMARY_ATTRIBUTE_GROUPS.map((group) => ({
    ...group,
    definitions: available.filter((definition) => group.fields.includes(definition.key) && matches(definition)),
  })).filter((group) => group.definitions.length);
  const toggleGroup = (key) => setExpandedGroups((current) => {
    const next = new Set(current);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });
  const renderDefinition = (definition) => <button type="button" key={definition.key} onClick={() => onAdd(definition)}><span>{definition.label}</span><small>{definition.kind === "combo" ? tr("Type & pick") : definition.kind === "range" ? tr("Range") : definition.kind === "search" ? tr("Search") : definition.kind === "date_range" ? tr("Date range") : definition.kind === "multiselect" ? (definition.group === "PlayStyles" ? "PlayStyle" : tr("Choose")) : tr("Choose")}</small><Plus size={13} /></button>;
  return <div className="criterion-menu" role="dialog" aria-label={tr("Add scouting criterion")} ref={menuRef}>
    <header><div><strong>{tr("Filter by attribute")}</strong><small>{tr("Only verified, filterable snapshot fields appear here.")}</small></div><button type="button" onClick={onClose} aria-label={tr("Close criterion menu")}><X size={14} /></button></header>
    <label className="criterion-menu-search"><Search size={14} /><input autoFocus value={query} onChange={(event) => setQuery(event.target.value)} placeholder={tr("Search attributes")} /></label>
    <div className="criterion-menu-list">
      {FILTER_GROUPS.map((group) => {
        const groupItems = directAvailable.filter((definition) => definition.group === group);
        if (!groupItems.length) return null;
        return <section key={group}><h4>{tr(group)}</h4>{groupItems.map(renderDefinition)}</section>;
      })}
      {!!primaryAvailable.length && <section className="criterion-primary-section"><h4>{tr("Detailed attributes")}</h4>{primaryAvailable.map((group) => {
        const open = expandedGroups.has(group.key) || Boolean(normalizedQuery);
        return <div className={`criterion-primary-group ${open ? "open" : ""}`} key={group.key}>
          <button type="button" className="criterion-primary-toggle" onClick={() => toggleGroup(group.key)}><span>{tr(group.label)}</span><small>{tr("{count} fields", { count: group.definitions.length })}</small><ChevronDown size={13} /></button>
          {open && <div className="criterion-primary-fields">{group.definitions.map(renderDefinition)}</div>}
        </div>;
      })}</section>}
      {!directAvailable.length && !primaryAvailable.length && <p className="criterion-menu-empty">{tr("No verified filterable fields match this search.")}</p>}
    </div>
  </div>;
}

const ContractCell = memo(function ContractCell({ player }) {
  const contract = mtContract(player);
  const wage = Number(player.weekly_wage);
  return <span className={`bench-contract tone-${contract.tone}`} title={contract.text === "-" ? tr("Contract end year not available") : tr("Contract: {text}", { text: contract.text })}>
    {contract.text === "-" ? <UnknownValue>-</UnknownValue> : <strong>{contract.text}</strong>}
    {wage > 0 && <small>{perWeek(formatEuroShort(wage))}</small>}
  </span>;
});

function isRecentlyJoined(player, careerDate, maxDays = 365) {
  if (!player?.join_date || !careerDate || isFreeAgent(player)) return false;
  const refMs = Date.parse(String(careerDate).slice(0, 10));
  const joinMs = Date.parse(String(player.join_date).slice(0, 10));
  if (!Number.isFinite(refMs) || !Number.isFinite(joinMs)) return false;
  const daysAtClub = (refMs - joinMs) / 86_400_000;
  return daysAtClub <= maxDays;
}

const BenchRow = memo(function BenchRow({
  player,
  rowIndex,
  rowStart,
  rowSize,
  isActive,
  isNew,
  isNewSeason,
  seasonLabel,
  recentlyJoined = false,
  onPlayer,
  watched = false,
  compared = false,
  onToggleWatchlist,
  onToggleCompare,
}) {
  const primaryPos = String(player.position || "").toUpperCase();
  const secondaryPositions = playerPositions(player).filter((position) => position !== primaryPos).slice(0, 3);
  const handleClick = useCallback(() => {
    onPlayer(player);
  }, [onPlayer, player]);

  return (
    <div
      role="row"
      tabIndex={-1}
      aria-rowindex={rowIndex + 1}
      aria-selected={isActive}
      className={`bench-player-row bench-grid ${isActive ? "active" : ""}`}
      style={{ transform: `translateY(${rowStart}px)`, height: `${rowSize}px`, cursor: "pointer" }}
      onClick={handleClick}
    >
      <span className="bench-player">
        <span className="neon-row-actions" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            className={`neon-mini-btn star ${watched ? "active" : ""}`}
            onClick={() => onToggleWatchlist?.(player)}
            title={watched ? tr("Remove from watchlist") : tr("Add to watchlist")}
            aria-label={watched ? tr("Remove from watchlist") : tr("Add to watchlist")}
          >
            <Star size={13} fill={watched ? "currentColor" : "none"} />
          </button>
          <button
            type="button"
            className={`neon-mini-btn ${compared ? "active" : ""}`}
            onClick={() => onToggleCompare?.(player)}
            title={compared ? tr("Remove from Compare tray") : tr("Add to Compare tray")}
            aria-label={compared ? tr("Remove from Compare tray") : tr("Add to Compare tray")}
          >
            <GitCompareArrows size={13} />
          </button>
        </span>
        <PlayerMonogram player={player} />
        <i>
          <strong>
            <span lang="en">{displayPlayerName(player)}</span>
            <PlayerFlag iso={player.nationality_iso} name={player.nationality_name || player.nationality} />
            {isNewSeason ? (
              <span className="candidate-tag regen" style={{ fontSize: "10px", marginLeft: "6px" }} title={tr("Introduced in current season")}>
                {seasonLabel ? tr("NEW ({seasonLabel})", { seasonLabel }) : tr("NEW")}
              </span>
            ) : isNew ? (
              <span className="candidate-tag regen" style={{ fontSize: "10px", marginLeft: "6px" }} title={tr("New in latest snapshot")}>
                {tr("NEW")}
              </span>
             ) : null}
             <LoanBadge isOnLoan={player.is_on_loan} compact />
             <RetiringBadge isRetiring={player.is_retiring} compact />
             {recentlyJoined && <span className="trait-badge recent-join" title={tr("Joined {join_date} — recently joined club (transfer locked in EA FC)", { join_date: formatDate(player.join_date) })}>{tr("NEW CLUB")}</span>}
             {player.is_one_club_player === true && <span className="trait-badge one-club" title={tr("Career One Club Player (hidden trait, save-verified)")}>{tr("ONE CLUB")}</span>}
             {player.is_injury_prone === true && <span className="trait-badge injury" title={tr("Career Injury Prone (hidden trait, save-verified)")}>{tr("INJURY PRONE")}</span>}
           </strong>
          <small>{player.name_resolution_kind && player.name_resolution_kind !== "FULL_NAME" && player.name_resolution_kind !== "COMMON_NAME" ? `${identityLabel(player)} · ` : ""}ID {player.player_id}</small>
        </i>
      </span>
      <BenchFact value={player.overall} status={fieldStatus(player, "overall_rating", "VERIFIED")} />
      <BenchFact value={player.potential} status={fieldStatus(player, "potential", "VERIFIED")} />
      <span className="numeric">{player.age ?? <UnknownValue>{tr("Not available")}</UnknownValue>}</span>
      <span><i className="position-pill">{known(player.position) ? player.position : "—"}</i></span>
      <span className="secondary-positions">
        {secondaryPositions.length > 0 ? (
          secondaryPositions.map((position) => <i key={position}>{position}</i>)
        ) : (
          <UnknownValue>—</UnknownValue>
        )}
      </span>
      <span className="bench-height">{player.height_cm ? <><b>{player.height_cm}</b><small>cm</small></> : <UnknownValue>—</UnknownValue>}</span>
      <BenchFact value={player.pace} status={fieldStatus(player, "sprint_speed", "VERIFIED")} />
      <ContractCell player={player} />
      <span className="bench-team">
        <TeamMark player={player} reference={hasReferencePresentation(player)} />
        <i><strong>{presentationTeam(player)}</strong><small><LeagueMark player={player} reference={hasReferencePresentation(player)} />{known(presentationLeague(player)) ? presentationLeague(player) : tr("League not resolved")}{hasReferencePresentation(player) && <em>{tr("Reference · not career-current")}</em>}</small>{(() => { const est = estimateMarketValue(player); return est ? <b className="est-value" title={tr("Estimated market value (HEURISTIC): {low} - {high}. Not stored in the save; fitted on in-game scout readings from OVR, age and weekly wage.", { low: formatEuroShort(est.low), high: formatEuroShort(est.high) })}>{`\u2248 ${formatEuroShort(est.mid)}`}<em>HEURISTIC</em></b> : null; })()}{(Number(player.international_reputation) > 0 || Number(player.release_clause) > 0) && <span className="bench-extra">{Number(player.international_reputation) > 0 && <b className="rep-stars" title={tr("International reputation {international_reputation}/5", { international_reputation: player.international_reputation })}>{"\u2605".repeat(Number(player.international_reputation))}</b>}{Number(player.release_clause) > 0 && <b className="clause-chip" title={tr("Release clause (save-verified)")}>{tr("Clause {value}", { value: formatEuroShort(Number(player.release_clause)) })}</b>}</span>}</i>
      </span>
      <BenchPlayStyles player={player} />
      <Delta value={player.ovr_delta} />
    </div>
  );
});

const CORE_DIRECT_KEYS = new Set(["overall", "potential", "age", "pac", "sho", "pas", "dri", "def", "phy", "pace"]);

function ScoutTableBench({
  active = true, players, newPlayerIds = null, seasonNewPlayerIds = null, seasonLabel = null,
  newPlayerRecords = EMPTY_ARRAY, filterableTotal, fieldAvailability, scope, persistenceContext,
  careerDate = null, onPlayer, isWatched = () => false, onToggleWatchlist = () => {}, isCompared = () => false,
  onToggleCompare = () => {}, watchlistCount = 0, compareCount = 0, onNavigate = () => {},
  onOpenWatchlistCompare = () => {}, managedClubId = null, requestedView = null,
}) {
  const storageKey = `scoutlas.players.view.${persistenceContext?.careerId ?? "unknown"}.${persistenceContext?.branchId ?? "unknown"}`;
  const persisted = useMemo(() => { try { const raw = window.localStorage.getItem(storageKey); return raw ? JSON.parse(raw) : null; } catch { return null; } }, [storageKey]);
  const [preset, setPreset] = useState(() => persisted?.preset || "ALL");
  const [hideRecentlyJoined, setHideRecentlyJoined] = useState(() => Boolean(persisted?.hideRecentlyJoined));
  const [search, setSearch] = useState(() => persisted?.search || "");
  const [criteria, setCriteria] = useState(() => sanitizeCriteria(persisted?.criteria || {}));
  const [positions, setPositions] = useState(() => persisted?.positions || []);
  const [posMode, setPosMode] = useState(() => persisted?.posMode || "primary");
  const [sort, setSort] = useState(() => persisted?.sort || { key: "potential", direction: "desc" });
  const [activeIndex, setActiveIndex] = useState(0);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [criterionMenuOpen, setCriterionMenuOpen] = useState(false);
  const [stateHydrated, setStateHydrated] = useState(false);

  // Restore last bench filter/sort from workspace SQLite (survives random port restarts)
  useEffect(() => {
    let cancelled = false;
    setStateHydrated(false);
    fetch(`/api/ui-prefs?keys=${encodeURIComponent(storageKey)}`)
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => {
        if (cancelled) return;
        const saved = res?.prefs?.[storageKey];
        if (saved && typeof saved === "object") {
          if (saved.preset) setPreset(saved.preset);
          if (typeof saved.hideRecentlyJoined === "boolean") setHideRecentlyJoined(saved.hideRecentlyJoined);
          if (typeof saved.search === "string") setSearch(saved.search);
          if (saved.criteria) setCriteria(sanitizeCriteria(saved.criteria));
          if (Array.isArray(saved.positions)) setPositions(saved.positions);
          if (saved.posMode) setPosMode(saved.posMode);
          if (saved.sort?.key) setSort(saved.sort);
        }
        setStateHydrated(true);
      })
      .catch(() => { if (!cancelled) setStateHydrated(true); });
    return () => { cancelled = true; };
  }, [storageKey]);

  const searchResponse = useCanonicalSearch(search, 25_000, 180);
  const parentRef = useRef(null);
  const playersByOccurrence = useMemo(() => new Map(players.map((player) => [player.occurrence_key, player])), [players]);
  const searchedPlayers = useMemo(() => searchResponse.results.flatMap((hit) => { const player = playersByOccurrence.get(hit.occurrence_key); return player ? [{ ...player, ...hit }] : []; }), [playersByOccurrence, searchResponse.results]);
  const leagues = useMemo(() => [...new Set(players.map((player) => presentationLeague(player)).filter(known))].sort(), [players]);
  const comboOptions = useMemo(() => {
    const build = (key) => {
      const counts = new Map();
      for (const player of players) {
        const value = playerFieldValue(player, key);
        if (!known(value)) continue;
        const text = String(value);
        counts.set(text, (counts.get(text) || 0) + 1);
      }
      return [...counts.entries()].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
    };
    return { league: build("league"), team: build("team"), nationality: build("nationality") };
  }, [players]);
  const referencePresentationActive = useMemo(() => players.some(hasReferencePresentation), [players]);
  const scopedDiffNewPlayers = useMemo(() => {
    const selectedScope = String(scope?.gender_scope || "UNKNOWN").toUpperCase();
    return (Array.isArray(newPlayerRecords) ? newPlayerRecords : []).filter((player) => {
      const playerScope = String(player.gender_scope || "UNKNOWN").toUpperCase();
      return selectedScope === "ALL_GENDERS" ? ["MEN", "WOMEN", "UNKNOWN"].includes(playerScope) : playerScope === selectedScope;
    });
  }, [newPlayerRecords, scope?.gender_scope]);
  const scoutingPlayers = useMemo(() => {
    if ((preset !== "NEW" && preset !== "NEW_SEASON") || !scopedDiffNewPlayers.length) return players;
    const existingIds = new Set(players.map((player) => player.player_id));
    return [...players, ...scopedDiffNewPlayers.filter((player) => !existingIds.has(player.player_id))];
  }, [players, preset, scopedDiffNewPlayers]);
  const definitions = useMemo(() => buildFilterDefinitions(fieldAvailability, leagues), [fieldAvailability, leagues]);
  const availableDefinitions = useMemo(() => definitions.filter((definition) => criterionAvailability(definition, fieldAvailability)), [definitions, fieldAvailability]);
  const definitionMap = useMemo(() => new Map(definitions.map((definition) => [definition.key, definition])), [definitions]);
  const unavailableCriteria = useMemo(() => Object.keys(criteria).filter((key) => !definitionMap.has(key) || !criterionAvailability(definitionMap.get(key), fieldAvailability)), [criteria, definitionMap, fieldAvailability]);

  useEffect(() => {
    const payload = {
      snapshotId: persistenceContext?.snapshotId,
      preset,
      search,
      criteria,
      sort,
      positions,
      posMode,
    };
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(payload));
    } catch {
      /* local persistence is best effort */
    }
    if (!stateHydrated) return undefined;
    const timer = window.setTimeout(() => {
      fetch("/api/ui-prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: storageKey, value: payload }),
      }).catch(() => {});
    }, 500);
    return () => window.clearTimeout(timer);
  }, [stateHydrated, storageKey, persistenceContext?.snapshotId, preset, search, criteria, sort, positions, posMode]);

  const toggleGroup = useCallback((groupName) => {
    const groupPositions = POS_GROUPS[groupName] || [];
    setPositions((current) => {
      const hasAll = groupPositions.every((p) => current.includes(p));
      if (hasAll) {
        return current.filter((p) => !groupPositions.includes(p));
      }
      return Array.from(new Set([...current, ...groupPositions]));
    });
  }, []);

  const togglePosition = useCallback((pos) => {
    setPositions((current) => {
      if (current.includes(pos)) {
        return current.filter((p) => p !== pos);
      }
      return [...current, pos];
    });
  }, []);

  const selectedPosSet = useMemo(() => new Set(positions.map((p) => String(p).toUpperCase())), [positions]);
  const hasPosFilter = selectedPosSet.size > 0;

  const filtered = useMemo(() => {
    const filterStartedAt = performance.now();
    const query = search.trim();
    const source = query
      ? (preset === "NEW" || preset === "NEW_SEASON")
        ? scoutingPlayers.filter((player) => `${displayPlayerName(player)} ${player.player_id || ""} ${presentationTeam(player)} ${presentationLeague(player)} ${player.position || ""}`.toLowerCase().includes(query.toLowerCase()))
        : (searchResponse.query === query ? searchedPlayers : [])
      : scoutingPlayers;

    const criteriaEntries = Object.entries(criteria).filter(([_, val]) => {
      if (val === undefined || val === null || val === "" || val === "ALL" || val === "ANY") return false;
      if (typeof val === "object") {
        if (val.min === "" && val.max === "") return false;
        if (Array.isArray(val) && val.length === 0) return false;
      }
      return true;
    });
    const hasCriteria = criteriaEntries.length > 0;

    const result = source.filter((player) => {
      if (hasPosFilter) {
        if (posMode === "primary") {
          const primary = playerPrimaryPosition(player);
          if (!selectedPosSet.has(primary)) return false;
        } else {
          const allPos = playerPositions(player);
          if (!allPos.some((p) => selectedPosSet.has(p))) return false;
        }
      }
      const isNew = newPlayerIds ? newPlayerIds.has(player.player_id) : Boolean(player.is_new);
      const isNewSeason = seasonNewPlayerIds ? seasonNewPlayerIds.has(player.player_id) : false;
      const recentlyJoined = isRecentlyJoined(player, careerDate);
      if (hideRecentlyJoined && recentlyJoined) return false;
      const presetMatch = preset === "ALL"
        || (preset === "AVAILABLE_NOW" && !recentlyJoined)
        || (preset === "FREE_AGENTS" && isFreeAgent(player))
        || (preset === "PRE_CONTRACT" && isPreContractEligible(player, managedClubId))
        || (preset === "CLAUSE_BARGAINS" && isClauseBargain(player, estimateMarketValue))
        || (preset === "POT_RISERS" && Number(player.pot_delta) > 0)
        || (preset === "RETIRING" && Boolean(player.is_retiring))
        || (preset === "NEW_SEASON" && isNewSeason)
        || (preset === "NEW" && isNew)
        || (preset === "WONDERKIDS" && player.age !== null && player.potential !== null && player.age <= 21 && player.potential >= 85)
        || (preset === "IMPROVED" && player.ovr_delta > 0)
        || (preset === "PACE" && player.pace !== null && player.pace >= 85)
        || (preset === "CHANGED_TEAM" && player.team_changed)
        || (preset === "GAINED_PS_PLUS" && Boolean(player.gained_playstyle_plus));
      if (!presetMatch) return false;
      if (!hasCriteria) return true;
      return criteriaEntries.every(([key, value]) => {
        const definition = definitionMap.get(key);
        return definition ? criterionMatches(player, definition, value) : true;
      });
    });

    const direction = sort.direction === "asc" ? 1 : -1;
    const sortedPlayers = [...result].sort((a, b) => {
      let aVal = a[sort.key];
      let bVal = b[sort.key];
      if (sort.key === "name") {
        aVal = displayPlayerName(a);
        bVal = displayPlayerName(b);
      } else if (sort.key === "team") {
        aVal = presentationTeam(a);
        bVal = presentationTeam(b);
      } else if (sort.key === "overall") {
        aVal = a.overall;
        bVal = b.overall;
      } else if (sort.key === "potential") {
        aVal = a.potential;
        bVal = b.potential;
      } else if (sort.key === "age") {
        aVal = a.age;
        bVal = b.age;
      } else if (sort.key === "position") {
        aVal = a.position;
        bVal = b.position;
      } else if (sort.key === "pac" || sort.key === "pace") {
        aVal = a.pac ?? a.pace;
        bVal = b.pac ?? b.pace;
      } else if (sort.key === "sho") {
        aVal = a.sho;
        bVal = b.sho;
      } else if (sort.key === "pas") {
        aVal = a.pas;
        bVal = b.pas;
      } else if (sort.key === "dri") {
        aVal = a.dri;
        bVal = b.dri;
      } else if (sort.key === "def") {
        aVal = a.def;
        bVal = b.def;
      } else if (sort.key === "phy") {
        aVal = a.phy;
        bVal = b.phy;
      } else if (sort.key === "playstyle_count") {
        aVal = (Array.isArray(a.playstyles) ? a.playstyles.length : 0) + (Array.isArray(a.playstyles_plus) ? a.playstyles_plus.length : 0);
        bVal = (Array.isArray(b.playstyles) ? b.playstyles.length : 0) + (Array.isArray(b.playstyles_plus) ? b.playstyles_plus.length : 0);
      } else if (sort.key === "ovr_delta") {
        aVal = a.ovr_delta;
        bVal = b.ovr_delta;
      } else if (sort.key === "contract_year") {
        aVal = a.contract_year > 0 ? a.contract_year : null;
        bVal = b.contract_year > 0 ? b.contract_year : null;
      } else if (sort.key === "height_cm") {
        aVal = a.height_cm;
        bVal = b.height_cm;
      } else if (sort.key === "weekly_wage") {
        aVal = Number(a.weekly_wage) > 0 ? Number(a.weekly_wage) : null;
        bVal = Number(b.weekly_wage) > 0 ? Number(b.weekly_wage) : null;
      } else if (sort.key === "estimated_value") {
        const ea = estimateMarketValue(a);
        const eb = estimateMarketValue(b);
        aVal = ea ? ea.mid : null;
        bVal = eb ? eb.mid : null;
      } else if (sort.key === "release_clause") {
        aVal = Number(a.release_clause) > 0 ? Number(a.release_clause) : null;
        bVal = Number(b.release_clause) > 0 ? Number(b.release_clause) : null;
      } else if (sort.key === "potential_gap") {
        aVal = Number.isFinite(Number(a.potential)) && Number.isFinite(Number(a.overall)) ? Math.max(0, Number(a.potential) - Number(a.overall)) : null;
        bVal = Number.isFinite(Number(b.potential)) && Number.isFinite(Number(b.overall)) ? Math.max(0, Number(b.potential) - Number(b.overall)) : null;
      }
      const aNull = aVal === null || aVal === undefined || aVal === "";
      const bNull = bVal === null || bVal === undefined || bVal === "";
      if (aNull && bNull) return compareNullable(a.player_id, b.player_id);
      if (aNull) return 1;
      if (bNull) return -1;
      const cmp = compareNullable(aVal, bVal);
      if (cmp !== 0) return cmp * direction;
      return compareNullable(a.player_id, b.player_id);
    });
    window.__scoutlasPerformance = {
      ...(window.__scoutlasPerformance || {}),
      playerFilterSortMs: performance.now() - filterStartedAt,
      playerFilterResultCount: sortedPlayers.length,
    };
    return sortedPlayers;
  }, [players, scoutingPlayers, newPlayerIds, seasonNewPlayerIds, searchedPlayers, search, searchResponse.query, preset, hideRecentlyJoined, careerDate, criteria, definitionMap, sort, hasPosFilter, posMode, selectedPosSet]);

  const rowVirtualizer = useVirtualizer({ count: filtered.length, getScrollElement: () => parentRef.current, estimateSize: () => 68, overscan: 8 });
  const visible = rowVirtualizer.getVirtualItems();

  const filters = useMemo(() => {
    const list = [
      { key: "scope", label: tr("Scope: {value}", { value: genderScopeLabel(scope?.gender_scope) }) },
      preset !== "ALL" && { key: "preset", label: presetLabel(preset, seasonLabel) },
      hideRecentlyJoined && { key: "hideRecentlyJoined", label: tr("Hide recently joined (≤12m)") },
      hasPosFilter && {
        key: "positions",
        label: tr("Pos ({value}): {value2}", { value: posMode === "primary" ? tr("Primary") : tr("Inc. Sec"), value2: positions.join(", ") }),
      },
      ...Object.entries(criteria)
        .map(([key, value]) => {
          const definition = definitionMap.get(key);
          if (!definition) return null;
          if (definition.kind === "range" || definition.kind === "date_range") {
            const hasMin = value?.min !== "" && value?.min !== undefined && value?.min !== null;
            const hasMax = value?.max !== "" && value?.max !== undefined && value?.max !== null;
            if (!hasMin && !hasMax) return null;
          } else if (definition.kind === "select") {
            if (value === "ALL" || value === "ANY" || value === "" || value === null || value === undefined) return null;
          } else if (definition.kind === "multiselect") {
            if (!Array.isArray(value) || value.length === 0) return null;
          } else if (definition.kind === "search") {
            if (!value || !String(value).trim()) return null;
          } else if (definition.kind === "combo") {
            if (!Array.isArray(value) || value.length === 0) return null;
          }
          return { key, label: criterionChip(definition, value) };
        })
        .filter(Boolean),
    ].filter(Boolean);
    return list;
  }, [scope?.gender_scope, preset, hideRecentlyJoined, seasonLabel, hasPosFilter, posMode, positions, criteria, definitionMap]);

  const clearFilters = useCallback(() => {
    setPreset("ALL");
    setHideRecentlyJoined(false);
    setSearch("");
    setPositions([]);
    setPosMode("primary");
    setCriteria({});
    setCriterionMenuOpen(false);
  }, []);

  const addCriterion = useCallback((definition) => {
    setCriteria((current) => ({ ...current, [definition.key]: criterionDefault(definition) }));
    setCriterionMenuOpen(false);
    setFiltersOpen(true);
  }, []);

  const removeFilter = useCallback((key) => {
    if (key === "scope") return;
    if (key === "preset") setPreset("ALL");
    else if (key === "hideRecentlyJoined") setHideRecentlyJoined(false);
    else if (key === "positions") setPositions([]);
    else setCriteria((current) => {
      const next = { ...current };
      delete next[key];
      return next;
    });
  }, []);

  const updateCriterion = useCallback((key, value) => {
    setCriteria((current) => {
      if (value === undefined) {
        const next = { ...current };
        delete next[key];
        return next;
      }
      return { ...current, [key]: value };
    });
  }, []);

  const toggleSort = useCallback((key) => setSort((current) => ({ key, direction: current.key === key ? (current.direction === "desc" ? "asc" : "desc") : (ASC_FIRST_SORTS.has(key) ? "asc" : "desc") })), []);
  // Saved views: named filter sets stored in workspace SQLite (survives port changes across launches).
  const viewsKey = `scoutlas.players.views.${persistenceContext?.careerId ?? "unknown"}.${persistenceContext?.branchId ?? "unknown"}`;
  const [savedViews, setSavedViews] = useState([]);
  const [viewsOpen, setViewsOpen] = useState(false);
  const [viewName, setViewName] = useState("");
  const [viewGlobal, setViewGlobal] = useState(true);
  const viewsRef = useRef(null);

  useEffect(() => {
    const cid = persistenceContext?.careerId;
    const bid = persistenceContext?.branchId;
    if (cid == null || bid == null) return undefined;
    let cancelled = false;
    fetch(`/api/saved-views?career_id=${cid}&branch_id=${bid}`)
      .then((r) => (r.ok ? r.json() : null))
      .then(async (res) => {
        if (cancelled) return;
        const dbViews = Array.isArray(res?.views) ? res.views : [];
        if (dbViews.length > 0) {
          setSavedViews(dbViews);
        } else {
          // One-time migration from localStorage if any
          let cached = [];
          try { const raw = window.localStorage.getItem(viewsKey); cached = raw ? JSON.parse(raw) : []; } catch { cached = []; }
          if (Array.isArray(cached) && cached.length > 0) {
            setSavedViews(cached);
            fetch("/api/saved-views", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ career_id: cid, branch_id: bid, action: "save_many", views: cached }),
            }).catch(() => {});
          } else {
            setSavedViews([]);
          }
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [persistenceContext?.careerId, persistenceContext?.branchId, viewsKey]);

  const saveCurrentView = () => {
    const name = viewName.trim().slice(0, 48);
    if (!name) return;
    const cid = persistenceContext?.careerId ?? 0;
    const bid = persistenceContext?.branchId ?? 0;
    const entry = {
      id: `v-${Date.now()}`,
      name,
      scope_kind: viewGlobal ? "GLOBAL" : "BRANCH",
      preset,
      search,
      criteria,
      positions,
      posMode,
      sort,
    };
    const nextLocal = [entry, ...savedViews.filter((v) => !(v.name.toLowerCase() === name.toLowerCase() && (v.scope_kind || "BRANCH") === entry.scope_kind))].slice(0, 40);
    setSavedViews(nextLocal);
    setViewName("");
    fetch("/api/saved-views", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ career_id: cid, branch_id: bid, action: "save", view: entry }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((res) => { if (Array.isArray(res?.views)) setSavedViews(res.views); })
      .catch(() => {});
  };
  const deleteSavedView = (viewId) => {
    const cid = persistenceContext?.careerId ?? 0;
    const bid = persistenceContext?.branchId ?? 0;
    setSavedViews((cur) => cur.filter((entry) => entry.id !== viewId));
    fetch("/api/saved-views", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ career_id: cid, branch_id: bid, action: "delete", view_id: viewId }),
    }).catch(() => {});
  };
  const applyView = (view) => {
    setPreset(view.preset || "ALL");
    setSearch(view.search || "");
    setCriteria(sanitizeCriteria(view.criteria || {}));
    setPositions(Array.isArray(view.positions) ? view.positions : []);
    setPosMode(view.posMode || "primary");
    setSort(view.sort || { key: "potential", direction: "desc" });
    setViewsOpen(false);
  };
  // A search started from the overview; it waits until the last used filters are restored, so it is not overwritten.
  const requestedNonce = useRef(null);
  useEffect(() => {
    if (!stateHydrated || !requestedView || requestedNonce.current === requestedView.nonce) return;
    requestedNonce.current = requestedView.nonce;
    setHideRecentlyJoined(false);
    applyView(requestedView.view);
  }, [stateHydrated, requestedView]);
  useEffect(() => {
    if (!viewsOpen) return undefined;
    const onDown = (event) => { if (viewsRef.current && !viewsRef.current.contains(event.target)) setViewsOpen(false); };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [viewsOpen]);
  const fuzzyCorrection = useMemo(() => (!search.trim() || searchResponse.loading || searchResponse.query !== search.trim() || searchResponse.totalMatches) ? null : findFuzzyCorrection(search, players), [search, searchResponse.loading, searchResponse.query, searchResponse.totalMatches, players]);
  const selectAt = useCallback((index) => {
    const next = Math.max(0, Math.min(filtered.length - 1, index));
    setActiveIndex(next);
    rowVirtualizer.scrollToIndex(next, { align: "auto", behavior: "auto" });
  }, [filtered.length, rowVirtualizer]);

  useEffect(() => {
    if (!active) return undefined;
    const handleGlobalKeyDown = (event) => {
      const tag = document.activeElement?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        selectAt(activeIndex + 1);
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        selectAt(activeIndex - 1);
      } else if (event.key === "Enter" && filtered[activeIndex]) {
        event.preventDefault();
        onPlayer(filtered[activeIndex]);
      }
    };
    window.addEventListener("keydown", handleGlobalKeyDown);
    return () => window.removeEventListener("keydown", handleGlobalKeyDown);
  }, [active, activeIndex, filtered, onPlayer, selectAt]);

  const handleTableKeyDown = useCallback((event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      selectAt(activeIndex + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      selectAt(activeIndex - 1);
    } else if (event.key === "Enter" && filtered[activeIndex]) {
      onPlayer(filtered[activeIndex]);
    }
  }, [activeIndex, filtered, onPlayer, selectAt]);

  const extraCriteriaKeys = useMemo(
    () => Object.keys(criteria).filter((k) => !CORE_DIRECT_KEYS.has(k) && criteria[k] !== undefined),
    [criteria]
  );

  const hasActiveFilters = filters.length > 1 || search.trim() !== "";
  const invalidRanges = Object.entries(criteria)
    .filter(([, range]) => range && typeof range === "object" && !Array.isArray(range) && range.min !== "" && range.max !== "" && range.min != null && range.max != null && Number.isFinite(Number(range.min)) && Number.isFinite(Number(range.max)) && Number(range.min) > Number(range.max))
    .map(([key]) => definitionMap.get(key)?.label || tr(labelForField(key)));
  const viewSummary = (view) => {
    const count = Object.keys(view.criteria || {}).length + (Array.isArray(view.positions) && view.positions.length ? 1 : 0) + (view.preset && view.preset !== "ALL" ? 1 : 0) + (view.search ? 1 : 0);
    return tr("{count} filters", { count });
  };
  const viewsUi = <div className="bench-views" ref={viewsRef}>
    <button type="button" className={viewsOpen ? "open" : ""} onClick={() => setViewsOpen((value) => !value)} aria-expanded={viewsOpen}><Bookmark size={12} />{savedViews.length ? tr("Views ({count})", { count: savedViews.length }) : tr("Views")}</button>
    {viewsOpen && <div className="views-pop" role="dialog" aria-label={tr("Saved views")}>
      <div className="views-save">
        <input value={viewName} maxLength={48} placeholder={hasActiveFilters ? tr("Name the current filters") : tr("Set filters first")} onChange={(event) => setViewName(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") saveCurrentView(); }} />
        <button type="button" disabled={!viewName.trim() || !hasActiveFilters} onClick={saveCurrentView}>{tr("Save")}</button>
      </div>
      <div className="views-scope-row">
        <label><input type="checkbox" checked={viewGlobal} onChange={(e) => setViewGlobal(e.target.checked)} /><span>{tr("Available in all careers")}</span></label>
        <span>{tr("Stored in DB")}</span>
      </div>
      {savedViews.length > 0
        ? <ul>{savedViews.map((view) => <li key={view.id}><button type="button" className="views-apply" onClick={() => applyView(view)}><strong>{view.name}</strong><small>{viewSummary(view)}{view.scope_kind === "GLOBAL" ? tr(" · Global") : ""}</small></button><button type="button" className="views-del" aria-label={tr("Delete {name}", { name: view.name })} onClick={() => deleteSavedView(view.id)}><X size={12} /></button></li>)}</ul>
        : <p className="views-empty">{tr("Save a filter preset to bring it back in one click. Stored permanently in your Scoutlas database.")}</p>}
    </div>}
  </div>;

  return <div className="bench-page"><div className="scouting-bench">
    <aside className={`bench-filters ${filtersOpen ? "mobile-open" : ""}`}>
      <header>
        <strong>{tr("Scouting criteria")}</strong>
        {hasActiveFilters && <button type="button" onClick={clearFilters}>{tr("Reset all")}</button>}
      </header>

      {/* Search Bar */}
      <label className="bench-search">
        <span>{tr("Search")}</span>
        <i><Search size={14} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder={tr("Player, club, league, nation or ID...")} /></i>
      </label>

      {/* Preset View Selector */}
      <label className="filter-field">
        <span>{tr("Scouting view")}</span>
        <select value={preset} onChange={(event) => setPreset(event.target.value)}>
          <option value="ALL">{tr("All players")}</option>
          <option value="AVAILABLE_NOW">{tr("Available now (Not recently joined)")}</option>
          <option value="FREE_AGENTS">{tr("Free agents")}</option>
          <option value="PRE_CONTRACT">{tr("Pre-contract (Age 23+, ending)")}</option>
          <option value="CLAUSE_BARGAINS">{tr("Clause bargains (HEURISTIC)")}</option>
          <option value="POT_RISERS">{tr("Dynamic POT ↑")}</option>
          <option value="RETIRING">{tr("Retiring soon")}</option>
          <option value="NEW_SEASON">{seasonLabel ? tr("New this season ({seasonLabel})", { seasonLabel }) : tr("New this season")}</option>
          <option value="NEW">{tr("New this snapshot")}</option>
          <option value="GAINED_PS_PLUS">{tr("Gained PlayStyle+")}</option>
          <option value="WONDERKIDS">{tr("Wonderkids")}</option>
          <option value="IMPROVED">{tr("Improved")}</option>
          <option value="PACE">{tr("Pace 85+")}</option>
          <option value="CHANGED_TEAM">{tr("Changed team")}</option>
        </select>
        <ChevronDown size={14} />
      </label>
      <label className="bench-toggle-row" title={tr("Filter out players who joined their club within the last 12 months (likely locked from transfer in EA FC)")}>
        <input type="checkbox" checked={hideRecentlyJoined} onChange={(e) => setHideRecentlyJoined(e.target.checked)} />
        <span>{tr("Hide recently joined (≤ 12m)")}</span>
      </label>

      {/* FIFA-CM Style Positions Section */}
      <div className="bench-filter-section">
        <div className="filter-section-head">
          <span>{tr("Position")}</span>
          {positions.length > 0 && (
            <button type="button" className="section-clear-btn" onClick={() => setPositions([])}>
              {tr("Clear ({count})", { count: positions.length })}
            </button>
          )}
        </div>

        {/* Group Filter Pills */}
        <div className="pos-group-row">
          <button
            type="button"
            className={`pos-group-btn ${positions.length === 0 ? "active" : ""}`}
            onClick={() => setPositions([])}
          >
            {tr("ALL")}
          </button>
          <button
            type="button"
            className={`pos-group-btn ${POS_GROUPS.ATT.every((p) => positions.includes(p)) ? "active" : ""}`}
            onClick={() => toggleGroup("ATT")}
          >
            ATT
          </button>
          <button
            type="button"
            className={`pos-group-btn ${POS_GROUPS.MID.every((p) => positions.includes(p)) ? "active" : ""}`}
            onClick={() => toggleGroup("MID")}
          >
            MID
          </button>
          <button
            type="button"
            className={`pos-group-btn ${POS_GROUPS.DEF.every((p) => positions.includes(p)) ? "active" : ""}`}
            onClick={() => toggleGroup("DEF")}
          >
            DEF
          </button>
          <button
            type="button"
            className={`pos-group-btn ${positions.length === 1 && positions[0] === "GK" ? "active" : ""}`}
            onClick={() => setPositions(["GK"])}
          >
            GK
          </button>
        </div>

        {/* Individual Position Grid */}
        <div className="pos-pills-grid">
          {POSITIONS.map((pos) => {
            const isSelected = positions.includes(pos);
            return (
              <button
                key={pos}
                type="button"
                className={`pos-pill ${isSelected ? "selected" : ""}`}
                onClick={() => togglePosition(pos)}
              >
                {pos}
              </button>
            );
          })}
        </div>

        {/* Position Mode Toggle: Primary vs Include Secondary */}
        <div className="pos-mode-row">
          <span className="pos-mode-label">{tr("Mode:")}</span>
          <div className="pos-mode-toggle">
            <button
              type="button"
              className={posMode === "primary" ? "active" : ""}
              onClick={() => setPosMode("primary")}
              title={tr("Only match player's primary position")}
            >
              {tr("Primary only")}
            </button>
            <button
              type="button"
              className={posMode === "all" ? "active" : ""}
              onClick={() => setPosMode("all")}
              title={tr("Match if primary or secondary position includes selected")}
            >
              {tr("Inc. secondary")}
            </button>
          </div>
        </div>
      </div>

      {/* Ratings & Core Section */}
      <div className="bench-filter-section">
        <div className="filter-section-head">
          <span>{tr("Ratings & Age")}</span>
        </div>
        <div className="quick-ranges-grid">
          <QuickRangeInput
            label={tr("Overall (OVR)")}
            min={criteria.overall?.min || ""}
            max={criteria.overall?.max || ""}
            onChange={(val) => updateCriterion("overall", val)}
          />
          <QuickRangeInput
            label={tr("Potential (POT)")}
            min={criteria.potential?.min || ""}
            max={criteria.potential?.max || ""}
            onChange={(val) => updateCriterion("potential", val)}
          />
          <QuickRangeInput
            label={tr("Age")}
            min={criteria.age?.min || ""}
            max={criteria.age?.max || ""}
            onChange={(val) => updateCriterion("age", val)}
          />
        </div>
      </div>

      {/* Primary 6 Face Attributes Section (Pace, Shooting, Passing, Dribbling, Defending, Physicality) */}
      <div className="bench-filter-section">
        <div className="filter-section-head">
          <span>{tr("Primary Attributes (Summary)")}</span>
          {["pac", "sho", "pas", "dri", "def", "phy"].some((k) => criteria[k] && (criteria[k].min || criteria[k].max)) && (
            <button
              type="button"
              className="section-clear-btn"
              onClick={() => {
                setCriteria((curr) => {
                  const next = { ...curr };
                  ["pac", "sho", "pas", "dri", "def", "phy"].forEach((k) => delete next[k]);
                  return next;
                });
              }}
            >
              {tr("Clear")}
            </button>
          )}
        </div>
        <div className="quick-ranges-grid">
          <QuickRangeInput
            label={tr("Pace (PAC)")}
            min={criteria.pac?.min || ""}
            max={criteria.pac?.max || ""}
            onChange={(val) => updateCriterion("pac", val)}
          />
          <QuickRangeInput
            label={tr("Shooting (SHO)")}
            min={criteria.sho?.min || ""}
            max={criteria.sho?.max || ""}
            onChange={(val) => updateCriterion("sho", val)}
          />
          <QuickRangeInput
            label={tr("Passing (PAS)")}
            min={criteria.pas?.min || ""}
            max={criteria.pas?.max || ""}
            onChange={(val) => updateCriterion("pas", val)}
          />
          <QuickRangeInput
            label={tr("Dribbling (DRI)")}
            min={criteria.dri?.min || ""}
            max={criteria.dri?.max || ""}
            onChange={(val) => updateCriterion("dri", val)}
          />
          <QuickRangeInput
            label={tr("Defending (DEF)")}
            min={criteria.def?.min || ""}
            max={criteria.def?.max || ""}
            onChange={(val) => updateCriterion("def", val)}
          />
          <QuickRangeInput
            label={tr("Physicality (PHY)")}
            min={criteria.phy?.min || ""}
            max={criteria.phy?.max || ""}
            onChange={(val) => updateCriterion("phy", val)}
          />
        </div>
      </div>

      {/* Dynamically Added Specific Attributes Stack */}
      {extraCriteriaKeys.length > 0 && (
        <div className="bench-filter-section">
          <div className="filter-section-head">
            <span>{tr("Extra Filters")}</span>
          </div>
          <div className="criteria-stack">
            {extraCriteriaKeys.map((key) => {
              const definition = definitionMap.get(key);
              return definition ? (
                <CriterionControl
                  key={key}
                  definition={definition}
                  value={criteria[key]}
                  comboOptions={comboOptions[key]}
                  onChange={(next) => updateCriterion(key, next)}
                  onRemove={() => removeFilter(key)}
                />
              ) : null;
            })}
          </div>
        </div>
      )}

      {!!unavailableCriteria.length && (
        <div className="bench-filter-note bench-filter-warning">
          <Info size={14} />
          <span>{tr("Not available as a filter in this snapshot: {fields}", { fields: unavailableCriteria.map((key) => tr(labelForField(key))).join(", ") })}</span>
        </div>
      )}

      <div className="criterion-add-wrap">
        <button
          type="button"
          className="criterion-add"
          aria-expanded={criterionMenuOpen}
          onClick={() => setCriterionMenuOpen((value) => !value)}
        >
          <Plus size={14} />
          <span>{tr("Add specific attribute")}</span>
        </button>
        {criterionMenuOpen && (
          <CriterionMenu
            definitions={definitions}
            fieldAvailability={fieldAvailability}
            activeKeys={new Set(Object.keys(criteria))}
            onAdd={addCriterion}
            onClose={() => setCriterionMenuOpen(false)}
          />
        )}
      </div>
    </aside>
    <section className="bench-results"><div className="bench-evidence-bar"><div><strong>{num(filtered.length)}</strong><span>{tr("players")}</span>{scope?.gender_scope && scope.gender_scope !== "UNKNOWN" && <small className={`scope-readout scope-${scope.gender_scope.toLowerCase()}`}>{genderScopeLabel(scope.gender_scope)}</small>}</div><div className="bench-bar-right"><button type="button" className="tb-btn" style={{ height: "28px", padding: "0 10px", fontSize: "11.5px" }} onClick={() => onNavigate("watchlist")} title={tr("Open Watchlist & Transfer Board")}><Star size={12} /><span>{tr("Watchlist ({count})", { count: watchlistCount })}</span></button>{compareCount > 0 && <button type="button" className="tb-btn primary" style={{ height: "28px", padding: "0 10px", fontSize: "11.5px" }} onClick={onOpenWatchlistCompare} title={tr("Open Watchlist Compare Workbench")}><GitCompareArrows size={12} /><span>{tr("Compare ({count})", { count: compareCount })}</span></button>}{viewsUi}<button className="mobile-filter-button" onClick={() => setFiltersOpen((value) => !value)}><Filter size={16} />{tr("Filters")}</button></div></div>
      {fuzzyCorrection && <div className="table-correction"><Sparkles size={15} /><span>{tr("No canonical match. Did you mean")}{" "}<button onClick={() => setSearch(fuzzyCorrection)}>{fuzzyCorrection}</button>?</span></div>}
      {filters.length > 0 && <div className="bench-active-filters active"><strong>{tr("Filters")}</strong><div>{filters.map((filter) => <button key={filter.key} onClick={() => removeFilter(filter.key)}>{filter.label}<X size={11} /></button>)}</div></div>}
      <div className="bench-table" role="grid" aria-rowcount={filtered.length}>
        <div className="bench-table-head bench-grid" role="row">
          <SortHead label={tr("Player")} sortKey="name" sort={sort} onSort={toggleSort} />
          <SortHead label="OVR" sortKey="overall" sort={sort} onSort={toggleSort} />
          <SortHead label="POT" sortKey="potential" sort={sort} onSort={toggleSort} />
          <SortHead label={tr("Age")} sortKey="age" sort={sort} onSort={toggleSort} />
          <SortHead label={tr("Pos")} sortKey="position" sort={sort} onSort={toggleSort} />
          <span className="bench-static-head">{tr("Secondary")}</span>
          <SortHead label={tr("Height")} sortKey="height_cm" sort={sort} onSort={toggleSort} />
          <SortHead label={tr("Pace")} sortKey="pace" sort={sort} onSort={toggleSort} />
          <SortHead label={tr("Contract")} sortKey="contract_year" sort={sort} onSort={toggleSort} />
          <SortHead label={referencePresentationActive ? tr("Reference club / league") : tr("Team / league")} sortKey="team" sort={sort} onSort={toggleSort} />
          <SortHead label="PlayStyles" sortKey="playstyle_count" sort={sort} onSort={toggleSort} />
          <SortHead label="Δ" sortKey="ovr_delta" sort={sort} onSort={toggleSort} />
        </div>
        <div className="bench-table-scroll" ref={parentRef} tabIndex="0" onKeyDown={handleTableKeyDown}>
          <div className="virtual-body" style={{ height: `${rowVirtualizer.getTotalSize()}px` }}>
            {visible.map((virtualRow) => {
              const player = filtered[virtualRow.index];
              if (!player) return null;
              const isActive = virtualRow.index === activeIndex;
              const isNew = newPlayerIds ? newPlayerIds.has(player.player_id) : Boolean(player.is_new);
              const isNewSeason = seasonNewPlayerIds ? seasonNewPlayerIds.has(player.player_id) : false;
              return (
                <BenchRow
                  key={player.occurrence_key || player.player_id || virtualRow.index}
                  player={player}
                  rowIndex={virtualRow.index}
                  rowStart={virtualRow.start}
                  rowSize={virtualRow.size}
                  isActive={isActive}
                  isNew={isNew}
                  isNewSeason={isNewSeason}
                  seasonLabel={seasonLabel}
                  recentlyJoined={isRecentlyJoined(player, careerDate)}
                  onPlayer={onPlayer}
                  watched={isWatched(player.player_id)}
                  compared={isCompared(player.player_id)}
                  onToggleWatchlist={onToggleWatchlist}
                  onToggleCompare={onToggleCompare}
                />
              );
            })}
            {!filtered.length && <div className="empty-table"><Search size={24} /><strong>{tr("No players match this scouting bench view")}</strong><p>{tr("Adjust your criteria. Only verified fields are used to filter players.")}</p>{invalidRanges.length > 0 && <p className="empty-warn">{tr("Min is higher than max in: {value}", { value: invalidRanges.join(", ") })}</p>}{filters.length > 0 && <button onClick={clearFilters}>{tr("Reset criteria")}</button>}</div>}
          </div>
        </div>
        <footer className="bench-table-footer"><span>{tr("{count} players", { count: filtered.length })}</span></footer>
      </div>
    </section>
  </div></div>;
}

const PlayStyleMiniDiamond = memo(function PlayStyleMiniDiamond({ name, isPlus, category }) {
  const cleanName = name ? name.replace(/\+/g, "").trim() : "";
  const slug = cleanName.toLowerCase().replace(/\s+/g, "-");
  const iconData = playstyleIcons[slug]; // no stand-in: another PlayStyle's icon would be wrong
  const displayName = `${cleanName}${isPlus ? "+" : ""}`;
  const tooltip = `${displayName}${category ? ` (${category})` : ""}`;
  return (
    <div className={`mini-diamond ${isPlus ? "plus" : "standard"}`} title={tooltip}>
      <svg viewBox="0 0 100 100" className="mini-diamond-frame">
        <polygon points="50,4 96,50 50,96 4,50" className="diamond-outer-poly" />
        <polygon points="50,11 89,50 50,89 11,50" className="diamond-inner-poly" />
      </svg>
      {iconData && (
        <svg
          viewBox={iconData.viewBox}
          className="mini-diamond-symbol"
          dangerouslySetInnerHTML={{ __html: iconData.svg_content }}
        />
      )}
      {isPlus && <span className="mini-diamond-plus">+</span>}
    </div>
  );
});


const BenchPlayStyles = memo(function BenchPlayStyles({ player }) {
  const plusList = Array.isArray(player.playstyles_plus) ? player.playstyles_plus : [];
  const stdList = Array.isArray(player.playstyles) ? player.playstyles : [];
  if (!plusList.length && !stdList.length) {
    return <span className="bench-ps-empty" title={tr("0 verified PlayStyles")}>—</span>;
  }
  const titleText = [...plusList.map((p) => `${p.name || "PlayStyle"}+`), ...stdList.map((p) => p.name || "PlayStyle")].join(", ");
  return (
    <div className="bench-ps-cell mini-icons" title={titleText}>
      {plusList.map((ps, idx) => (
        <PlayStyleMiniDiamond
          key={`plus-${ps.name || idx}`}
          name={ps.name || "PlayStyle"}
          isPlus={true}
          category={ps.category}
        />
      ))}
      {stdList.map((ps, idx) => (
        <PlayStyleMiniDiamond
          key={`std-${ps.name || idx}`}
          name={ps.name || "PlayStyle"}
          isPlus={false}
          category={ps.category}
        />
      ))}
    </div>
  );
});




const SortHead = memo(function SortHead({ label, sortKey, sort, onSort }) { return <button className={sort.key === sortKey ? "sorted" : ""} onClick={() => onSort(sortKey)}>{label}{sort.key === sortKey ? (sort.direction === "desc" ? <ArrowDown size={12} /> : <ArrowUp size={12} />) : null}</button>; });

function PlayerDetail({
  player: catalogPlayer, catalog = [], onBack, backLabel, onOpenPlayer, snapshots,
  isWatched, onToggleWatchlist, isWatchedFn = () => false, onToggleWatchlistPlayer = () => {},
  isCompared = false, isComparedFn = () => false, onToggleCompare = () => {},
}) {
  const { t } = useI18n();
  const [profile, setProfile] = useState(null);
  const [profileState, setProfileState] = useState({ status: "loading", error: null, attempt: 0 });
  useEffect(() => {
    const controller = new AbortController();
    setProfile(null);
    setProfileState((current) => ({ ...current, status: "loading", error: null }));
    const parameters = new URLSearchParams();
    const context = catalogPlayer.profileContext;
    if (!context || [context.careerId, context.branchId, context.snapshotId].some((value) => !Number.isInteger(value))) {
      setProfileState((current) => ({ ...current, status: "error", error: tr("Player context is unavailable. Reopen the player from the active workspace.") }));
      return () => controller.abort();
    }
    parameters.set("career_id", context.careerId);
    parameters.set("branch_id", context.branchId);
    parameters.set("snapshot_id", context.snapshotId);
    if (catalogPlayer.occurrence_key) parameters.set("occurrence_key", catalogPlayer.occurrence_key);
    fetch(`/api/player/${catalogPlayer.player_id}?${parameters}`, { signal: controller.signal })
      .then(async (response) => { const payload = await response.json(); if (!response.ok) throw new Error(apiText(payload.message) || apiText(payload.error) || tr("Player profile API returned {status}", { status: response.status })); return payload; })
      .then((payload) => {
        if (payload.career_id !== context.careerId || payload.branch_id !== context.branchId || payload.snapshot_id !== context.snapshotId
          || payload.player?.player_id !== catalogPlayer.player_id
          || (catalogPlayer.occurrence_key && payload.occurrence_key !== catalogPlayer.occurrence_key)) {
          throw new Error(tr("Player profile does not match the selected workspace and snapshot. Reopen the player."));
        }
        if (controller.signal.aborted) return;
        setProfile(payload.player); setProfileState((current) => ({ ...current, status: "ready", error: null }));
      })
      .catch((error) => { if (error.name !== "AbortError") setProfileState((current) => ({ ...current, status: "error", error: error.message })); });
    return () => controller.abort();
  }, [catalogPlayer.player_id, catalogPlayer.occurrence_key, catalogPlayer.profileContext, profileState.attempt]);
  const rawProfilePlayer = profile || catalogPlayer;
  const primStats = computePrimaryAttributes(rawProfilePlayer);
  // Profile API rows carry raw attributes only: attach the derived card stats and the normalised contract end year.
  const rawContractYear = Number(rawProfilePlayer.contract_year);
  const player = { ...rawProfilePlayer, pac: primStats.pac, sho: primStats.sho, pas: primStats.pas, dri: primStats.dri, def: primStats.def, phy: primStats.phy,
    contract_year: Number.isFinite(rawContractYear) && rawContractYear > 0 && rawContractYear < 100 ? 2000 + rawContractYear : rawProfilePlayer.contract_year };
  const hasPrevious = snapshots.length > 1;
  const activeSnapshot = snapshots.find((snapshot) => snapshot.snapshot_id === player.snapshot_id) || snapshots[0];
  const identityKind = player.name_resolution_kind || "UNRESOLVED";
  const physical = [["acceleration", tr("Acceleration")], ["sprint_speed", tr("Sprint speed")], ["agility", tr("Agility")], ["balance", tr("Balance")], ["jumping", tr("Jumping")], ["stamina", tr("Stamina")], ["strength", tr("Strength")], ["reactions", tr("Reactions")]];
  const mental = [["aggression", tr("Aggression")], ["attacking_position", tr("Attacking position")], ["composure", tr("Composure")], ["interceptions", tr("Interceptions")], ["defensive_awareness", tr("Defensive awareness")], ["vision", tr("Vision")], ["standing_tackle", tr("Standing tackle")], ["sliding_tackle", tr("Sliding tackle")]];
  const technical = [["ball_control", tr("Ball control")], ["crossing", tr("Crossing")], ["curve", tr("Curve")], ["dribbling", tr("Dribbling")], ["finishing", tr("Finishing")], ["long_passing", tr("Long passing")], ["long_shots", tr("Long shots")], ["short_passing", tr("Short passing")], ["shot_power", tr("Shot power")], ["volleys", tr("Volleys")]];
  const goalkeeper = [["gk_diving", tr("GK diving")], ["gk_handling", tr("GK handling")], ["gk_kicking", tr("GK kicking")], ["gk_positioning", tr("GK positioning")], ["gk_reflexes", tr("GK reflexes")]];
  const isGoalkeeper = String(player.position || "").toUpperCase() === "GK";
  const estValue = estimateMarketValue(player);
  const releaseClauseVal = Number(player.release_clause);
  const hasReleaseClause = Number.isFinite(releaseClauseVal) && releaseClauseVal > 0;
  const releaseClauseVerified = fieldStatus(player, "release_clause", hasReleaseClause ? "VERIFIED" : "UNKNOWN") === "VERIFIED" || player.release_clause === null || hasReleaseClause;
  const repStars = Number(player.international_reputation);
  const parentClub = player.parent_club_name || player.parent_club_name_from_loan;
  const positionFits = useMemo(() => computePositionFits(player), [player]);

  return <div className="page player-profile-page"><button className="back-button" onClick={onBack}><ArrowLeft size={16} />{backLabel || tr("Back to players")}</button>
    {profileState.status !== "ready" && <div className={`profile-load-state ${profileState.status === "error" ? "error" : ""}`} role={profileState.status === "error" ? "alert" : "status"}>{profileState.status === "error" ? <CircleAlert size={17} /> : <Database size={17} />}<span><strong>{profileState.status === "error" ? tr("Detailed evidence could not be loaded") : tr("Loading verified profile evidence…")}</strong><small>{profileState.error || tr("The compact catalog values are shown while evidence and provenance load.")}</small></span>{profileState.status === "error" && <button type="button" onClick={() => setProfileState((current) => ({ ...current, attempt: current.attempt + 1 }))}>{tr("Retry profile")}</button>}</div>}
    <section className="profile-hero"><div className="profile-portrait"><PlayerMonogram player={player} large />{!(player?.portrait_url || player?.face_url) && <span>{tr("PORTRAIT")}<br />{tr("NOT AVAILABLE")}</span>}</div><div className="profile-name"><h1 lang="en">{displayPlayerName(player)}<PlayerFlag iso={player.nationality_iso} name={player.nationality_name || player.nationality} /></h1><p><strong lang="en">{teamLabel(player)}</strong><span> · </span>{known(player.league) ? player.league : <UnknownValue>{tr("League unknown")}</UnknownValue>}{parentClub && <span>{" "}{tr("· Parent:")}{" "}<strong>{parentClub}</strong></span>}</p><div className="profile-meta"><span><PlayerFlag iso={player.nationality_iso} name={player.nationality_name || player.nationality} />{player.nationality ? `${player.nationality}${player.nationality_iso ? ` (${player.nationality_iso})` : ""}` : tr("Nationality unknown")}</span><span>{known(player.position) ? player.position : tr("Position unknown")}</span><span>{tr("Born: {birthdate}", { birthdate: formatBirthdate(player.birthdate) })}</span>{player.join_date && <span>{tr("Joined: {join_date}", { join_date: formatDate(player.join_date) })}</span>}<span>{footLabel(player.preferred_foot) || tr("Foot unknown")}</span><span>{player.height_cm ? `${player.height_cm} cm` : tr("Height unknown")}</span><span>{player.weight_kg ? `${player.weight_kg} kg` : tr("Weight unknown")}</span><LoanBadge isOnLoan={player.is_on_loan} /><RetiringBadge isRetiring={player.is_retiring} />{player.is_one_club_player === true && <span className="trait-badge one-club">{tr("ONE CLUB")}</span>}{player.is_injury_prone === true && <span className="trait-badge injury">{tr("INJURY PRONE")}</span>}</div>
      <div className="neon-profile-extras">
        {Number(player.weekly_wage) > 0 && <span className="neon-profile-pill" title={tr("Direct save value (CZUM.cmGX)")}><small>{tr("Wage")}</small><strong>{perWeek(`€${num(Math.round(Number(player.weekly_wage)))}`)}</strong></span>}
        {estValue && <span className="neon-profile-pill value" title={tr("Heuristic estimate ({low} – {high}). Not stored in the save.", { low: formatEuroShort(estValue.low), high: formatEuroShort(estValue.high) })}><small>{tr("Est. value · HEURISTIC")}</small><strong>{`≈ ${formatEuroShort(estValue.mid)}`}</strong></span>}
        {hasReleaseClause && <span className="neon-profile-pill clause" title={tr("Direct save value (CZUM.pSzm)")}><small>{tr("Release clause")}</small><strong>{formatEuroShort(releaseClauseVal)}</strong></span>}
        {Number.isFinite(repStars) && repStars > 0 && <span className="neon-profile-pill rep" title={tr("International reputation {repStars}/5", { repStars })}><small>{tr("Rep")}</small><strong>{"★".repeat(repStars)}</strong></span>}
      </div>
      <div style={{ display: "flex", gap: "8px", marginTop: "12px", flexWrap: "wrap" }}>
        <button type="button" className={`watchlist-toggle-action ${isWatched ? "active" : ""}`} onClick={onToggleWatchlist}><Star size={14} fill={isWatched ? "currentColor" : "none"} /><span>{isWatched ? tr("In Watchlist") : tr("Add to Watchlist")}</span></button>
        <button type="button" className={`watchlist-toggle-action ${isCompared ? "active" : ""}`} onClick={() => onToggleCompare(catalogPlayer)}><GitCompareArrows size={14} /><span>{isCompared ? t("cmp.added") : t("cmp.add")}</span></button>
      </div>
    </div><div className="profile-ratings"><HeroFact label="OVR" value={player.overall} status={fieldStatus(player, "overall_rating", "VERIFIED")} /><HeroFact label="POT" value={player.potential} status={fieldStatus(player, "potential", "VERIFIED")} accent /><HeroFact label={tr("AGE")} value={player.age} status={player.age === null ? "UNKNOWN" : "COMPUTED"} /><HeroFact label={tr("PACE")} value={player.pace} status={fieldStatus(player, "sprint_speed", "VERIFIED")} /></div></section>
    <div className="profile-summary-card">
      {cardStats(player).map((c) => <div className="profile-summary-item" key={c.key}>
        <small>{tr(c.long)}</small>
        <strong className={statTierClass(c.value)}>{c.value ?? "\u2014"}</strong>
      </div>)}
    </div>
    <div className="profile-metrics">
      <ProfileMetric label={tr("Contract year")} value={player.contract_year} status={fieldStatus(player, "contract_year", "UNKNOWN")} />
      <div className="profile-metric profile-metric--countdown">
        <span>{tr("Contract countdown")}</span>
        <ContractCountdown
          contractYear={player.contract_year}
          contractYearsRemaining={player.contract_years_remaining}
          status={player.contract_years_remaining_status || "UNKNOWN"}
          careerDate={activeSnapshot?.career_date}
        />
      </div>
      <ProfileMetric label={tr("Skill moves")} value={player.skill_moves} status={fieldStatus(player, "skill_moves", "UNKNOWN")} />
      <ProfileMetric label={tr("Weak foot")} value={player.weak_foot} status={fieldStatus(player, "weak_foot", "UNKNOWN")} />
      <ProfileMetric label="PlayStyles" value={playStyleEvidence(player).countVerified ? player.playstyle_count : null} status={playStyleEvidence(player).countVerified ? "VERIFIED" : "UNKNOWN"} />
      <ProfileMetric label="PlayStyle+" value={playStyleEvidence(player).plusVerified ? (player.has_playstyle_plus ? tr("Yes") : tr("No")) : null} status={playStyleEvidence(player).plusVerified ? "VERIFIED" : "UNKNOWN"} />
    </div>
    <PlayerProfilePlaystyles player={player} />
    {(player.player_roles || []).length > 0 && (
      <section className="neon-roles-strip">
        <div className="neon-posfit-head">
          <h2>{t("roles.title")}</h2>
          <span>{t("roles.note")}</span>
        </div>
        <div className="neon-roles-list">
          {(player.player_roles || []).map((r, idx) => (
            <span key={`${r.position}-${r.name}-${idx}`} className={`neon-role-chip lg ${r.tier === "++" ? "pp" : ""}`} title={tr("CZUM.role1..9 · {value} (COMPUTED)", { value: r.tier === "++" ? "Role++" : "Role+" })}>
              <b>{r.position}</b>
              <span lang="en">{r.name}</span>
              <em>{r.tier}</em>
            </span>
          ))}
        </div>
      </section>
    )}
    {positionFits.length > 0 && (
      <section className="neon-posfit-strip">
        <div className="neon-posfit-head">
          <h2>{t("posfit.title")}</h2>
          <span>{t("posfit.note")}</span>
        </div>
        <div className="neon-posfit-grid">
          {positionFits.map((fit) => (
            <div key={fit.position} className={`neon-posfit-cell ${fit.isPrimary ? "is-primary" : fit.delta > 0 ? "is-better" : ""}`} title={tr("{position}: estimated {rating} (HEURISTIC)", { position: fit.position, rating: fit.rating })}>
              <span>{fit.position}{fit.isPrimary ? " ★" : fit.isSecondary ? " ·" : ""}</span>
              <strong>{fit.rating}</strong>
              {!fit.isPrimary && fit.delta !== null && fit.delta > 0 && <em>+{fit.delta}</em>}
            </div>
          ))}
        </div>
      </section>
    )}
    <div className="profile-attribute-grid"><AttributeColumn title={tr("Physical")} fields={physical} player={player} /><AttributeColumn title={tr("Mental")} fields={mental} player={player} /><AttributeColumn title={tr("Technical")} fields={technical} player={player} /><AttributeColumn title={isGoalkeeper ? tr("Goalkeeper") : tr("Position / other")} fields={isGoalkeeper ? goalkeeper : [["preferred_position_1_label", tr("Primary position")], ["preferred_position_2_label", tr("Secondary 1")], ["preferred_position_3_label", tr("Secondary 2")], ["preferred_position_4_label", tr("Secondary 3")], ["preferred_foot", tr("Preferred foot")], ["height_cm", tr("Height")], ["weight_kg", tr("Weight")], ["birthdate", tr("Birth date")]]} player={player} /></div>
    {!player.is_preview && <RatingHistory playerId={player.player_id} context={catalogPlayer.profileContext} />}
    {!player.is_preview && catalog.length > 0 && (
      <SimilarPlayersPanel
        player={player}
        catalog={catalog}
        onOpenPlayer={onOpenPlayer}
        isWatched={isWatchedFn}
        onToggleWatchlist={onToggleWatchlistPlayer}
        isCompared={isComparedFn}
        onToggleCompare={onToggleCompare}
        estimateMarketValue={estimateMarketValue}
        formatEuroShort={formatEuroShort}
        displayPlayerName={displayPlayerName}
        presentationTeam={presentationTeam}
      />
    )}
    {(player.rating_source?.mini_update_id || estValue) && (
      <section className="profile-evidence-strip">
        <div className="profile-evidence-facts">
          {player.rating_source?.mini_update_id ? <span>OVR / POT <b>{tr("Mini {value} · {patch_date}", { value: String(player.rating_source.mini_update_id).padStart(2, "0"), patch_date: formatDate(player.rating_source.patch_date) })}</b></span> : null}
          {estValue ? <span>{tr("Estimated value")}{" "}<b title={tr("Not stored in the save; estimated from OVR, age and weekly wage.")}>{`≈ ${formatEuroShort(estValue.mid)} (${formatEuroShort(estValue.low)} – ${formatEuroShort(estValue.high)}) · HEURISTIC`}</b></span> : null}
          <span>{tr("Player ID")}{" "}<b>{player.player_id}</b></span>
        </div>
      </section>
    )}
  </div>;
}
function AttributeColumn({ title, fields, player }) { return <section className="profile-attribute-column"><h2>{title}</h2>{fields.map(([key, label]) => { const item = player.evidence?.[key]; const rawValue = playerFieldValue(player, key); const value = key === "birthdate" ? formatBirthdate(rawValue) : key === "preferred_foot" ? footLabel(rawValue) : rawValue; const status = item?.status || fieldStatus(player, key, rawValue === null || rawValue === undefined ? "UNKNOWN" : "VERIFIED"); const missing = rawValue === null || rawValue === undefined || rawValue === ""; const eff = missing ? "UNKNOWN" : status; const numeric = typeof rawValue === "number" || (!missing && /^\d+(\.\d+)?$/.test(String(rawValue))); const ratingScale = numeric && Number(rawValue) >= 0 && Number(rawValue) <= 99 && !["height_cm", "weight_kg", "birthdate"].includes(key); return <div className="profile-attribute" key={key}><span>{label}</span><strong>{missing ? "—" : value}</strong>{ratingScale && <i><em style={{ width: `${Math.max(0, Math.min(100, Number(rawValue)))}%` }} /></i>}{(eff === "HEURISTIC" || eff === "UNKNOWN") && <EvidenceMark status={eff} />}</div>; })}</section>; }
function ProfileMetric({ label, value, status }) { const missing = value === null || value === undefined || value === ""; const eff = missing ? "UNKNOWN" : status; return <div className="profile-metric"><span>{label}</span><strong>{missing ? "—" : value}</strong>{(eff === "HEURISTIC" || eff === "UNKNOWN") && <EvidenceMark status={eff} />}</div>; }
function HeroFact({ label, value, status, accent }) { return <div className={accent ? "accent" : ""}><small>{label}</small><strong>{value ?? "—"}</strong>{(value === null || value === undefined || status === "HEURISTIC") && <span>{status === "HEURISTIC" ? tr("Heuristic") : tr("Unknown")}</span>}</div>; }

function PlayStyleDiamond({ name, isPlus }) {
  const cleanName = name ? name.replace(/\+/g, "").trim() : "";
  const slug = cleanName.toLowerCase().replace(/\s+/g, "-");
  const iconData = playstyleIcons[slug]; // no stand-in: another PlayStyle's icon would be wrong
  return (
    <div className={`playstyle-diamond ${isPlus ? "plus" : "standard"}`} title={name}>
      <svg viewBox="0 0 100 100" className="diamond-frame-svg">
        <polygon
          points="50,4 96,50 50,96 4,50"
          className="diamond-outer-poly"
        />
        <polygon
          points="50,10 90,50 50,90 10,50"
          className="diamond-inner-poly"
        />
      </svg>
      {iconData && (
        <svg
          viewBox={iconData.viewBox}
          className="diamond-symbol-svg"
          dangerouslySetInnerHTML={{ __html: iconData.svg_content }}
        />
      )}
      {isPlus && <span className="diamond-plus-badge">+</span>}
    </div>
  );
}

function PlayerProfilePlaystyles({ player }) {
  const count = typeof player.playstyle_count === "number" ? player.playstyle_count : 0;
  const hasPlus = Boolean(player.has_playstyle_plus);
  const playstyles = Array.isArray(player.playstyles) ? player.playstyles : [];
  const playstylesPlus = Array.isArray(player.playstyles_plus) ? player.playstyles_plus : [];
  const totalCount = count + (hasPlus ? 1 : 0);
  const isGoalkeeper = playerPositions(player).some((position) => normalizeText(position) === "gk");

  if (totalCount === 0) {
    return (
      <section className="profile-playstyles">
        <div>
          <h2>PlayStyles</h2>
        </div>
        <div className="playstyle-empty-shelf">
          <div className="playstyle-empty-diamond">◇</div>
          <div className="playstyle-empty-info">
            <strong>{tr("No PlayStyles")}</strong>
          </div>
        </div>
      </section>
    );
  }

  const plusItems = playstylesPlus.length > 0 ? playstylesPlus : (hasPlus ? [{ slot: "?", name: null }] : []);
  const standardItems = playstyles.length > 0 ? playstyles : Array.from({ length: count }, (_, i) => ({ slot: i + 1, name: null }));

  return (
    <section className="profile-playstyles">
      <div className="playstyles-header">
        <h2>PlayStyles</h2>
      </div>
      <div className="playstyle-shelf">
        {plusItems.map((ps, idx) => {
          const rawName = ps.name || (ps.slot !== "?" ? tr("Slot {slot}", { slot: ps.slot }) : "PlayStyle+");
          const displayName = rawName.endsWith("+") ? rawName : `${rawName}+`;
          const category = ps.category || "PlayStyle+";
          const status = ps.status || (ps.name ? "VERIFIED" : "UNKNOWN");
          return (
            <div
              key={`plus-${ps.slot ?? idx}`}
              className="playstyle-item plus"
              title={tr("PlayStyle+: {rawName} ({category}) · SAVE_DERIVED ({status})", { rawName, category, status })}
            >
              <PlayStyleDiamond name={rawName} isPlus={true} />
              <div className="playstyle-caption">
                <strong lang="en">{displayName}</strong>
                <small>{category}</small>
              </div>
            </div>
          );
        })}
        {standardItems.map((ps, idx) => {
          const displayName = ps.name || (ps.slot ? tr("Slot {slot}", { slot: ps.slot }) : `PlayStyle ${idx + 1}`);
          const category = ps.category || "PlayStyle";
          const status = ps.status || (ps.name ? "VERIFIED" : "UNKNOWN");
          return (
            <div
              key={`std-${ps.slot ?? idx}`}
              className="playstyle-item standard"
              title={tr("PlayStyle: {displayName} ({category}) · SAVE_DERIVED ({status})", { displayName, category, status })}
            >
              <PlayStyleDiamond name={displayName} isPlus={false} />
              <div className="playstyle-caption">
                <strong lang="en">{displayName}</strong>
                <small>{category}</small>
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function playStyleEvidence(player) {
  const countStatus = fieldStatus(player, "playstyle_count", "UNKNOWN");
  const plusStatus = fieldStatus(player, "has_playstyle_plus", "UNKNOWN");
  const countVerified = countStatus === "VERIFIED" && Number.isInteger(player.playstyle_count) && player.playstyle_count >= 0 && player.playstyle_count <= 7;
  const plusVerified = plusStatus === "VERIFIED" && typeof player.has_playstyle_plus === "boolean";
  return { countVerified, plusVerified, hasVerifiedEvidence: countVerified || (plusVerified && player.has_playstyle_plus) };
}



function workspaceLabel(scope) { return scope?.workspace_name || scope?.branch_name || scope?.career_name || scope?.career_label || tr("Career workspace"); }
function presentationLeague(player) { return hasReferencePresentation(player) && known(player.reference_league) ? player.reference_league : player.league; }
function identityLabel(player) { return tr(IDENTITY_LABELS[player.name_resolution_kind] || (player.name_resolution_status === "VERIFIED" ? "Resolved identity" : "Name unresolved")); }
function fieldStatus(player, field, fallback) {
  const value = field === "overall_rating" ? player.overall : field === "potential" ? player.potential : field === "sprint_speed" ? player.pace : player[field];
  if (value === null || value === undefined) return "UNKNOWN";
  const verboseStatus = player.field_status?.[field];
  if (verboseStatus) return verboseStatus;
  const statusIndex = catalogStatusFieldIndex.get(field);
  const code = statusIndex === undefined ? null : player.status_codes?.[statusIndex];
  return (code && catalogStatusEncoding[code]) || fallback;
}
const ASC_FIRST_SORTS = new Set(["name", "team", "age", "position", "contract_year"]);
function sanitizeCriteria(criteria) {
  const next = {};
  for (const [key, value] of Object.entries(criteria || {})) {
    if (COMBO_KEYS.has(key) && !Array.isArray(value)) continue; // older builds stored these as free text
    next[key] = value;
  }
  return next;
}
const PRESET_LABELS = { AVAILABLE_NOW: "Available now", FREE_AGENTS: "Free agents", PRE_CONTRACT: "Pre-contract (23+)", CLAUSE_BARGAINS: "Clause bargains (HEURISTIC)", POT_RISERS: "Dynamic POT ↑", RETIRING: "Retiring soon", NEW_SEASON: "New this season", NEW: "New this snapshot", GAINED_PS_PLUS: "Gained PlayStyle+", WONDERKIDS: "Wonderkids", IMPROVED: "Improved", PACE: "Pace 85+", CHANGED_TEAM: "Changed team" };
function presetLabel(value, seasonLabel = null) {
  if (value === "NEW_SEASON" && seasonLabel) return tr("New ({seasonLabel})", { seasonLabel });
  return PRESET_LABELS[value] ? tr(PRESET_LABELS[value]) : value;
}

class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }
  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }
  componentDidCatch(error, errorInfo) {
    console.error("Scoutlas UI ErrorBoundary caught an error:", error, errorInfo);
  }
  render() {
    if (this.state.hasError) {
      return (
        <div style={{ padding: "40px", color: "#f85149", background: "#0e131b", fontFamily: "system-ui, sans-serif", minHeight: "100vh" }}>
          <h2 style={{ color: "#fff" }}>{tr("An unexpected interface error occurred")}</h2>
          <pre style={{ background: "#161b22", padding: "16px", borderRadius: "6px", overflowX: "auto", color: "#e6edf3" }}>
            {String(this.state.error?.stack || this.state.error?.message || this.state.error)}
          </pre>
          <button
            style={{ padding: "8px 16px", background: "#238636", color: "#fff", border: "none", borderRadius: "6px", cursor: "pointer", marginTop: "16px", fontWeight: "bold" }}
            onClick={() => window.location.reload()}
          >
            {tr("Reload Interface")}
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

function AppWithBoundary(props) {
  return (
    <ErrorBoundary>
      <App {...props} />
    </ErrorBoundary>
  );
}

export default AppWithBoundary;

