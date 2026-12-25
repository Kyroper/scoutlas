import { useMemo, useState } from "react";
import { GitCompareArrows, Star } from "lucide-react";
import { findSimilarPlayers } from "./playerAnalytics.js";
import { useI18n, perWeek, tr } from "./i18n.js";

export function SimilarPlayersPanel({
  player,
  catalog,
  onOpenPlayer,
  isWatched,
  onToggleWatchlist,
  isCompared,
  onToggleCompare,
  estimateMarketValue,
  formatEuroShort,
  displayPlayerName,
  presentationTeam,
}) {
  const { t } = useI18n();
  const [youngerOnly, setYoungerOnly] = useState(false);
  const [lowerWageOnly, setLowerWageOnly] = useState(false);
  const [expiringOnly, setExpiringOnly] = useState(false);
  const [samePosOnly, setSamePosOnly] = useState(true);
  const [pot80, setPot80] = useState(false);

  const matches = useMemo(
    () => findSimilarPlayers(player, catalog, {
      limit: 12,
      youngerOnly,
      lowerWageOnly,
      expiringOnly,
      samePosOnly,
      minPot: pot80 ? 80 : 0,
    }),
    [player, catalog, youngerOnly, lowerWageOnly, expiringOnly, samePosOnly, pot80],
  );

  if (!catalog?.length) return null;

  return (
    <section className="neon-similar-panel">
      <header className="nsp-head">
        <div>
          <h2>{t("sim.title")}</h2>
          <p>{t("sim.subtitle")}</p>
        </div>
        <div className="nsp-filters">
          <button type="button" className={samePosOnly ? "active" : ""} onClick={() => setSamePosOnly((v) => !v)}>{t("sim.samePos")}</button>
          <button type="button" className={youngerOnly ? "active" : ""} onClick={() => setYoungerOnly((v) => !v)}>{t("sim.younger")}</button>
          <button type="button" className={lowerWageOnly ? "active" : ""} onClick={() => setLowerWageOnly((v) => !v)}>{t("sim.lowerWage")}</button>
          <button type="button" className={expiringOnly ? "active" : ""} onClick={() => setExpiringOnly((v) => !v)}>{t("sim.expiring")}</button>
          <button type="button" className={pot80 ? "active" : ""} onClick={() => setPot80((v) => !v)}>{t("sim.pot80")}</button>
        </div>
      </header>

      {matches.length > 0 ? (
        <div className="nsp-table">
          <div className="nsp-row nsp-row-head">
            <span>{t("sim.match")}</span>
            <span>{tr("Player")}</span>
            <span>{tr("Pos")}</span>
            <span>{tr("Age")}</span>
            <span>OVR / POT</span>
            <span>{tr("Wage")}</span>
            <span>{tr("Est. value")}</span>
            <span>{tr("Contract")}</span>
            <span />
          </div>
          {matches.map(({ player: m, similarity }) => {
            const est = estimateMarketValue(m);
            const watched = isWatched(m.player_id);
            const compared = isCompared(m.player_id);
            return (
              <div key={m.occurrence_key || m.player_id} className="nsp-row" onClick={() => onOpenPlayer(m)}>
                <span className={`nsp-sim ${similarity >= 85 ? "high" : similarity >= 75 ? "mid" : ""}`}>{similarity}%</span>
                <span className="nsp-who">
                  <strong lang="en">{displayPlayerName(m)}</strong>
                  <small>{presentationTeam(m)}</small>
                </span>
                <span><i className="position-pill">{m.position || "—"}</i></span>
                <span className="num">{m.age ?? "—"}</span>
                <span className="num"><b>{m.overall ?? "—"}</b> / {m.potential ?? "—"}</span>
                <span className="num">{Number(m.weekly_wage) > 0 ? perWeek(formatEuroShort(Number(m.weekly_wage))) : "—"}</span>
                <span className="num">{est ? `≈ ${formatEuroShort(est.mid)}` : "—"}</span>
                <span className="num">{m.contract_year || "—"}{m.contract_years_remaining === 0 ? tr(" · Ends") : ""}</span>
                <span className="nsp-acts" onClick={(e) => e.stopPropagation()}>
                  <button
                    type="button"
                    className={`neon-mini-btn ${compared ? "active" : ""}`}
                    onClick={() => onToggleCompare(m)}
                    title={compared ? t("cmp.added") : t("cmp.add")}
                  >
                    <GitCompareArrows size={13} />
                  </button>
                  <button
                    type="button"
                    className={`neon-mini-btn star ${watched ? "active" : ""}`}
                    onClick={() => onToggleWatchlist(m)}
                    title={watched ? tr("Remove from watchlist") : tr("Add to watchlist")}
                  >
                    <Star size={13} fill={watched ? "currentColor" : "none"} />
                  </button>
                </span>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="nsp-empty">{t("sim.empty")}</p>
      )}
    </section>
  );
}
