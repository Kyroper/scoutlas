import { activeLocale, tr } from "./i18n.js";
// Scoutlas Heuristic Regen, Pre-gen & Generated Wonderkid Detection Engine (FC27-calibrated)
// All parent-player links are explicitly labelled HEURISTIC (never VERIFIED).

export const CANDIDATE_DISCLAIMER =
  "Heuristic parent link — EA FC saves do not store an explicit parent player_id pointer.";

// Team-linked real players of the user's own game at career start (POT >= 78, non-Icon), read by the local
// server. Any of them absent from the current save has retired / exited the DB, allowing regen matching even
// without a prior snapshot. Empty until the game's names have been read.
let STAR_BASELINE = [];
export async function loadStarBaseline() {
  if (STAR_BASELINE.length) return STAR_BASELINE.length;
  try {
    const response = await fetch("/api/regen-baseline");
    if (response.ok) STAR_BASELINE = (await response.json()).players || [];
  } catch { /* regen parents are then suggested from snapshot differences only */ }
  return STAR_BASELINE.length;
}

export const REGEN_POT_MIN_DELTA = -2;
export const REGEN_POT_MAX_DELTA = 4;   // Empirical FC27: 88% of true regens are +1; dynamic POT up to +3/+4
export const PREGEN_POT_MIN_DELTA = -4;
export const PREGEN_POT_MAX_DELTA = 10; // Empirical FC27 (539 real pre-gens): spans -4 to +8 (rare +9/+10)
const MIN_CANDIDATE_POT = 80;
const MIN_PREGEN_PARENT_POT = 75;
const MIN_UNMATCHED_WONDERKID_POT = 83;

function genderOf(player) {
  const value = player?.gender_scope || player?.gender || "UNKNOWN";
  return value === "MEN" || value === "WOMEN" ? value : "UNKNOWN";
}

function gendersCompatible(left, right) {
  const a = genderOf(left);
  const b = genderOf(right);
  return a === b || a === "UNKNOWN" || b === "UNKNOWN";
}

