import React, { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, CircleAlert, Plus, Power, RotateCw, Search, Trash2, X } from "lucide-react";
import "./flat.css";
import "./start.css";
import { ClubCrest, clubTitle } from "./ClubCrest.jsx";
import { LANGUAGES, apiText, dayLabel, num, tr, useI18n } from "./i18n.js";
import { groupSaves, saveClubLang, saveClubName, saveFileTime, suggestedCareerName, useSaveList } from "./saves.js";

function shortMoney(value) {
  if (value >= 1e6) return `€${(value / 1e6).toFixed(value >= 1e7 ? 0 : 1)}M`;
  return value >= 1e3 ? `€${Math.round(value / 1e3)}K` : `€${Math.round(value)}`;
}

function Dialog({ labelledBy, onClose, children }) {
  const ref = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const node = ref.current;
    const previous = document.activeElement;
    const onKey = (event) => {
      if (event.key === "Escape") { event.stopPropagation(); closeRef.current(); return; }
      if (event.key !== "Tab" || !node) return;
      const items = [...node.querySelectorAll("button:not([disabled]), input:not([disabled])")];
      if (!items.length) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    return () => { document.removeEventListener("keydown", onKey, true); previous?.focus?.(); };
  }, []);
  return <div className="st-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <section className="st-dialog" ref={ref} role="dialog" aria-modal="true" aria-labelledby={labelledBy}>{children}</section>
  </div>;
}

/** One bar per squad player, strongest first: solid up to today's OVR, cyan up to the potential. */
function SquadStrip({ squad }) {
  const [hovered, setHovered] = useState(null);
  const shown = hovered === null ? null : squad.players[hovered];
  return <div className="st-strip">
    <div className="st-strip-head">
      <h2>{tr("Squad strength")}</h2>
      {shown
        ? <p className="st-strip-player"><b lang="en">{shown[2] || tr("Player")}</b> {shown[0]} OVR{shown[1] > shown[0] ? ` · ${shown[1]} POT` : ""}</p>
        : <p className="st-strip-key"><span className="is-now" />{tr("Today")}<span className="is-later" />{tr("Room to grow")}</p>}
    </div>
    <div className="st-bars" role="img" aria-label={tr("{count} players, average OVR {average}", { count: squad.size, average: squad.average_overall })} onMouseLeave={() => setHovered(null)}>
      {squad.players.map(([overall, potential], index) => <span key={index} className={hovered === index ? "is-hovered" : ""} onMouseEnter={() => setHovered(index)}>
        <i style={{ height: `${Math.max(0, (potential ?? overall) - overall)}%` }} />
        <b style={{ height: `${overall}%` }} />
      </span>)}
    </div>
  </div>;
}

function OpenCareer({ career, branch, title, busy, onOpen, onAddSave, onDelete }) {
  const { squad, club } = branch;
  const saves = branch.snapshot_count || 0;
  const facts = [
    [tr("Manager"), career.fingerprint?.manager_name, true],
    [tr("In-game date"), dayLabel(branch.career_date)],
    [tr("Snapshots"), saves ? num(saves) : null],
    [tr("Branch"), branch.label && branch.label !== "main" ? branch.label : null, true],
  ].filter(([, value]) => value);
  const figures = squad ? [
    [num(squad.size), tr("players")],
    [num(squad.average_overall), tr("average OVR")],
    squad.average_age ? [num(squad.average_age), tr("average age")] : null,
    squad.weekly_wage ? [shortMoney(squad.weekly_wage), tr("wages per week")] : null,
  ].filter(Boolean) : [];
  return <div className="st-open">
    <header>
      {title !== career.label && <p lang="en">{career.label}</p>}
      <h1 lang="en" className={title.length > 18 ? "is-long" : ""}>{title}</h1>
    </header>
    <div className="st-stage">
      <ClubCrest clubId={club?.club_id} clubName={club?.club_name} label={title} size={300} />
      {squad ? <div className="st-numbers">
        <dl className="st-figures">{figures.map(([value, label]) => <div key={label}><dd>{value}</dd><dt>{label}</dt></div>)}</dl>
        <dl className="st-names">
          {squad.best && <div><dt>{tr("Best player")}</dt><dd><span lang="en" className="fl-ellipsis">{squad.best.name}</span><b>{squad.best.overall}</b></dd></div>}
          {squad.prospect && <div><dt>{tr("Brightest prospect")}</dt><dd><span lang="en" className="fl-ellipsis">{squad.prospect.name}</span><b>{squad.prospect.overall}<em>{squad.prospect.potential}</em></b></dd></div>}
        </dl>
        {squad.as_of && <p className="st-asof">{tr("Squad on {date}, the last full snapshot. Open the career to see today's.", { date: dayLabel(squad.as_of) })}</p>}
      </div> : <p className="st-nosquad">{saves ? tr("The squad summary appears after the next save you add.") : tr("This career has no save yet. Add the first one to begin.")}</p>}
    </div>
    {squad && <SquadStrip squad={squad} />}
    <footer>
      {facts.length > 0 && <dl>{facts.map(([label, value, name]) => <div key={label}><dt>{label}</dt><dd lang={name ? "en" : undefined}>{value}</dd></div>)}</dl>}
      <div>
        {saves > 0 && <button type="button" className="fl-btn is-primary st-go" onClick={onOpen} disabled={busy}>{tr("Continue")}<ArrowRight size={18} strokeWidth={2.4} /></button>}
        <button type="button" className={`fl-btn ${saves ? "" : "is-primary st-go"}`} onClick={onAddSave} disabled={busy}>{saves ? tr("Add a save") : tr("Add the first save")}</button>
        <button type="button" className="fl-btn st-delete" onClick={onDelete} disabled={busy} aria-label={tr("Delete {label}", { label: career.label })} title={tr("Delete")}><Trash2 size={18} /></button>
      </div>
    </footer>
  </div>;
}

