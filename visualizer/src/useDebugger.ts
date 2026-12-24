import { useCallback, useEffect, useRef, useState } from "react";
import type { OffTheHookClient } from "./api/client";
import type { Breakpoint, DebugMessage, HoldItem, RecordedEntry, RunState, WorkspaceProjection } from "./api/types";
import type { LiveHook } from "./debugTrace";

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function useDebugger(client: OffTheHookClient) {
  const [connected, setConnected] = useState(false);
  const [state, setState] = useState<RunState | null>(null);
  const [graph, setGraph] = useState<WorkspaceProjection | null>(null);
  const [holds, setHolds] = useState<HoldItem[]>([]);
  const [entries, setEntries] = useState<RecordedEntry[]>([]);
  const [liveHooks, setLiveHooks] = useState<LiveHook[]>([]);
  const [breakpoints, setBreakpoints] = useState<Breakpoint[]>([]);
  const [historyError, setHistoryError] = useState("");
  const [error, setError] = useState("");
  const [connectionAttempt, setConnectionAttempt] = useState(0);
  const breakpointRequest = useRef(0);

  const refreshBreakpoints = useCallback(async () => {
    const request = ++breakpointRequest.current;
    try {
      const list = await client.listBreakpoints();
      if (request === breakpointRequest.current) setBreakpoints(list);
    } catch (error) {
      if (request === breakpointRequest.current) setError(`Could not load breakpoints. ${errorMessage(error)}`);
    }
  }, [client]);

  async function refreshGraph() {
    try { setGraph(await client.getGraph()); }
    catch (error) { setError(`Could not refresh the workspace. ${errorMessage(error)}`); }
  }

  useEffect(() => {
    let active = true;
    let runId: string | null = null;
    let socket: WebSocket;
    let retry: number | undefined;

    function connect() {
      socket = new WebSocket(client.wsUrl());

      socket.onmessage = ({ data }) => {
        if (!active) return;
        let message: DebugMessage;
        try {
          message = JSON.parse(data);
        } catch {
          return;
        }

        switch (message.type) {
          case "init": {
            const initSocket = socket;
            const nextRunId = message.state.run_id;
            if (nextRunId !== runId) {
              setEntries([]);
              setLiveHooks([]);
            }
            runId = nextRunId;
            setState(message.state);
            setGraph(message.graph);
            setHolds(message.holds);
            setConnected(true);
            setHistoryError("");
            void refreshBreakpoints();
            void client.getEntries(nextRunId).then((history) => {
              if (!active || socket !== initSocket || runId !== nextRunId) return;
              // Events can arrive over the socket while the history request is in flight.
              setEntries((live) => {
                const merged = new Map(history.map((entry) => [entry.seq, entry]));
                for (const entry of live) merged.set(entry.seq, entry);
                return [...merged.values()].sort((a, b) => a.seq - b.seq);
              });
            }).catch((error) => {
              if (active && socket === initSocket) setHistoryError(errorMessage(error));
            });
            break;
          }
          case "event": {
            setEntries((items) => items.some(({ seq }) => seq === message.entry.seq)
              ? items : [...items, message.entry]);
            const hook = { entry: message.entry, arrivedAt: performance.now() };
            setLiveHooks((hooks) => [...hooks.slice(-23), hook]);
            setState(message.state);
            setHolds((items) => items.filter((hold) => hold.event.event_id !== message.entry.event.event_id));
            break;
          }
          case "fs_change":
            setGraph(message.graph);
            break;
          case "breakpoint_hit":
            setHolds((items) => [...items.filter((hold) => hold.hold_id !== message.hold.hold_id), message.hold]);
            if (message.state) setState(message.state);
            void refreshBreakpoints();
            break;
          case "hold_closed":
            setHolds((items) => items.filter((hold) => hold.hold_id !== message.hold_id));
            break;
          case "state":
            setState(message.state);
            break;
          case "breakpoint_resolved":
          case "breakpoints_changed":
            void refreshBreakpoints();
            break;
          case "mode_changed":
            setState((current) => current && { ...current, mode: message.mode });
            break;
        }
      };

      socket.onclose = () => {
        if (!active) return;
        setConnected(false);
        retry = window.setTimeout(connect, 2000);
      };
      socket.onerror = () => socket.close();
    }

    setConnected(false);
    connect();
    return () => {
      active = false;
      breakpointRequest.current += 1;
      window.clearTimeout(retry);
      socket.close();
    };
  }, [client, connectionAttempt, refreshBreakpoints]);

  return {
    connected, state, graph, holds, entries, liveHooks, breakpoints, historyError, error, setError,
    refreshBreakpoints, refreshGraph,
    reconnect: () => setConnectionAttempt((attempt) => attempt + 1),
  };
}
