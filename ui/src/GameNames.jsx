import React, { useCallback, useEffect, useState } from "react";
import { Modal } from "./Dialogs.jsx";
import { activeLocale, apiText, num, tr } from "./i18n.js";

/** Player names come from the user's own game: what was read, and choosing the game when it was not found. */
function useGameNames(refreshKey) {
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [warning, setWarning] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    fetch("/api/names", { signal: controller.signal })
      .then((response) => (response.ok ? response.json() : null))
      .then((payload) => { if (payload) setInfo(payload); })
      .catch(() => {});
    return () => controller.abort();
  }, [refreshKey]);
  /** Opens the Windows file window. Resolves to the name source, or null when nothing usable was chosen. */
  const choose = useCallback(async () => {
    setBusy(true); setWarning("");
    try {
      const response = await fetch("/api/names/choose-game", { method: "POST" });
      const payload = await response.json();
      if (!response.ok || payload.status === "dialog_unavailable") throw new Error(apiText(payload.message) || tr("The game folder could not be opened."));
      if (payload.status !== "selected") return null;
      setInfo(payload.names);
      return payload.names;
    } catch (error) { setWarning(error.message); return null; } finally { setBusy(false); }
  }, []);
  return { info, busy, warning, choose };
}

function problem(info) {
  return info?.status === "NO_MATCH"
    ? tr("The game was found, but its player names do not match this save.")
    : tr("Scoutlas reads player names from your own game, and it could not find EA SPORTS FC 27 on this computer.");
}

/** Shown when an import stops because names are missing. `onReady(withoutNames)` starts the import again. */
export function GameNamesDialog({ onReady, onClose }) {
  const { info, busy, warning, choose } = useGameNames();
  return <Modal title={tr("Player names are missing")} titleId="game-names-title" onClose={() => { if (!busy) onClose(); }}
    footer={<>
      <button type="button" className="dg-btn" onClick={() => onReady(true)} disabled={busy}>{tr("Continue without names")}</button>
      <button type="button" className="dg-btn is-primary" onClick={async () => { if (await choose()) onReady(false); }} disabled={busy}>{busy ? tr("Reading names…") : tr("Choose FC27.exe")}</button>
    </>}>
    <p className="dg-hint">{problem(info)}</p>
    <p className="dg-hint">{tr("Without names the career still opens, but players and nations stay unnamed. You can choose the game later in Data health.")}</p>
    {warning && <p className="dg-hint" role="alert">{warning}</p>}
  </Modal>;
}

/** Data Health section about the name source. */
export default function GameNamesPanel({ refreshKey, onRead }) {
  const { info, busy, warning, choose } = useGameNames(refreshKey);
  if (!info || info.status === "NOT_READ") return null;
  const ready = info.status === "READY";
  const readAt = info.read_at ? new Intl.DateTimeFormat(activeLocale(), { day: "numeric", month: "long", year: "numeric" }).format(new Date(info.read_at)) : "";
  return <section className="dh-block dh-panel">
    <h2>{tr("Player names")}</h2>
    <p className={ready ? "" : "is-warn"}>{ready ? tr("{count} names were read from your own game on {date}.", { count: num(info.names), date: readAt }) : problem(info)}</p>
    {!ready && <div className="dh-act">
      <span>{tr("Choose FC27.exe in the game folder and the names are filled in.")}</span>
      <button type="button" className="fl-btn" onClick={async () => { const next = await choose(); if (next?.status === "READY") onRead?.(); }} disabled={busy}>{busy ? tr("Reading names…") : tr("Choose FC27.exe")}</button>
    </div>}
    {warning && <p className="is-warn" role="alert">{warning}</p>}
  </section>;
}
