import { useEffect, useMemo, useState } from "react";
import { ArrowRight, GitCompareArrows, Sparkles, Star, Trash2, X } from "lucide-react";
import { footLabel, perWeek, tr, useI18n } from "./i18n.js";

const ATTR_CATEGORIES = [
  {
    key: "physical",
    labelKey: "cmp.catPhysical",
    fields: [
      ["acceleration", "Acceleration"], ["sprint_speed", "Sprint speed"], ["agility", "Agility"],
      ["balance", "Balance"], ["jumping", "Jumping"], ["stamina", "Stamina"],
      ["strength", "Strength"], ["reactions", "Reactions"],
    ],
  },
  {
    key: "mental",
    labelKey: "cmp.catMental",
    fields: [
      ["aggression", "Aggression"], ["attacking_position", "Positioning"], ["composure", "Composure"],
      ["interceptions", "Interceptions"], ["defensive_awareness", "Def. awareness"], ["vision", "Vision"],
      ["standing_tackle", "Standing tackle"], ["sliding_tackle", "Sliding tackle"],
    ],
  },
  {
    key: "technical",
    labelKey: "cmp.catTechnical",
    fields: [
      ["ball_control", "Ball control"], ["crossing", "Crossing"], ["curve", "Curve"],
      ["dribbling", "Dribbling"], ["finishing", "Finishing"], ["free_kick_accuracy", "FK accuracy"],
      ["heading_accuracy", "Heading"], ["long_passing", "Long passing"], ["long_shots", "Long shots"],
      ["penalties", "Penalties"], ["short_passing", "Short passing"], ["shot_power", "Shot power"],
      ["volleys", "Volleys"],
    ],
  },
  {
    key: "gk",
    labelKey: "cmp.catGk",
    fields: [
      ["gk_diving", "GK Diving"], ["gk_handling", "GK Handling"], ["gk_kicking", "GK Kicking"],
      ["gk_positioning", "GK Positioning"], ["gk_reflexes", "GK Reflexes"],
    ],
  },
];

function numOf(value) {
  const n = Number(value);
  return value !== null && value !== undefined && value !== "" && Number.isFinite(n) ? n : null;
}

function statTier(val) {
  if (val === null) return "";
  if (val >= 85) return "tier-elite";
  if (val >= 75) return "tier-high";
  if (val >= 65) return "tier-mid";
  if (val >= 50) return "tier-low";
  return "tier-sub";
}

function bestIndexes(values, mode = "max") {
  const nums = values.map((v) => numOf(v));
  const valid = nums.filter((v) => v !== null);
  if (valid.length < 2) return new Set();
  const target = mode === "min" ? Math.min(...valid) : Math.max(...valid);
  const allEqual = valid.every((v) => v === target);
  if (allEqual) return new Set();
  const set = new Set();
  nums.forEach((v, idx) => { if (v === target) set.add(idx); });
  return set;
}

