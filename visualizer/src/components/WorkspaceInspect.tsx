import { CircleDot, Crosshair, FileText, FolderOpen } from "lucide-react";
import type { Breakpoint, BreakpointTarget, WorkspaceProjection } from "../api/types";
import { baseName, fileLayer, ICM_LAYERS, workspaceBreakpointOptions, targetBreakpoints } from "../workspaceGraph";
import type { WorkspaceGraph, WorkspaceItem } from "../workspaceGraph";
import { formatNumber } from "../debugTrace";
import { BreakpointCheck } from "./BreakpointCheck";

interface Props {
  item: WorkspaceItem;
  graph: WorkspaceGraph;
  projection: WorkspaceProjection;
  breakpoints: Breakpoint[];
  canEdit: boolean;
  onAdd: (target: BreakpointTarget) => void;
  onRemove: (...ids: string[]) => void;
  onSelect: (path: string) => void;
}

export function WorkspaceInspect({ item, graph, projection, breakpoints, canEdit, onAdd, onRemove, onSelect }: Props) {
  const file = item.type === "file" ? item.file : undefined;
  const stage = item.type === "stage" ? item.stage : undefined;
  const title = stage?.name || file?.label || baseName(item.path);
  const layer = item.type === "file" ? ICM_LAYERS.find(({ id }) => id === fileLayer(item)) : undefined;
  const path = stage?.contract_path ?? item.path;
  const related = item.type === "folder" ? [] : projection.edges.flatMap((edge) => {
    if (edge.source === path) return [{ ...edge, path: edge.target }];
    if (edge.target === path) return [{ ...edge, path: edge.source }];
    return [];
  });

  return (
    <div className="inspect-content">
      <div className="inspect-event">
        <span className="event-glyph">{item.type === "stage" ? <Crosshair size={17} /> : item.type === "folder" ? <FolderOpen size={17} /> : <FileText size={17} />}</span>
        <div><h3>{title}</h3><span className="mono graph-inspect-path">{item.path}</span></div>
      </div>
      <dl className="inspect-fields">
        <div><dt>Type</dt><dd>{stage ? "Stage" : item.type === "folder" ? "Folder" : file ? "File" : "Declared output"}</dd></div>
        {stage && <div><dt>Contract</dt><dd>{stage.contract_path}</dd></div>}
        {layer && <div><dt>ICM layer</dt><dd>{layer.id} · {layer.name}</dd></div>}
        {file && <div><dt>Est. tokens</dt><dd>{formatNumber(file.estimated_tokens)}</dd></div>}
      </dl>
      <div className="inspect-section">
        <h3><CircleDot size={14} /> Pause on</h3>
        <ul className="breakpoint-checklist" aria-label={`Breakpoints for ${item.path}`}>
          {workspaceBreakpointOptions(item).map(({ target, label, description, existingOnly }) => {
            const active = targetBreakpoints(target, breakpoints);
            if (existingOnly && !active.length) return null;
            return (
              <BreakpointCheck
                key={label}
                label={label}
                description={description}
                disabled={!canEdit}
                checked={active.length > 0}
                onChange={(checked) => checked ? onAdd(target) : onRemove(...active.map(({ id }) => id))}
              />
            );
          })}
        </ul>
      </div>
      {related.length > 0 && (
        <div className="inspect-section">
          <h3>Linked files</h3>
          <ul className="graph-related">
            {related.map((edge, index) => (
              <li key={index}>
                <span className="muted">{edge.kind.replaceAll("_", " ")}{!edge.resolved ? " · missing" : ""}</span>
                {graph.items.has(edge.path)
                  ? <button className="graph-related-link mono" onClick={() => onSelect(edge.path)}>{edge.path}</button>
                  : <code>{edge.path}</code>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
