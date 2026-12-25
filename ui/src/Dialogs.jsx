import React, { useEffect, useMemo, useRef, useState } from "react";
import { CircleAlert, CircleCheck, Info, X } from "lucide-react";
import "./dialogs.css";
import { activeLocale, apiText, num, tr } from "./i18n.js";

function fmtDate(value) {
  if (!value || value === "UNKNOWN" || typeof value !== "string") return tr("Not available");
  try {
    const d = new Date(value.includes("T") ? value : `${value}T12:00:00Z`);
    if (isNaN(d.getTime())) return tr("Not available");
    return new Intl.DateTimeFormat(activeLocale(), { day: "2-digit", month: "short", year: "numeric" }).format(d);
  } catch { return tr("Not available"); }
}
const pad2 = (n) => String(n).padStart(2, "0");
const orDash = (v) => (v === null || v === undefined || v === "" || v === "UNKNOWN" ? tr("Not available") : v);

export function Modal({ title, titleId, sub, onClose, wide = false, children, footer }) {
  const ref = useRef(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const node = ref.current;
    const previous = document.activeElement;
    const onKey = (event) => {
      if (event.key === "Escape") { event.stopPropagation(); closeRef.current(); return; }
      if (event.key !== "Tab" || !node) return;
      const items = [...node.querySelectorAll("button:not([disabled]), input:not([disabled]), select:not([disabled]), summary")];
      if (!items.length) return;
      const first = items[0]; const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey, true);
    return () => { document.removeEventListener("keydown", onKey, true); previous?.focus?.(); };
  }, []);
  return <div className="dg-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) closeRef.current(); }}>
    <section className={`dg-modal ${wide ? "is-wide" : ""}`} ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId}>
      <header className="dg-head">
        <div><h2 id={titleId}>{title}</h2>{sub && <p>{sub}</p>}</div>
        <button type="button" className="dg-close" onClick={onClose} aria-label={tr("Close")}><X size={16} /></button>
      </header>
      <div className="dg-body">{children}</div>
      {footer && <footer className="dg-foot">{footer}</footer>}
    </section>
  </div>;
}

function Facts({ rows }) {
  return <dl className="dg-facts">{rows.map(([label, value, note, tone]) => <div key={label} className={tone ? `is-${tone}` : ""}><dt>{tr(label)}</dt><dd><strong>{value}</strong>{note && <span>{note}</span>}</dd></div>)}</dl>;
}

function Notice({ tone = "info", title, children }) {
  const Icon = tone === "error" ? CircleAlert : tone === "ok" ? CircleCheck : Info;
  return <div className={`dg-notice is-${tone}`} role={tone === "error" ? "alert" : "status"}><Icon size={18} /><div>{title && <strong>{title}</strong>}{children && <p>{children}</p>}</div></div>;
}

function Check({ checked, onChange, title, text }) {
  return <label className="dg-check"><input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} /><span><strong>{title}</strong>{text && <small>{text}</small>}</span></label>;
}

const ACTION_LABELS = {
  patch_candidate: ["Ready to apply", "ok"],
  UNCHANGED_UPDATE: ["No new changes", "info"],
  no_relevant_changes: ["No relevant changes", "info"],
  MANUAL_REVIEW: ["Needs manual review", "error"],
  DATE_UNKNOWN: ["In-game date unknown", "error"],
  REJECTED_WRONG_SCOPE: ["Belongs to a different career", "error"],
  OLDER_SAVE_REJECTED: ["Older than the current baseline", "error"],
};

