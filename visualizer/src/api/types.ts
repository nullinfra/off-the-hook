export type EnforcementMode = "observe" | "debug";

export type ToolVerb = "READ_FILE" | "WRITE_FILE" | "EDIT_FILE" | "RUN_CMD" | "SEARCH" | "OTHER";

export type BreakpointKind =
  | "stage_enter"
  | "violation"
  | "tool_verb"
  | "path_glob"
  | "path_tool_verb"
  | "stop"
  | "step_next"
  | "next_hook";

export interface PolicyViolation {
  policy: string;
  severity: "info" | "warning" | "error";
  code: string;
  message: string;
  stage_id: string | null;
  target_path: string | null;
}

export interface CanonicalTool {
  verb: string;
  raw_name: string;
  tool_call_id: string | null;
  target_path: string | null;
  command: string | null;
  read_paths?: string[];
  file_changes?: Partial<Record<ToolVerb, string[]>>;
  raw_args: Record<string, unknown>;
  output_preview: string | null;
  error: string | null;
}

export interface CanonicalEvent {
  event_id: string;
  timestamp: string;
  harness: string;
  event_type: string;
  raw_event_name: string;
  session_id: string;
  step_idx: number | null;
  cwd: string | null;
  transcript_path: string | null;
  model_name: string | null;
  prompt: string | null;
  tool: CanonicalTool | null;
  termination_reason: string | null;
  continuation_active: boolean;
  raw_payload: Record<string, unknown>;
}

export interface ControlDecision {
  action: string;
  reason: string | null;
  rewritten_args: Record<string, unknown> | null;
  injected_text: string | null;
  violations: PolicyViolation[];
}

export interface RecordedEntry {
  seq: number;
  timestamp: string;
  event: CanonicalEvent;
  decision: ControlDecision;
  active_stage: string | null;
  stage_tokens_loaded: number;
  snapshot_path: string | null;
  snapshot_hash: string | null;
}

export interface RunState {
  run_id: string;
  workspace_root: string;
  mode: EnforcementMode;
  active_stage: string | null;
  step_count: number;
  token_budget: number;
  loaded_files: string[];
  stage_tokens_loaded: number;
  node_visit_counts: Record<string, number>;
  edge_traversal_counts: Record<string, number>;
  violations: PolicyViolation[];
  pending_hints: string[];
  transcript_paths: string[];
  /** Harnesses whose file accesses are observed as they happen. */
  supervised?: number;
}

export interface Breakpoint {
  id: string;
  kind: BreakpointKind;
  value: string;
  enabled: boolean;
  one_shot: boolean;
  exact_stage?: boolean;
  tool_verb?: ToolVerb | null;
}

export interface BreakpointTarget {
  kind: BreakpointKind;
  value: string;
  exactStage?: boolean;
  toolVerb?: ToolVerb;
}

export type ICMLayer = "L0" | "L1" | "L2" | "L3" | "L4";

export interface WorkspaceProjection {
  directories?: string[];
  nodes: Array<{ id: string; label: string; kind: string; layer: ICMLayer | "META" | "UNKNOWN"; estimated_tokens: number }>;
  stages: Array<{ stage_id: string; name: string; contract_path: string }>;
  edges: Array<{ source: string; target: string; kind: string; resolved: boolean }>;
}

export interface HoldItem {
  hold_id: string;
  breakpoint_id: string;
  event: CanonicalEvent;
  matched_path?: string | null;
  /** False if the call was paused because nobody can see what it does, not because it reached the breakpoint. */
  certain?: boolean;
  paused_state?: RunState | null;
  proposed_decision: ControlDecision;
  created_at: string;
}

export interface HoldResolution {
  action: "resume" | "step" | "deny" | "rewrite";
  reason?: string;
  rewritten_args?: Record<string, unknown>;
  inject_hint?: string;
}

export interface ReplaySnapshot {
  run_id: string;
  seq: number;
  total_entries: number;
  active_stage: string | null;
  stage_tokens_loaded: number;
  loaded_files: string[];
  node_visits: Record<string, number>;
  violations: PolicyViolation[];
  last_entry: RecordedEntry | null;
}

export type DebugMessage =
  | { type: "init"; state: RunState; holds: HoldItem[]; graph: WorkspaceProjection }
  | { type: "event"; state: RunState; entry: RecordedEntry }
  | { type: "fs_change"; graph: WorkspaceProjection }
  | { type: "breakpoint_hit"; hold: HoldItem; state?: RunState }
  | { type: "hold_closed"; hold_id: string }
  | { type: "state"; state: RunState }
  | { type: "breakpoint_resolved" }
  | { type: "breakpoints_changed" }
  | { type: "mode_changed"; mode: EnforcementMode };
