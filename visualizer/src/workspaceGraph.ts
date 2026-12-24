import type { Breakpoint, BreakpointTarget, ICMLayer, ToolVerb, WorkspaceProjection } from "./api/types";

export const ICM_LAYERS: ReadonlyArray<{ id: ICMLayer; name: string }> = [
  { id: "L0", name: "Identity" },
  { id: "L1", name: "Routing" },
  { id: "L2", name: "Stage contracts" },
  { id: "L3", name: "Reference material" },
  { id: "L4", name: "Working artifacts" },
];

export function fileLayer(item: FileItem) {
  return item.file ? item.file.layer : "L4";
}

export interface FolderItem {
  type: "folder" | "stage";
  path: string;
  children: WorkspaceItem[];
  stage?: WorkspaceProjection["stages"][number];
}

export interface FileItem {
  type: "file";
  path: string;
  file?: WorkspaceProjection["nodes"][number];
}

export type WorkspaceItem = FolderItem | FileItem;

export const baseName = (path: string) => path.slice(path.lastIndexOf("/") + 1);
const parentPath = (path: string) => path.slice(0, Math.max(0, path.lastIndexOf("/")));

export function buildWorkspaceGraph(projection: WorkspaceProjection) {
  const root: FolderItem = { type: "folder", path: "", children: [] };
  const items = new Map<string, WorkspaceItem>([["", root]]);

  function addFolder(path: string): FolderItem {
    const existing = items.get(path);
    if (existing && existing.type !== "file") return existing;
    const folder: FolderItem = { type: "folder", path, children: [] };
    addFolder(parentPath(path)).children.push(folder);
    items.set(path, folder);
    return folder;
  }

  const stages = projection.stages.map((stage) => {
    const folder = addFolder(parentPath(stage.contract_path));
    folder.type = "stage";
    folder.stage = stage;
    return folder;
  });

  for (const dir of projection.directories ?? []) addFolder(dir);
  for (const file of projection.nodes) {
    const item: FileItem = { type: "file", path: file.id, file };
    addFolder(parentPath(file.id)).children.push(item);
    items.set(item.path, item);
  }
  for (const edge of projection.edges) {
    const path = edge.target;
    if (edge.kind !== "outputs_to" || edge.resolved || !path || path.startsWith("/") || path.split("/").includes("..") || items.has(path)) continue;
    const item: FileItem = { type: "file", path };
    addFolder(parentPath(path)).children.push(item);
    items.set(path, item);
  }
  for (const item of items.values()) {
    if (item.type !== "file") {
      const contract = item.stage?.contract_path;
      item.children.sort((a, b) => Number(b.path === contract) - Number(a.path === contract)
        || Number(a.type === "file") - Number(b.type === "file") || a.path.localeCompare(b.path));
    }
  }

  const stageIndexes = new Map(stages.map((stage, index) => [stage.path, index]));
  function stageIndex(path: string) {
    let candidate = path;
    while (candidate) {
      const match = stageIndexes.get(candidate);
      if (match !== undefined) return match;
      candidate = parentPath(candidate);
    }
    return -1;
  }

  const filesByLayer = new Map<string, FileItem[]>(ICM_LAYERS.map(({ id }) => [id, []]));
  const layerColumns = [...stages, null].map((stage) => ({ stage, files: new Map<string, FileItem[]>() }));
  const shared = layerColumns[layerColumns.length - 1];
  const otherFiles: FileItem[] = [];
  for (const item of items.values()) {
    if (item.type !== "file") continue;
    const layer = fileLayer(item);
    (filesByLayer.get(layer) ?? otherFiles).push(item);
    if (layer === "L2" || layer === "L3" || layer === "L4") {
      const column = layerColumns[stageIndex(item.path)] ?? shared;
      const cell = column.files.get(layer);
      if (cell) cell.push(item);
      else column.files.set(layer, [item]);
    }
  }
  return { root, stages, items, filesByLayer, layerColumns, otherFiles };
}

export type WorkspaceGraph = ReturnType<typeof buildWorkspaceGraph>;

const PATH_ACTIONS = [
  { verb: "READ_FILE", label: "Read", description: "Pause any tool or program before it opens a file here for reading." },
  { verb: "WRITE_FILE", label: "Write", description: "Pause any tool or program before it creates or writes a file here." },
  { verb: "EDIT_FILE", label: "Edit", description: "Pause any tool or program before it changes, moves, or deletes an existing file here." },
  { verb: "SEARCH", label: "Search", description: "Pause before the names in this folder are listed or a search covers it." },
] satisfies Array<{ verb: ToolVerb; label: string; description: string }>;

export function workspaceBreakpointOptions(item: WorkspaceItem) {
  const path = item.path.replace(/[?*\[]/g, (char) => `[${char}]`);
  const target: BreakpointTarget = { kind: "path_glob", value: item.type === "file" ? path : path + "/*" };
  const options = PATH_ACTIONS.map(({ verb, label, description }) => {
    const actionTarget: BreakpointTarget = { kind: "path_tool_verb", value: target.value, toolVerb: verb };
    return { target: actionTarget, label, description, existingOnly: false };
  });
  if (item.type === "stage" && item.stage) {
    options.unshift({
      target: { kind: "stage_enter", value: item.stage.stage_id, exactStage: true },
      label: "Stage entry", description: "Pause when the assistant starts reading or changing files in this stage.", existingOnly: false,
    });
  }
  options.push({ target, label: "Any access", description: "Pause on any matching file access.", existingOnly: true });
  return options;
}

export function targetBreakpoints(target: BreakpointTarget, breakpoints: Breakpoint[]) {
  return breakpoints.filter((bp) => bp.enabled && bp.kind === target.kind && bp.value === target.value
    && (bp.tool_verb ?? undefined) === target.toolVerb);
}

export function workspaceBreakpointTargets(graph: WorkspaceGraph, breakpoints: Breakpoint[]) {
  const targets = new Map<string, { item: WorkspaceItem; label: string }>();
  for (const item of graph.items.values()) {
    if (!item.path) continue;
    for (const { target, label } of workspaceBreakpointOptions(item)) {
      for (const { id } of targetBreakpoints(target, breakpoints)) targets.set(id, { item, label });
    }
  }
  return targets;
}
