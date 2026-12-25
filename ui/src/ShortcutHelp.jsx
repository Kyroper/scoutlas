import { useEffect } from "react";
import { Globe, Keyboard, X } from "lucide-react";
import { LANGUAGES, tr, useI18n } from "./i18n.js";

const SHORTCUTS = [
  ["Ctrl + K  /  /", "Focus global player, club & ID search"],
  ["↑  /  ↓", "Move through table or global search results"],
  ["Enter", "Open selected player profile"],
  ["C", "Open Compare overlay (when ≥ 2 players in tray)"],
  ["1 – 6", "Switch top tabs (Overview → Data Health)"],
  ["?", "Open shortcuts & preferences"],
  ["Esc", "Close open popover, modal or Compare overlay"],
];

export function ShortcutHelp({ open, onClose, autoOpenCareer, onToggleAutoOpen }) {
  const { lang, setLang, t } = useI18n();

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="neon-overlay-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <section className="neon-shortcuts-modal" role="dialog" aria-modal="true" aria-label={t("kb.title")}>
        <header className="ncm-head">
          <div>
            <h2><Keyboard size={18} /> {t("kb.title")}</h2>
          </div>
          <button type="button" className="ncm-close" onClick={onClose} aria-label={tr("Close")}>
            <X size={16} />
          </button>
        </header>

        <div className="nsm-body">
          <div className="nsm-prefs">
            <div className="nsm-pref-row">
              <span><Globe size={15} /> {t("kb.language")}</span>
              <div className="nsm-seg">
                {LANGUAGES.map((language) => <button key={language.code} type="button" className={lang === language.code ? "active" : ""} onClick={() => setLang(language.code)}>{language.label}</button>)}
              </div>
            </div>
            <label className="nsm-pref-check">
              <input type="checkbox" checked={Boolean(autoOpenCareer)} onChange={(e) => onToggleAutoOpen(e.target.checked)} />
              <span>{t("kb.autoOpen")}</span>
            </label>
          </div>

          <ul className="nsm-list">
            {SHORTCUTS.map(([keys, desc]) => (
              <li key={keys}>
                <kbd>{keys}</kbd>
                <span>{tr(desc)}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>
    </div>
  );
}
