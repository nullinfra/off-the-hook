import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { CircleAlert, GitFork, List, Pause, Play, SkipForward, X } from "lucide-react";
import { OffTheHookClient } from "./api/client";
import type { BreakpointTarget, HoldResolution, RecordedEntry, ReplaySnapshot } from "./api/types";
import { DebugControls } from "./components/DebugControls";
import { Inspector } from "./components/Inspector";
import { Splitter, useStoredSize } from "./components/Splitter";
import { RuntimeBar, TopBar } from "./components/TopBar";
import { TracePane } from "./components/TracePane";
import { WorkspaceGraph } from "./components/WorkspaceGraph";
import { WorkspaceInspect } from "./components/WorkspaceInspect";
import { eventLabel, eventTarget } from "./debugTrace";
import { errorMessage, useDebugger } from "./useDebugger";
import { buildWorkspaceGraph, workspaceBreakpointTargets } from "./workspaceGraph";

const DEFAULT_DAEMON = "http://127.0.0.1:8765";
const DAEMON_SETTING = "offthehook.daemonUrl";
const THEME_SETTING = "offthehook.theme";
const LEFT_PANE = { initial: 232, min: 180, max: 460 };
const RIGHT_PANE = { initial: 360, min: 280, max: 720 };

export function App() {
  const [daemonUrl, setDaemonUrl] = useState(() => {
    try { return window.localStorage.getItem(DAEMON_SETTING) || DEFAULT_DAEMON; }
    catch { return DEFAULT_DAEMON; }
  });
  return <Debugger key={daemonUrl} daemonUrl={daemonUrl} onChangeDaemon={(url) => {
    setDaemonUrl(url);
    try { window.localStorage.setItem(DAEMON_SETTING, url); }
    catch { /* The connection can still be changed for this page. */ }
  }} />;
}

