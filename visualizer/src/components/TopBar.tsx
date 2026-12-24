import { useState } from "react";
import { Bug, ChevronRight, Moon, RefreshCw, Settings2, Sun } from "lucide-react";
import { formatNumber } from "../debugTrace";

interface Props {
  daemonUrl: string;
  connected: boolean;
  workspace: string | undefined;
  theme: "light" | "dark";
  onToggleTheme: () => void;
  onConnect: (url: string) => void;
}

export function TopBar({ daemonUrl, connected, workspace, theme, onToggleTheme, onConnect }: Props) {
  const [showConnection, setShowConnection] = useState(false);
  const [draft, setDraft] = useState(daemonUrl);
  const [error, setError] = useState("");
  const themeAction = theme === "dark" ? "Switch to light mode" : "Switch to dark mode";

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-icon"><Bug size={18} /></span>
        <h1>OffTheHook <span>Debugger</span></h1>
      </div>
      {workspace && (
        <div className="workspace-path mono" title={workspace}>
          <ChevronRight size={14} />
          <span>{workspace.split(/[/\\]/).filter(Boolean).at(-1) ?? workspace}</span>
        </div>
      )}
      <div className="connection">
        <span className={`connection-status ${connected ? "online" : ""}`} role="status">
          <span className="status-dot" />{connected ? "Connected" : "Disconnected"}
        </span>
        <button type="button" className="icon-button" aria-label={themeAction} title={themeAction} onClick={onToggleTheme}>
          {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
        </button>
        <button
          className="icon-button"
          aria-label="Connection settings"
          aria-expanded={showConnection}
          onClick={() => {
            setDraft(daemonUrl);
            setError("");
            setShowConnection(!showConnection);
          }}
        ><Settings2 size={16} /></button>
        {showConnection && (
          <form className="connection-form" onSubmit={(event) => {
            event.preventDefault();
            let url: URL;
            try {
              url = new URL(draft.trim());
              if (!["http:", "https:"].includes(url.protocol) || url.search || url.hash) throw new Error();
            } catch {
              setError("Enter an HTTP or HTTPS daemon URL.");
              return;
            }
            onConnect(url.href.replace(/\/+$/, ""));
            setShowConnection(false);
          }}>
            <label htmlFor="daemon-url">Daemon URL</label>
            <div className="inline-fields">
              <input id="daemon-url" value={draft} onChange={(event) => setDraft(event.target.value)} />
              <button type="submit"><RefreshCw size={13} /> Connect</button>
            </div>
            {error && <span className="text-error" role="alert">{error}</span>}
          </form>
        )}
      </div>
    </header>
  );
}

interface RuntimeProps {
  status: "Paused" | "Replay" | "Live" | "Waiting" | "Offline";
  stage: string | null | undefined;
  tokens: number | undefined;
  budget: number | undefined;
  issues: number | undefined;
  runId: string | null;
  supervised: number | undefined;
}

export function RuntimeBar({ status, stage, tokens, budget, issues, runId, supervised }: RuntimeProps) {
  const overBudget = budget !== undefined && tokens !== undefined && tokens > budget;
  return (
    <section className="runtime" aria-label="Runtime status">
      <div className={`runtime-status ${status.toLowerCase()}`}><span className="status-dot" />{status}</div>
      <div className="runtime-metric">
        <span>Active stage</span><strong className="mono" title={stage ?? undefined}>{stage ?? "—"}</strong>
      </div>
      <div className="runtime-metric">
        <span>Context tokens</span>
        <strong className={`mono ${overBudget ? "text-error" : ""}`}>
          {tokens === undefined ? "—" : formatNumber(tokens)}
          {budget !== undefined && <span className="muted"> / {formatNumber(budget)}</span>}
        </strong>
      </div>
      <div className="runtime-metric">
        <span>Violations</span>
        <strong className={`mono ${issues ? "text-warning" : ""}`}>{issues ?? "—"}</strong>
      </div>
      {supervised !== undefined && (
        <div className="runtime-metric" title={supervised
          ? "Every file access is checked as it happens, whichever program makes it."
          : "No harness was started with `oth run`. Calls that might reach a breakpoint are paused as a precaution."}>
          <span>File access</span>
          <strong className={supervised ? "text-success" : ""}>{supervised ? "Watched" : "Not watched"}</strong>
        </div>
      )}
      {runId && <span className="runtime-id mono" title={runId}>{runId}</span>}
    </section>
  );
}
