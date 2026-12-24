"""Runs real programs and checks that the kernel stops them at breakpoints.

No test here tells OffTheHook what a command does. Each one checks what happened when it ran.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn

from offthehook.adapters import install_hooks
from offthehook.server import create_app
from offthehook.tracer.seccomp import unsupported_reason

pytestmark = pytest.mark.skipif(unsupported_reason() is not None, reason=str(unsupported_reason()))

BRIEF = "01_input/brief.md"
FILES = {
    "AGENTS.md": "# Demo\n",
    BRIEF: "secret-of-the-brief\n",
    "01_input/CONTEXT.md": "# 01_input\n\n## Inputs\n- Working: `brief.md`\n",
    "02_map/CONTEXT.md": "# 02_map\n\n## Inputs\n- Working: `../01_input/brief.md`\n\nDo NOT load: `../_shared/secret.md`\n",
    "_shared/secret.md": "secret\n",
    "notes.md": "x\n",
}


class Session:
    """A daemon and a supervised fake harness, driven the way a user and a model would."""

    def __init__(self, workspace: Path, *flags: str, harness: str = "claude") -> None:
        self.workspace = workspace
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.url = f"http://127.0.0.1:{probe.getsockname()[1]}"
        app = create_app(workspace, enable_watcher=False)
        self.engine = app.state.engine
        port = int(self.url.rpartition(":")[2])
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        threading.Thread(target=self.server.run, daemon=True).start()
        self.api = httpx.Client(base_url=self.url, timeout=10)
        wait_for(lambda: self.server.started)
        if harness != "none":
            install_hooks(workspace, harnesses=[harness], daemon_url=self.url)
        self.process = subprocess.Popen(
            [
                *(sys.executable, "-P", "-m", "offthehook.tracer", "--url", self.url, "--harness", harness, "--"),
                *(sys.executable, str(Path(__file__).parent / "fake_harness.py"), self.url, *flags),
            ],
            cwd=workspace,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.calls = 0
        assert self.answer()["tracer"]

    def restore(self) -> None:
        for path in list(self.workspace.iterdir()):
            if path.name not in {".offthehook", ".claude"}:
                shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
        write_files(self.workspace)
        for bp in self.api.get("/api/breakpoints").json():
            self.api.delete(f"/api/breakpoints/{bp['id']}")

    def pause_on(self, verb: str, path: str = BRIEF) -> dict:
        return self.add(kind="path_tool_verb", value=path, tool_verb=verb)

    def add(self, **breakpoint: object) -> dict:
        response = self.api.post("/api/breakpoints", json=breakpoint)
        assert response.status_code == 200
        return response.json()

    def send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def answer(self) -> dict:
        return json.loads(self.process.stdout.readline())

    def start(self, tool: str, run: str = "", **arguments: object) -> None:
        self.calls += 1
        self.send({"id": f"t{self.calls}", "tool": tool, "input": arguments or {"command": run}, "run": run})

    def holds(self) -> list[dict]:
        return self.api.get("/api/holds").json()

    def resolve(self, hold: dict, action: str = "resume", **fields: object) -> None:
        self.api.post(f"/api/holds/{hold['hold_id']}/resolve", json={"action": action, **fields})

    def finish(self, action: str = "resume", **fields: object) -> tuple[dict, list[dict]]:
        """Resolve every pause until the call ends. Returns its answer and the pauses."""
        result: list[dict] = []
        reader = threading.Thread(target=lambda: result.append(self.answer()))
        reader.start()
        seen: list[dict] = []
        deadline = time.monotonic() + 30
        while reader.is_alive():
            assert time.monotonic() < deadline, "the call did not finish"
            for hold in self.holds():
                if hold["hold_id"] not in {item["hold_id"] for item in seen}:
                    seen.append(hold)
                    self.resolve(hold, action, **fields)
            reader.join(0.01)
        return result[0], seen

    def bash(self, command: str, action: str = "resume", **fields: object) -> tuple[str, list[dict]]:
        self.start("Bash", command)
        answer, holds = self.finish(action, **fields)
        return answer.get("output", ""), holds

    def next_hold(self) -> dict:
        wait_for(self.holds)
        return self.holds()[0]

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(10)
        self.api.close()
        self.server.should_exit = True


def wait_for(condition: Callable[[], object], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


def write_files(workspace: Path) -> None:
    for name, text in FILES.items():
        path = workspace / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Session]:
    workspace = tmp_path_factory.mktemp("workspace")
    write_files(workspace)
    session = Session(workspace)
    yield session
    session.close()


@pytest.fixture
def live(shared: Session) -> Session:
    shared.restore()
    return shared


def compiled(tmp_path: Path, source: str, *flags: str) -> Path:
    compiler = shutil.which("gcc") or shutil.which("cc")
    if not compiler:
        pytest.skip("needs a C compiler")
    (tmp_path / "program.c").write_text(source, encoding="utf-8")
    program = tmp_path / "zorblax"  # No list of commands could have contained this.
    result = subprocess.run([compiler, *flags, "-o", program, tmp_path / "program.c"], capture_output=True, text=True)
    if result.returncode:
        pytest.skip(f"cannot compile with {flags}")
    return program


@pytest.mark.parametrize(
    "command",
    [
        "cat 01_input/brief.md",
        'for f in 01_input/brief.md notes.md; do echo "== $f"; cat "$f"; done',
        "sed -n 1,20p 01_input/brief.md",
        "awk '{print}' 01_input/brief.md",
        "grep -rn x .",
        "cat */br*",
        "(cd 01_input; cat brief.md)",
        "d=01_input; cat $d/brief.md",
        "find . -name '*.md' | xargs cat",
        "wc -l < 01_input/brief.md",
        "cp 01_input/brief.md /dev/null",
        "cat ./01_input/../01_input//brief.md",
        "cat /proc/self/cwd/01_input/brief.md",
        "cat /dev/fd/3 3< 01_input/brief.md",
        "ln -s brief.md 01_input/alias.md; cat 01_input/alias.md",
        "ln 01_input/brief.md hard.md",
        "mv 01_input/brief.md /tmp/oth-test-moved; rm -f /tmp/oth-test-moved",
        "tar cf /dev/null 01_input; tar cf - 01_input | wc -c",
        # The path never appears in the command, in any form.
        f"{sys.executable} -c \"import base64; print(open(base64.b64decode('MDFfaW5wdXQvYnJpZWYubWQ=')).read())\"",
        f"{sys.executable} -c \"import glob; [open(p).read() for p in glob.glob('**/*', recursive=True) if p[-3:] == '.md']\"",
        "echo Y2F0IDAxX2lucHV0L2JyaWVmLm1k | base64 -d | sh",
        # A process that detaches from everything that started it.
        "setsid sh -c 'sleep 0.1; cat 01_input/brief.md' & sleep 0.4",
    ],
)
def test_every_way_of_reading_is_stopped(live: Session, command: str) -> None:
    live.pause_on("READ_FILE")
    _, holds = live.bash(command)
    assert [hold["matched_path"] for hold in holds[:1]] == [BRIEF]
    assert holds[0]["certain"]


@pytest.mark.parametrize(
    "command",
    [
        "cat notes.md 02_map/*.md",
        "ls -la 01_input 01_input/brief.md",
        "echo cat 01_input/brief.md",
        "cat > notes.md <<'EOF'\nsee 01_input/brief.md\nEOF",
        "test -f 01_input/brief.md && stat 01_input/brief.md",
        "grep brief notes.md # cat 01_input/brief.md",
        "cat 01_input/brief.md.missing",
        "echo hi > 01_input/brief.md",
        "true",
    ],
)
def test_what_does_not_read_is_not_stopped(live: Session, command: str) -> None:
    live.pause_on("READ_FILE")
    assert live.bash(command)[1] == []


@pytest.mark.parametrize(
    "command",
    [
        "echo hi > 01_input/brief.md",
        "echo hi >> 01_input/brief.md",
        "sed -i s/x/y/ 01_input/brief.md",
        "rm 01_input/brief.md",
        "rm -rf 01_input",
        "mv 01_input old",
        "mv notes.md 01_input/brief.md",
        "echo hi | tee 01_input/brief.md",
        "truncate -s 0 01_input/*.md",
        f"{sys.executable} -c \"import os; os.truncate('01_input/brief.md', 3)\"",
        f"{sys.executable} -c \"import os; os.replace('notes.md', '01_input/brief.md')\"",
    ],
)
def test_every_way_of_changing_is_stopped_before_it_happens(live: Session, command: str) -> None:
    live.pause_on("EDIT_FILE")
    live.start("Bash", command)
    hold = live.next_hold()
    assert hold["matched_path"] == BRIEF
    assert (live.workspace / BRIEF).read_text() == FILES[BRIEF]
    live.resolve(hold)
    live.finish()
    path = live.workspace / BRIEF
    assert not path.exists() or path.read_text() != FILES[BRIEF] or "sed" in command


def test_creating_a_file_is_a_write_and_not_an_edit(live: Session) -> None:
    live.pause_on("WRITE_FILE", "02_map/output/*")
    live.pause_on("EDIT_FILE", "02_map/output/*")
    for command in ("mkdir -p 02_map/output; echo a > 02_map/output/new.md", "touch 02_map/output/b", "cp notes.md 02_map/output/c"):
        _, holds = live.bash(command)
        assert [hold["event"]["tool"]["verb"] for hold in holds] == ["WRITE_FILE"], command


@pytest.mark.parametrize("flags", [(), ("-static",), ("-m32",)])
def test_unknown_program_with_raw_system_calls(live: Session, tmp_path: Path, flags: tuple[str, ...]) -> None:
    program = compiled(
        tmp_path,
        """
        #include <fcntl.h>
        #include <sys/syscall.h>
        #include <unistd.h>
        int main(void) {
            char buffer[64];
            char path[] = {'0'^1,'1'^1,'_'^1,'i'^1,'n'^1,'p'^1,'u'^1,'t'^1,'/'^1,'b'^1,'r'^1,'i'^1,'e'^1,'f'^1,'.'^1,'m'^1,'d'^1,0};
            for (char *c = path; *c; c++) *c ^= 1;
            int fd = syscall(SYS_openat, AT_FDCWD, path, O_RDONLY);
            write(1, buffer, read(fd, buffer, sizeof buffer));
        }
        """,
        *flags,
    )
    live.pause_on("READ_FILE")
    output, holds = live.bash(str(program))
    assert [hold["matched_path"] for hold in holds] == [BRIEF]
    assert holds[0]["event"]["raw_payload"]["program"] == "zorblax"
    assert "secret-of-the-brief" in output


def test_io_uring_cannot_be_used_to_get_around(live: Session, tmp_path: Path) -> None:
    program = compiled(
        tmp_path,
        """
        #include <errno.h>
        #include <stdio.h>
        #include <sys/syscall.h>
        #include <unistd.h>
        int main(void) { char params[256] = {0}; long fd = syscall(425, 4, params); printf("%d", fd < 0 ? errno : 0); }
        """,
    )
    assert live.bash(str(program))[0] == "38"


def test_static_go_program(live: Session, tmp_path: Path) -> None:
    if not shutil.which("go"):
        pytest.skip("needs Go")
    (tmp_path / "main.go").write_text(
        'package main\nimport ("os";"sync")\nfunc main() { var w sync.WaitGroup; for i := 0; i < 8; i++ { w.Add(1); '
        'go func() { b, _ := os.ReadFile("01_input/brief.md"); os.Stdout.Write(b); w.Done() }() }; w.Wait() }'
    )
    environment = {**os.environ, "CGO_ENABLED": "0", "GOCACHE": str(tmp_path / "cache"), "GOFLAGS": "-mod=mod"}
    subprocess.run(["go", "build", "-o", "reader", "main.go"], cwd=tmp_path, env=environment, check=True)
    live.pause_on("READ_FILE")
    output, holds = live.bash(str(tmp_path / "reader"))
    assert len(holds) == 1  # Eight threads, one program, one question.
    assert output.count("secret-of-the-brief") == 8


@pytest.mark.parametrize("mount", ["01_input", "."])
def test_sandbox_that_mounts_the_workspace_elsewhere(live: Session, tmp_path: Path, mount: str) -> None:
    script = "cat /mnt/brief.md" if mount == "01_input" else "cat /mnt/01_input/brief.md"
    command = f"unshare -rm sh -c 'mount --bind {live.workspace / mount} /mnt && {script}'"
    if subprocess.run(["unshare", "-rm", "true"], capture_output=True).returncode:
        pytest.skip("needs user namespaces")
    live.pause_on("READ_FILE")
    output, holds = live.bash(command)
    assert "secret-of-the-brief" in output
    assert [hold["matched_path"] for hold in holds] == [BRIEF]


def test_hard_link_made_beforehand(live: Session, tmp_path: Path) -> None:
    os.link(live.workspace / BRIEF, tmp_path / "elsewhere.txt")
    live.pause_on("READ_FILE")
    assert [hold["matched_path"] for hold in live.bash(f"cat {tmp_path / 'elsewhere.txt'}")[1]] == [BRIEF]


def test_the_program_waits_and_a_denial_reaches_program_and_model(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.start("Bash", "echo before > notes.md; cat 01_input/brief.md; echo after > notes.md; cat 01_input/brief.md")
    hold = live.next_hold()
    time.sleep(0.3)
    assert (live.workspace / "notes.md").read_text() == "before\n"
    assert live.api.post(f"/api/holds/{hold['hold_id']}/resolve", json={"action": "rewrite", "rewritten_args": {}}).status_code == 400
    live.resolve(hold, "deny", reason="Use the summary.")
    answer, _ = live.finish("deny", reason="Use the summary.")
    assert "secret-of-the-brief" not in answer["output"]
    assert "Permission denied" in answer["output"]
    assert "Use the summary." in answer["after"]["hookSpecificOutput"]["additionalContext"]
    assert (live.workspace / "notes.md").read_text() == "after\n"


def test_a_program_stops_once_per_breakpoint_and_again_in_the_next_call(live: Session) -> None:
    live.pause_on("READ_FILE", "01_input/*")
    for _ in range(2):
        assert len(live.bash(f"{sys.executable} -c \"for i in range(3): open('01_input/brief.md'); open('01_input/CONTEXT.md')\"")[1]) == 1


def test_file_tool_stops_at_the_hook_only(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.start("Read", file_path=str(live.workspace / BRIEF))
    answer, holds = live.finish()
    assert [hold["event"]["event_type"] for hold in holds] == ["pre_tool"]
    assert "secret-of-the-brief" in answer["output"]


def test_file_tool_that_opens_something_else_is_stopped(live: Session) -> None:
    (live.workspace / "innocent.md").symlink_to(BRIEF)
    live.pause_on("READ_FILE")
    live.start("Read", file_path=str(live.workspace / "innocent.md"))
    assert [hold["matched_path"] for hold in live.finish()[1]] == [BRIEF]


def test_tools_of_the_future_need_no_support(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.start("QuantumPeek", "cat 01_input/brief.md", target="whatever")
    assert [hold["matched_path"] for hold in live.finish()[1]] == [BRIEF]
    live.start("QuantumPeek", "cat notes.md", target=BRIEF)
    assert live.finish()[1] == []


def test_breakpoint_set_while_a_program_runs(live: Session) -> None:
    live.start("Bash", "until test -e go; do sleep 0.02; done; cat 01_input/brief.md")
    time.sleep(0.2)
    live.pause_on("READ_FILE")
    (live.workspace / "go").touch()
    assert [hold["matched_path"] for hold in live.finish()[1]] == [BRIEF]


def test_background_job_is_still_watched_after_its_call(live: Session) -> None:
    live.pause_on("READ_FILE")
    _, holds = live.bash("(sleep 0.5; cat 01_input/brief.md > copy.md) > /dev/null 2>&1 &")
    assert holds == []
    hold = live.next_hold()
    assert hold["matched_path"] == BRIEF
    live.resolve(hold)
    wait_for(lambda: (live.workspace / "copy.md").exists() and (live.workspace / "copy.md").read_text())


def test_harness_housekeeping_between_calls_does_not_stop(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.send({"outside": "cat 01_input/brief.md"})
    answer, holds = live.finish()
    assert "secret-of-the-brief" in answer["output"]
    assert holds == []


def test_pause_disappears_when_the_program_is_killed(live: Session) -> None:
    live.pause_on("READ_FILE")
    live.start("Bash", "timeout 0.5 cat 01_input/brief.md; echo done")
    live.next_hold()
    wait_for(lambda: not live.holds())
    assert "done" in live.answer()["output"]


def test_stage_entry_by_command(live: Session) -> None:
    live.bash("cat 02_map/CONTEXT.md")
    live.add(kind="stage_enter", value="01_input", exact_stage=True)
    assert live.bash("ls 01_input")[1] == []
    assert len(live.bash("cat 01_input/brief.md 01_input/CONTEXT.md")[1]) == 1
    assert live.bash("head 01_input/CONTEXT.md")[1] == []
    assert live.engine.state.active_stage == "01_input"
    assert live.bash("cat 02_map/CONTEXT.md")[1] == []
    assert live.engine.state.active_stage == "02_map"
    assert len(live.bash("tail 01_input/brief.md")[1]) == 1


def test_violation_by_command_is_stopped_and_recorded(live: Session) -> None:
    live.bash("cat 02_map/CONTEXT.md")
    live.bash("cat _shared/secret.md")
    codes = [violation.code for violation in live.engine.state.violations]
    assert "DO_NOT_LOAD_VIOLATION" in codes
    live.add(kind="violation")
    _, holds = live.bash("cat _shared/secret.md")
    assert [violation["code"] for hold in holds for violation in hold["proposed_decision"]["violations"]] == ["DO_NOT_LOAD_VIOLATION"]


def test_verb_breakpoints(live: Session) -> None:
    for verb, hit, miss in (
        ("READ_FILE", "cat notes.md", "echo a > notes.md"),
        ("WRITE_FILE", "echo a > new.md", "cat notes.md"),
        ("SEARCH", "ls 01_input", "cat notes.md"),
    ):
        bp = live.add(kind="tool_verb", value=verb)
        assert len(live.bash(hit)[1]) == 1, verb
        assert live.bash(miss)[1] == [], verb
        live.api.delete(f"/api/breakpoints/{bp['id']}")


def test_finished_call_lists_what_it_did(live: Session) -> None:
    before = live.engine.state.step_count
    live.bash("cat notes.md 01_input/brief.md; echo a > made.md; echo b >> notes.md; echo c > gone.tmp; rm gone.tmp")
    entry = live.api.get(f"/api/runs/{live.engine.state.run_id}/entries").json()[-1]
    tool = entry["event"]["tool"]
    assert tool["read_paths"] == ["notes.md", BRIEF]
    assert tool["file_changes"] == {"WRITE_FILE": ["made.md"], "EDIT_FILE": ["notes.md"]}
    assert live.engine.state.step_count == before + 2
    replayed = live.api.get(f"/api/runs/{live.engine.state.run_id}/replay/99999").json()
    assert replayed["loaded_files"] == live.engine.state.loaded_files
    assert replayed["node_visits"] == live.engine.state.node_visit_counts


def test_only_what_a_command_prints_counts_as_context(live: Session) -> None:
    (live.workspace / "notes.md").write_text("word " * 4000)
    live.engine.refresh_workspace()

    def added(command: str) -> int:
        before = live.engine.state.stage_tokens_loaded
        live.engine.state.loaded_files.clear()
        live.bash(command)
        return live.engine.state.stage_tokens_loaded - before

    assert added("cat notes.md > /dev/null") == 0
    assert added("head -c 400 notes.md") == 100
    assert added("cat notes.md") > 1000


@pytest.fixture
def alone(tmp_path: Path) -> Iterator[Callable[..., Session]]:
    write_files(tmp_path)
    sessions: list[Session] = []

    def start(*flags: str, **options: str) -> Session:
        sessions.append(Session(tmp_path, *flags, **options))
        return sessions[-1]

    yield start
    for session in sessions:
        session.close()


def test_program_without_any_hooks(alone: Callable[..., Session]) -> None:
    session = alone("--no-hooks", harness="none")
    session.pause_on("READ_FILE")
    session.send({"outside": "cat 01_input/brief.md"})
    assert [hold["matched_path"] for hold in session.finish()[1]] == [BRIEF]
    wait_for(lambda: session.engine.state.node_visit_counts.get(BRIEF) == 1)


def test_harness_whose_hooks_never_arrive_is_still_watched(alone: Callable[..., Session]) -> None:
    session = alone("--no-hooks")
    session.pause_on("READ_FILE")
    session.send({"outside": "cat 01_input/brief.md"})
    assert [hold["matched_path"] for hold in session.finish()[1]] == [BRIEF]


def test_daemon_going_away_releases_the_program(alone: Callable[..., Session]) -> None:
    session = alone()
    session.pause_on("READ_FILE")
    session.start("Bash", "timeout 20 cat 01_input/brief.md > copy.md")
    session.next_hold()
    session.server.should_exit = True
    session.server.force_exit = True
    wait_for(lambda: (session.workspace / "copy.md").read_text(), 15)


def run_supervised(*command: str, **options: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-P", "-m", "offthehook.tracer", "--url", "http://127.0.0.1:9", "--", *command],
        capture_output=True, text=True, timeout=20, **options,
    )  # fmt: skip


def test_old_kernels_are_not_supervised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("platform.release", lambda: "5.4.0-150-generic")
    assert "5.9" in str(unsupported_reason())
    monkeypatch.setattr("platform.release", lambda: "10.0.1")
    assert unsupported_reason() is None


def test_harnesses_are_known_by_their_programs() -> None:
    from offthehook.tracer.launcher import _harness_name

    names = ("/usr/bin/claude", "codex", "agy", "antigravity", "C:/x/claude.EXE", "vim")
    assert [_harness_name(name) and _harness_name(name).value for name in names] == [
        "claude", "codex", "antigravity", "antigravity", "claude", None,
    ]


def test_launcher_is_transparent() -> None:
    result = run_supervised("sh", "-c", "read line; echo $line; echo problem >&2; exit 7", input="hello\n")
    assert (result.returncode, result.stdout) == (7, "hello\n")
    assert "problem" in result.stderr
    assert run_supervised("sh", "-c", "kill -9 $$").returncode == 137
    assert run_supervised("no-such-command-zorblax").returncode == 127
    started = time.monotonic()
    assert run_supervised("sh", "-c", "(sleep 5; cat /etc/hostname) > /dev/null 2>&1 & echo out").stdout == "out\n"
    assert time.monotonic() - started < 4  # Not kept waiting by what was left in the background.


def test_supervisor_outlives_a_signal_to_the_whole_group() -> None:
    process = subprocess.Popen(
        [
            *(sys.executable, "-P", "-m", "offthehook.tracer", "--url", "http://127.0.0.1:9", "--", "sh", "-c"),
            "trap 'cat /etc/hostname > /dev/null && exit 9' TERM; while :; do sleep 0.1; done",
        ],
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    time.sleep(1)
    os.killpg(process.pid, signal.SIGTERM)
    assert process.wait(5) == 9


def test_launcher_passes_on_termination() -> None:
    process = subprocess.Popen(
        [sys.executable, "-P", "-m", "offthehook.tracer", "--url", "http://127.0.0.1:9", "--", "sleep", "30"],
        stderr=subprocess.DEVNULL,
    )
    time.sleep(1)
    process.terminate()
    assert process.wait(5) == 143