function Debugger({ daemonUrl, onChangeDaemon }: {
  daemonUrl: string;
  onChangeDaemon: (url: string) => void;
}) {
  const client = useMemo(() => new OffTheHookClient(daemonUrl), [daemonUrl]);
  const debug = useDebugger(client);
  const { connected, state, holds, breakpoints, setError } = debug;
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    try { return window.localStorage.getItem(THEME_SETTING) === "light" ? "light" : "dark"; }
    catch { return "dark"; }
  });
  const [archiveId, setArchiveId] = useState<string | null>(null);
  const [archive, setArchive] = useState<{ runId: string; entries: RecordedEntry[]; error: string } | null>(null);
  const [selection, setSelection] = useState<{ runId: string; seq: number } | null>(null);
  const [replay, setReplay] = useState<{ runId: string; seq: number; snapshot?: ReplaySnapshot; error?: string } | null>(null);
  const [holdId, setHoldId] = useState<string | null>(null);
  const [inspection, setInspection] = useState<"event" | "context" | "workspace">("workspace");
  const [centerView, setCenterView] = useState<"graph" | "trace">("graph");
  const [workspacePath, setWorkspacePath] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  const [leftWidth, setLeftWidth, resetLeft] = useStoredSize("controlsWidth", LEFT_PANE.initial);
  const [rightWidth, setRightWidth, resetRight] = useStoredSize("inspectorWidth", RIGHT_PANE.initial);
  const busy = useRef(false);
  const inspector = useRef<HTMLElement>(null);
  const graph = useMemo(() => debug.graph ? buildWorkspaceGraph(debug.graph) : null, [debug.graph]);
  const breakpointLocations = useMemo(() => graph ? workspaceBreakpointTargets(graph, breakpoints) : new Map<string, never>(), [graph, breakpoints]);
  const breakpointPaths = useMemo(() => new Set(Array.from(breakpointLocations.values(), ({ item }) => item.path)), [breakpointLocations]);
  const workspaceItem = workspacePath ? graph?.items.get(workspacePath) : null;

  const runId = archiveId ?? state?.run_id ?? null;
  const currentArchive = archive && archive.runId === archiveId ? archive : null;
  const entries = archiveId ? currentArchive?.entries ?? [] : debug.entries;
  const viewingLive = !archiveId && !(selection && selection.runId === runId);
  const selectedEntry = selection && selection.runId === runId
    ? entries.find((entry) => entry.seq === selection.seq) ?? null
    : entries.at(-1) ?? null;
  const hold = viewingLive ? holds.find((item) => item.hold_id === holdId) ?? holds[0] ?? null : null;
  const graphHook = hold ? { event: hold.event, decision: hold.proposed_decision, paused: true, matchedPath: hold.matched_path } : selectedEntry;
  const displayedHoldId = hold?.hold_id;
  const displayedState = hold?.paused_state ?? state;
  const replaySeq = viewingLive ? null : selectedEntry?.seq ?? null;
  const recordedState = replay && replay.runId === runId && replay.seq === replaySeq ? replay : null;
  const snapshot = recordedState?.snapshot;
  const context = viewingLive
    ? displayedState && {
      stage: displayedState.active_stage, tokens: displayedState.stage_tokens_loaded,
      files: displayedState.loaded_files, visits: displayedState.node_visit_counts, violations: displayedState.violations,
    }
    : snapshot && {
      stage: snapshot.active_stage, tokens: snapshot.stage_tokens_loaded,
      files: snapshot.loaded_files, visits: snapshot.node_visits, violations: snapshot.violations,
    };
  const status = !viewingLive ? "Replay" : !connected ? "Offline" : hold ? "Paused" : entries.length ? "Live" : "Waiting";

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#f1f4f8" : "#101114");
    try { window.localStorage.setItem(THEME_SETTING, theme); }
    catch { /* The theme can still be changed for this page. */ }
  }, [theme]);

  useEffect(() => {
    if (displayedHoldId) setInspection("event");
  }, [displayedHoldId]);

  useEffect(() => {
    if (!archiveId) return;
    let active = true;
    void client.getEntries(archiveId).then((entries) => {
      if (active) setArchive({ runId: archiveId, entries, error: "" });
    }).catch((error) => {
      if (active) setArchive({ runId: archiveId, entries: [], error: errorMessage(error) });
    });
    return () => { active = false; };
  }, [archiveId, client]);

  useEffect(() => {
    if (replaySeq === null || !runId) return;
    let active = true;
    void client.replayAt(runId, replaySeq).then((snapshot) => {
      if (active) setReplay({ runId, seq: replaySeq, snapshot });
    }).catch((error) => {
      if (active) setReplay({ runId, seq: replaySeq, error: errorMessage(error) });
    });
    return () => { active = false; };
  }, [client, replaySeq, runId]);

  function followLive() {
    setArchiveId(null);
    setSelection(null);
  }

  function revealInspector() {
    if (window.matchMedia("(max-width: 640px)").matches) inspector.current?.scrollIntoView({ block: "start" });
  }

  function selectWorkspace(path: string) {
    setWorkspacePath(path);
    setCenterView("graph");
    setInspection("workspace");
  }

  async function runAction(key: string, label: string, action: () => Promise<unknown>) {
    if (busy.current) return;
    busy.current = true;
    setPending(key);
    setError("");
    try {
      await action();
    } catch (error) {
      setError(`${label}. ${errorMessage(error)}`);
    } finally {
      busy.current = false;
      setPending(null);
    }
  }

  function resolveHold(item: NonNullable<typeof hold>, resolution: HoldResolution) {
    void runAction("hold", "Could not resolve the paused call", () => client.resolveHold(item.hold_id, resolution));
  }

  function addBreakpoint(target: BreakpointTarget) {
    void runAction("breakpoint", "Could not add breakpoint", async () => {
      await client.createBreakpoint(target);
      await debug.refreshBreakpoints();
    });
  }

  function removeBreakpoint(...ids: string[]) {
    void runAction("breakpoint", "Could not remove breakpoint", async () => {
      try {
        await Promise.all(ids.map((id) => client.deleteBreakpoint(id)));
      } finally {
        await debug.refreshBreakpoints();
      }
    });
  }

  return (
    <div className="app-shell">
      <TopBar
        daemonUrl={daemonUrl}
        connected={connected}
        workspace={state?.workspace_root}
        theme={theme}
        onToggleTheme={() => setTheme((current) => current === "light" ? "dark" : "light")}
        onConnect={(url) => url === daemonUrl ? debug.reconnect() : onChangeDaemon(url)}
      />
      <RuntimeBar
        status={status}
        stage={viewingLive ? context?.stage : selectedEntry?.active_stage}
        tokens={viewingLive ? context?.tokens : selectedEntry?.stage_tokens_loaded}
        budget={viewingLive ? displayedState?.token_budget : undefined}
        issues={context?.violations.length}
        runId={runId}
        supervised={viewingLive && connected ? state?.supervised ?? 0 : undefined}
      />
      {debug.error && (
        <div className="error-banner" role="alert">
          <CircleAlert size={16} /><span>{debug.error}</span>
          <button className="icon-button" aria-label="Dismiss error" onClick={() => setError("")}><X size={15} /></button>
        </div>
      )}
      {holds.length > 0 && (
        <div className="pause-banner" role="region" aria-label="Breakpoint controls">
          <Pause size={17} />
          <div className="pause-details">
            <strong>{hold ? hold.certain === false ? "Paused as a precaution" : "Paused at breakpoint" : `${holds.length} live call${holds.length === 1 ? "" : "s"} paused`}</strong>
            {hold && <code title={hold.matched_path ?? eventTarget(hold.event) ?? undefined}>{eventLabel(hold.event)}{(hold.matched_path ?? eventTarget(hold.event)) ? ` · ${hold.matched_path ?? eventTarget(hold.event)}` : ""}</code>}
          </div>
          <div className="pause-actions">
            {hold ? (
              <>
                <button className="resume" disabled={!connected || pending !== null} onClick={() => resolveHold(hold, { action: "resume" })}><Play size={14} /> Resume</button>
                <button disabled={!connected || pending !== null} title="Pause at the next tool call or turn end" onClick={() => resolveHold(hold, { action: "step" })}><SkipForward size={14} /> Step</button>
                {["pre_tool", "file_access"].includes(hold.event.event_type) && <button disabled={!connected || pending !== null} onClick={() => resolveHold(hold, { action: "deny" })}>Deny</button>}
              </>
            ) : <button onClick={() => {
              followLive();
              setInspection("event");
              revealInspector();
            }}>Inspect live pause</button>}
          </div>
        </div>
      )}
      <main
        className="debug-workspace"
        style={{ "--controls-width": `${leftWidth}px`, "--inspector-width": `${rightWidth}px` } as CSSProperties}
      >
        <DebugControls
          connected={connected && pending === null}
          mode={state?.mode}
          breakpoints={breakpoints}
          holds={holds}
          activeHold={hold?.hold_id ?? null}
          pending={pending}
          locations={breakpointLocations}
          onMode={(mode) => void runAction("mode", "Could not change enforcement mode", () => client.setMode(mode))}
          onAdd={addBreakpoint}
          onRemove={removeBreakpoint}
          onLocate={selectWorkspace}
          onHold={(id) => {
            followLive();
            setHoldId(id);
            setInspection("event");
            revealInspector();
          }}
        />
        <Splitter
          orientation="vertical" label="Resize debug controls"
          value={leftWidth} min={LEFT_PANE.min} max={LEFT_PANE.max}
          onChange={setLeftWidth} onReset={resetLeft}
        />
        <div className="center-pane">
          <nav className="debug-views" aria-label="Debugger view">
            <button aria-pressed={centerView === "graph"} onClick={() => setCenterView("graph")}><GitFork size={16} /> Workspace graph</button>
            <button aria-pressed={centerView === "trace"} onClick={() => {
              setCenterView("trace");
              setInspection((current) => current === "workspace" ? "event" : current);
            }}><List size={16} /> Hook trace <span className="count mono">{entries.length}</span></button>
          </nav>
          <div className="center-view" hidden={centerView !== "graph"}>
            <WorkspaceGraph
              graph={graph}
              breakpointPaths={breakpointPaths}
              selected={workspacePath}
              activeStage={viewingLive ? context?.stage : selectedEntry?.active_stage}
              current={graphHook}
              liveHooks={debug.liveHooks}
              viewingLive={viewingLive}
              visible={centerView === "graph"}
              loaded={context?.files ?? []}
              connected={connected}
              onSelect={(path) => {
                selectWorkspace(path);
                revealInspector();
              }}
              onRefresh={() => void debug.refreshGraph()}
            />
          </div>
          <div className="center-view" hidden={centerView !== "trace"}>
            <TracePane
              connected={connected}
              entries={entries}
              selectedSeq={viewingLive ? null : selectedEntry?.seq ?? null}
              viewingLive={viewingLive}
              runId={runId}
              archiveId={archiveId}
              liveRunId={state?.run_id}
              loading={Boolean(archiveId && !currentArchive)}
              historyError={archiveId ? currentArchive?.error ?? "" : debug.historyError}
              onSelect={(entry) => {
                if (runId) setSelection({ runId, seq: entry.seq });
                setInspection((current) => current === "context" ? current : "event");
                revealInspector();
              }}
              onLive={followLive}
              onArchive={(id) => {
                setArchive(null);
                setArchiveId(id);
                setSelection(null);
              }}
              onListRuns={async () => {
                try {
                  return await client.listRuns();
                } catch (error) {
                  setError(`Could not load recordings. ${errorMessage(error)}`);
                  return [];
                }
              }}
            />
          </div>
        </div>
        <Splitter
          orientation="vertical" label="Resize inspector" invert
          value={rightWidth} min={RIGHT_PANE.min} max={RIGHT_PANE.max}
          onChange={setRightWidth} onReset={resetRight}
        />
        <Inspector
          panelRef={inspector}
          entry={hold ? null : selectedEntry}
          hold={hold}
          context={context ?? null}
          contextMessage={recordedState?.error ? `Replay unavailable. ${recordedState.error}` : viewingLive ? "Connect to the daemon to inspect runtime context." : replaySeq === null ? "No recorded context." : "Loading recorded context…"}
          replay={!viewingLive}
          view={inspection}
          onView={setInspection}
          workspace={workspaceItem && graph && debug.graph && (
            <WorkspaceInspect
              item={workspaceItem}
              graph={graph}
              projection={debug.graph}
              breakpoints={breakpoints}
              canEdit={connected && pending === null}
              onAdd={addBreakpoint}
              onRemove={removeBreakpoint}
              onSelect={selectWorkspace}
            />
          )}
          canResolve={connected && pending === null}
          onResolve={resolveHold}
        />
      </main>
    </div>
  );
}