/** A career found in the save folder that Scoutlas does not know yet. */
function FoundCareer({ save, count, busy, onStart, onOther }) {
  const [label, setLabel] = useState(() => suggestedCareerName(save));
  const title = saveClubName(save);
  const details = [
    [tr("Manager"), save.manager_name, true],
    [tr("Slot"), save.save_slot_number != null ? num(save.save_slot_number) : null],
    [tr("File time"), saveFileTime(save)],
    [tr("Files of this career"), count > 1 ? num(count) : null],
  ].filter(([, value]) => value);
  const submit = (event) => { event.preventDefault(); if (!busy && label.trim()) onStart(save, label.trim()); };
  return <form className="st-open" onSubmit={submit}>
    <header><h1 lang={saveClubLang(save)} className={title.length > 18 ? "is-long" : ""}>{title}</h1></header>
    <div className="st-stage">
      <ClubCrest clubId={save.current_club_id} clubName={save.current_club} label={save.manager_name} size={300} />
      <div className="st-numbers">
        <dl className="st-figures is-single"><div><dd>{dayLabel(save.valid_in_game_date) || tr("In-game date unknown")}</dd><dt>{tr("In-game date")}</dt></div></dl>
        <dl className="st-names">{details.map(([name, value, person]) => <div key={name}><dt>{name}</dt><dd lang={person ? "en" : undefined}>{value}</dd></div>)}</dl>
      </div>
    </div>
    <footer>
      <label className="st-name"><span>{tr("Career name")}</span><input className="st-input" value={label} maxLength={120} onChange={(event) => setLabel(event.target.value)} /></label>
      <div>
        <button type="submit" className="fl-btn is-primary st-go" disabled={busy || !label.trim()}>{tr("Start with this career")}<ArrowRight size={18} strokeWidth={2.4} /></button>
        <button type="button" className="fl-btn" onClick={onOther} disabled={busy}>{tr("All save files")}</button>
      </div>
    </footer>
  </form>;
}

