import { tr } from "./i18n.js";

// Scoutlas Neon — Client-side deterministic analytics
// Similarity scores are COMPUTED from verified save attributes.
// Position Fit & Clause Bargains are explicitly HEURISTIC (never save-stored facts).

const OUTFIELD_ATTRS = [
  "acceleration", "sprint_speed", "agility", "balance", "jumping", "stamina", "strength", "reactions",
  "aggression", "attacking_position", "composure", "interceptions", "defensive_awareness", "vision",
  "standing_tackle", "sliding_tackle", "ball_control", "crossing", "curve", "dribbling", "finishing",
  "free_kick_accuracy", "heading_accuracy", "long_passing", "long_shots", "penalties",
  "short_passing", "shot_power", "volleys",
];

const GK_ATTRS = [
  "gk_diving", "gk_handling", "gk_kicking", "gk_positioning", "gk_reflexes", "reactions", "sprint_speed", "acceleration",
];

// Standard EA-style position attribute weight profiles (sum = 1.00 per position)
// Used both for Position Fit (HEURISTIC) and position-weighted similarity (COMPUTED).
const POSITION_WEIGHTS = {
  GK: { gk_diving: 0.21, gk_handling: 0.21, gk_positioning: 0.21, gk_reflexes: 0.21, reactions: 0.11, gk_kicking: 0.05 },
  CB: { defensive_awareness: 0.14, standing_tackle: 0.17, sliding_tackle: 0.10, heading_accuracy: 0.10, strength: 0.10, aggression: 0.07, interceptions: 0.13, short_passing: 0.05, ball_control: 0.04, reactions: 0.05, sprint_speed: 0.02, jumping: 0.03 },
  LB: { sliding_tackle: 0.14, standing_tackle: 0.11, interceptions: 0.12, defensive_awareness: 0.08, stamina: 0.08, reactions: 0.08, crossing: 0.09, heading_accuracy: 0.04, ball_control: 0.07, short_passing: 0.07, sprint_speed: 0.07, acceleration: 0.05 },
  RB: { sliding_tackle: 0.14, standing_tackle: 0.11, interceptions: 0.12, defensive_awareness: 0.08, stamina: 0.08, reactions: 0.08, crossing: 0.09, heading_accuracy: 0.04, ball_control: 0.07, short_passing: 0.07, sprint_speed: 0.07, acceleration: 0.05 },
  CDM: { short_passing: 0.14, interceptions: 0.14, long_passing: 0.10, defensive_awareness: 0.09, standing_tackle: 0.12, ball_control: 0.10, reactions: 0.07, vision: 0.04, stamina: 0.06, strength: 0.04, aggression: 0.05, sliding_tackle: 0.05 },
  CM: { short_passing: 0.17, long_passing: 0.13, vision: 0.13, ball_control: 0.14, dribbling: 0.07, reactions: 0.08, attacking_position: 0.06, stamina: 0.06, standing_tackle: 0.05, interceptions: 0.05, long_shots: 0.04, finishing: 0.02 },
  CAM: { short_passing: 0.16, vision: 0.14, ball_control: 0.15, attacking_position: 0.09, dribbling: 0.13, finishing: 0.07, long_shots: 0.05, acceleration: 0.04, sprint_speed: 0.03, agility: 0.03, reactions: 0.07, long_passing: 0.04 },
  LM: { crossing: 0.10, dribbling: 0.15, ball_control: 0.13, short_passing: 0.11, attacking_position: 0.08, vision: 0.07, acceleration: 0.07, sprint_speed: 0.06, finishing: 0.06, stamina: 0.05, reactions: 0.07, long_passing: 0.05 },
  RM: { crossing: 0.10, dribbling: 0.15, ball_control: 0.13, short_passing: 0.11, attacking_position: 0.08, vision: 0.07, acceleration: 0.07, sprint_speed: 0.06, finishing: 0.06, stamina: 0.05, reactions: 0.07, long_passing: 0.05 },
  LW: { dribbling: 0.16, ball_control: 0.14, finishing: 0.10, attacking_position: 0.09, short_passing: 0.09, crossing: 0.09, acceleration: 0.07, sprint_speed: 0.06, vision: 0.06, reactions: 0.07, long_shots: 0.04, agility: 0.03 },
  RW: { dribbling: 0.16, ball_control: 0.14, finishing: 0.10, attacking_position: 0.09, short_passing: 0.09, crossing: 0.09, acceleration: 0.07, sprint_speed: 0.06, vision: 0.06, reactions: 0.07, long_shots: 0.04, agility: 0.03 },
  CF: { finishing: 0.11, attacking_position: 0.13, dribbling: 0.14, ball_control: 0.15, shot_power: 0.05, reactions: 0.09, short_passing: 0.09, vision: 0.08, acceleration: 0.05, sprint_speed: 0.05, long_shots: 0.04, heading_accuracy: 0.02 },
  ST: { finishing: 0.18, attacking_position: 0.13, heading_accuracy: 0.10, shot_power: 0.10, reactions: 0.08, dribbling: 0.07, ball_control: 0.10, volleys: 0.02, long_shots: 0.03, acceleration: 0.04, sprint_speed: 0.05, strength: 0.05, short_passing: 0.05 },
};