export function CompareDock({
  players,
  open,
  onOpen,
  onOpenWorkbench,
  onClose,
  onRemove,
  onClear,
  onOpenPlayer,
  isWatched,
  onToggleWatchlist,
  cardStats,
  estimateMarketValue,
  formatEuroShort,
  displayPlayerName,
  presentationTeam,
}) {
  const { t } = useI18n();
  const [cat, setCat] = useState("all");
  const [onlyDiff, setOnlyDiff] = useState(false);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [open, onClose]);

  const allGk = useMemo(() => players.length > 0 && players.every((p) => String(p.position || "").toUpperCase() === "GK"), [players]);

  const visibleCategories = useMemo(() => {
    if (cat === "all") return allGk ? ATTR_CATEGORIES.filter((c) => c.key === "gk" || c.key === "physical") : ATTR_CATEGORIES.filter((c) => c.key !== "gk");
    return ATTR_CATEGORIES.filter((c) => c.key === cat);
  }, [cat, allGk]);

  if (!players.length) return null;

  const summaryRows = [
    { label: "OVR", get: (p) => numOf(p.overall), fmt: (v) => v ?? "—", mode: "max" },
    { label: "POT", get: (p) => numOf(p.potential), fmt: (v) => v ?? "—", mode: "max" },
    {
      label: tr("Growth"),
      get: (p) => (numOf(p.potential) !== null && numOf(p.overall) !== null ? Math.max(0, numOf(p.potential) - numOf(p.overall)) : null),
      fmt: (v) => (v !== null ? `+${v}` : "—"),
      mode: "max",
    },
    { label: tr("Age"), get: (p) => numOf(p.age), fmt: (v) => (v !== null ? `${v}` : "—"), mode: "min" },
    { label: tr("Height"), get: (p) => numOf(p.height_cm), fmt: (v) => (v !== null ? `${v} cm` : "—"), mode: "max" },
    {
      label: "WF / SM",
      get: (p) => (numOf(p.weak_foot) ?? 0) + (numOf(p.skill_moves) ?? 0),
      fmt: (_v, p) => `${p.weak_foot ?? "—"}★ / ${p.skill_moves ?? "—"}★ · ${p.preferred_foot ? footLabel(p.preferred_foot, true) : "—"}`,
      mode: "max",
    },
    {
      label: tr("Contract"),
      get: (p) => numOf(p.contract_year),
      fmt: (v, p) => (v ? `${v}${p.contract_years_remaining === 0 ? tr(" (Ends)") : ""}` : "—"),
      mode: "none",
    },
    {
      label: tr("Weekly wage"),
      get: (p) => { const w = numOf(p.weekly_wage); return w && w > 0 ? w : null; },
      fmt: (v) => (v !== null ? perWeek(formatEuroShort(v)) : "—"),
      mode: "min",
    },
    {
      label: tr("Est. value (HEURISTIC)"),
      get: (p) => { const e = estimateMarketValue(p); return e ? e.mid : null; },
      fmt: (v) => (v !== null ? `≈ ${formatEuroShort(v)}` : "—"),
      mode: "min",
    },
    {
      label: tr("Release clause"),
      get: (p) => { const c = numOf(p.release_clause); return c && c > 0 ? c : null; },
      fmt: (v) => (v !== null ? formatEuroShort(v) : tr("None")),
      mode: "min",
    },
    {
      label: tr("Reputation"),
      get: (p) => numOf(p.international_reputation),
      fmt: (v) => (v ? "★".repeat(v) : "—"),
      mode: "max",
    },
  ];

  const cardRows = cardStats(players[0]).map((c, idx) => ({
    key: c.key,
    label: c.short,
    values: players.map((p) => cardStats(p)[idx]?.value ?? null),
  }));

  return (
    <>
      <div className="neon-compare-dock" role="region" aria-label={t("cmp.trayTitle")}>
        <div className="ncd-label">
          <GitCompareArrows size={15} />
          <strong>{t("cmp.trayTitle")}</strong>
          <span>{players.length}/4</span>
        </div>
        <div className="ncd-chips">
          {players.map((p) => (
            <div key={p.player_id} className="ncd-chip">
              <span className="ncd-pos">{p.position || "—"}</span>
              <button type="button" className="ncd-name" onClick={() => onOpenPlayer(p)} title={presentationTeam(p)}>
                {displayPlayerName(p)}
              </button>
              <b className="ncd-ovr">{p.overall ?? "—"}/{p.potential ?? "—"}</b>
              <button type="button" className="ncd-rm" onClick={() => onRemove(p.player_id)} aria-label={tr("Remove {item}", { item: displayPlayerName(p) })}>
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
        <div className="ncd-actions">
          <button
            type="button"
            className="ncd-clear"
            onClick={() => players.forEach((p) => { if (!isWatched(p.player_id)) onToggleWatchlist(p); })}
            title={tr("Pin all compared players to Watchlist")}
          >
            <Star size={13} />
          </button>
          <button type="button" className="ncd-clear" onClick={onClear} title={t("cmp.clear")}>
            <Trash2 size={13} />
          </button>
          {onOpenWorkbench && (
            <button
              type="button"
              className="ncd-open"
              onClick={onOpenWorkbench}
              title={tr("Open full Compare Workbench in Watchlist")}
            >
              <GitCompareArrows size={14} />
              <span>{tr("Watchlist Compare ({count})", { count: players.length })}</span>
            </button>
          )}
          <button
            type="button"
            className="ncd-clear"
            disabled={players.length < 2}
            onClick={onOpen}
            title={players.length < 2 ? t("cmp.needTwo") : tr("Quick overlay popup")}
          >
            <ArrowRight size={13} />
          </button>
        </div>
      </div>

      {open && (
        <div
          className="neon-overlay-backdrop"
          role="presentation"
          onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}
        >
          <section className="neon-compare-modal" role="dialog" aria-modal="true" aria-label={t("cmp.trayTitle")}>
            <header className="ncm-head">
              <div>
                <h2>{`${t("cmp.compare")} · ${tr("{count} players", { count: players.length })}`}</h2>
                <p>{tr("Green highlights mark the leading value per row (lower for age, wage and cost).")}</p>
              </div>
              <div className="ncm-head-actions">
                <button type="button" className="ncm-ghost" onClick={onClear}>
                  <Trash2 size={14} /><span>{t("cmp.clear")}</span>
                </button>
                <button type="button" className="ncm-close" onClick={onClose} aria-label={t("cmp.close")}>
                  <X size={16} />
                </button>
              </div>
            </header>

            <div className="ncm-body">
              <div className="ncm-grid ncm-players-head" style={{ "--cols": players.length }}>
                <div className="ncm-row-label" />
                {players.map((p) => {
                  const watched = isWatched(p.player_id);
                  return (
                    <div key={p.player_id} className="ncm-player-col">
                      <div className="ncm-p-top">
                        <span className="position-pill">{p.position || "—"}</span>
                        <div className="ncm-p-btns">
                          <button type="button" className={`ncm-icon ${watched ? "is-star" : ""}`} onClick={() => onToggleWatchlist(p)} title={watched ? tr("Remove from watchlist") : tr("Add to watchlist")}>
                            <Star size={13} fill={watched ? "currentColor" : "none"} />
                          </button>
                          <button type="button" className="ncm-icon" onClick={() => { onClose(); onOpenPlayer(p); }} title={t("cmp.openProfile")}>
                            <ArrowRight size={13} />
                          </button>
                          <button type="button" className="ncm-icon" onClick={() => onRemove(p.player_id)} title={tr("Remove")}>
                            <X size={13} />
                          </button>
                        </div>
                      </div>
                      <strong lang="en" className="ncm-p-name">{displayPlayerName(p)}</strong>
                      <small className="ncm-p-team">{presentationTeam(p)}</small>
                      <div className="ncm-p-badges">
                        <span className="ncm-badge-ovr">OVR {p.overall ?? "—"}</span>
                        <span className="ncm-badge-pot">POT {p.potential ?? "—"}</span>
                        {p.is_one_club_player === true && <span className="trait-badge one-club">{tr("1 CLUB")}</span>}
                        {p.is_injury_prone === true && <span className="trait-badge injury">{tr("INJURY PRONE")}</span>}
                      </div>
                    </div>
                  );
                })}
              </div>

              <div className="ncm-section">
                <h3>{t("cmp.summary")}</h3>
                {summaryRows.map((row) => {
                  const vals = players.map((p) => row.get(p));
                  const winners = row.mode === "none" ? new Set() : bestIndexes(vals, row.mode);
                  return (
                    <div key={row.label} className="ncm-grid ncm-data-row" style={{ "--cols": players.length }}>
                      <span className="ncm-row-label">{row.label}</span>
                      {players.map((p, idx) => (
                        <span key={p.player_id} className={`ncm-cell ${winners.has(idx) ? "is-best" : ""}`}>
                          {row.fmt(vals[idx], p)}
                        </span>
                      ))}
                    </div>
                  );
                })}
              </div>

              <div className="ncm-section">
                <h3>{t("cmp.coreStats")}</h3>
                {cardRows.map((row) => {
                  const winners = bestIndexes(row.values, "max");
                  return (
                    <div key={row.key} className="ncm-grid ncm-bar-row" style={{ "--cols": players.length }}>
                      <span className="ncm-row-label">{row.label}</span>
                      {players.map((p, idx) => {
                        const val = row.values[idx];
                        return (
                          <div key={p.player_id} className={`ncm-bar-cell ${winners.has(idx) ? "is-best" : ""}`}>
                            <b className={statTier(val)}>{val ?? "—"}</b>
                            <span className="ncm-bar-track"><i style={{ width: `${Math.min(100, val || 0)}%` }} className={statTier(val)} /></span>
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>

              <div className="ncm-section">
                <h3>{t("cmp.playstyles")} &amp; {t("roles.title")}</h3>
                <div className="ncm-grid ncm-ps-row" style={{ "--cols": players.length }}>
                  <span className="ncm-row-label">PlayStyles</span>
                  {players.map((p) => {
                    const plus = Array.isArray(p.playstyles_plus) ? p.playstyles_plus : [];
                    const std = Array.isArray(p.playstyles) ? p.playstyles : [];
                    return (
                      <div key={p.player_id} className="ncm-ps-list">
                        {plus.map((ps, i) => <span key={`p-${i}`} className="ncm-ps plus"><Sparkles size={10} />{ps.name || ps}+</span>)}
                        {std.map((ps, i) => <span key={`s-${i}`} className="ncm-ps">{ps.name || ps}</span>)}
                        {!plus.length && !std.length && <span className="ncm-muted">—</span>}
                      </div>
                    );
                  })}
                </div>
                <div className="ncm-grid ncm-ps-row" style={{ "--cols": players.length }}>
                  <span className="ncm-row-label">{t("roles.short")}</span>
                  {players.map((p) => {
                    const roles = Array.isArray(p.player_roles) ? p.player_roles : [];
                    return (
                      <div key={p.player_id} className="ncm-ps-list">
                        {roles.slice(0, 6).map((r, i) => (
                          <span key={`r-${i}`} className={`neon-role-chip ${r.tier === "++" ? "pp" : ""}`}>
                            <b>{r.position}</b> {r.name}<em>{r.tier}</em>
                          </span>
                        ))}
                        {!roles.length && <span className="ncm-muted">—</span>}
                      </div>
                    );
                  })}
                </div>
              </div>

              <div className="ncm-section">
                <div className="ncm-attr-head">
                  <h3>{t("cmp.detailedAttrs")}</h3>
                  <div className="ncm-attr-controls">
                    <div className="ncm-cat-pills">
                      <button type="button" className={cat === "all" ? "active" : ""} onClick={() => setCat("all")}>{t("cmp.allAttrs")}</button>
                      {ATTR_CATEGORIES.map((c) => (
                        <button key={c.key} type="button" className={cat === c.key ? "active" : ""} onClick={() => setCat(c.key)}>{t(c.labelKey)}</button>
                      ))}
                    </div>
                    <label className="ncm-diff-toggle">
                      <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} />
                      <span>{t("cmp.onlyDiff")}</span>
                    </label>
                  </div>
                </div>

                {visibleCategories.map((group) => {
                  const rows = group.fields.filter(([key]) => {
                    if (!onlyDiff) return true;
                    const vals = players.map((p) => numOf(p[key])).filter((v) => v !== null);
                    if (vals.length < 2) return false;
                    return Math.max(...vals) - Math.min(...vals) >= 5;
                  });
                  if (!rows.length) return null;
                  return (
                    <div key={group.key} className="ncm-attr-group">
                      <h4>{t(group.labelKey)}</h4>
                      {rows.map(([key, label]) => {
                        const vals = players.map((p) => numOf(p[key]));
                        const winners = bestIndexes(vals, "max");
                        const valid = vals.filter((v) => v !== null);
                        const spread = valid.length >= 2 ? Math.max(...valid) - Math.min(...valid) : 0;
                        return (
                          <div key={key} className={`ncm-grid ncm-attr-row ${spread >= 10 ? "is-big-diff" : ""}`} style={{ "--cols": players.length }}>
                            <span className="ncm-row-label">{tr(label)}{spread >= 5 && <em>Δ{spread}</em>}</span>
                            {players.map((p, idx) => (
                              <span key={p.player_id} className={`ncm-cell num ${statTier(vals[idx])} ${winners.has(idx) ? "is-best" : ""}`}>
                                {vals[idx] ?? "—"}
                              </span>
                            ))}
                          </div>
                        );
                      })}
                    </div>
                  );
                })}
              </div>
            </div>
          </section>
        </div>
      )}
    </>
  );
}
