import type {
  Breakpoint,
  BreakpointTarget,
  EnforcementMode,
  HoldResolution,
  RecordedEntry,
  ReplaySnapshot,
  WorkspaceProjection,
} from "./types";

export class OffTheHookClient {
  constructor(public baseUrl: string) {}

  wsUrl(): string {
    return this.baseUrl.replace(/^http/, "ws") + "/ws/events";
  }

  private async request<T>(path: string, method = "GET", data?: object): Promise<T> {
    const res = await fetch(this.baseUrl + path, {
      method,
      ...(data && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => null);
      const detail = typeof body?.detail === "string" ? body.detail : res.statusText;
      throw new Error(`${res.status} ${detail}`);
    }
    return res.json() as Promise<T>;
  }

  setMode(mode: EnforcementMode): Promise<{ mode: EnforcementMode }> {
    return this.request("/api/mode", "POST", { mode });
  }

  listBreakpoints(): Promise<Breakpoint[]> {
    return this.request("/api/breakpoints");
  }

  getGraph(): Promise<WorkspaceProjection> {
    return this.request("/api/graph");
  }

  createBreakpoint({ kind, value, exactStage, toolVerb }: BreakpointTarget): Promise<Breakpoint> {
    return this.request("/api/breakpoints", "POST", { kind, value, exact_stage: exactStage, tool_verb: toolVerb });
  }

  deleteBreakpoint(id: string): Promise<{ removed: boolean }> {
    return this.request(`/api/breakpoints/${encodeURIComponent(id)}`, "DELETE");
  }

  resolveHold(id: string, resolution: HoldResolution): Promise<{ resolved: boolean }> {
    return this.request(`/api/holds/${encodeURIComponent(id)}/resolve`, "POST", resolution);
  }

  listRuns(): Promise<string[]> {
    return this.request("/api/runs");
  }

  getEntries(runId: string): Promise<RecordedEntry[]> {
    return this.request(`/api/runs/${encodeURIComponent(runId)}/entries`);
  }

  replayAt(runId: string, seq: number): Promise<ReplaySnapshot> {
    return this.request(`/api/runs/${encodeURIComponent(runId)}/replay/${seq}`);
  }
}
