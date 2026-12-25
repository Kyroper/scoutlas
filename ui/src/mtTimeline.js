import { activeLocale, tr } from "./i18n.js";
// Pure data model for My Team > Timeline. No React, no network: built only from the bootstrap payload
// (transfer_history, roster_history, snapshots), so every figure can be traced to stored save data.

export const GENERATED_ID_MIN = 280000; // regens / pre-gens / academy intake live above this id
const FREE_AGENT_POOL_IDS = new Set([111591]);
const SENIOR_EXCLUDED = new Set(["YOUTH_SQUAD", "SCOUTED"]);
const KIND_ORDER = { ARRIVAL: 0, PROMOTION: 1, DEPARTURE: 2 };

export function parseDay(value) {
  if (!value) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value));
  if (!match) return null;
  return Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
}

export function formatDay(value) {
  const ms = parseDay(value);
  if (ms === null) return tr("Date unknown");
  return new Date(ms).toLocaleDateString(activeLocale(), { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
}

export function ageAt(birthdate, onDate) {
  const born = parseDay(birthdate); const at = parseDay(onDate);
  if (born === null || at === null) return null;
  const b = new Date(born); const a = new Date(at);
  let age = a.getUTCFullYear() - b.getUTCFullYear();
  if (a.getUTCMonth() < b.getUTCMonth() || (a.getUTCMonth() === b.getUTCMonth() && a.getUTCDate() < b.getUTCDate())) age -= 1;
  return age >= 0 && age < 70 ? age : null;
}

function describeEvent(event, entry) {
  const pid = event.player_id;
  const generated = Number(pid) >= GENERATED_ID_MIN;
  const type = event.event_type;
  const base = { eventId: event.event_id, playerId: pid, snapshotId: event.snapshot_id, date: event.career_date, provenance: event.source_provenance || null };
  if (type === "TRANSFER_IN") return { ...base, kind: "ARRIVAL", sub: tr("SIGNED"), label: tr("Signed"), from: event.source_club_name || null, to: event.target_club_name || null };
  if (type === "FREE_SIGNING") {
    if (generated) return { ...base, kind: "PROMOTION", sub: tr("INTAKE"), label: tr("Academy intake"), from: tr("Generated player"), to: event.target_club_name || null };
    return { ...base, kind: "ARRIVAL", sub: tr("FREE"), label: tr("Joined"), from: tr("Previous club unknown"), to: event.target_club_name || null };
  }
  if (type === "YOUTH_PROMOTION") return { ...base, kind: "PROMOTION", sub: tr("PROMOTED"), label: tr("Promoted"), from: tr("Youth Academy"), to: event.target_club_name || null };
  if (type === "TRANSFER_OUT") {
    const released = FREE_AGENT_POOL_IDS.has(Number(event.target_club_id));
    return { ...base, kind: "DEPARTURE", sub: released ? tr("RELEASED") : tr("SOLD"), label: released ? tr("Left as free agent") : tr("Left"), from: event.source_club_name || null, to: released ? tr("Free agents") : (event.target_club_name || null) };
  }
  return null;
}

export function buildTimeline({ events = [], rosterHistory = [], snapshots = [] }) {
  const ordered = [...snapshots].sort((a, b) => a.snapshot_id - b.snapshot_id);
  const prevOf = new Map(); const byId = new Map();
  ordered.forEach((snap, index) => { byId.set(snap.snapshot_id, snap); prevOf.set(snap.snapshot_id, index ? ordered[index - 1] : null); });

  const rosterByPid = new Map();
  for (const entry of rosterHistory) {
    const current = rosterByPid.get(entry.player_id);
    if (!current || Number(entry.roster_entry_id) > Number(current.roster_entry_id)) rosterByPid.set(entry.player_id, entry);
  }

  const items = []; const eventPlayers = new Set();
  for (const event of events) {
    const item = describeEvent(event, rosterByPid.get(event.player_id));
    if (!item) continue;
    const entry = rosterByPid.get(event.player_id);
    item.name = entry?.display_name || tr("Player {value}", { value: event.player_id });
    item.position = entry?.last_known_position && !["RES", "SUB", "—"].includes(entry.last_known_position) ? entry.last_known_position : null;
    item.ovr = Number.isFinite(Number(entry?.last_known_overall)) ? Number(entry.last_known_overall) : null;
    item.pot = Number.isFinite(Number(entry?.last_known_potential)) ? Number(entry.last_known_potential) : null;
    item.age = ageAt(entry?.birthdate, event.career_date);
    item.status = entry?.status || null;
    eventPlayers.add(`${event.snapshot_id}:${event.player_id}`);
    items.push(item);
  }

  // Players that vanished from the club without a recorded transfer (contract ended, left the pool).
  for (const entry of rosterByPid.values()) {
    if (!["NOT_VISIBLE"].includes(entry.status)) continue;
    if (items.some((item) => item.playerId === entry.player_id && item.kind === "DEPARTURE")) continue;
    const next = ordered.find((snap) => snap.snapshot_id > Number(entry.last_seen_in_club_snapshot_id));
    if (!next) continue;
    items.push({ eventId: `nv-${entry.roster_entry_id}`, playerId: entry.player_id, snapshotId: next.snapshot_id, date: next.career_date, provenance: "COMPUTED",
      kind: "DEPARTURE", sub: tr("GONE"), label: tr("No longer at the club"), from: null, to: null, name: entry.display_name || tr("Player {value}", { value: entry.player_id }),
      position: entry.last_known_position && !["RES", "SUB", "—"].includes(entry.last_known_position) ? entry.last_known_position : null,
      ovr: Number.isFinite(Number(entry.last_known_overall)) ? Number(entry.last_known_overall) : null,
      pot: Number.isFinite(Number(entry.last_known_potential)) ? Number(entry.last_known_potential) : null,
      age: ageAt(entry.birthdate, next.career_date), status: entry.status });
  }

  const periodMap = new Map();
  for (const item of items) {
    if (!periodMap.has(item.snapshotId)) {
      const snap = byId.get(item.snapshotId); const prev = prevOf.get(item.snapshotId);
      periodMap.set(item.snapshotId, { snapshotId: item.snapshotId, date: snap?.career_date || item.date, prevSnapshotId: prev?.snapshot_id ?? null, prevDate: prev?.career_date ?? null, items: [] });
    }
    periodMap.get(item.snapshotId).items.push(item);
  }
  const periods = [...periodMap.values()].sort((a, b) => b.snapshotId - a.snapshotId);
  for (const period of periods) {
    period.items.sort((a, b) => (KIND_ORDER[a.kind] - KIND_ORDER[b.kind]) || ((b.ovr ?? -1) - (a.ovr ?? -1)) || String(a.name).localeCompare(String(b.name)));
    const count = (kind) => period.items.filter((item) => item.kind === kind).length;
    period.counts = { ARRIVAL: count("ARRIVAL"), PROMOTION: count("PROMOTION"), DEPARTURE: count("DEPARTURE") };
    const days = parseDay(period.date) !== null && parseDay(period.prevDate) !== null ? Math.round((parseDay(period.date) - parseDay(period.prevDate)) / 86400000) : null;
    period.spanDays = days;
  }

  // Starting point: the squad already at the club when the first managed snapshot was read.
  const firstSeen = rosterHistory.map((entry) => Number(entry.first_seen_snapshot_id)).filter(Number.isFinite);
  const startSnapshotId = firstSeen.length ? Math.min(...firstSeen) : null;
  let baseline = null;
  if (startSnapshotId !== null) {
    const players = [];
    for (const entry of rosterHistory) {
      if (Number(entry.first_seen_snapshot_id) !== startSnapshotId) continue;
      if (SENIOR_EXCLUDED.has(entry.status)) continue;
      if (eventPlayers.has(`${startSnapshotId}:${entry.player_id}`)) continue;
      players.push({ playerId: entry.player_id, name: entry.display_name || tr("Player {value}", { value: entry.player_id }),
        position: entry.last_known_position && !["RES", "SUB", "—"].includes(entry.last_known_position) ? entry.last_known_position : null,
        ovr: Number.isFinite(Number(entry.last_known_overall)) ? Number(entry.last_known_overall) : null,
        pot: Number.isFinite(Number(entry.last_known_potential)) ? Number(entry.last_known_potential) : null,
        age: ageAt(entry.birthdate, byId.get(startSnapshotId)?.career_date), status: entry.status });
    }
    players.sort((a, b) => (b.ovr ?? -1) - (a.ovr ?? -1) || String(a.name).localeCompare(String(b.name)));
    const snap = byId.get(startSnapshotId);
    baseline = { snapshotId: startSnapshotId, date: snap?.career_date || null, players };
  }

  const totals = {
    arrivals: items.filter((i) => i.kind === "ARRIVAL").length,
    promotions: items.filter((i) => i.kind === "PROMOTION").length,
    departures: items.filter((i) => i.kind === "DEPARTURE").length,
  };
  const best = (kind) => items.filter((i) => i.kind === kind && i.ovr !== null).sort((a, b) => b.ovr - a.ovr || (b.pot ?? 0) - (a.pot ?? 0))[0] || null;
  return {
    periods, baseline, totals, snapshotCount: ordered.length,
    firstDate: ordered[0]?.career_date || null, lastDate: ordered[ordered.length - 1]?.career_date || null,
    highlights: { arrival: best("ARRIVAL"), departure: best("DEPARTURE") },
    hasEvents: items.length > 0,
  };
}
