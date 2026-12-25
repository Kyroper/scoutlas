// Small player and club marks shared by several screens. Image addresses that failed once are remembered here for all of them.
import { memo, useState } from "react";
import { tr } from "./i18n.js";
import { isCustomClub } from "./ClubCrest.jsx";
import { getFlagClass, initials, known } from "./playerHelpers.js";

const STATUS_HELP = {
  VERIFIED: "Supported by a documented source and structural decoding.",
  COMPUTED: "Deterministically derived from verified values.",
  HEURISTIC: "A candidate inference, never treated as a confirmed fact.",
  UNKNOWN: "Not stored, unresolved, or not independently validated.",
};

export const PlayerFlag = memo(function PlayerFlag({ iso, name, className = "" }) {
  const flagClass = getFlagClass(iso, name);
  if (!flagClass) return null;
  const title = name ? `${name} (${iso})` : iso;
  return <span className={`player-flag-icon ${flagClass} ${className}`.trim()} title={title} aria-label={title} />;
});

// Create-a-Club teams have no crest artwork in the game files: show a neutral blank shield instead of initials.
export function BlankCrest({ className = "" }) {
  return <svg className={`blank-crest ${className}`} viewBox="0 0 64 72" aria-hidden="true" focusable="false">
    <path d="M32 4 58 12v22c0 16-12 28-26 34C18 62 6 50 6 34V12z" />
    <path d="M32 16 48 21v13c0 9-7 17-16 21-9-4-16-12-16-21V21z" />
  </svg>;
}

export const EvidenceMark = memo(function EvidenceMark({ status, long = false }) {
  const value = status || "UNKNOWN"; const initialsMap = { VERIFIED: "V", COMPUTED: "C", HEURISTIC: "H", UNKNOWN: "U" };
  return <span className={`evidence-mark evidence-${value.toLowerCase()}`} title={tr(STATUS_HELP[value])}><b>{initialsMap[value]}</b>{long && <span>{value[0]}{value.slice(1).toLowerCase()}</span>}</span>;
});

export const BenchFact = memo(function BenchFact({ value, status }) {
  const missing = value === null || value === undefined;
  const eff = missing ? "UNKNOWN" : status;
  return <span className="bench-fact"><strong>{value ?? "—"}</strong>{(eff === "HEURISTIC" || eff === "UNKNOWN") && <EvidenceMark status={eff} />}</span>;
});

const FAILED_ASSET_URLS = new Set();

export const PlayerMonogram = memo(function PlayerMonogram({ player, large = false }) {
  const rawUrl = player?.portrait_url || player?.face_url || player?.player_face_url || player?.image_url || null;
  const [failedUrl, setFailedUrl] = useState(null);
  const portrait = rawUrl && failedUrl !== rawUrl && !FAILED_ASSET_URLS.has(rawUrl) ? rawUrl : null;
  return <span className={`player-monogram ${large ? "large" : ""}`} title={portrait ? tr("Player portrait") : tr("Portrait not available in save")}>
    {portrait ? <img key={portrait} src={portrait} alt="" decoding="async" onError={() => { FAILED_ASSET_URLS.add(portrait); setFailedUrl(portrait); }} /> : <span className="anonymous-portrait" aria-hidden="true"><svg viewBox="0 0 32 32" focusable="false"><circle cx="16" cy="10" r="6" /><path d="M5 29c.8-6.5 5-10 11-10s10.2 3.5 11 10" /></svg></span>}
  </span>;
});

export const TeamMark = memo(function TeamMark({ player, reference = false }) {
  const [failedUrl, setFailedUrl] = useState(null);
  const teamName = reference ? player?.reference_team : (known(player?.team) ? player.team : null);
  if (!reference && isCustomClub(teamName)) return <BlankCrest className="team-mark team-mark-blank" />;
  const rawUrl = reference ? player?.reference_team_logo_url : (player?.team_logo_url || player?.team_crest_url || player?.team_badge_url) || null;
  const logo = rawUrl && failedUrl !== rawUrl && !FAILED_ASSET_URLS.has(rawUrl) ? rawUrl : null;
  return logo ? <img key={logo} className="team-mark" src={logo} alt="" decoding="async" onError={() => { FAILED_ASSET_URLS.add(logo); setFailedUrl(logo); }} /> : <span className="team-mark team-mark-fallback" aria-label={tr("Team badge unavailable")} title={reference ? tr("Reference club badge unavailable") : tr("Team badge not available in this save")}>{teamName ? initials(teamName) : "?"}</span>;
});

export const LeagueMark = memo(function LeagueMark({ player, reference = false }) {
  const [failedUrl, setFailedUrl] = useState(null);
  const rawUrl = (reference ? player?.reference_league_logo_url : (player?.league_logo_url || player?.league_badge_url)) || null;
  const logo = rawUrl && failedUrl !== rawUrl && !FAILED_ASSET_URLS.has(rawUrl) ? rawUrl : null;
  return logo ? <img key={logo} className="league-mark" src={logo} alt="" decoding="async" onError={() => { FAILED_ASSET_URLS.add(logo); setFailedUrl(logo); }} /> : <span className="league-mark league-mark-fallback" aria-hidden="true" title={reference ? tr("Reference league badge unavailable") : tr("League badge not available in this save")}>L</span>;
});
