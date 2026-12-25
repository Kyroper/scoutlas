import React, { useCallback, useEffect, useState } from "react";
import { Modal } from "./Dialogs.jsx";
import { activeLocale, apiText, tr } from "./i18n.js";

function size(bytes) {
  const mb = (Number(bytes) || 0) / (1024 * 1024);
  const [value, unit] = mb >= 1024 ? [mb / 1024, "GB"] : [mb, "MB"];
  return `${new Intl.NumberFormat(activeLocale(), { maximumFractionDigits: unit === "GB" ? 1 : 0 }).format(value)} ${unit}`;
}

/** Disk use of the Scoutlas data folder, and the confirmed cleaning of replaced save copies. */
export default function StoragePanel({ refreshKey }) {
  const [info, setInfo] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);

  const load = useCallback((signal) => fetch("/api/storage", { signal })
    .then((response) => (response.ok ? response.json() : null))
    .then((payload) => { if (payload?.status === "ready") setInfo(payload); })
    .catch(() => {}), []);
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load, refreshKey]);

  const clean = async () => {
    setBusy(true); setNote(null);
    try {
      const response = await fetch("/api/storage/cleanup", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirmation: "CLEAN" }) });
      const payload = await response.json();
      if (!response.ok) throw new Error(apiText(payload.message) || tr("The old copies could not be cleaned."));
      if (payload.storage?.status === "ready") setInfo(payload.storage);
      setNote({ text: tr("{size} freed.", { size: size(payload.freed_bytes) }) });
    } catch (error) { setNote({ text: error.message, warn: true }); } finally { setBusy(false); setConfirming(false); }
  };

  if (!info) return null;
  const cleanable = info.cleanable || {};
  const rows = [
    ["Player history", info.database],
    ["Save copies", info.save_copies],
    ["Backups", info.backups],
    ["Prepared views and images", info.cache],
  ];
  return <section className="dh-block dh-panel">
    <h2>{tr("Disk space")}</h2>
    <p>{tr("Scoutlas uses {used}. {free} is free on this drive.", { used: size(info.total), free: size(info.free) })}</p>
    <dl>{rows.map(([label, bytes]) => <div key={label}><dt>{tr(label)}</dt><dd>{size(bytes)}</dd></div>)}</dl>
    {cleanable.files > 0 && <div className="dh-act">
      <span>{tr("{count} old save copies are no longer needed ({size}).", { count: cleanable.files, size: size(cleanable.bytes) })}</span>
      <button type="button" className="fl-btn" onClick={() => setConfirming(true)} disabled={busy}>{tr("Clean old copies")}</button>
    </div>}
    {note && <p className={note.warn ? "is-warn" : ""} role="status">{note.text}</p>}
    {confirming && <Modal title={tr("Clean old copies?")} titleId="storage-clean-title" onClose={() => { if (!busy) setConfirming(false); }}
      footer={<><button type="button" className="dg-btn" onClick={() => setConfirming(false)} disabled={busy}>{tr("Cancel")}</button><button type="button" className="dg-btn is-primary" onClick={clean} disabled={busy}>{busy ? tr("Cleaning…") : tr("Clean")}</button></>}>
      <p className="dg-hint">{tr("This removes the copies Scoutlas made of older saves ({size}). Your saves in the game are not touched, and your squad history and match minutes stay.", { size: size(cleanable.bytes) })}</p>
    </Modal>}
  </section>;
}
