import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, ChevronRight, CircleDot, Crosshair, FileText, Folder, FolderOpen, GitFork, Layers, RefreshCw } from "lucide-react";
import { graphHookPath, graphHookStatus, toolPaths } from "../debugTrace";
import type { GraphHook, LiveHook } from "../debugTrace";
import { baseName, ICM_LAYERS } from "../workspaceGraph";
import type { FolderItem, WorkspaceGraph as Graph, WorkspaceItem } from "../workspaceGraph";
import { GraphActivity } from "./GraphActivity";

interface Props {
  graph: Graph | null;
  breakpointPaths: ReadonlySet<string>;
  selected: string | null;
  activeStage: string | null | undefined;
  current: GraphHook | null;
  liveHooks: LiveHook[];
  viewingLive: boolean;
  visible: boolean;
  loaded: string[];
  connected: boolean;
  onSelect: (path: string) => void;
  onRefresh: () => void;
}

export function WorkspaceGraph({
  graph, breakpointPaths, selected, activeStage, current, liveHooks, viewingLive, visible, loaded, connected, onSelect, onRefresh,
}: Props) {
  const [view, setView] = useState<"stages" | "layers">("stages");
  const [followActivity, setFollowActivity] = useState(true);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [scrollRequest, setScrollRequest] = useState<{ path: string } | null>(null);
  const surface = useRef<HTMLDivElement>(null);
  const loadedFiles = useMemo(() => new Set(loaded), [loaded]);
  const rootFiles = graph?.root.children.filter((item) => item.type === "file") ?? [];
  const otherFolders = graph?.root.children.filter((item) => item.type === "folder") ?? [];
  const currentFile = graphHookPath(current);
  const currentId = current?.event.event_id;
  const currentTone = current ? graphHookStatus(current).tone : "other";
  const pulses = useMemo(() => {
    const files = new Map<string, LiveHook>();
    for (const hook of liveHooks) {
      const tool = hook.entry.event.tool;
      if (!tool) continue;
      for (const path of toolPaths(tool)) files.set(path, hook);
    }
    return files;
  }, [liveHooks]);

  function scrollTo(path: string) {
    setCollapsed((previous) => {
      const closed = new Set(previous);
      for (const folder of previous) {
        if (path.startsWith(folder + "/")) closed.delete(folder);
      }
      return closed.size === previous.size ? previous : closed;
    });
    setScrollRequest({ path });
  }

  useEffect(() => {
    if (selected) scrollTo(selected);
  }, [selected]);

  useEffect(() => {
    if (visible && connected && followActivity && viewingLive && currentFile) scrollTo(currentFile);
  }, [visible, connected, followActivity, viewingLive, currentFile, currentId]);

  useEffect(() => {
    if (!visible || !scrollRequest) return;
    const viewport = surface.current;
    const item = viewport?.querySelector<HTMLElement>(`[data-graph-item="${CSS.escape(scrollRequest.path)}"]`);
    if (!viewport || !item || !viewport.clientHeight) return;
    const rect = item.getBoundingClientRect();
    const bounds = viewport.getBoundingClientRect();
    const top = rect.top < bounds.top ? rect.top - bounds.top - 10 : Math.max(0, rect.bottom - bounds.bottom + 10);
    const left = rect.left < bounds.left ? rect.left - bounds.left - 10 : Math.max(0, rect.right - bounds.right + 10);
    if (top || left) viewport.scrollBy({ top, left });
  }, [visible, scrollRequest, graph, view]);

  function toggleFolder(path: string) {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function marker(item: WorkspaceItem) {
    const active = breakpointPaths.has(item.path);
    return (
      <button
        type="button"
        className={`graph-breakpoint ${active ? "active" : ""}`}
        aria-label={`Configure breakpoints for ${item.path}${active ? " (active)" : ""}`}
        title={active ? "Edit active breakpoints" : "Configure breakpoints"}
        onClick={() => onSelect(item.path)}
      ><CircleDot size={15} /></button>
    );
  }

  function itemRow(item: WorkspaceItem, showPath = false) {
    const isFolder = item.type === "folder";
    const open = isFolder && !collapsed.has(item.path);
    const isCurrent = item.path === currentFile;
    const pulse = viewingLive ? pulses.get(item.path) : undefined;

    return (
      <div className={`graph-file-row ${selected === item.path ? "selected" : ""} ${isCurrent ? `current ${currentTone}` : ""}`} data-graph-item={item.path}>
        {pulse && <span
          key={pulse.entry.event.event_id}
          className={`file-hook-pulse ${graphHookStatus(pulse.entry).tone}`}
          style={{ animationDelay: `${-Math.max(0, performance.now() - pulse.arrivedAt)}ms` }}
          aria-hidden="true"
        />}
        {isFolder && (
          <button
            className="folder-toggle"
            aria-label={`${open ? "Collapse" : "Expand"} ${item.path}`}
            aria-expanded={open}
            onClick={() => toggleFolder(item.path)}
          >{open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}</button>
        )}
        <button className="graph-item-select" aria-pressed={selected === item.path} aria-label={`Select ${isFolder ? "folder" : "file"} ${item.path}`} onClick={() => { onSelect(item.path); scrollTo(item.path); }}>
          {isFolder ? open ? <FolderOpen size={15} /> : <Folder size={15} /> : <FileText size={14} />}
          <span className={`mono graph-filename ${showPath ? "layer-file-name" : ""} ${item.type === "file" && !item.file ? "planned-file" : ""}`} title={item.path}>
            <span>{baseName(item.path)}</span>
            {showPath && item.path.includes("/") && <small className="muted truncate">{item.path.slice(0, item.path.lastIndexOf("/"))}</small>}
          </span>
          {loadedFiles.has(item.path) && <i className="loaded-file-dot" title="Tracked in the stage context" />}
        </button>
        {marker(item)}
      </div>
    );
  }

  function files(folder: FolderItem) {
    const children = folder.children.filter((child) => child.type !== "stage");
    if (!children.length) return <p className="graph-empty-folder">Empty folder</p>;
    return (
      <ul className="graph-tree">
        {children.map((child) => (
          <li key={child.path}>
            {itemRow(child)}
            {child.type === "folder" && !collapsed.has(child.path) && files(child)}
          </li>
        ))}
      </ul>
    );
  }

  return (
    <section className="graph-pane pane" aria-label="Workspace graph">
      <div className="graph-toolbar">
        <div className="graph-layout-picker" role="group" aria-label="Graph layout">
          <button aria-pressed={view === "stages"} onClick={() => setView("stages")}><GitFork size={14} /> Stages</button>
          <button aria-pressed={view === "layers"} onClick={() => setView("layers")}><Layers size={14} /> L0–L4</button>
        </div>
        <div>
          <button className="graph-follow" aria-pressed={followActivity} onClick={() => setFollowActivity(!followActivity)} disabled={!viewingLive}>Auto-scroll</button>
          <button className="icon-button" disabled={!connected} aria-label="Refresh workspace graph" title="Refresh workspace graph" onClick={onRefresh}><RefreshCw size={14} /></button>
        </div>
      </div>
      <GraphActivity current={current} hooks={liveHooks} live={viewingLive} connected={connected} graph={graph} onSelect={(path) => { onSelect(path); scrollTo(path); }} />
      <div className="graph-surface" ref={surface}>
        {graph && view === "layers" ? (
          <div className="graph-content layer-graph">
            {ICM_LAYERS.slice(0, 2).map(({ id, name }) => {
              const items = graph.filesByLayer.get(id) ?? [];
              return (
                <section key={id} className={`layer-lane ${id.toLowerCase()} ${items.some((item) => item.path === currentFile) ? "active-layer" : ""}`}>
                  <h3><span className="layer-id mono">{id}</span> {name}</h3>
                  {items.length > 0 ? (
                    <ul>{items.map((item) => <li key={item.path}>{itemRow(item, true)}</li>)}</ul>
                  ) : <p className="graph-empty-folder">No files in this layer.</p>}
                </section>
              );
            })}
            <div className="layer-stage-grid" style={{
              gridTemplateColumns: `122px repeat(${graph.layerColumns.length}, minmax(150px, 1fr))`,
              minWidth: 122 + graph.layerColumns.length * 150,
            }}>
              <div className="layer-column-heading" />
              {graph.layerColumns.map(({ stage }) => (
                <div
                  key={stage?.path ?? ""}
                  className={`layer-column-heading ${stage?.stage?.stage_id === activeStage ? "active" : ""} ${stage && selected === stage.path ? "selected" : ""}`}
                  data-graph-item={stage?.path}
                >
                  {stage ? (
                    <>
                      <button className="graph-item-select" aria-label={`Select stage ${stage.stage?.stage_id}`} aria-pressed={selected === stage.path} onClick={() => onSelect(stage.path)}>
                        <Crosshair size={14} /><span className="mono graph-filename" title={stage.path}>{stage.path}</span>
                      </button>
                      {marker(stage)}
                    </>
                  ) : <><FolderOpen size={14} /> Shared</>}
                </div>
              ))}
              {ICM_LAYERS.slice(2).map(({ id, name }) => (
                <section key={id} className={`layer-stage-row ${id.toLowerCase()}`} aria-label={`${id} ${name}`}>
                  <h3><span className="layer-id mono">{id}</span> {name}</h3>
                  {graph.layerColumns.map(({ stage, files }) => (
                    <div className="layer-stage-cell" key={stage?.path ?? ""} role="group" aria-label={stage?.path ?? "Shared"}>
                      <ul>{(files.get(id) ?? []).map((item) => <li key={item.path}>{itemRow(item, true)}</li>)}</ul>
                    </div>
                  ))}
                </section>
              ))}
            </div>
            {graph.otherFiles.length > 0 && (
              <section className="layer-lane miscellaneous-files">
                <h3>Other files</h3>
                <ul>{graph.otherFiles.map((item) => <li key={item.path}>{itemRow(item, true)}</li>)}</ul>
              </section>
            )}
          </div>
        ) : graph ? (
          <div className="graph-content">
            <div className="graph-key">
              <span className="graph-legend"><CircleDot size={14} /> Breakpoint</span>
            </div>
            {graph.stages.length > 0 && (
              <div className="stage-graph" style={{ gridTemplateColumns: `repeat(${graph.stages.length}, minmax(195px, 1fr))` }}>
                {graph.stages.map((folder) => (
                  <article key={folder.path} className={`stage-node ${folder.stage?.stage_id === activeStage ? "active-stage" : ""}`}>
                    <div className={`stage-node-header ${selected === folder.path ? "selected" : ""}`} data-graph-item={folder.path}>
                      <button className="graph-item-select" aria-pressed={selected === folder.path} aria-label={`Select stage ${folder.stage?.stage_id}`} onClick={() => onSelect(folder.path)}>
                        <Crosshair size={16} />
                        <span className="mono truncate" title={folder.path}>{folder.path}</span>
                      </button>
                      {marker(folder)}
                    </div>
                    {folder.stage?.name && <p className="stage-name" title={folder.stage.name}>{folder.stage.name}</p>}
                    {files(folder)}
                  </article>
                ))}
              </div>
            )}
            {(rootFiles.length > 0 || otherFolders.length > 0) && (
              <section className="workspace-files">
                <h3><FolderOpen size={15} /> Workspace files</h3>
                <div className={rootFiles.length && otherFolders.length ? "workspace-file-columns split" : "workspace-file-columns"}>
                  {rootFiles.length > 0 && <div className="workspace-root-files">{otherFolders.length > 0 && <h4>Root</h4>}{files({ ...graph.root, children: rootFiles })}</div>}
                  {otherFolders.length > 0 && <div className="workspace-other-folders">{files({ ...graph.root, children: otherFolders })}</div>}
                </div>
              </section>
            )}
            {graph.root.children.length === 0 && <p className="graph-empty-folder">The workspace has no files.</p>}
          </div>
        ) : (
          <div className="empty-state">
            <span className="empty-icon"><GitFork size={20} /></span>
            <strong>Waiting for workspace</strong>
            <p>Connect to the daemon to load stages and files.</p>
          </div>
        )}
      </div>
    </section>
  );
}
