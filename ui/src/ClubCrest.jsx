import React, { useState } from "react";

// Create-a-Club teams have no crest artwork in the game files.
export function isCustomClub(name) { return /^create club\b/i.test(String(name || "").trim()); }

/** Club name for people: a created club goes by its career name. */
export function clubTitle(club, careerLabel) {
  return club?.club_name && !isCustomClub(club.club_name) ? club.club_name : careerLabel;
}

/** The club's crest, or a drawn shield with the first letter when there is no artwork. */
export function ClubCrest({ clubId, clubName, label, size = 48 }) {
  const id = Number(clubId);
  const src = !isCustomClub(clubName) && Number.isInteger(id) && id >= 1 ? `/api/assets/clubs/${id - 1}.png` : null;
  const [failed, setFailed] = useState(null);
  if (src && failed !== src) return <img className="fl-crest" src={src} alt="" width={size} height={size} onError={() => setFailed(src)} />;
  const letter = String((isCustomClub(clubName) ? label : clubName || label) || "S").trim().charAt(0).toLocaleUpperCase();
  return <svg className="fl-crest" width={size} height={size} viewBox="0 0 64 72" aria-hidden="true" focusable="false">
    <path d="M32 3 59 11v23c0 17-12 29-27 35C17 63 5 51 5 34V11z" fill="#111216" stroke="#6a6d76" strokeWidth="2" />
    <path d="M32 9 53 15v19c0 14-9 23-21 28-12-5-21-14-21-28V15z" fill="none" stroke="#36383f" strokeWidth="1.5" />
    <text x="32" y="45" textAnchor="middle" fill="#f4f5f2" fontFamily='"Barlow Condensed", sans-serif' fontWeight="700" fontSize="30">{letter}</text>
  </svg>;
}