export function MiniCandidateReview({ detection, busy, onClose, onPreview, onFallback }) {
  const all = [...(detection.candidates || []), ...(detection.blocked_candidates || [])];
  const unique = all.filter((candidate, index, list) => list.findIndex((item) => item.path === candidate.path) === index);
  const canPreview = (c) => c.selection_status === "ELIGIBLE" || c.selection_status === "TRANSFER_DEADLINE_REVIEW" || c.selection_status == null;
  return <Modal titleId="dg-mc-title" title={tr("Choose a save")} sub={apiText(detection.message) || tr("Pick the save to compare with your current baseline.")} onClose={onClose} wide
    footer={<><button type="button" className="dg-btn" onClick={onFallback} disabled={busy}>{tr("Browse for a file")}</button><button type="button" className="dg-btn" onClick={onClose}>{tr("Close")}</button></>}>
    {unique.length > 0 ? <ul className="dg-list">{unique.map((c) => {
      const ok = canPreview(c);
      const status = c.selection_status || "ELIGIBLE";
      return <li key={c.path} className={`dg-row ${ok ? "" : "is-blocked"}`}>
        <div className="dg-row-main"><strong>{c.save_slot_number != null ? tr("Save {save_slot_number}", { save_slot_number: c.save_slot_number }) : c.filename}</strong><span>{[c.current_club, c.manager_name].filter(Boolean).join(" · ") || tr("Team not available")}</span></div>
        <div className="dg-row-meta"><span>{fmtDate(c.valid_in_game_date)}</span><small className={ok ? "" : "is-error"}>{ok ? (status === "TRANSFER_DEADLINE_REVIEW" ? tr("Transfer deadline date") : tr("Matches this career")) : (apiText(c.selection_reason) || tr("Not selectable"))}</small></div>
        <button type="button" className="dg-btn" disabled={busy || !ok} onClick={() => onPreview(c.path)}>{status === "TRANSFER_DEADLINE_REVIEW" ? tr("Review") : ok ? tr("Preview") : tr("Blocked")}</button>
      </li>;
    })}</ul> : <Notice tone="info" title={tr("No matching save found")}>{tr("Only saves that belong to the active career are listed. Nothing was written.")}</Notice>}
  </Modal>;
}

function signedNumber(n) { return n > 0 ? `+${n}` : `${n}`; }

function RatingMovers({ preview, catalog }) {
  const rows = preview.rating_changes?.players || [];
  const names = useMemo(() => new Map((catalog || []).map((p) => [p.player_id, p.display_name || p.name])), [catalog]);
  if (!rows.length) return null;
  const shown = rows.slice(0, 8);
  const rc = preview.rating_changes || {};
  return <div className="dg-movers">
    <h4>{tr("Biggest rating moves")}<small>{tr("{count} changes involve a 75+ rating", { count: rc.notable_count ?? rows.length })}</small></h4>
    <ul>{shown.map((r) => <li key={r.player_id}>
      <strong>{names.get(r.player_id) || tr("Player {value}", { value: r.player_id })}</strong>
      <span>OVR {r.ovr[0] ?? "-"} → {r.ovr[1] ?? "-"}{r.d_ovr ? <u className={r.d_ovr > 0 ? "up" : "down"}>{signedNumber(r.d_ovr)}</u> : null}</span>
      <span>POT {r.pot[0] ?? "-"} → {r.pot[1] ?? "-"}{r.d_pot ? <u className={r.d_pot > 0 ? "up" : "down"}>{signedNumber(r.d_pot)}</u> : null}</span>
    </li>)}</ul>
  </div>;
}

