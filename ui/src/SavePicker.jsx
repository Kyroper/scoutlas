import React, { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowRight, ArrowUp, Check, CircleAlert, X } from "lucide-react";
import "./flat.css";
import "./picker.css";
import { ClubCrest } from "./ClubCrest.jsx";
import { dayLabel, tr } from "./i18n.js";
import { saveClubLang, saveClubName, saveFileTime, suggestedCareerName, useSaveList } from "./saves.js";

const DAY = 86400000;
function daysApart(save) {
  const from = Date.parse(save.match?.career_date);
  const to = Date.parse(save.valid_in_game_date);
  return Number.isFinite(from) && Number.isFinite(to) ? Math.round((to - from) / DAY) : null;
}
function sameScope(a, b) { return a != null && b != null && a.career_id === b.career_id && a.branch_id === b.branch_id; }

function Relation({ save }) {
  const { match } = save;
  if (!match) return <span className="sp-rel">{tr("No match yet")}</span>;
  const days = daysApart(save);
  const state = {
    IMPORTED: ["is-done", <Check size={14} strokeWidth={2.4} />, tr("Already added")],
    NEWER: ["is-newer", <ArrowUp size={14} strokeWidth={2.4} />, tr("{count} days ahead", { count: days })],
    OLDER: ["", <ArrowDown size={14} strokeWidth={2.4} />, tr("{count} days behind", { count: Math.abs(days) })],
    SAME_DATE: ["", null, tr("Same day")],
  }[match.relation] || ["", null, tr("In-game date unknown")];
  return <><b lang="en" className="fl-ellipsis">{match.career_label}</b><span className={`sp-rel ${state[0]}`}>{state[1]}{state[2]}</span></>;
}

function Option({ name, checked, onChange, title, time, children }) {
  return <label className={`sp-option ${checked ? "is-on" : ""}`}>
    <input type="radio" name={name} checked={checked} onChange={onChange} />
    <span><b>{title}</b>{time && <small>{time}</small>}</span>
    <p>{children}</p>
  </label>;
}

/** What can be done with the selected save. `target` is the career this save should go to, when one is already chosen. */
function SavePanel({ save, target, preferFull, busy, onMini, onImport }) {
  const { match } = save;
  const fc27 = save.game_version === "fc27";
  const newer = match?.relation === "NEWER";
  const canMini = Boolean(match?.certain && newer && fc27);
  const elsewhere = Boolean(target && match && !sameScope(target, match));
  const [mode, setMode] = useState(preferFull ? "FULL" : "MINI");
  const [place, setPlace] = useState(target ? "TARGET" : "NEW");
  const [label, setLabel] = useState(() => (match ? "" : suggestedCareerName(save)));
  const useMini = canMini && mode === "MINI";
  const matched = match && { career_id: match.career_id, branch_id: match.branch_id, label: match.career_label };
  const linked = match ? matched : place === "TARGET" ? target : null;
  const submit = () => {
    if (useMini) onMini(save, matched);
    else if (linked) onImport(save, { mode: "EXISTING", careerId: linked.career_id, branchId: linked.branch_id }, linked.label, Boolean(match?.certain));
    else onImport(save, { mode: "NEW_CAREER", careerLabel: label.trim() }, label.trim(), false);
  };
  return <div className="sp-panel">
    <ClubCrest clubId={save.current_club_id} clubName={save.current_club} label={match?.career_label || save.manager_name} size={150} />
    <h2 lang={saveClubLang(save)}>{saveClubName(save)}</h2>
    <div className="sp-dates">
      {match && <><div><small><span lang="en">{match.career_label}</span> · {tr("last save")}</small><b>{dayLabel(match.career_date, "short") || "—"}</b></div><ArrowRight size={20} /></>}
      <div><small>{tr("This file")}</small><b className={newer ? "is-newer" : ""}>{dayLabel(save.valid_in_game_date, "short") || tr("In-game date unknown")}</b></div>
    </div>
    {elsewhere && <p className="sp-note">{tr("This file belongs to {career}, not to {target}. It will be added to {career}.", { career: match.career_label, target: target.label })}</p>}
    {match?.relation === "IMPORTED"
      ? <p className="sp-note is-plain">{tr("This exact file is already in {career}. Save again in the game to bring in something new.", { career: match.career_label })}</p>
      : <>
        {match && match.relation !== "NEWER" && <p className="sp-note">{match.relation === "OLDER"
          ? tr("This file is older than the last save of {career}. It cannot be a Mini Update, but it can be added to the history as a full snapshot.", { career: match.career_label })
          : tr("This file is not ahead of the last save of {career}, so only a full snapshot is possible.", { career: match.career_label })}</p>}
        {canMini && <div className="sp-options" role="radiogroup" aria-label={tr("How to add it")}>
          <Option name="sp-mode" checked={mode === "MINI"} onChange={() => setMode("MINI")} title={tr("Mini Update")} time={tr("about {count} s", { count: 25 })}>{tr("Your squad in full; OVR, POT and transfers for everyone else. You see the changes before they are saved.")}</Option>
          <Option name="sp-mode" checked={mode === "FULL"} onChange={() => setMode("FULL")} title={tr("header.fullSnapshot")} time={tr("about {count} s", { count: 35 })}>{tr("Every player with all their data, kept as a permanent snapshot.")}</Option>
        </div>}
        {!match && <div className="sp-options" role="radiogroup" aria-label={tr("Where to add it")}>
          {target && <Option name="sp-place" checked={place === "TARGET"} onChange={() => setPlace("TARGET")} title={tr("Add to {career}", { career: target.label })}>{tr("You check the club and the date once more before it is saved.")}</Option>}
          <Option name="sp-place" checked={place === "NEW"} onChange={() => setPlace("NEW")} title={tr("Start a new career")}>{tr("Scoutlas keeps the history of this save on its own.")}</Option>
          {place === "NEW" && <input className="sp-input" value={label} maxLength={120} onChange={(event) => setLabel(event.target.value)} placeholder={tr("Career name")} aria-label={tr("Career name")} />}
        </div>}
        <button type="button" className="fl-btn is-primary" disabled={busy || (!linked && !label.trim())} onClick={submit}>
          {useMini ? tr("See the changes") : linked ? tr("Add to {career}", { career: linked.label }) : tr("Create the career and add")}
        </button>
      </>}
  </div>;
}

