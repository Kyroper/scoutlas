// Player, team, value and snapshot formatting shared by several screens. No components and no state.
import { activeLocale, tr } from "./i18n.js";

const GK_CARD = [["gk_diving", "DIV", "DIVING (DIV)"], ["gk_handling", "HAN", "HANDLING (HAN)"], ["gk_kicking", "KIC", "KICKING (KIC)"], ["gk_reflexes", "REF", "REFLEXES (REF)"], ["spd", "SPD", "SPEED (SPD)"], ["gk_positioning", "POS", "POSITIONING (POS)"]];

const OUTFIELD_CARD = [["pac", "PAC", "PACE (PAC)"], ["sho", "SHO", "SHOOTING (SHO)"], ["pas", "PAS", "PASSING (PAS)"], ["dri", "DRI", "DRIBBLING (DRI)"], ["def", "DEF", "DEFENDING (DEF)"], ["phy", "PHY", "PHYSICALITY (PHY)"]];

// GK cards use DIV/HAN/KIC/REF/SPD/POS: the first five equal the GK attributes, SPD uses the exact pace formula.
function isGoalkeeperPlayer(p) {
  return String(p?.position || p?.preferred_position_1_label || "").toUpperCase() === "GK";
}

export function cardStats(p) {
  const clamp = (v) => (Number.isFinite(Number(v)) && v !== null && v !== "" ? Math.min(99, Math.max(1, Math.round(Number(v)))) : null);
  if (isGoalkeeperPlayer(p)) {
    const sprint = Number(p.sprint_speed ?? p.pace ?? NaN);
    const accel = Number(p.acceleration ?? sprint);
    const spd = Number.isFinite(sprint) ? Math.round(sprint * 0.55 + accel * 0.45) : null;
    return GK_CARD.map(([key, short, long]) => ({ key, short, long, value: key === "spd" ? clamp(spd) : clamp(p[key]) }));
  }
  return OUTFIELD_CARD.map(([key, short, long]) => ({ key, short, long, value: clamp(p[key]) }));
}

export const POSITIONS = ["GK", "RB", "LB", "CB", "CDM", "CM", "CAM", "RM", "LM", "RW", "LW", "CF", "ST"];

