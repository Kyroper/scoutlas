import { useCallback, useEffect, useRef, useState } from "react";
import { isCustomClub } from "./ClubCrest.jsx";
import { activeLocale, apiText, tr } from "./i18n.js";

/** The career files in the FC 27 save folder. Pass `enabled = false` to leave the folder alone. */
export function useSaveList(enabled = true) {
  const [state, setState] = useState({ status: "loading", saves: [] });
  const request = useRef(null);
  const reload = useCallback(() => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "loading", saves: [] });
    fetch("/api/save/list", { signal: controller.signal })
      .then(async (response) => {
        const payload = await response.json();
        if (!response.ok) throw new Error(apiText(payload.message) || tr("The save folder could not be read."));
        setState({ status: payload.status, saves: payload.saves || [], directory: payload.save_directory });
      })
      .catch((error) => { if (error.name !== "AbortError") setState({ status: "error", saves: [], message: error.message }); });
  }, []);
  useEffect(() => {
    if (enabled) reload();
    return () => request.current?.abort();
  }, [enabled, reload]);
  return [state, reload];
}

export function saveClubName(save) {
  return !save.current_club ? tr("Club not read") : isCustomClub(save.current_club) ? tr("Your own club") : save.current_club;
}
/** Language of the club name shown for a save: real names are not translated. */
export function saveClubLang(save) { return save.current_club && !isCustomClub(save.current_club) ? "en" : undefined; }
export function saveFileTime(save) {
  return new Intl.DateTimeFormat(activeLocale(), { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(save.file_mtime * 1000));
}
/** Name proposed for a career started from this save. */
export function suggestedCareerName(save) {
  return (save.current_club && !isCustomClub(save.current_club) ? save.current_club : save.manager_name) || "";
}
/** One entry per club and manager with its latest file; a player's autosaves and slots are not separate careers. */
export function groupSaves(saves) {
  const groups = new Map();
  for (const save of [...saves].sort((a, b) => b.file_mtime - a.file_mtime)) {
    const key = `${save.current_club_id}|${save.manager_name}`;
    if (groups.has(key)) groups.get(key).count += 1;
    else groups.set(key, { key, save, count: 1 });
  }
  return [...groups.values()];
}
