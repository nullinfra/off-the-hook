import type { CanonicalEvent, CanonicalTool, ControlDecision, RecordedEntry } from "./api/types";

export interface LiveHook {
  entry: RecordedEntry;
  arrivedAt: number;
}

export interface GraphHook {
  event: CanonicalEvent;
  decision: ControlDecision;
  paused?: boolean;
  matchedPath?: string | null;
}

export function graphHookPath(hook: GraphHook | null) {
  const tool = hook?.event.tool;
  return hook?.matchedPath ?? (tool && toolPaths(tool)[0]) ?? null;
}

/** The files a tool call named, and after it finished also those it was seen using. */
export function toolPaths(tool: CanonicalTool): string[] {
  return [
    ...(tool.target_path ? [tool.target_path] : []),
    ...(tool.read_paths ?? []),
    ...Object.values(tool.file_changes ?? {}).flat(),
  ];
}

const FILE_OPERATIONS: Record<string, { label: string; tone: "read" | "write" }> = {
  READ_FILE: { label: "Read", tone: "read" },
  WRITE_FILE: { label: "Write", tone: "write" },
  EDIT_FILE: { label: "Edit", tone: "write" },
};

export function graphHookStatus({ event, decision, paused }: GraphHook) {
  const operation = event.tool && FILE_OPERATIONS[event.tool.verb];
  const name = operation?.label ?? eventLabel(event);
  if (paused) return { label: `${name} paused`, tone: "paused" };
  if (["deny", "terminate", "force_continue"].includes(decision.action)) return { label: `${name} blocked`, tone: "blocked" };
  if (event.tool?.error || event.raw_event_name === "PostToolUseFailure") return { label: `${name} failed`, tone: "blocked" };
  if (!operation) return { label: name, tone: "other" };
  const phase = event.event_type === "pre_tool" ? " requested" : event.event_type === "post_tool" ? " finished" : "";
  return { label: name + phase, tone: operation.tone };
}

export const formatNumber = new Intl.NumberFormat().format;
const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

export function formatTime(timestamp: string): string {
  const time = new Date(timestamp);
  return Number.isNaN(time.valueOf()) ? "—" : clock.format(time);
}

export function eventLabel(event: CanonicalEvent): string {
  return event.tool?.verb || event.raw_event_name || event.event_type;
}

export function eventTarget(event: CanonicalEvent): string | null {
  const observed = event.event_type === "file_access" && event.tool ? toolPaths(event.tool).join(", ") : "";
  return event.tool?.target_path || event.tool?.command || observed || null;
}

export function eventTone(entry: RecordedEntry): "error" | "warning" | "normal" {
  if (
    entry.event.tool?.error ||
    ["deny", "terminate", "force_continue"].includes(entry.decision.action) ||
    entry.decision.violations.some((violation) => violation.severity === "error")
  ) return "error";
  if (entry.decision.violations.length || entry.decision.action !== "allow") return "warning";
  return "normal";
}
