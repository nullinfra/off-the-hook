# OffTheHook Debugger

The debugger connects to the OffTheHook daemon and displays live hook calls, policy decisions, and the files loaded into the active stage. Set breakpoints to pause a hooked harness and resume, step to the next tool call, deny the call, or rewrite its arguments.

## Run Locally

1. With the Python environment set up per the [project README](../README.md#quickstart), start the daemon from the project root.
   ```bash
   .venv/bin/oth serve discovery-to-scope --mode debug --port 8765
   ```
2. In a second terminal at the project root, start the debugger UI.
   ```bash
   npm --prefix visualizer ci
   npm --prefix visualizer run dev -- --strictPort
   ```
3. Open [the debugger](http://localhost:5173/).
4. In a third terminal, install the hooks once, then start your harness in the workspace through `oth run`. **File access** in the debugger changes to **Watched**.
   ```bash
   cd discovery-to-scope
   ../.venv/bin/oth install . --harness claude
   ../.venv/bin/oth run -- claude
   ```

The **Workspace graph** opens by default. Click the breakpoint marker beside a file, folder, or stage to open its checklist in the inspector. Choose **Read**, **Write**, **Edit**, or **Search** to pause before that action at the selected path. Folder and stage rules cover their contents. A stage also has a **Stage entry** breakpoint. The **Breakpoints** panel links back to active locations. Use the sun or moon in the top bar to switch appearance. The browser remembers your choice.

While a hooked harness runs, the graph shows the latest hook and highlights recent reads, writes, edits, and blocked calls. **Auto-scroll** follows the latest file. Select **L0–L4** to switch from stages to the five-layer context hierarchy described by Jake Van Clief and David McDermott. File breakpoints work in both layouts. [ICM paper, Section 3.2 and Figure 1](https://arxiv.org/html/2603.16021v2#S3.SS2)

L0 and L1 span the workspace. L2 through L4 have one column per stage, with workspace-wide files in **Shared**. Breakpoints follow what happens to a file, whichever tool, command, or script does it. With `oth run` on Linux, the program stops just before it touches the file, and the inspector names the program and the path. Otherwise OffTheHook sees only the hooks, and a call that might reach the breakpoint is **paused as a precaution**. See [How breakpoints work](../README.md#how-breakpoints-work). Breakpoints are saved in `.offthehook/breakpoints.json` and survive a daemon restart.

Check a global breakpoint to turn it on and uncheck it to turn it off. Hover over a control or focus it with the keyboard to see what it does. Expand **Tool verb** to choose individual tool actions. **Pause on next hook** pauses at the next prompt submission, tool call, or turn end and clears itself after the hit. The inspector captures the stage, token count, and loaded files at the pause. **Resume** releases the hook, and **Step** waits for the next tool call or turn end.

**Debug** enforces workspace policies, such as blocking a read outside the active stage's declared inputs or a write to `_shared/`. **Observe** keeps the violations in the trace and lets those calls proceed. Breakpoints work in both modes.

Select **Hook trace** to inspect events and policy decisions. Open **Context** in the inspector to see the loaded files and policy violations at that point. **Recordings** opens earlier runs from the same workspace, and **Return to live** follows the current run again.

See [Discovery to Scope’s walkthrough](../discovery-to-scope/START-HERE.md) for a sample prompt and the review step between mapping and drafting a scope.