export function MiniUpdatePreview({ preview, catalog = [], busy, onClose, onConfirm, onOpenPlayers }) {
  const blocked = ["MANUAL_REVIEW", "DATE_UNKNOWN", "REJECTED_WRONG_SCOPE", "OLDER_SAVE_REJECTED"].includes(preview.action);
  const [ack, setAck] = useState(false);
  const fullDate = preview.baseline?.career_date || "UNKNOWN";
  const last = preview.baseline?.last_mini_update;
  const ready = !blocked && !preview.date_confirmation_required && preview.action === "patch_candidate" && Boolean(preview.source?.path) && Boolean(preview.patch_fingerprint);
  const [label, tone] = ACTION_LABELS[preview.action] || [preview.action || preview.status || "Preview", blocked ? "error" : "info"];
  const team = preview.field_counts?.team_id || 0;
  const contract = (preview.field_counts?.contract_year || 0) + (preview.field_counts?.contract_status || 0);
  const reviews = preview.review_count || 0;
  const ratingCount = preview.rating_change_count || 0;
  const hasRatings = preview.rating_changes && Object.keys(preview.rating_changes).length > 0;
  const srcName = preview.source?.save_title || preview.source?.filename || tr("Selected save");
  return <Modal titleId="dg-mu-title" title={tr("Mini Update")} sub={tr("Preview only. Nothing has been written yet.")} onClose={onClose} wide
    footer={<><button type="button" className="dg-btn" onClick={onOpenPlayers}>{tr("Open players")}</button>{ready && <button type="button" className="dg-btn is-primary" disabled={busy || !ack} onClick={onConfirm}>{busy ? tr("Saving") : tr("Apply Mini Update")}</button>}<button type="button" className="dg-btn" onClick={onClose}>{tr("Close")}</button></>}>
    <Facts rows={[
      ["dlg.save", srcName, preview.source?.filename && preview.source.filename !== srcName ? preview.source.filename : null],
      ["Career", `${preview.scope?.career_label || tr("Career")} / ${preview.scope?.branch_label || "main"}`],
      ["In-game date", fmtDate(preview.source_date || preview.source?.valid_in_game_date), preview.source?.calendar_date_status === "VERIFIED" ? tr("Verified from save") : orDash(preview.source?.calendar_date_status)],
      ["Baseline", preview.baseline?.snapshot_id ? tr("Snapshot {value}", { value: pad2(preview.baseline.snapshot_id) }) : tr("Not available"), fmtDate(fullDate)],
    ]} />
    <Notice tone={tone} title={tr(label)}>
      {preview.action === "UNCHANGED_UPDATE"
        ? tr("This save is already in Scoutlas. Save your career in FC 27 or advance the calendar, then run Mini Update again.")
        : apiText(preview.reason) || null}
    </Notice>
    {preview.date_confirmation_required && <Notice tone="error" title={tr("Transfer deadline date")}>{tr("{value} is a special EA date. You can preview, but applying is disabled.", { value: orDash(preview.source?.valid_in_game_date) })}</Notice>}
    {!blocked && <div className={`dg-stats ${hasRatings ? "has-4" : ""}`}>
      <div><b>{num(team)}</b><span>{tr("Team changes")}</span></div>
      <div><b>{num(contract)}</b><span>{tr("Contract changes")}</span></div>
      {hasRatings && <div><b>{num(ratingCount)}</b><span>{tr("Rating changes")}</span></div>}
      <div><b>{reviews}</b><span>{tr("Needs review")}</span></div>
    </div>}
    {!blocked && hasRatings && <RatingMovers preview={preview} catalog={catalog} />}
    {!blocked && <p className="dg-hint">{hasRatings ? tr("OVR and potential are refreshed for every player. Attributes and PlayStyles stay as in the full snapshot, so import a full snapshot to refresh those. Open Players to check a specific player.") : tr("Ratings, potential, attributes and PlayStyles stay as in the full snapshot. Open Players to check a specific player.")}</p>}
    <details className="dg-details"><summary>{tr("Technical details")}</summary><dl>
      <div><dt>{tr("Source SHA")}</dt><dd>{preview.source?.sha256 || tr("Not available")}</dd></div>
      <div><dt>{tr("Projection")}</dt><dd>{preview.projection_version || tr("Not available")}</dd></div>
      <div><dt>{tr("Last Mini Update")}</dt><dd>{last?.mini_update_id ? tr("Mini {value} · {patch_date} · {value2}", { value: pad2(last.mini_update_id), patch_date: fmtDate(last.patch_date), value2: preview.baseline?.applied_mini_update_ids?.includes(last.mini_update_id) ? tr("included in baseline") : tr("not in baseline") }) : tr("None")}</dd></div>
    </dl></details>
    {ready && <Check checked={ack} onChange={setAck} title={tr("Apply this Mini Update")} text={hasRatings ? tr("Writes the verified team and contract changes plus every player's current OVR and potential. Your existing snapshots are never modified.") : tr("Writes the verified team and contract changes. Your existing snapshots are never modified.")} />}
  </Modal>;
}

