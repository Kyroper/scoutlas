import { useEffect, useMemo, useState } from "react";
import { ArrowRight, ChevronDown } from "lucide-react";
import { apiText, num, tr } from "./i18n.js";
import { PlayerFlag, PlayerMonogram } from "./PlayerMarks.jsx";
import { displayPlayerName, known, snapshotDateLabel, snapshotName, teamDisplayName, teamLabel, valueOrDash } from "./playerHelpers.js";
import "./flat.css";
import "./watchlist.css";
import "./snapshots.css";

const ROW_LIMIT = 120;
const DIFF_TIMEOUT_MS = 90_000;
// Which figure opens first: the first of these that has players in it.
const OPENING_ORDER = ["up", "club", "new", "pot", "down", "ps", "gone"];

function clubSide(value) {
  if (!known(value)) return "—";
  return /^NG - FA/i.test(value) ? tr("Free agents (pool)") : teamDisplayName(value);
}

function Change({ row }) {
  if (row.kind === "club") return <span className="sn-move"><span className="fl-ellipsis" title={row.before}>{row.before}</span><ArrowRight size={15} aria-hidden="true" /><b className="fl-ellipsis" title={row.after}>{row.after}</b></span>;
  if (row.kind === "text") return <span className="sn-move"><b className="fl-ellipsis">{row.after}</b></span>;
  if (row.kind === "player") return <span className="sn-rate"><small>OVR</small><b>{valueOrDash(row.before)}</b><small>POT</small><b>{valueOrDash(row.after)}</b></span>;
  return <span className="sn-rate"><span>{row.before}</span><ArrowRight size={15} aria-hidden="true" /><b>{row.after}</b><em className={row.delta > 0 ? "is-up" : "is-down"}>{row.delta > 0 ? `+${row.delta}` : row.delta}</em></span>;
}