function utcDate(month, day, year) { return new Date(Date.UTC(Number(year), Number(month) - 1, Number(day))); }
export function formatBirthdate(value) {
  if (!value || value === "UNKNOWN" || value === "null") return tr("Birth date unknown");
  const str = String(value).trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(str);
  if (!match) return str;
  const [, year, month, day] = match;
  return utcDate(month, day, year).toLocaleDateString(activeLocale(), { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" });
}

export function extractMonthDay(value) {
  if (!value) return null;
  const str = String(value).trim();
  const match = /^\d{4}-(\d{2})-(\d{2})$/.exec(str);
  if (!match) return null;
  return `${match[1]}-${match[2]}`;
}

export function formatMonthDayLabel(monthDayStr) {
  if (!monthDayStr) return tr("Unknown");
  const [month, day] = monthDayStr.split("-");
  return utcDate(month, day, 2000).toLocaleDateString(activeLocale(), { day: "numeric", month: "long", timeZone: "UTC" });
}

function getPlayerPositions(player) {
  if (player.preferred_positions && Array.isArray(player.preferred_positions)) {
    const clean = player.preferred_positions.filter(Boolean);
    if (clean.length) return clean;
  }
  if (player.positions && Array.isArray(player.positions)) {
    const clean = player.positions.filter(Boolean);
    if (clean.length) return clean;
  }
  const list = [];
  const posKeys = [
    "preferred_position_1_label",
    "preferred_position_2_label",
    "preferred_position_3_label",
    "preferred_position_4_label",
  ];
  for (const k of posKeys) {
    const val = player[k] || player.attributes?.[k]?.value;
    if (val && val !== "UNKNOWN" && val !== "null" && !list.includes(val)) {
      list.push(val);
    }
  }
  if (!list.length && player.position && player.position !== "UNKNOWN") {
    list.push(player.position);
  }
  return list;
}

function getPlayerNationalityId(player) {
  return player.nationality_id ?? player.attributes?.nationality_id?.value ?? null;
}

function getPlayerNationalityKey(player) {
  const id = getPlayerNationalityId(player);
  if (id !== null && id !== undefined && id !== "") return `id:${id}`;
  const nm = player.nationality_name || player.nationality;
  return nm ? `nm:${String(nm).trim().toLowerCase()}` : null;
}

function isFreeAgentPlayer(player) {
  return (
    player.free_agent === true ||
    player.team_id === 111591 ||
    player.team_id === 131367 ||
    String(player.roster_type || "").toUpperCase() === "FREE_AGENT"
  );
}

function sameLeague(a, b) {
  if (a.league_id != null && b.league_id != null && Number(a.league_id) === Number(b.league_id)) return true;
  if (a.league && b.league && String(a.league).trim().toLowerCase() === String(b.league).trim().toLowerCase()) return true;
  return false;
}

function sameClub(a, b) {
  const aTid = a.team_id ?? a.club_id ?? null;
  const bTid = b.team_id ?? b.club_id ?? null;
  if (aTid && bTid && Number(aTid) === Number(bTid)) return true;
  const aName = a.team || a.current_team || a.current_team_name || "";
  const bName = b.team || b.current_team || b.current_team_name || "";
  return Boolean(aName && bName && aName.trim().toLowerCase() === bName.trim().toLowerCase());
}

export function detectCandidates(players = [], diffEvents = []) {
  if (!players || !players.length) return [];

  const realPlayers = [];
  const generatedPlayers = [];

  for (const p of players) {
    if (p.player_id <= 280000) {
      realPlayers.push(p);
    } else {
      generatedPlayers.push(p);
    }
  }
  if (!generatedPlayers.length) return [];

  // 1. Index active real players (POT >= 75) by (natKey, MM-DD, primaryPos) for same-club Pre-gen detection
  const activeRealByKey = new Map();
  for (const r of realPlayers) {
    const rPot = typeof r.potential === "number" ? r.potential : 0;
    if (rPot < MIN_PREGEN_PARENT_POT) continue;
    const natKey = getPlayerNationalityKey(r);
    const md = extractMonthDay(r.birthdate);
    const rPos = getPlayerPositions(r);
    if (!natKey || !md || !rPos.length) continue;
    const key = `${natKey}|${md}|${rPos[0]}`;
    if (!activeRealByKey.has(key)) activeRealByKey.set(key, []);
    activeRealByKey.get(key).push(r);
  }

  // 2. Build retired-player lookup by (natKey, MM-DD, primaryPos) from snapshot diffs + FC27 reference baseline
  const activeIds = new Set(players.map((p) => p.player_id));
  const retiredByKey = new Map();
  const addRetiredTarget = (target) => {
    const natKey = getPlayerNationalityKey(target);
    const md = extractMonthDay(target.birthdate);
    const tPos = getPlayerPositions(target);
    if (!natKey || !md || !tPos.length) return;
    const key = `${natKey}|${md}|${tPos[0]}`;
    if (!retiredByKey.has(key)) retiredByKey.set(key, []);
    if (!retiredByKey.get(key).some((item) => item.player_id === target.player_id)) {
      retiredByKey.get(key).push(target);
    }
  };

  for (const event of diffEvents || []) {
    if (event?.kind !== "DISAPPEARED" || event.player_id == null || event.player_id > 280000) continue;
    const targetPot = typeof event.potential === "number" ? event.potential : 0;
    if (targetPot < 76) continue;
    addRetiredTarget({
      player_id: event.player_id,
      display_name: event.display_name || event.name || tr("Player {value}", { value: event.player_id }),
      nationality_id: event.nationality_id ?? null,
      nationality_name: event.nationality_name || event.nationality || tr("Unknown"),
      birthdate: event.birthdate || null,
      preferred_positions: event.preferred_positions || event.positions || [],
      overall: event.overall ?? null,
      potential: targetPot,
      team: event.current_team || event.team || null,
      team_id: event.team_id ?? null,
      league: event.league || null,
      league_id: event.league_id ?? null,
      gender: event.gender || event.gender_scope || "UNKNOWN",
      from_snapshot_diff: true,
    });
  }

  for (const star of STAR_BASELINE) {
    if (activeIds.has(star.player_id) || (star.potential || 0) < 78) continue;
    addRetiredTarget(star);
  }

  const candidates = [];

  for (const gen of generatedPlayers) {
    const gPot = typeof gen.potential === "number" ? gen.potential : 0;
    if (gPot < MIN_CANDIDATE_POT) continue;

    const gNatKey = getPlayerNationalityKey(gen);
    const gNatId = getPlayerNationalityId(gen);
    const gMd = extractMonthDay(gen.birthdate);
    const gPositions = getPlayerPositions(gen);
    const gAge = typeof gen.age === "number" ? gen.age : null;
    const gTeamName = gen.team || gen.current_team || gen.current_team_name || "";
    const gFreeAgent = isFreeAgentPlayer(gen);

    if (!gNatKey || !gMd || !gPositions.length) continue;
    const lookupKey = `${gNatKey}|${gMd}|${gPositions[0]}`;

    // A. Best REGEN match (retired player with exact nat + MM-DD + primary position + FC27 dPOT window)
    let bestRegen = null;
    for (const target of retiredByKey.get(lookupKey) || []) {
      if (!gendersCompatible(gen, target)) continue;
      const tPot = typeof target.potential === "number" ? target.potential : 0;
      const potDelta = gPot - tPot;
      if (potDelta < REGEN_POT_MIN_DELTA || potDelta > REGEN_POT_MAX_DELTA) continue;

      const tPositions = getPlayerPositions(target);
      const isExactAllPositions =
        gPositions.length === tPositions.length &&
        gPositions.every((pos, i) => pos === tPositions[i]);
      const isSameLg = !gFreeAgent && sameLeague(gen, target);
      const isTypicalBoost = potDelta === 1 || potDelta === 0 || potDelta === 2;

      const score =
        (potDelta === 1 ? 40 : isTypicalBoost ? 28 : 12) +
        (isSameLg ? 25 : gFreeAgent ? 15 : 0) +
        (isExactAllPositions ? 15 : 0) +
        (target.from_snapshot_diff ? 10 : 0) +
        tPot * 0.2;

      if (!bestRegen || score > bestRegen.score) {
        bestRegen = { target, potDelta, tPositions, isExactAllPositions, isSameLg, isTypicalBoost, score };
      }
    }

    if (bestRegen) {
      const { target, potDelta, tPositions, isExactAllPositions, isSameLg, isTypicalBoost } = bestRegen;
      const confidence = (isTypicalBoost || isSameLg || isExactAllPositions) ? "HIGH HEURISTIC" : "MEDIUM HEURISTIC";
      const spawnDetail = isSameLg
        ? tr("Spawned in retired star's league ({value})", { value: gen.league || target.league })
        : gFreeAgent
        ? tr("Spawned as Free Agent (classic expiring-contract retirement rule)")
        : `${gTeamName || tr("Unknown club")}${gen.league ? ` · ${gen.league}` : ""}`;

      candidates.push({
        candidate_id: `regen_${gen.player_id}_${target.player_id}`,
        candidate_type: "REGEN_CANDIDATE",
        confidence,
        score: bestRegen.score,
        player: gen,
        target_player: target,
        pot_delta: potDelta,
        is_exact_positions: isExactAllPositions,
        is_same_club: false,
        is_same_league: isSameLg,
        matched_criteria: [
          {
            field: tr("Nationality"),
            detail: `${gen.nationality_name || gen.nationality || target.nationality_name}${gNatId ? ` (ID ${gNatId})` : ""}`,
            status: "VERIFIED",
          },
          {
            field: tr("Birth day & month"),
            detail: tr("{gMd} (100% exact match)", { gMd: formatMonthDayLabel(gMd) }),
            status: "VERIFIED",
          },
          {
            field: tr("Primary position"),
            detail: isExactAllPositions
              ? tr("Exact match: {value}", { value: gPositions.join(", ") })
              : tr("{value} exact (Candidate: {value2} vs Retired: {value3})", { value: gPositions[0], value2: gPositions.join(", "), value3: tPositions.join(", ") }),
            status: "VERIFIED",
          },
          {
            field: tr("Potential inheritance"),
            detail: tr("Retired {potential} POT → Regen {gPot} POT ({value}{value2})", { potential: target.potential, gPot, value: potDelta >= 0 ? `+${potDelta}` : potDelta, value2: potDelta === 1 ? tr(" · classic FC27 +1") : "" }),
            status: "COMPUTED",
          },
          {
            field: tr("Spawn context"),
            detail: spawnDetail,
            status: isSameLg || gFreeAgent ? "VERIFIED" : "COMPUTED",
          },
          {
            field: tr("Generated ID"),
            detail: `ID ${gen.player_id}${gAge ? tr(" · Age {gAge}", { gAge }) : ""}`,
            status: "VERIFIED",
          },
        ],
        unmatched_randomized_fields: ["preferred_foot", "height_cm", "weight_kg", "skill_moves", "weak_foot", "display_name"],
        disclaimer: tr(CANDIDATE_DISCLAIMER),
      });
      continue; // Already matched as a Regen
    }

    // B. Best PRE-GEN match (active real player at SAME CLUB or gen's previous club + exact nat/MM-DD/primary pos)
    let bestPregen = null;
    for (const target of activeRealByKey.get(lookupKey) || []) {
      if (target.player_id === gen.player_id || !gendersCompatible(gen, target)) continue;
      const isSame = sameClub(gen, target);
      const isPrevClubMatch = Boolean(
        !isSame &&
        gen.previous_club_id &&
        target.team_id &&
        Number(gen.previous_club_id) === Number(target.team_id)
      );
      // Empirical FC27 rule: 100% of true Pre-gens spawn at the parent's exact club.
      // Reject unrelated clubs so random birthday coincidences never pollute the radar.
      if (!isSame && !isPrevClubMatch) continue;

      const tPot = typeof target.potential === "number" ? target.potential : 0;
      const potDelta = gPot - tPot;
      if (potDelta < PREGEN_POT_MIN_DELTA || potDelta > PREGEN_POT_MAX_DELTA) continue;

      const tPositions = getPlayerPositions(target);
      const isExactAllPositions =
        gPositions.length === tPositions.length &&
        gPositions.every((pos, i) => pos === tPositions[i]);

      const score =
        (isSame ? 50 : 28) +
        (isExactAllPositions ? 18 : 8) +
        (potDelta >= -2 && potDelta <= 8 ? 16 : 6) +
        gPot * 0.25;

      if (!bestPregen || score > bestPregen.score) {
        bestPregen = { target, potDelta, tPositions, isExactAllPositions, isSame, isPrevClubMatch, score };
      }
    }

    if (bestPregen) {
      const { target, potDelta, tPositions, isExactAllPositions, isSame } = bestPregen;
      const confidence = isSame && (potDelta >= -2 && potDelta <= 8) ? "HIGH HEURISTIC" : "MEDIUM HEURISTIC";
      const tTeamName = target.team || target.current_team || target.current_team_name || "";

      candidates.push({
        candidate_id: `pregen_${gen.player_id}_${target.player_id}`,
        candidate_type: "PREGEN_CANDIDATE",
        confidence,
        score: bestPregen.score,
        player: gen,
        target_player: target,
        pot_delta: potDelta,
        is_exact_positions: isExactAllPositions,
        is_same_club: isSame,
        matched_criteria: [
          {
            field: tr("Club spawn link"),
            detail: isSame
              ? tr("Exact same club ({value})", { value: gTeamName || tTeamName || tr("Same Club") })
              : tr("Previous club match (spawned at {value}, now @ {value2})", { value: tTeamName || tr("parent club"), value2: gTeamName || tr("new club") }),
            status: isSame ? "VERIFIED" : "HEURISTIC",
          },
          {
            field: tr("Nationality"),
            detail: `${gen.nationality_name || gen.nationality}${gNatId ? ` (ID ${gNatId})` : ""}`,
            status: "VERIFIED",
          },
          {
            field: tr("Birth day & month"),
            detail: tr("{gMd} (100% exact match)", { gMd: formatMonthDayLabel(gMd) }),
            status: "VERIFIED",
          },
          {
            field: tr("Primary position"),
            detail: isExactAllPositions
              ? tr("Exact match: {value}", { value: gPositions.join(", ") })
              : tr("{value} exact (Pre-gen: {value2} vs Active: {value3})", { value: gPositions[0], value2: gPositions.join(", "), value3: tPositions.join(", ") }),
            status: "VERIFIED",
          },
          {
            field: tr("Potential progression"),
            detail: tr("Active {potential} POT → Pre-gen {gPot} POT ({value})", { potential: target.potential, gPot, value: potDelta >= 0 ? `+${potDelta}` : potDelta }),
            status: "COMPUTED",
          },
          {
            field: tr("Generated ID"),
            detail: `ID ${gen.player_id}${gAge ? tr(" · Age {gAge}", { gAge }) : ""}`,
            status: "VERIFIED",
          },
        ],
        unmatched_randomized_fields: ["preferred_foot", "height_cm", "weight_kg", "skill_moves", "weak_foot", "display_name"],
        disclaimer: tr(CANDIDATE_DISCLAIMER),
      });
      continue;
    }

    // C. Elite Unmatched Generated Wonderkid (ID > 280k, Age <= 22, POT >= 83 — e.g. youth intake / boosted regen)
    if (gPot >= MIN_UNMATCHED_WONDERKID_POT && (gAge === null || gAge <= 22)) {
      candidates.push({
        candidate_id: `gen_${gen.player_id}`,
        candidate_type: "GENERATED_WONDERKID",
        confidence: "VERIFIED GENERATED",
        score: gPot * 0.5,
        player: gen,
        target_player: null,
        pot_delta: null,
        is_exact_positions: false,
        is_same_club: false,
        matched_criteria: [
          {
            field: tr("Generated ID"),
            detail: tr("ID {player_id} (non-real career-generated player)", { player_id: gen.player_id }),
            status: "VERIFIED",
          },
          {
            field: tr("Potential & Age"),
            detail: `POT ${gPot} · OVR ${gen.overall ?? "—"}${gAge ? tr(" · Age {gAge}", { gAge }) : ""}`,
            status: "VERIFIED",
          },
          {
            field: tr("Parent status"),
            detail: tr("No retired star or same-club pre-gen parent matched — likely youth intake, free-agent gen, or boosted lower-POT regen."),
            status: "UNKNOWN",
          },
        ],
        unmatched_randomized_fields: [],
        disclaimer: tr("Confirmed career-generated player (ID > 280,000); parent link is unknown."),
      });
    }
  }

  // Sort: matched Regens & Pre-gens first (HIGH > MEDIUM > POT DESC), then unmatched Elite Generated by POT DESC
  const typeRank = (t) => (t === "REGEN_CANDIDATE" ? 0 : t === "PREGEN_CANDIDATE" ? 1 : 2);
  candidates.sort((a, b) => {
    const aMatched = a.candidate_type !== "GENERATED_WONDERKID" ? 0 : 1;
    const bMatched = b.candidate_type !== "GENERATED_WONDERKID" ? 0 : 1;
    if (aMatched !== bMatched) return aMatched - bMatched;
    const confA = a.confidence === "HIGH HEURISTIC" ? 2 : 1;
    const confB = b.confidence === "HIGH HEURISTIC" ? 2 : 1;
    if (confA !== confB) return confB - confA;
    const potDiff = (b.player?.potential || 0) - (a.player?.potential || 0);
    if (potDiff !== 0) return potDiff;
    const ovrDiff = (b.player?.overall || 0) - (a.player?.overall || 0);
    if (ovrDiff !== 0) return ovrDiff;
    return typeRank(a.candidate_type) - typeRank(b.candidate_type);
  });

  return candidates;
}