const OPEN_WIDTH = 900;
const CLOSED_WIDTH = 150;
const ADD_WIDTH = 96;
function useWindowWidth() {
  const [width, setWidth] = useState(window.innerWidth);
  useEffect(() => {
    const onResize = () => setWidth(window.innerWidth);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  return width;
}

/** Careers side by side as tall columns; once they no longer fit, a searchable list next to the open one. */
function CareerPicker({ items, openKey, onPick, onAdd, busy, label, children }) {
  const width = useWindowWidth();
  const [query, setQuery] = useState("");
  const columns = OPEN_WIDTH + (items.length - 1) * CLOSED_WIDTH + (onAdd ? ADD_WIDTH : 0) <= width;
  if (columns) return <main className="st-careers" aria-label={label}>
    {items.map((item) => <section key={item.key} className={`st-col ${item.key === openKey ? "is-open" : ""}`}>
      {item.key === openKey ? children
        : <button type="button" className="st-closed" onClick={() => onPick(item.key)} aria-label={tr("Show {label}", { label: item.title === item.name ? item.title : `${item.title}, ${item.name}` })}>
            <ClubCrest clubId={item.clubId} clubName={item.clubName} label={item.letter} size={78} />
            <strong lang={item.titleLang}>{item.title}</strong>
            <span><b lang="en" className="fl-ellipsis">{item.name}</b><small>{item.note}</small></span>
          </button>}
    </section>)}
    {onAdd && <section className="st-col is-add"><button type="button" className="st-closed" onClick={onAdd} disabled={busy}><Plus size={34} strokeWidth={2} /><strong>{tr("New career")}</strong></button></section>}
  </main>;
  const needle = query.trim().toLocaleLowerCase();
  const shown = needle ? items.filter((item) => `${item.title} ${item.name} ${item.person || ""}`.toLocaleLowerCase().includes(needle)) : items;
  return <main className="st-careers is-list" aria-label={label}>
    <aside className="st-side">
      {onAdd && <button type="button" className="st-add" onClick={onAdd} disabled={busy}><Plus size={22} strokeWidth={2.4} />{tr("New career")}</button>}
      {items.length > 10 && <label className="st-search"><Search size={18} /><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder={tr("Search {count} careers", { count: items.length })} aria-label={tr("Search {count} careers", { count: items.length })} /></label>}
      <div className="st-list fl-scroll">
        {shown.map((item) => <button type="button" key={item.key} className={`st-item ${item.key === openKey ? "is-on" : ""}`} aria-pressed={item.key === openKey} onClick={() => onPick(item.key)}>
          <ClubCrest clubId={item.clubId} clubName={item.clubName} label={item.letter} size={46} />
          <span><strong lang={item.titleLang} className="fl-ellipsis">{item.title}</strong><small lang="en" className="fl-ellipsis">{item.name === item.title ? item.person : item.name}</small></span>
          <time>{item.shortNote}</time>
        </button>)}
        {!shown.length && <p className="st-none">{tr("No career matches this search.")}</p>}
      </div>
    </aside>
    <section className="st-col is-open">{children}</section>
  </main>;
}

/** First run: careers already waiting in the FC 27 folder, or how to get one there. */
function FirstRun({ busy, onStart, onImport, onBrowse }) {
  const [state, reload] = useSaveList();
  const [picked, setPicked] = useState(null);
  const groups = useMemo(() => groupSaves(state.saves), [state.saves]);
  if (state.status === "loading") return <main className="st-empty" aria-busy="true"><p className="st-looking"><i aria-hidden="true" />{tr("Looking through the FC 27 save folder…")}</p></main>;
  if (!groups.length) return <main className="st-empty">
    <h1>{tr("No career save found yet")}</h1>
    <p>{state.status === "error" ? state.message
      : state.status === "DIRECTORY_MISSING" ? tr("There is no EA SPORTS FC 27 save folder on this computer. Open Career Mode in the game and save once, and the folder appears by itself.")
      : tr("Save your career once in the game, then come back here. Scoutlas finds the file by itself.")}</p>
    <div className="st-empty-actions">
      <button type="button" className="fl-btn is-primary" onClick={reload} disabled={busy}><RotateCw size={18} strokeWidth={2.4} />{tr("Look again")}</button>
      <button type="button" className="fl-btn" onClick={onBrowse} disabled={busy}>{tr("Choose the file myself")}</button>
    </div>
    {state.directory && <p className="st-path">{tr("Folder searched")}<span lang="en">{state.directory}</span></p>}
  </main>;
  const open = groups.find((group) => group.key === picked) || groups[0];
  const items = groups.map(({ key, save }) => ({
    key, title: saveClubName(save), titleLang: saveClubLang(save), name: save.manager_name || "", letter: save.manager_name,
    clubId: save.current_club_id, clubName: save.current_club, note: dayLabel(save.valid_in_game_date), shortNote: dayLabel(save.valid_in_game_date, "short"),
  }));
  return <>
    <div className="st-welcome"><h1>{groups.length > 1 ? tr("Which career do we start with?") : tr("Your career is ready to read")}</h1><p>{tr("{count} careers are waiting in your FC 27 save folder. You can add the others later.", { count: groups.length })}</p></div>
    <CareerPicker items={items} openKey={open.key} onPick={setPicked} busy={busy} label={tr("Careers")}>
      <FoundCareer key={open.key} save={open.save} count={open.count} busy={busy} onStart={onStart} onOther={onImport} />
    </CareerPicker>
  </>;
}

export default function StartScreen({
  careers, activeScope, lastScope = null, data, busy, message, messageIsError = false, unsupportedSchema, rejected,
  onImport, onBrowse, onStart, onOpen, onAddSave, onDelete, onExit, onClose,
}) {
  const { lang, setLang } = useI18n();
  useEffect(() => {
    if (!onClose) return undefined;
    const onKey = (event) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  const [pendingDelete, setPendingDelete] = useState(null);
  const [picked, setPicked] = useState(null);
  // The career opened last comes first and is the one shown wide.
  const front = activeScope || lastScope;
  const rows = useMemo(() => {
    const all = careers.flatMap((career) => (career.branches || []).map((branch) => ({ career, branch, key: `${career.career_id}:${branch.branch_id}`, title: clubTitle(branch.club, career.label) })));
    const first = all.findIndex((row) => row.career.career_id === front?.career_id && row.branch.branch_id === front?.branch_id);
    if (first > 0) all.unshift(...all.splice(first, 1));
    return all;
  }, [careers, front?.career_id, front?.branch_id]);
  const open = rows.find((row) => row.key === picked) || rows[0];
  const items = rows.map(({ career, branch, key, title }) => ({
    key, title, titleLang: "en", name: career.label, person: career.fingerprint?.manager_name, letter: title, clubId: branch.club?.club_id, clubName: branch.club?.club_name,
    note: dayLabel(branch.career_date) || tr("No saves yet"), shortNote: dayLabel(branch.career_date, "short") || tr("No saves yet"),
  }));
  const isError = rejected || messageIsError;
  const notice = message || (rejected ? apiText(data?.last_import?.message) : "");

  const confirmDelete = () => {
    const target = pendingDelete;
    if (!target || busy) return;
    setPendingDelete(null);
    onDelete(target.career.career_id, target.branch.branch_id);
  };

  return <div className="start-screen flat-ui">
    <header className="st-top">
      <img className="st-logo" src="/brand/scoutlas-horizontal-lockup.svg" alt="Scoutlas" />
      <div className="st-tools">
        <select value={lang} onChange={(event) => setLang(event.target.value)} aria-label={tr("Language")}>{LANGUAGES.map((language) => <option key={language.code} value={language.code}>{language.label}</option>)}</select>
        {onClose && <button type="button" onClick={onClose} aria-label={tr("Back to workspace")} title={tr("Back to workspace")}><X size={18} /></button>}
        <button type="button" onClick={onExit} aria-label={tr("Exit Scoutlas")} title={tr("Exit")}><Power size={18} /></button>
      </div>
    </header>

    {unsupportedSchema && data?.message && <div className="st-notice" role="alert"><CircleAlert size={18} /><span>{apiText(data.message)}</span></div>}

    {open
      ? <CareerPicker items={items} openKey={open.key} onPick={setPicked} onAdd={onImport} busy={busy} label={tr("Careers")}>
          <OpenCareer key={open.key} career={open.career} branch={open.branch} title={open.title} busy={busy}
            onOpen={() => onOpen(open.career.career_id, open.branch.branch_id)}
            onAddSave={() => onAddSave(open.career.career_id, open.branch.branch_id)}
            onDelete={() => setPendingDelete(open)} />
        </CareerPicker>
      : <FirstRun busy={busy} onStart={onStart} onImport={onImport} onBrowse={onBrowse} />}

    <footer className="st-foot">
      {notice
        ? <p className={isError ? "is-error" : "is-status"} role={isError ? "alert" : "status"}>{busy && !isError && <i aria-hidden="true" />}{notice}</p>
        : <p>{tr("Scoutlas only reads your save files, it never changes them.")}</p>}
    </footer>

    {pendingDelete && <Dialog labelledBy="st-del-title" onClose={() => setPendingDelete(null)}>
      <h2 id="st-del-title">{tr("Delete “{label}”?", { label: pendingDelete.career.label })}</h2>
      <p>{pendingDelete.branch.snapshot_count ? tr("This removes the career and its {count} snapshots from Scoutlas.", { count: pendingDelete.branch.snapshot_count }) : tr("This removes the career from Scoutlas.")} {tr("Your EA save files are not touched. This cannot be undone.")}</p>
      <div className="st-actions">
        <button type="button" className="fl-btn" autoFocus onClick={() => setPendingDelete(null)}>{tr("Cancel")}</button>
        <button type="button" className="fl-btn is-danger" onClick={confirmDelete}>{tr("Delete career")}</button>
      </div>
    </Dialog>}
  </div>;
}
