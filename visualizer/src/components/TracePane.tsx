import { useEffect, useMemo, useRef, useState } from "react";
import { Archive, ArrowDownToLine, ChevronLeft, ChevronRight, Filter, List, Search, Terminal, Waypoints } from "lucide-react";
import type { RecordedEntry } from "../api/types";
import { Splitter, useStoredSize } from "./Splitter";
import { eventLabel, eventTarget, eventTone, formatNumber, formatTime } from "../debugTrace";

interface Props {
  connected: boolean;
  entries: RecordedEntry[];
  selectedSeq: number | null;
  viewingLive: boolean;
  runId: string | null;
  archiveId: string | null;
  liveRunId: string | undefined;
  historyError: string;
  loading: boolean;
  onSelect: (entry: RecordedEntry) => void;
  onLive: () => void;
  onArchive: (id: string) => void;
  onListRuns: () => Promise<string[]>;
}

const PLOT_SIZE = 48;
const PLOT_HEIGHT = { initial: 56, min: 40, max: 280 };

export function TracePane({
  connected, entries, selectedSeq, viewingLive, runId, archiveId, liveRunId, historyError, loading, onSelect, onLive, onArchive, onListRuns,
}: Props) {
  const [query, setQuery] = useState("");
  const [issuesOnly, setIssuesOnly] = useState(false);
  const [showRuns, setShowRuns] = useState(false);
  const [runs, setRuns] = useState<string[]>([]);
  const [plotHeight, setPlotHeight, resetPlotHeight] = useStoredSize("overviewHeight", PLOT_HEIGHT.initial);
  const traceBody = useRef<HTMLDivElement>(null);
  const selectedRow = useRef<HTMLButtonElement>(null);

  const events = useMemo(() => {
    const term = query.trim().toLowerCase();
    return [...entries].reverse().filter((entry) => {
      if (issuesOnly && eventTone(entry) === "normal") return false;
      if (!term) return true;
      return [
        `#${entry.seq}`, entry.event.harness, eventLabel(entry.event), eventTarget(entry.event),
        entry.event.event_type, entry.event.raw_event_name, entry.decision.action, entry.decision.reason,
        ...entry.decision.violations.flatMap((violation) => [violation.code, violation.message]),
      ].some((value) => value?.toLowerCase().includes(term));
    });
  }, [entries, query, issuesOnly]);

  useEffect(() => {
    if (viewingLive && traceBody.current) traceBody.current.scrollTop = 0;
  }, [viewingLive, runId]);

  useEffect(() => {
    const row = selectedRow.current;
    const container = traceBody.current;
    if (!row || !container) return;
    const viewport = container.getBoundingClientRect();
    const element = row.getBoundingClientRect();
    if (element.top < viewport.top || element.bottom > viewport.bottom) {
      row.scrollIntoView({ block: "nearest" });
    }
  }, [selectedSeq, runId]);

  const selectedIndex = selectedSeq === null ? entries.length - 1 : entries.findIndex(({ seq }) => seq === selectedSeq);
  const plotStart = Math.max(0, Math.min(selectedIndex - Math.floor(PLOT_SIZE / 2), entries.length - PLOT_SIZE));
  const plotEntries = entries.slice(plotStart, plotStart + PLOT_SIZE);
  const selectedEntry = entries[selectedIndex];

  return (
    <section className="trace pane" aria-label="Hook trace">
      <div className="pane-heading trace-heading">
        <List size={17} /><h2>Hook trace</h2>
        <span className="count mono">{formatNumber(entries.length)}</span>
        <div className="heading-actions">
          <button
            disabled={!connected}
            aria-expanded={showRuns}
            onClick={() => {
              if (!showRuns) void onListRuns().then(setRuns);
              setShowRuns(!showRuns);
            }}
          ><Archive size={14} /> Recordings</button>
          <button className={viewingLive ? "follow-live" : "primary"} onClick={() => {
            onLive();
            if (traceBody.current) traceBody.current.scrollTop = 0;
          }} aria-pressed={viewingLive}>
            <ArrowDownToLine size={14} />{viewingLive ? "Following live" : "Return to live"}
          </button>
        </div>
      </div>
      {showRuns && (
        <div className="recordings">
          <label className="field-label" htmlFor="recording-select">Recording</label>
          <select id="recording-select" value={archiveId ?? ""} onChange={(event) => {
            if (event.target.value) onArchive(event.target.value);
            else onLive();
          }}>
            <option value="">Live run</option>
            {[...new Set([...(archiveId ? [archiveId] : []), ...runs])].filter((id) => id !== liveRunId).sort().reverse().map((id) => (
              <option key={id} value={id}>{id}</option>
            ))}
          </select>
          {!runs.some((id) => id !== liveRunId) && <span className="muted">No previous recordings found.</span>}
        </div>
      )}
      <div className="trace-toolbar">
        <label className="search-field">
          <Search size={15} />
          <input type="search" aria-label="Filter events" placeholder="Filter events…" value={query} onChange={(event) => setQuery(event.target.value)} />
        </label>
        <button className="filter-button" aria-pressed={issuesOnly} onClick={() => setIssuesOnly(!issuesOnly)}><Filter size={13} /> Issues only</button>
        {(query || issuesOnly) && <span className="match-count muted mono">{events.length} match{events.length === 1 ? "" : "es"}</span>}
      </div>

      <div className="trace-columns trace-labels" aria-hidden="true">
        <span>Seq</span><span>Time</span><span>Event</span><span>Target</span><span>Decision</span>
      </div>
      <div className={viewingLive ? "trace-body live-trace" : "trace-body"} ref={traceBody}>
        {historyError && <p className="inline-alert" role="status">Recording unavailable. {historyError}</p>}
        {events.length ? (
          <ol className="trace-list">
            {events.map((entry) => (
              <li key={entry.seq}>
                <button
                  ref={entry.seq === selectedSeq ? selectedRow : null}
                  className={`trace-columns trace-row ${eventTone(entry)}`}
                  aria-pressed={entry.seq === selectedSeq}
                  onClick={() => onSelect(entry)}
                >
                  <span className="mono sequence">#{entry.seq}</span>
                  <span className="mono event-time">{formatTime(entry.timestamp)}</span>
                  <span className="row-event"><code title={eventLabel(entry.event)}>{eventLabel(entry.event)}</code><small>{entry.event.harness}</small></span>
                  <code className="truncate target" title={eventTarget(entry.event) ?? undefined}>{eventTarget(entry.event) ?? "—"}</code>
                  <span className="decision" title={entry.decision.reason ?? undefined}>{entry.decision.action.replaceAll("_", " ")}{entry.decision.violations.length > 0 && <span className="issue-count"> · {entry.decision.violations.length}</span>}</span>
                </button>
              </li>
            ))}
          </ol>
        ) : (
          <div className="empty-state">
            <span className="empty-icon"><Terminal size={20} /></span>
            <strong>{loading ? "Loading recording…" : entries.length ? "No matching events" : archiveId ? "No recorded events" : connected ? "Waiting for hook events" : "Waiting for the daemon"}</strong>
            <p>{!loading && (entries.length ? "Change the search or turn off Issues only." : archiveId ? "" : connected ? "Start a run in a harness with OffTheHook hooks installed." : "Start the OffTheHook daemon or update the connection settings.")}</p>
          </div>
        )}
      </div>

      <Splitter
        orientation="horizontal" label="Resize trace overview" invert
        value={plotHeight} min={PLOT_HEIGHT.min} max={PLOT_HEIGHT.max}
        onChange={setPlotHeight} onReset={resetPlotHeight}
      />
      <div className="trace-overview">
        <div className="overview-heading">
          <div><Waypoints size={15} /><h3>Trace overview</h3></div>
          <div className="replay-navigation">
            <button className="icon-button" aria-label="Previous event" disabled={selectedIndex <= 0} onClick={() => onSelect(entries[selectedIndex - 1])}><ChevronLeft size={16} /></button>
            <span className="mono">{selectedEntry ? `#${selectedEntry.seq}` : "—"}</span>
            <button className="icon-button" aria-label="Next event" disabled={selectedIndex < 0 || selectedIndex >= entries.length - 1} onClick={() => onSelect(entries[selectedIndex + 1])}><ChevronRight size={16} /></button>
          </div>
        </div>
        <div className="overview-plot" style={{ height: plotHeight }} role="group" aria-label="Recent events by severity">
          {plotEntries.map((entry) => (
            <button
              key={entry.seq}
              className={`plot-event ${eventTone(entry)}`}
              aria-label={`Event ${entry.seq}, ${eventLabel(entry.event)}, ${entry.decision.action}`}
              aria-pressed={entry.seq === selectedSeq}
              title={`#${entry.seq} ${eventLabel(entry.event)} · ${entry.decision.action}`}
              onClick={() => onSelect(entry)}
            ><span /></button>
          ))}
          {!plotEntries.length && <span className="muted">Recorded events appear here</span>}
        </div>
        <div className="overview-footer mono">
          <span>{plotEntries.length ? `#${plotEntries[0].seq} – #${plotEntries[plotEntries.length - 1].seq}` : "No recorded events"}</span>
          <span className="overview-key"><i /> Routine <i className="warning" /> Flagged <i className="error" /> Error</span>
        </div>
      </div>
    </section>
  );
}