export default function SavePicker({ target = null, preferFull = false, busy, onClose, onMini, onImport, onBrowse }) {
  const [state] = useSaveList();
  const [selectedPath, setSelectedPath] = useState(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const onKey = (event) => { if (event.key === "Escape") { event.stopPropagation(); closeRef.current(); } };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, []);
  // Saves of the chosen career first, then the newest file.
  const saves = useMemo(() => {
    const rank = (save) => (!target ? 0 : sameScope(save.match, target) ? 0 : save.match ? 2 : 1);
    return [...state.saves].sort((a, b) => rank(a) - rank(b) || b.file_mtime - a.file_mtime);
  }, [state.saves, target?.career_id, target?.branch_id]);
  // Another career's save is never preselected while the chosen career has one of its own.
  const own = target ? saves.filter((save) => sameScope(save.match, target)) : [];
  const candidates = own.length ? own : saves;
  const selected = saves.find((save) => save.path === selectedPath) || (!target && saves.find((save) => !save.match)) || candidates.find((save) => save.match?.relation !== "IMPORTED") || candidates[0];
  const ownCount = own.filter((save) => save.match.relation === "NEWER").length;
  const problem = state.status === "error" ? state.message
    : state.status === "DIRECTORY_MISSING" ? tr("The FC 27 save folder was not found on this computer. Choose the file yourself.")
    : state.status === "ready" && !saves.length ? tr("There is no career save in the FC 27 folder yet.") : null;

  return <div className="save-picker flat-ui" role="dialog" aria-modal="true" aria-labelledby="sp-title">
    <header className="sp-top">
      <img src="/brand/scoutlas-horizontal-lockup.svg" alt="Scoutlas" />
      <button type="button" onClick={onClose} disabled={busy}><X size={18} />{tr("Cancel")}</button>
    </header>
    <main className="sp-main">
      <section className="sp-list">
        <div className="sp-head">
          <div>
            <h1 id="sp-title">{tr("Which save do we read?")}</h1>
            <p>{state.status === "loading" ? tr("Looking through the FC 27 save folder…")
              : problem ? "" : [tr("{count} career files in the FC 27 save folder.", { count: saves.length }), ownCount ? tr("{count} of them are ahead of {career}.", { count: ownCount, career: target.label }) : "", !target && saves.every((save) => save.match) ? tr("All of them belong to careers you already have.") : ""].filter(Boolean).join(" ")}</p>
          </div>
          <button type="button" className="fl-btn" onClick={() => onBrowse(target)} disabled={busy}>{tr("Choose another file")}</button>
        </div>
        {problem && <p className="sp-problem" role="alert"><CircleAlert size={20} />{problem}</p>}
        {(saves.length > 0 || state.status === "loading") && <div className="sp-row sp-row-head" aria-hidden="true"><span>{tr("Club")}</span><span>{tr("In-game date")}</span><span>{tr("Slot")}</span><span>{tr("File time")}</span><span>{tr("Matching career")}</span></div>}
        <div className="sp-rows fl-scroll" aria-busy={state.status === "loading"}>
          {state.status === "loading" && [0, 1, 2, 3, 4].map((key) => <div key={key} className="sp-row is-loading" />)}
          {saves.map((save) => <button type="button" key={save.path} className={`sp-row ${save.path === selected?.path ? "is-selected" : ""}`} aria-pressed={save.path === selected?.path} onClick={() => setSelectedPath(save.path)}>
            <span className="sp-club">
              <ClubCrest clubId={save.current_club_id} clubName={save.current_club} label={save.match?.career_label || save.manager_name} size={50} />
              <span><b lang={saveClubLang(save)} className="fl-ellipsis">{saveClubName(save)}</b><small lang="en">{save.manager_name}</small></span>
            </span>
            <span className="sp-date">{dayLabel(save.valid_in_game_date, "short") || "—"}</span>
            <span>{save.save_slot_number != null ? tr("Slot {slot}", { slot: save.save_slot_number }) : "—"}</span>
            <span>{saveFileTime(save)}</span>
            <span className="sp-match"><Relation save={save} /></span>
          </button>)}
        </div>
      </section>
      <aside className="sp-side fl-scroll">{selected && <SavePanel key={selected.path} save={selected} target={target} preferFull={preferFull} busy={busy} onMini={onMini} onImport={onImport} />}</aside>
    </main>
  </div>;
}