const DISPLAY_POSITIONS = ["ST", "CF", "LW", "RW", "CAM", "LM", "RM", "CM", "CDM", "LB", "RB", "CB"];

function readNum(player, key) {
  const raw = player?.[key] ?? player?.attributes?.[key]?.value;
  const n = Number(raw);
  return Number.isFinite(n) && raw !== null && raw !== undefined && raw !== "" ? n : null;
}

/**
 * Compute estimated rating across positions from the player's 34 attributes.
 * Explicitly HEURISTIC: EA's exact OVR formula includes international rep & hidden rounding.
 */
export function computePositionFits(player) {
  if (!player) return [];
  const primary = String(player.position || "").toUpperCase();
  if (primary === "GK") return [];
  const baseOvr = Number(player.overall);
  const results = [];
  for (const pos of DISPLAY_POSITIONS) {
    const weights = POSITION_WEIGHTS[pos];
    if (!weights) continue;
    let total = 0;
    let wSum = 0;
    for (const [attr, weight] of Object.entries(weights)) {
      const val = readNum(player, attr);
      if (val === null) continue;
      total += val * weight;
      wSum += weight;
    }
    if (wSum < 0.7) continue;
    const rawRating = Math.round(total / wSum);
    results.push({
      position: pos,
      rating: rawRating,
      isPrimary: pos === primary,
      isSecondary: Array.isArray(player.positions) && player.positions.includes(pos) && pos !== primary,
      delta: Number.isFinite(baseOvr) ? rawRating - baseOvr : null,
    });
  }
  return results.sort((a, b) => b.rating - a.rating || (a.isPrimary ? -1 : b.isPrimary ? 1 : 0));
}

/**
 * Find similar players in the active catalog using position-weighted attribute distance + cosine similarity.
 * Returns up to `limit` results with a COMPUTED similarity percentage (0..100).
 */
export function findSimilarPlayers(target, catalog = [], options = {}) {
  if (!target || !Array.isArray(catalog) || !catalog.length) return [];
  const {
    limit = 16,
    youngerOnly = false,
    lowerWageOnly = false,
    expiringOnly = false,
    samePosOnly = false,
    minPot = 0,
  } = options;

  const targetPos = String(target.position || "").toUpperCase();
  const isGk = targetPos === "GK";
  const attrs = isGk ? GK_ATTRS : OUTFIELD_ATTRS;
  const posWeights = POSITION_WEIGHTS[targetPos] || {};
  const weights = attrs.map((k) => 1 + (posWeights[k] || 0) * 14);
  const weightSum = weights.reduce((s, w) => s + w, 0);

  const targetVec = attrs.map((k) => readNum(target, k));
  const validIndices = [];
  for (let i = 0; i < attrs.length; i += 1) {
    if (targetVec[i] !== null) validIndices.push(i);
  }
  if (validIndices.length < 5) return [];

  const targetAge = Number(target.age);
  const targetWage = Number(target.weekly_wage);
  const targetOvr = Number(target.overall);
  const scored = [];

  for (let idx = 0; idx < catalog.length; idx += 1) {
    const p = catalog[idx];
    if (!p || p.player_id === target.player_id) continue;
    const pPos = String(p.position || "").toUpperCase();
    if (isGk ? pPos !== "GK" : pPos === "GK") continue;
    if (samePosOnly && pPos !== targetPos) continue;
    if (youngerOnly && (!Number.isFinite(Number(p.age)) || !Number.isFinite(targetAge) || Number(p.age) >= targetAge)) continue;
    if (lowerWageOnly && (!Number.isFinite(Number(p.weekly_wage)) || Number(p.weekly_wage) <= 0 || !Number.isFinite(targetWage) || Number(p.weekly_wage) >= targetWage)) continue;
    if (expiringOnly && !(p.contract_years_remaining === 0 && p.contract_years_remaining_status === "COMPUTED")) continue;
    if (minPot > 0 && (!Number.isFinite(Number(p.potential)) || Number(p.potential) < minPot)) continue;

    // Cheap OVR pre-filter when not filtering strictly for younger/cheaper prospects
    if (!youngerOnly && !lowerWageOnly && !expiringOnly && Number.isFinite(targetOvr) && Number.isFinite(Number(p.overall))) {
      if (Math.abs(Number(p.overall) - targetOvr) > 16) continue;
    }

    let weightedAbsDiff = 0;
    let usedWeight = 0;
    let dot = 0;
    let normA = 0;
    let normB = 0;

    for (let j = 0; j < validIndices.length; j += 1) {
      const i = validIndices[j];
      const a = targetVec[i];
      const b = readNum(p, attrs[i]);
      if (b === null) continue;
      const w = weights[i];
      weightedAbsDiff += Math.abs(a - b) * w;
      usedWeight += w;
      dot += w * a * b;
      normA += w * a * a;
      normB += w * b * b;
    }
    if (usedWeight < weightSum * 0.6) continue;
    const meanDiff = weightedAbsDiff / usedWeight; // ~0..30 typical
    const cosine = normA > 0 && normB > 0 ? dot / Math.sqrt(normA * normB) : 0;
    // Blend magnitude proximity (65%) and shape cosine (35%)
    const distScore = Math.max(0, 1 - meanDiff / 24);
    const shapeScore = Math.max(0, (cosine - 0.90) / 0.10);
    const similarity = Math.round(Math.max(0, Math.min(99, (distScore * 0.68 + shapeScore * 0.32) * 100)));
    if (similarity < 45) continue;
    scored.push({ player: p, similarity, meanDiff: Number(meanDiff.toFixed(1)) });
  }

  scored.sort((a, b) => b.similarity - a.similarity || a.meanDiff - b.meanDiff || (Number(b.player.potential) || 0) - (Number(a.player.potential) || 0));
  return scored.slice(0, limit);
}