export default function Snapshots({ data, catalog = [], onDiffChange, onPlayer }) {
  const compatibleSnapshots = useMemo(() => data.snapshots.filter((snapshot) => snapshot.career_id === data.scope?.career_id && snapshot.branch_id === data.scope?.branch_id), [data]);
  const [baseline, setBaseline] = useState(null); const [target, setTarget] = useState(null); const [diff, setDiff] = useState(null); const [diffError, setDiffError] = useState(null); const [diffLoading, setDiffLoading] = useState(false);
  const [picked, setPicked] = useState(null);
  const scope = data.scope?.gender_scope; // the server counts only the players of this scope
  const catalogById = useMemo(() => new Map(catalog.map((player) => [player.player_id, player])), [catalog]);
  useEffect(() => { if (compatibleSnapshots.length < 2) { onDiffChange?.(null); setBaseline(null); setTarget(null); return; } setTarget((value) => compatibleSnapshots.some((snapshot) => snapshot.snapshot_id === value) ? value : compatibleSnapshots[0].snapshot_id); setBaseline((value) => compatibleSnapshots.some((snapshot) => snapshot.snapshot_id === value) ? value : compatibleSnapshots[1].snapshot_id); }, [compatibleSnapshots, onDiffChange]);
  useEffect(() => {
    const listed = (id) => compatibleSnapshots.some((snapshot) => snapshot.snapshot_id === id);
    if (!listed(baseline) || !listed(target) || baseline === target) { onDiffChange?.(null); setDiff(null); return; }
    const controller = new AbortController(); let active = true; let timedOut = false;
    const timeoutId = window.setTimeout(() => { timedOut = true; controller.abort(); }, DIFF_TIMEOUT_MS);
    setDiffLoading(true); setDiffError(null); setDiff(null);
    (async () => {
      const response = await fetch(`/api/diff?baseline=${baseline}&target=${target}`, { signal: controller.signal });
      const text = await response.text();
      let payload;
      try { payload = text ? JSON.parse(text) : null; } catch { throw new Error(tr("Comparison response was incomplete or invalid JSON.")); }
      if (!response.ok) throw new Error(apiText(payload?.message) || tr("Diff request failed ({status}).", { status: response.status }));
      if (!payload?.summary) throw new Error(tr("Comparison response did not include a summary."));
      return payload;
    })().then((payload) => {
      if (!active) return;
      setDiff(payload); onDiffChange?.(payload);
    }).catch((error) => {
      if (!active) return;
      setDiff(null); onDiffChange?.(null);
      setDiffError(timedOut ? tr("The comparison took too long.") : error.message);
    }).finally(() => {
      window.clearTimeout(timeoutId);
      if (active) setDiffLoading(false);
    });
    return () => { active = false; window.clearTimeout(timeoutId); controller.abort(); };
  }, [baseline, target, scope, compatibleSnapshots, onDiffChange]);

  const hasBaseline = compatibleSnapshots.length > 1 && baseline && target;
  const summary = diff?.summary || {};
  const figures = hasBaseline && diff ? [
    { key: "new", label: tr("New players"), value: summary.new_players },
    { key: "up", label: tr("Ratings up"), value: summary.overall_rating_up, up: true },
    { key: "down", label: tr("Ratings down"), value: summary.overall_rating_down },
    { key: "pot", label: tr("Potential changes"), value: summary.potential_changes },
    { key: "club", label: tr("Club changes"), value: summary.club_moves ?? summary.team_link_changes },
    { key: "ps", label: tr("PlayStyle+ gained"), value: summary.playstyle_plus_gained ?? summary.playstyle_plus_changes },
    { key: "gone", label: tr("No longer visible"), value: summary.disappeared_players },
  ] : [];
  const figure = figures.find((item) => item.key === picked) || OPENING_ORDER.map((key) => figures.find((item) => item.key === key)).find((item) => item?.value > 0) || figures[0] || null;
  const shown = figure?.key;

  const rows = useMemo(() => {
    if (!shown || !diff) return [];
    if (shown === "new" || shown === "gone") {
      return [...(shown === "new" ? diff.new_players : diff.disappeared_players) || []]
        .sort((a, b) => (Number(b.overall) || 0) - (Number(a.overall) || 0)).slice(0, ROW_LIMIT)
        .map((p) => ({ id: p.player_id, name: p.display_name || p.name, player: { ...p, ...catalogById.get(p.player_id) }, kind: "player", before: p.overall, after: p.potential }));
    }
    const events = diff.leading_events?.[{ up: "overall_up", down: "overall_down", pot: "potential", club: "club", ps: "playstyle_plus" }[shown]] || [];
    return events.map((event) => {
      const kind = shown === "club" ? "club" : shown === "ps" ? "text" : "rating";
      const side = kind === "club" ? clubSide : (value) => value;
      return { id: event.player_id, name: event.name, player: catalogById.get(event.player_id) || null, kind, before: side(event.before), after: side(event.after), delta: event.delta };
    });
  }, [shown, diff, catalogById]);

  const pickSnapshot = (id) => {
    if (!hasBaseline) return;
    if (id > baseline) setTarget(id); else if (id < target) setBaseline(id);
  };
  const savesLabel = compatibleSnapshots.length === 1 ? tr("1 save in this career.") : tr("{count} saves in this career.", { count: compatibleSnapshots.length });

  return <div className="page wb-page sn-page flat-ui">
    <aside className="wb-rail fl-scroll">
      <h1>{tr("Snapshots")}</h1>
      <div className="sn-list" role="list" aria-label={tr("Saves")}>
        {compatibleSnapshots.map((snapshot, index) => {
          const id = snapshot.snapshot_id;
          return <div role="listitem" key={id}><button type="button" className={`sn-save${hasBaseline && (id === target || id === baseline) ? " is-picked" : ""}`} onClick={() => pickSnapshot(id)} disabled={!hasBaseline}>
            <span>
              <b>{snapshotDateLabel(snapshot)}</b>
              <small>{[snapshotName(snapshot), snapshot.career_date_status === "CORRECTED" ? tr("date corrected") : null].filter(Boolean).join(" · ")}</small>
              <small title={snapshot.source_hash_short}>{tr("{count} players", { count: snapshot.player_count })}</small>
            </span>
            <span className="sn-marks">{index === 0 && <i>{tr("Active")}</i>}{hasBaseline && id === baseline && <i className="is-from">{tr("sn.from")}</i>}{hasBaseline && id === target && <i className="is-to">{tr("sn.to")}</i>}</span>
          </button></div>;
        })}
      </div>
      <p className="wb-note is-foot">{savesLabel}</p>
    </aside>

    <section className="wb-main" aria-label={tr("Compare two snapshots")}>
      {!hasBaseline
        ? <div className="wb-empty"><h2>{tr("Compare")}</h2><p>{tr("Import another save from this career to compare snapshots.")}</p></div>
        : <>
          <div className="wb-tools">
            <SnapshotSelect label={tr("sn.from")} value={baseline} onChange={setBaseline} snapshots={compatibleSnapshots} isDisabled={(snapshot) => target !== null && snapshot.snapshot_id >= target} />
            <ArrowRight size={18} aria-hidden="true" className="sn-arrow" />
            <SnapshotSelect label={tr("sn.to")} value={target} onChange={setTarget} snapshots={compatibleSnapshots} isDisabled={(snapshot) => baseline !== null && snapshot.snapshot_id <= baseline} />
          </div>
          {!diff
            ? <div className="wb-empty" role="status"><p>{diffLoading || !diffError ? tr("Building the comparison.") : tr("The comparison is unavailable. {value}", { value: diffError }).trim()}</p></div>
            : <>
              <div className="sn-figures" role="tablist" aria-label={tr("Compare")}>{figures.map((item) => <button type="button" key={item.key} role="tab" aria-selected={shown === item.key} onClick={() => setPicked(item.key)}>
                <b className={item.up && item.value > 0 ? "is-up" : ""}>{valueOrDash(typeof item.value === "number" ? num(item.value) : item.value)}</b><span>{item.label}</span>
              </button>)}</div>
              {(figure?.value > rows.length || (shown === "gone" && rows.length > 0)) && <p className="wb-note sn-info">{[
                figure?.value > rows.length && rows.length > 0 ? tr("The first {count} are listed.", { count: rows.length }) : null,
                shown === "gone" && rows.length > 0 ? tr("No longer visible does not mean retired. The save only shows the player is missing.") : null,
              ].filter(Boolean).join(" ")}</p>}
              {rows.length > 0
                ? <div className="sn-rows fl-scroll" key={shown}>{rows.map((row, index) => <PlayerRow key={`${row.id}-${index}`} row={row} onOpen={catalogById.has(row.id) ? () => onPlayer?.(row.id) : null} />)}</div>
                : <div className="wb-empty"><p>{tr("No players in this list.")}</p></div>}
            </>}
        </>}
    </section>
  </div>;
}

