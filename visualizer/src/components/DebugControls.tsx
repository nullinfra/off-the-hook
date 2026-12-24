import { useId } from "react";
import { ChevronRight, CircleDot, Crosshair, Pause, Trash2 } from "lucide-react";
import type { Breakpoint, BreakpointKind, BreakpointTarget, EnforcementMode, HoldItem } from "../api/types";
import { eventLabel, eventTarget } from "../debugTrace";
import type { workspaceBreakpointTargets } from "../workspaceGraph";
import { BreakpointCheck } from "./BreakpointCheck";

const BREAKPOINTS: Record<BreakpointKind, string> = {
  violation: "Policy violation",
  stage_enter: "Any stage entry",
  tool_verb: "Tool verb",
  path_glob: "Path glob",
  path_tool_verb: "Tool action on path",
  stop: "Harness stop",
  step_next: "Next tool or turn end",
  next_hook: "Pause on next hook",
};

interface BreakpointOption extends BreakpointTarget {
  label: string;
  description: string;
}

const GLOBAL_OPTIONS: BreakpointOption[] = [
  { kind: "violation", value: "", label: BREAKPOINTS.violation, description: "Pause when a workspace rule flags a tool or a program, such as a read of a restricted file." },
  { kind: "stage_enter", value: "", label: BREAKPOINTS.stage_enter, description: "Pause when the assistant reads or changes a file of a different stage." },
  { kind: "stop", value: "", label: BREAKPOINTS.stop, description: "Pause when the harness reports the end of the current assistant turn." },
  { kind: "next_hook", value: "", label: BREAKPOINTS.next_hook, description: "Pause at the next prompt, tool call, or turn end, then clear this checkbox automatically." },
];

const TOOL_OPTIONS: BreakpointOption[] = [
  { kind: "tool_verb", value: "READ_FILE", label: "Read file", description: "Pause when a tool or program opens a workspace file for reading." },
  { kind: "tool_verb", value: "WRITE_FILE", label: "Write file", description: "Pause when a file is created or written, by any tool or program." },
  { kind: "tool_verb", value: "EDIT_FILE", label: "Edit file", description: "Pause when an existing file is about to change, move, or be deleted." },
  { kind: "tool_verb", value: "RUN_CMD", label: "Run command", description: "Pause when a tool runs a shell command." },
  { kind: "tool_verb", value: "SEARCH", label: "Search", description: "Pause when a folder is listed or a search tool runs." },
  { kind: "tool_verb", value: "OTHER", label: "Other tools", description: "Pause when a tool falls outside the other action types." },
];

const MODES: Record<EnforcementMode, string> = { observe: "Observe", debug: "Debug" };
const MODE_DETAILS: Record<EnforcementMode, string> = {
  observe: "Logs violations and lets calls proceed when a workspace rule would block them.",
  debug: "Enforces workspace rules, including blocked reads, protected files, and stage checks.",
};

interface Props {
  connected: boolean;
  mode: EnforcementMode | undefined;
  breakpoints: Breakpoint[];
  holds: HoldItem[];
  activeHold: string | null;
  pending: string | null;
  locations: ReturnType<typeof workspaceBreakpointTargets>;
  onMode: (mode: EnforcementMode) => void;
  onAdd: (target: BreakpointTarget) => void;
  onRemove: (...ids: string[]) => void;
  onLocate: (path: string) => void;
  onHold: (id: string) => void;
}

