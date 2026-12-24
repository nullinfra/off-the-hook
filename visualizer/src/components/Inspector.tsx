import { useState } from "react";
import type { ReactNode, Ref } from "react";
import { Braces, Code2, FileText, GitBranch, ScanSearch, ShieldAlert } from "lucide-react";
import type { CanonicalEvent, ControlDecision, HoldItem, HoldResolution, PolicyViolation, RecordedEntry } from "../api/types";
import { eventLabel, eventTarget, formatNumber, formatTime } from "../debugTrace";

interface Context {
  stage: string | null;
  tokens: number;
  files: string[];
  visits: Record<string, number>;
  violations: PolicyViolation[];
}

interface Props {
  panelRef: Ref<HTMLElement>;
  entry: RecordedEntry | null;
  hold: HoldItem | null;
  context: Context | null;
  contextMessage: string;
  replay: boolean;
  view: "event" | "context" | "workspace";
  onView: (view: "event" | "context" | "workspace") => void;
  workspace: ReactNode;
  canResolve: boolean;
  onResolve: (hold: HoldItem, resolution: HoldResolution) => void;
}

export function Inspector({
  panelRef, entry, hold, context, contextMessage, replay, view, onView, workspace, canResolve, onResolve,
}: Props) {
  const event = hold?.event ?? entry?.event;
  const decision = hold?.proposed_decision ?? entry?.decision;

  return (
    <aside className="inspector pane" aria-label="Inspector" ref={panelRef}>
      <div className="pane-heading"><ScanSearch size={16} /><h2>Inspector</h2>
        {view === "event" && <span className="inspector-indicator mono">{hold ? "Paused call" : entry ? `#${entry.seq}` : ""}</span>}
      </div>
      <div className="inspector-tabs" role="group" aria-label="Inspector view">
        <button aria-pressed={view === "event"} onClick={() => onView("event")}>Event</button>
        <button aria-pressed={view === "context"} onClick={() => onView("context")}>Context</button>
        <button aria-pressed={view === "workspace"} onClick={() => onView("workspace")}>Workspace</button>
      </div>
      <div className="inspector-body">
        {view === "workspace" ? (
          workspace ?? <p className="panel-note muted">Select a stage, folder, or file in the graph.</p>
        ) : view === "context" ? (
          context ? <ContextInspect context={context} replay={replay} paused={Boolean(hold)} /> : <p className="panel-note muted">{contextMessage}</p>
        ) : event && decision ? (
          <EventInspect key={event.event_id} event={event} decision={decision} entry={entry} hold={hold} context={context} onInspectState={() => onView("context")} canResolve={canResolve} onResolve={onResolve} />
        ) : (
          <div className="empty-state inspector-empty">
            <span className="empty-icon"><Braces size={20} /></span>
            <strong>No event selected</strong>
            <p>Select an event to inspect its data and the policy decision.</p>
          </div>
        )}
      </div>
    </aside>
  );
}

function EventInspect({
  event, decision, entry, hold, context, onInspectState, canResolve, onResolve,
}: {
  event: CanonicalEvent;
  decision: ControlDecision;
  entry: RecordedEntry | null;
  hold: HoldItem | null;
  context: Context | null;
  onInspectState: () => void;
  canResolve: boolean;
  onResolve: Props["onResolve"];
}) {
  const tool = event.tool;
  const program = event.event_type === "file_access" ? event.raw_payload?.program as string | undefined : undefined;
  const changed = Object.values(tool?.file_changes ?? {}).flat();

  return (
    <div className="inspect-content">
      {hold?.certain === false && (
        <p className="inspect-notice" role="note">
          Paused as a precaution. This call may reach the breakpoint, but what it does cannot be seen from here.
          On Linux, start the harness with <code>oth run</code> to pause only when it really happens.
        </p>
      )}
      <div className="inspect-event">
        <span className="event-glyph"><Code2 size={17} /></span>
        <div><h3 className="mono">{eventLabel(event)}</h3><span>{event.harness} · {formatTime(event.timestamp)}</span></div>
      </div>
      <dl className="inspect-fields">
        <div><dt>Hook</dt><dd>{event.raw_event_name || event.event_type}</dd></div>
        <div><dt>Phase</dt><dd>{event.event_type}</dd></div>
        {tool?.raw_name && <div><dt>Tool</dt><dd>{tool.raw_name}</dd></div>}
        {eventTarget(event) && <div><dt>{tool?.target_path ? "Target" : "Command"}</dt><dd>{eventTarget(event)}</dd></div>}
        <div><dt>Session</dt><dd>{event.session_id}</dd></div>
        {hold && <div><dt>Breakpoint</dt><dd>{hold.breakpoint_id}</dd></div>}
        {hold?.matched_path && hold.matched_path !== tool?.target_path && <div><dt>Matched file</dt><dd>{hold.matched_path}</dd></div>}
        {program && <div><dt>Program</dt><dd>{program}</dd></div>}
        {tool?.read_paths?.length ? <div><dt>Files read</dt><dd>{tool.read_paths.join("\n")}</dd></div> : null}
        {changed.length > 0 && <div><dt>Files changed</dt><dd>{changed.join("\n")}</dd></div>}
        {entry?.active_stage && <div><dt>Stage</dt><dd>{entry.active_stage}</dd></div>}
        {entry && <div><dt>Context tokens</dt><dd>{formatNumber(entry.stage_tokens_loaded)}</dd></div>}
        {event.model_name && <div><dt>Model</dt><dd>{event.model_name}</dd></div>}
        {event.transcript_path && <div><dt>Transcript</dt><dd>{event.transcript_path}</dd></div>}
        {entry?.snapshot_hash && <div><dt>Snapshot</dt><dd>{entry.snapshot_path} <span className="muted">({entry.snapshot_hash})</span></dd></div>}
      </dl>
      <div className="inspect-section">
        <h3>{hold ? "Proposed decision" : "Decision"}</h3>
        <span className={`decision ${["deny", "terminate", "force_continue"].includes(decision.action) ? "text-error" : decision.action === "allow" ? "text-success" : "text-warning"}`}>
          {decision.action.replaceAll("_", " ")}
        </span>
        {decision.reason && <p>{decision.reason}</p>}
        <Violations violations={decision.violations} />
      </div>
      {hold && context && (
        <div className="inspect-section">
          <h3>Paused state</h3>
          <dl className="inspect-fields">
            <div><dt>Active stage</dt><dd>{context.stage ?? "—"}</dd></div>
            <div><dt>Context tokens</dt><dd>{formatNumber(context.tokens)}</dd></div>
            <div><dt>Loaded files</dt><dd>{context.files.length}</dd></div>
          </dl>
          <button onClick={onInspectState}>Inspect paused state</button>
        </div>
      )}
      {tool && <JsonBlock title="Tool arguments" data={tool.raw_args} open />}
      {hold && tool && event.event_type === "pre_tool" && <Rewrite hold={hold} canResolve={canResolve} onResolve={onResolve} />}
      {tool?.error && <div className="inspect-section"><h3 className="text-error">Tool error</h3><pre>{tool.error}</pre></div>}
      {tool?.output_preview && <div className="inspect-section"><h3>Output preview</h3><pre>{tool.output_preview}</pre></div>}
      {decision.rewritten_args && <JsonBlock title="Rewritten arguments" data={decision.rewritten_args} />}
      {event.prompt && <div className="inspect-section"><h3>Prompt</h3><pre>{event.prompt}</pre></div>}
      {event.termination_reason && <div className="inspect-section"><h3>Termination reason</h3><p>{event.termination_reason}</p></div>}
      <JsonBlock title="Raw hook payload" data={event.raw_payload ?? {}} />
      <JsonBlock title="Full decision" data={decision} />
    </div>
  );
}