export function normalizeText(value) {
  return String(value || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLocaleLowerCase("en").replace(/ı/g, "i").replace(/[^a-z0-9]+/g, " ").trim();
}

export function getFlagClass(iso, name) {
  if (name === "England") return "fi fi-gb-eng";
  if (name === "Scotland") return "fi fi-gb-sct";
  if (name === "Wales") return "fi fi-gb-wls";
  if (name === "Northern Ireland") return "fi fi-gb-nir";
  if (!iso || typeof iso !== "string" || iso.trim().length !== 2) return null;
  const upper = iso.trim().toUpperCase();
  if (upper === "XK") return "fi fi-xk";
  if (upper === "AN") return "fi fi-cw";
  if (!/^[A-Z]{2}$/.test(upper)) return null;
  return `fi fi-${upper.toLowerCase()}`;
}

export function playerPositions(player) {
  const secondaryPositions = Array.isArray(player.positions) ? player.positions : [];
  const resolved = [
    player.position,
    player.preferred_position_1_label,
    player.preferred_position_2_label,
    player.preferred_position_3_label,
    player.preferred_position_4_label,
    ...secondaryPositions,
  ].filter(known);
  return [...new Set(resolved.map((position) => String(position).toUpperCase().trim()))];
}

// Estimated market value (HEURISTIC v2.1). Calibrated on 152 live FC 27 in-game readings spanning
// €15K–€409M (OVR 49–93, Age 15–43, Wage €456–€4.83M/w, incl. academy prospects, GKs, veterans & stars).
// Median APE: 14.0% across all 152 players (76% within ±25%); 12.3% on the legacy 72-player domain.
const VALUE_MODEL = { minOvr: 45, maxOvr: 99, minAge: 15, maxAge: 45, minWage: 400, maxWage: 6_000_000, band: 1.25 };

const VALUE_DEF_POS = new Set(["CB", "LB", "RB", "LWB", "RWB", "CDM"]);

const LN_200K = Math.log(200_000);

export function estimateMarketValue(player) {
  const ovr = Number(player?.overall), age = Number(player?.age), wage = Number(player?.weekly_wage);
  if (![ovr, age, wage].every(Number.isFinite)) return null;
  if (ovr < VALUE_MODEL.minOvr || ovr > VALUE_MODEL.maxOvr || age < VALUE_MODEL.minAge || age > VALUE_MODEL.maxAge || wage < VALUE_MODEL.minWage || wage > VALUE_MODEL.maxWage) return null;
  const potRaw = Number(player?.potential);
  const pot = Number.isFinite(potRaw) && potRaw >= ovr ? potRaw : ovr;
  const pos = String(player?.position || "").toUpperCase();
  const isGk = pos === "GK" ? 1 : 0;
  const isDef = VALUE_DEF_POS.has(pos) ? 1 : 0;
  const logW = Math.log(Math.max(450, wage));
  const logW200 = Math.max(0, logW - LN_200K);
  const youthPot = Math.max(0, pot - Math.max(ovr, 78)) * Math.max(0, Math.min(1, (24 - age) / 6));
  const logValue =
    3.667909
    + 0.086073 * ovr
    - 0.007401 * Math.max(0, ovr - 65)
    + 0.032821 * Math.max(0, ovr - 75)
    - 0.026602 * Math.max(0, ovr - 85)
    - 0.033901 * Math.max(0, 21 - age)
    - 0.154281 * Math.max(0, Math.min(age, 26) - 21)
    - 0.247965 * Math.max(0, Math.min(age, 30) - 26)
    - 0.213151 * Math.max(0, Math.min(age, 35) - 30)
    - 0.082961 * Math.max(0, age - 35)
    + 0.057978 * youthPot
    + 0.099981 * isGk
    + 0.044371 * isDef
    + 0.635860 * logW
    - 0.375964 * logW200;
  let mid = Math.exp(logValue);
  // Scale down cleanly for WOMEN scope per EA player_women_values.ini (~0.85% of men's scale)
  if (String(player?.gender_scope || "").toUpperCase() === "WOMEN") {
    mid *= 0.0085;
  }
  return { mid, low: mid / VALUE_MODEL.band, high: mid * VALUE_MODEL.band };
}

export function formatEuroShort(value) {
  if (value >= 1e6) return `\u20ac${(value / 1e6).toFixed(value >= 1e7 ? 0 : 1)}M`;
  if (value >= 1e4) return `\u20ac${Math.round(value / 1e3)}K`;
  if (value >= 1e3) return `\u20ac${(value / 1e3).toFixed(1).replace(/\.0$/, "")}K`;
  return `\u20ac${Math.round(value)}`;
}

export function displayPlayerName(player) { return player.display_name || player.name || tr("Player {value}", { value: player.player_id ?? "?" }); }

// Free-agent pools keep their English name in the data, because filters and saved views compare against it.
const POOL_TEAM_NAMES = new Set(["Free agents", "Free agents (women)"]);

export function teamDisplayName(name) { return POOL_TEAM_NAMES.has(name) ? tr(name) : name; }

export function teamLabel(player) { return known(player.team) ? teamDisplayName(player.team) : tr("Team not resolved"); }

export function hasReferencePresentation(player) { return player?.reference_profile === "FC27_REFERENCE" && known(player.reference_team); }

export function presentationTeam(player) { return hasReferencePresentation(player) ? player.reference_team : teamLabel(player); }

export function known(value) { return value !== null && value !== undefined && String(value).trim() !== "" && String(value).toUpperCase() !== "UNKNOWN"; }

export function valueOrDash(value) { return value === null || value === undefined ? "—" : value; }

export function initials(value) { return String(value || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join("").toUpperCase(); }

export function compareNullable(left, right) {
  if (left === right) return 0;
  if (left === null || left === undefined || left === "") return 1;
  if (right === null || right === undefined || right === "") return -1;
  if (typeof left === "number" && typeof right === "number") {
    return left < right ? -1 : (left > right ? 1 : 0);
  }
  const leftStr = String(left);
  const rightStr = String(right);
  return leftStr < rightStr ? -1 : (leftStr > rightStr ? 1 : 0);
}

export function formatDate(value) {
  if (!value || value === "UNKNOWN" || typeof value !== "string") return tr("Date not available");
  try {
    const d = new Date(value.includes("T") ? value : `${value}T12:00:00Z`);
    if (isNaN(d.getTime())) return tr("Date not available");
    return new Intl.DateTimeFormat(activeLocale(), { day: "2-digit", month: "short", year: "numeric" }).format(d);
  } catch {
    return tr("Date not available");
  }
}

/** The API labels snapshots "Snapshot 05"; show that in the interface language. */
const GENDER_SCOPE_LABELS = { MEN: "Men", WOMEN: "Women", ALL_GENDERS: "All genders" };

export function genderScopeLabel(scope) { return tr(GENDER_SCOPE_LABELS[scope] || "Unknown"); }

export function snapshotName(snapshot) {
  const number = /^Snapshot (\d+)$/.exec(snapshot?.label || "")?.[1];
  return number ? tr("Snapshot {value}", { value: number }) : snapshot?.label;
}

export function snapshotDateLabel(snapshot) { return formatDate(snapshot?.career_date); }