const SPECIAL_POOL_IDS = new Set([111591, 131367, 112263]);

export function isPreContractEligible(player, managedClubId = null) {
  if (!player) return false;
  if (player.contract_years_remaining !== 0 || player.contract_years_remaining_status !== "COMPUTED") return false;
  const age = Number(player.age);
  if (!Number.isFinite(age) || age < 23) return false;
  if (SPECIAL_POOL_IDS.has(player.team_id)) return false;
  if (managedClubId != null && String(player.team_id) === String(managedClubId)) return false;
  return true;
}

export function isClauseBargain(player, estimateMarketValue) {
  const clause = Number(player?.release_clause);
  if (!Number.isFinite(clause) || clause <= 0) return false;
  const est = estimateMarketValue(player);
  if (!est || !Number.isFinite(est.mid) || est.mid <= 0) return false;
  return clause <= est.mid * 1.18;
}

export function formatWatchlistMarkdown(rows, estimateMarketValue, formatEuroShort) {
  const header = `| ${[tr("Player"), tr("Pos"), tr("Age"), "OVR", "POT", tr("Club"), tr("Contract"), tr("Wage"), tr("Est. value"), tr("Clause"), tr("Tag"), tr("Note")].join(" | ")} |`;
  const sep = "| --- | --- | ---: | ---: | ---: | --- | --- | ---: | ---: | ---: | --- | --- |";
  const body = rows.map((r) => {
    const est = estimateMarketValue(r);
    const estStr = est ? `~${formatEuroShort(est.mid)}` : "-";
    const wageStr = Number(r.weekly_wage) > 0 ? formatEuroShort(Number(r.weekly_wage)) : "-";
    const clauseStr = Number(r.release_clause) > 0 ? formatEuroShort(Number(r.release_clause)) : "-";
    const esc = (v) => String(v ?? "-").replace(/\|/g, "/").replace(/\r?\n/g, " ");
    return `| ${esc(r.display_name)} | ${esc(r.position)} | ${esc(r.age)} | ${esc(r.overall)} | ${esc(r.potential)} | ${esc(r.team)} | ${esc(r.contract_year || "-")} | ${wageStr} | ${estStr} | ${clauseStr} | ${esc(r.priority || "-")} | ${esc(r.note || "-")} |`;
  });
  return [header, sep, ...body].join("\n");
}

export function downloadCsv(filename, rows, columns) {
  const escapeCell = (value) => {
    const s = value === null || value === undefined ? "" : String(value);
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const lines = [
    columns.map((c) => escapeCell(c.label)).join(","),
    ...rows.map((row) => columns.map((c) => escapeCell(c.get(row))).join(",")),
  ];
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}