export function DebugControls({
  connected, mode, breakpoints, holds, activeHold, pending, locations, onMode, onAdd, onRemove, onLocate, onHold,
}: Props) {
  const checklistId = useId();
  const options = [...GLOBAL_OPTIONS, ...TOOL_OPTIONS].map(({ kind, value, ...option }) => ({
    ...option,
    kind,
    value,
    active: breakpoints.filter((bp) => bp.enabled && bp.kind === kind && (kind === "tool_verb" ? bp.value.toUpperCase() : bp.value) === value),
  }));
  const toolOptions = options.filter(({ kind }) => kind === "tool_verb");
  const activeTools = toolOptions.filter(({ active }) => active.length).length;
  const managedIds = new Set(options.flatMap(({ active }) => active.map(({ id }) => id)));
  const otherBreakpoints = breakpoints.filter(({ id }) => !managedIds.has(id));

  function breakpointCheck({ kind, value, label, description, active }: typeof options[number]) {
    return (
      <BreakpointCheck
        key={`${kind}-${value}`}
        label={label}
        description={description}
        checked={active.length > 0}
        disabled={!connected}
        onChange={(checked) => checked ? onAdd({ kind, value }) : onRemove(...active.map(({ id }) => id))}
      />
    );
  }

  return (
    <aside className="controls pane" aria-label="Debug controls">
      <section>
        <div className="pane-heading"><Crosshair size={15} /><h2>Debug controls</h2></div>
        <div className="controls-section">
          <label className="field-label" htmlFor="enforcement">Enforcement mode</label>
          <select
            id="enforcement"
            value={mode ?? ""}
            aria-describedby={mode ? "enforcement-detail" : undefined}
            disabled={!connected || pending === "mode"}
            onChange={(event) => onMode(event.target.value as EnforcementMode)}
          >
            {!mode && <option value="">Unavailable</option>}
            {Object.entries(MODES).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          {mode && <p id="enforcement-detail" className="muted mode-detail">{MODE_DETAILS[mode]}</p>}
        </div>
      </section>

      <section className="controls-section section-divider">
        <div className="section-title">
          <h3>Breakpoints <span className="count mono">{breakpoints.length}</span></h3>
        </div>
        <ul className="breakpoint-checklist" aria-label="Global breakpoints">
          {options.filter(({ kind }) => kind !== "tool_verb").map(breakpointCheck)}
          <li>
            <details className="breakpoint-tool-group">
              <summary className="breakpoint-choice" aria-describedby={`${checklistId}-tool-verb`}>
                <ChevronRight size={14} />
                Tool verb
                {activeTools > 0 && <span className="count mono">{activeTools}</span>}
                <span className="breakpoint-tooltip" role="tooltip" id={`${checklistId}-tool-verb`}>
                  Choose which tool actions pause the assistant, anywhere in the workspace.
                </span>
              </summary>
              <ul className="breakpoint-checklist" aria-label="Tool action breakpoints">{toolOptions.map(breakpointCheck)}</ul>
            </details>
          </li>
        </ul>
        {otherBreakpoints.length > 0 && (
          <ul className="control-list">
            {otherBreakpoints.map((breakpoint) => {
              const location = locations.get(breakpoint.id);
              const label = location?.label ?? (breakpoint.kind === "stage_enter" && breakpoint.value ? "Stage entry" : BREAKPOINTS[breakpoint.kind]);
              const path = location?.item.path ?? breakpoint.value;
              const content = <><span>{label}</span>{path && <code title={path}>{path}</code>}</>;
              return (
                <li key={breakpoint.id}>
                  <CircleDot size={13} className={breakpoint.enabled ? "breakpoint-dot" : "muted"} />
                  {location ? <button className="list-label locate-breakpoint" onClick={() => onLocate(location.item.path)} aria-label={`Show ${label.toLowerCase()} breakpoint at ${path}`}>{content}</button> : <div className="list-label">{content}</div>}
                  <button
                    className="icon-button"
                    aria-label={`Remove breakpoint ${label} ${path}`.trim()}
                    disabled={!connected || pending === "breakpoint"}
                    onClick={() => onRemove(breakpoint.id)}
                  ><Trash2 size={13} /></button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="controls-section section-divider">
        <div className="section-title"><h3>Paused calls <span className="count mono">{holds.length}</span></h3></div>
        {holds.length ? (
          <ul className="control-list hold-list">
            {holds.map((hold) => (
              <li key={hold.hold_id}>
                <button onClick={() => onHold(hold.hold_id)} aria-pressed={hold.hold_id === activeHold}>
                  <Pause size={13} />
                  <span className="list-label">
                    <code>{eventLabel(hold.event)}</code>
                    <span className="truncate" title={hold.matched_path ?? eventTarget(hold.event) ?? undefined}>{hold.matched_path ?? eventTarget(hold.event) ?? hold.event.harness}</span>
                  </span>
                </button>
              </li>
            ))}
          </ul>
        ) : <p className="muted panel-note">No calls paused.</p>}
      </section>

    </aside>
  );
}
