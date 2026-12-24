import { Activity, ArrowUpRight } from "lucide-react";
import { eventTarget, formatTime, graphHookPath, graphHookStatus, toolPaths } from "../debugTrace";
import type { GraphHook, LiveHook } from "../debugTrace";
import { baseName } from "../workspaceGraph";
import type { WorkspaceGraph } from "../workspaceGraph";

interface Props {
  current: GraphHook | null;
  hooks: LiveHook[];
  live: boolean;
  connected: boolean;
  graph: WorkspaceGraph | null;
  onSelect: (path: string) => void;
}

export function GraphActivity({ current, hooks, live, connected, graph, onSelect }: Props) {
  const status = current ? graphHookStatus(current) : null;
  const target = current ? eventTarget(current.event) : null;
  const currentPath = graphHookPath(current);
  const recent = new Map<string, LiveHook>();
  if (live) {
    for (const hook of [...hooks].reverse()) {
      const tool = hook.entry.event.tool;
      if (!tool) continue;
      for (const path of toolPaths(tool)) {
        if (path && path !== currentPath && !recent.has(path)) recent.set(path, hook);
        if (recent.size === 5) break;
      }
      if (recent.size === 5) break;
    }
  }

  return (
    <section className="graph-activity" aria-label="Graph activity">
      <div className="graph-activity-current">
        <Activity size={15} />
        <span className="activity-label">{live ? connected ? "Latest hook" : "Last received" : "Recorded hook"}</span>
        {current && status ? (
          <>
            <span className={`activity-operation ${status.tone}`}>{status.label}</span>
            {currentPath && graph?.items.has(currentPath) ? (
              <button className="activity-target mono truncate" onClick={() => onSelect(currentPath)} title={currentPath}>
                <span className="truncate">{currentPath}</span><ArrowUpRight size={12} />
              </button>
            ) : target && <code className="truncate" title={target}>{target}</code>}
            <time className="mono activity-time" dateTime={current.event.timestamp}>{formatTime(current.event.timestamp)}</time>
          </>
        ) : <span className="muted">{!live ? "Select an event in Hook trace." : "Waiting for harness hooks."}</span>}
      </div>
      {recent.size > 0 && (
        <div className="graph-activity-recent">
          <span className="activity-label">Recent files</span>
          <ul>
            {[...recent].map(([path, { entry }]) => {
              const signal = graphHookStatus(entry);
              return (
                <li key={path} className={signal.tone}>
                  {graph?.items.has(path) ? (
                    <button className="mono truncate" title={`${signal.label} · ${path}`} aria-label={`Locate recent file ${path}`} onClick={() => onSelect(path)}>
                      <i /> <span className="truncate">{baseName(path)}</span>
                    </button>
                  ) : <code className="truncate" title={`${signal.label} · ${path}`}><i /> {baseName(path)}</code>}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}