export function SavePreflight({ preflight, busy, onClose, onConfirm }) {
  const candidates = preflight.candidates || [];
  const [selectedPath, setSelectedPath] = useState(candidates[0]?.path || "");
  const [userDate, setUserDate] = useState(candidates[0]?.valid_in_game_date || "");
  const [ack, setAck] = useState(false);
  const selected = candidates.find((c) => c.path === selectedPath) || candidates[0];
  const dateVerified = selected?.calendar_date_status === "VERIFIED" && Boolean(selected?.valid_in_game_date);
  const isFc27 = selected?.game_version === "fc27";
  const dateReady = dateVerified || (isFc27 && /^\d{4}-\d{2}-\d{2}$/.test(userDate));
  const shownDate = dateVerified ? selected.valid_in_game_date : userDate;
  return <Modal titleId="dg-fs-title" title={tr("Import full snapshot")} sub={tr("Saves every player as a permanent snapshot. The source save is never modified.")} onClose={onClose} wide
    footer={<><button type="button" className="dg-btn" onClick={onClose}>{tr("Cancel")}</button><button type="button" className="dg-btn is-primary" disabled={busy || !dateReady || !ack} onClick={() => onConfirm({ ...selected, user_confirmed_date: shownDate })}>{busy ? tr("Importing") : dateReady ? tr("Import snapshot") : tr("Date required")}</button></>}>
    {candidates.length > 1 && <div className="dg-pick" role="radiogroup" aria-label={tr("Matching save files")}>{candidates.map((c) => <label key={c.path} className={c.path === selectedPath ? "is-selected" : ""}>
      <input type="radio" name="save-candidate" checked={c.path === selectedPath} onChange={() => { setSelectedPath(c.path); setUserDate(c.valid_in_game_date || ""); setAck(false); }} />
      <span><strong>{c.save_slot_number != null ? tr("Save {save_slot_number}", { save_slot_number: c.save_slot_number }) : c.filename}</strong><small>{[c.valid_in_game_date ? fmtDate(c.valid_in_game_date) : tr("Date not available"), c.current_club, c.manager_name].filter(Boolean).join(" · ")}</small></span>
    </label>)}</div>}
    <Facts rows={[
      ["Destination", preflight.destination || tr("Career workspace")],
      ["dlg.save", selected?.save_slot_number != null ? tr("Save {save_slot_number}", { save_slot_number: selected.save_slot_number }) : tr("Slot not available"), selected?.filename],
      ["Team", orDash(selected?.current_club), orDash(selected?.manager_name)],
      ["In-game date", dateReady ? fmtDate(shownDate) : tr("Not verified"), dateReady ? (dateVerified ? tr("Verified from save") : tr("Confirmed by you")) : null, dateReady ? null : "error"],
    ]} />
    {isFc27 && !dateVerified && <label className="dg-field"><span>{tr("In-game date")}</span><input type="date" value={userDate} onChange={(event) => { setUserDate(event.target.value); setAck(false); }} /><small>{tr("Enter the date shown in FC 27 for this save. It is stored as confirmed by you.")}</small></label>}
    {!dateReady && <Notice tone="error" title={tr("Import blocked")}>{isFc27 ? tr("Enter the in-game date for this save to continue.") : tr("This save format does not prove the career date, so ages and contracts would be unreliable. Nothing was written.")}</Notice>}
    {dateReady && <Check checked={ack} onChange={setAck} title={tr("Import this full snapshot")} text={tr("It cannot be undone from this screen.")} />}
  </Modal>;
}

