import { createContext, useContext } from "react";
import en from "./locales/en.json";
import es from "./locales/es.json";
import it from "./locales/it.json";
import tr_ from "./locales/tr.json";

// How interface text works:
// - tr("Weekly wage") uses the English text itself as the key, so en.json does not repeat it.
// - tr("Snapshot {id}", { id }) fills placeholders. {count} is written with the active number format
//   and also selects the plural form when the entry is { "one": "…", "other": "…" }.
// - Dotted keys such as "nav.overview" are for text whose English wording is not a safe key; they live in en.json.
// - VERIFIED / COMPUTED / HEURISTIC / UNKNOWN, OVR, POT and other data labels are never translated.
const MESSAGES = { en, tr: tr_, es, it };

export const LANGUAGES = [
  { code: "en", label: "English", locale: "en-GB" },
  { code: "tr", label: "Türkçe", locale: "tr-TR" },
  { code: "es", label: "Español", locale: "es-ES" },
  { code: "it", label: "Italiano", locale: "it-IT" },
];

let active = LANGUAGES[0];
let numberFormat = new Intl.NumberFormat(active.locale);
let pluralRules = new Intl.PluralRules(active.locale);

export function isLanguage(code) {
  return LANGUAGES.some((language) => language.code === code);
}

/** The system language if Scoutlas has it, otherwise English. */
export function systemLanguage() {
  const code = String(navigator.language || "").slice(0, 2).toLowerCase();
  return isLanguage(code) ? code : "en";
}

export function setActiveLanguage(code) {
  if (active.code === code) return;
  active = LANGUAGES.find((language) => language.code === code) || LANGUAGES[0];
  numberFormat = new Intl.NumberFormat(active.locale, { useGrouping: "always" });
  pluralRules = new Intl.PluralRules(active.locale);
  document.documentElement.lang = active.code;
}

export function activeLocale() {
  return active.locale;
}

export function num(value) {
  return numberFormat.format(value);
}

export function tr(text, params) {
  let message = MESSAGES[active.code][text] ?? en[text];
  if (message === undefined) {
    if (import.meta.env.DEV && active.code !== "en") (window.__i18nMissing ??= new Set()).add(text);
    message = text;
  }
  if (typeof message === "object") message = message[pluralRules.select(Number(params?.count))] ?? message.other;
  if (!params) return message;
  return message.replace(/\{(\w+)\}/g, (placeholder, name) => {
    if (!(name in params)) return placeholder;
    const value = params[name];
    if (value === null || value === undefined || value === false) return "";
    return name === "count" && typeof value === "number" ? num(value) : String(value);
  });
}

/** A weekly wage, e.g. "€45K/w". */
export function perWeek(amount) {
  return tr("{amount}/w", { amount });
}

/** "Right" / "Left" from the save, in full or as the one-letter form of the active language. */
export function footLabel(foot, short = false) {
  const side = String(foot || "").toLowerCase();
  if (side === "right") return short ? tr("foot.rightShort") : tr("foot.right");
  if (side === "left") return short ? tr("foot.leftShort") : tr("foot.left");
  return foot;
}

const REASON_TEXT = {
  DATE_UNKNOWN: "In-game date unknown",
  BASELINE_DATE_UNKNOWN: "The active full snapshot has no verified date.",
  SOURCE_UNREADABLE: "The save file could not be read",
  CAREER_SAVE_LINK_UNVERIFIED: "Could not be linked to this career",
  SOURCE_ALREADY_PROCESSED: "Already applied",
  SOURCE_DATE_NOT_NEWER_THAN_BASELINE: "Not newer than the full snapshot",
  SOURCE_HASH_CHANGED: "The save changed during the preview. Run Mini Update again.",
  PATCH_FINGERPRINT_CHANGED: "The save changed during the preview. Run Mini Update again.",
  NO_SCOPE_MATCH: "No save matches this career",
};

/** Text that comes from the local API: known messages are translated, anything else is shown as sent. */
export function apiText(message) {
  if (typeof message !== "string" || !message) return message;
  const text = REASON_TEXT[message] || message;
  return MESSAGES[active.code][text] === undefined ? text : tr(text);
}

export const I18nContext = createContext({ lang: "en", setLang: () => {}, t: tr });

export function useI18n() {
  return useContext(I18nContext);
}

/** An in-game day such as "6 January 2028", or null when the save has no usable date. */
export function dayLabel(value, month = "long") {
  const date = value ? new Date(`${String(value).slice(0, 10)}T12:00:00Z`) : null;
  if (!date || Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat(active.locale, { day: "numeric", month, year: "numeric" }).format(date);
}