function Rewrite({ hold, canResolve, onResolve }: { hold: HoldItem; canResolve: boolean; onResolve: Props["onResolve"] }) {
  const [input, setInput] = useState(() => JSON.stringify(hold.event.tool?.raw_args ?? {}, null, 2));
  const [error, setError] = useState("");
  return (
    <details className="json-block">
      <summary>Rewrite arguments</summary>
      <form className="rewrite-form" onSubmit={(event) => {
        event.preventDefault();
        let data: unknown;
        try {
          data = JSON.parse(input);
          if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error();
        } catch {
          setError("Enter a valid JSON object.");
          return;
        }
        setError("");
        onResolve(hold, { action: "rewrite", rewritten_args: data as Record<string, unknown> });
      }}>
        <textarea value={input} rows={5} aria-label="Rewritten arguments" onChange={(event) => setInput(event.target.value)} />
        {error && <span className="text-error" role="alert">{error}</span>}
        <button type="submit" disabled={!canResolve}>Apply and resume</button>
      </form>
    </details>
  );
}

function JsonBlock({ title, data, open }: { title: string; data: object; open?: boolean }) {
  return (
    <details className="json-block" open={open}>
      <summary>{title}</summary>
      <pre>{JSON.stringify(data, null, 2)}</pre>
    </details>
  );
}

function Violations({ violations }: { violations: PolicyViolation[] }) {
  if (!violations.length) return null;
  return (
    <ul className="finding-list">
      {violations.map((violation, index) => (
        <li key={index}>
          <div className={violation.severity === "error" ? "text-error" : violation.severity === "warning" ? "text-warning" : "muted"}>
            <ShieldAlert size={14} /><code>{violation.code}</code>
          </div>
          <p>{violation.message}</p>
          <small>{violation.policy}{violation.target_path && ` · ${violation.target_path}`}</small>
        </li>
      ))}
    </ul>
  );
}

function ContextInspect({ context, replay, paused }: { context: Context; replay: boolean; paused: boolean }) {
  return (
    <div className="inspect-content">
      <div className="inspect-section">
        <h3><GitBranch size={15} />{paused ? "Paused context" : replay ? "Recorded context" : "Live context"}</h3>
        <dl className="inspect-fields">
          <div><dt>Active stage</dt><dd>{context.stage ?? "—"}</dd></div>
          <div><dt>Context tokens</dt><dd>{formatNumber(context.tokens)}</dd></div>
        </dl>
      </div>
      <div className="inspect-section">
        <h3>Loaded files <span className="count mono">{context.files.length}</span></h3>
        {context.files.length ? (
          <ul className="loaded-files">
            {context.files.map((file) => (
              <li key={file}><FileText size={14} /><code title={file}>{file}</code><span className="muted mono" title="Visits in this run">{context.visits[file] ?? 0}×</span></li>
            ))}
          </ul>
        ) : <p className="muted">No file reads in this context.</p>}
      </div>
      <div className="inspect-section">
        <h3>Violations through this point <span className="count mono">{context.violations.length}</span></h3>
        {context.violations.length ? <Violations violations={context.violations} /> : <p className="muted">No policy violations recorded.</p>}
      </div>
    </div>
  );
}