function PlayerRow({ row, onOpen }) {
  const { player } = row;
  const name = player ? displayPlayerName(player) : row.name;
  const position = player?.position || player?.positions?.[0];
  const detail = [known(position) ? position : null, row.kind === "club" ? null : player && known(player.team) ? teamLabel(player) : null, row.kind === "club" && player?.overall != null ? `OVR ${player.overall}` : null].filter(Boolean).join(" · ");
  const Tag = onOpen ? "button" : "div";
  return <Tag {...(onOpen ? { type: "button", onClick: onOpen } : {})} className="sn-row">
    <PlayerMonogram player={player} />
    <span className="sn-who"><b><span lang="en" className="fl-ellipsis">{known(name) ? name : tr("Player {value}", { value: row.id })}</span><PlayerFlag iso={player?.nationality_iso} name={player?.nationality_name || player?.nationality} /></b><small className="fl-ellipsis">{detail || "—"}</small></span>
    <Change row={row} />
  </Tag>;
}

function SnapshotSelect({ label, value, onChange, snapshots, isDisabled }) {
  return <label className="sn-select"><span>{label}</span><select value={value ?? ""} onChange={(event) => onChange(Number(event.target.value))}>{snapshots.map((snapshot) => <option key={snapshot.snapshot_id} value={snapshot.snapshot_id} disabled={isDisabled(snapshot)}>{snapshotName(snapshot)} ({snapshotDateLabel(snapshot)}){snapshot.career_date_status === "CORRECTED" ? tr(", date corrected") : ""}</option>)}</select><ChevronDown size={15} aria-hidden="true" /></label>;
}