export function ImportAssignmentPicker({ activeScope, busy, onClose, onConfirm }) {
  const [careers, setCareers] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [mode, setMode] = useState(null);
  const [existingTarget, setExistingTarget] = useState("");
  const [branchCareerId, setBranchCareerId] = useState(activeScope?.career_id ? String(activeScope.career_id) : "");
  const [careerLabel, setCareerLabel] = useState("");
  const [branchLabel, setBranchLabel] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/careers", { signal: controller.signal }).then(async (response) => { const payload = await response.json(); if (!response.ok) throw new Error(apiText(payload.message) || tr("Careers could not be loaded.")); return payload; }).then((payload) => {
      const items = payload.careers || [];
      setCareers(items);
      const activeValue = activeScope?.career_id && activeScope?.branch_id ? `${activeScope.career_id}:${activeScope.branch_id}` : "";
      const available = items.flatMap((career) => (career.branches || []).map((branch) => `${career.career_id}:${branch.branch_id}`));
      setExistingTarget(available.includes(activeValue) ? activeValue : (available[0] || ""));
      if (!branchCareerId && items[0]) setBranchCareerId(String(items[0].career_id));
      if (!items.length) setMode("NEW_CAREER"); else setMode((m) => m || "EXISTING");
    }).catch((error) => { if (error.name !== "AbortError") setLoadError(error.message); });
    return () => controller.abort();
  }, [activeScope?.career_id, activeScope?.branch_id]);
  const options = (careers || []).flatMap((career) => (career.branches || []).map((branch) => ({ value: `${career.career_id}:${branch.branch_id}`, label: branch.label && branch.label !== "main" ? `${career.label} / ${branch.label}` : career.label, count: branch.snapshot_count })));
  const valid = mode === "EXISTING" ? Boolean(existingTarget) : mode === "NEW_CAREER" ? Boolean(careerLabel.trim()) : mode === "NEW_BRANCH" ? Boolean(branchCareerId && branchLabel.trim()) : false;
  const submit = (event) => {
    event?.preventDefault();
    if (!valid || busy) return;
    if (mode === "EXISTING") { const [careerId, branchId] = existingTarget.split(":").map(Number); onConfirm({ mode, careerId, branchId }); }
    else if (mode === "NEW_CAREER") onConfirm({ mode, careerLabel: careerLabel.trim() });
    else onConfirm({ mode, careerId: Number(branchCareerId), branchLabel: branchLabel.trim() });
  };
  const tabs = [["EXISTING", tr("Existing"), !options.length], ["NEW_CAREER", tr("New career"), false], ["NEW_BRANCH", tr("New branch"), !careers?.length]];
  return <Modal titleId="dg-ia-title" title={tr("Add a save")} sub={tr("Choose where this snapshot belongs, then pick the file.")} onClose={onClose}
    footer={<><button type="button" className="dg-btn" onClick={onClose}>{tr("Cancel")}</button><button type="button" className="dg-btn is-primary" disabled={busy || !valid} onClick={submit}>{busy ? tr("Importing") : tr("Choose save")}</button></>}>
    {loadError && <Notice tone="error" title={tr("Could not load careers")}>{loadError}</Notice>}
    {careers === null && !loadError ? <p className="dg-hint">{tr("Loading")}</p> : <form onSubmit={submit}>
      <div className="dg-seg" role="tablist">{tabs.map(([key, text, disabled]) => <button type="button" role="tab" aria-selected={mode === key} key={key} className={mode === key ? "is-on" : ""} disabled={disabled} onClick={() => setMode(key)}>{text}</button>)}</div>
      {mode === "EXISTING" && <label className="dg-field"><span>{tr("Career")}</span><select value={existingTarget} onChange={(event) => setExistingTarget(event.target.value)}>{options.map((o) => <option key={o.value} value={o.value}>{o.label} · {tr("{count} snapshots", { count: o.count })}</option>)}</select></label>}
      {mode === "NEW_CAREER" && <label className="dg-field"><span>{tr("Career name")}</span><input autoFocus maxLength="120" value={careerLabel} onChange={(event) => setCareerLabel(event.target.value)} placeholder={tr("e.g. My career")} /></label>}
      {mode === "NEW_BRANCH" && <div className="dg-row2"><label className="dg-field"><span>{tr("Career")}</span><select value={branchCareerId} onChange={(event) => setBranchCareerId(event.target.value)}>{(careers || []).map((c) => <option key={c.career_id} value={c.career_id}>{c.label}</option>)}</select></label><label className="dg-field"><span>{tr("Branch name")}</span><input maxLength="120" value={branchLabel} onChange={(event) => setBranchLabel(event.target.value)} placeholder={tr("e.g. alternate save")} /></label></div>}
    </form>}
  </Modal>;
}
