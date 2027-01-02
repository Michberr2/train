"""Work that goes on while nobody is there: a list of jobs Nalu works through, one after another, with a written report.

The list is a plain file, ~/.nalu/queue.md, one job to a line:

    - [ ] summarise what changed in this repository this week @ ~/train
    - [ ] ! add tests for cart.py and make them pass @ ~/shop

`@ folder` says where to work (the home folder if left out). A leading `!` is the owner's own word that this job may
change files and run commands in that folder without asking. A job without it only looks and answers: whatever would
need a yes is refused, and the report says so, because nobody is there to give it. Nothing that cannot be undone
(deleting, pushing) is ever done unattended: those always ask, and an unanswered question is a no.

One model on one computer does one job at a time, so the jobs run in order. Each gets its own report file under
~/.nalu/night/<date>/, and summary.md there says in a few lines how the night went.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

HOME_DIR = Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")
QUEUE = Path(os.environ.get("NALU_QUEUE_FILE") or HOME_DIR / "queue.md")
REPORTS = Path(os.environ.get("NALU_NIGHT_DIR") or HOME_DIR / "night")
JOB_SECONDS = int(os.environ.get("NALU_NIGHT_JOB_SECONDS", "1500"))
_LINE = re.compile(r"^(\s*[-*]\s*)\[( |x|X|!)\]\s*(.*)$")


def parse(line: str) -> dict[str, Any] | None:
    """A line of the list as a job, or None for any other line."""
    found = _LINE.match(line.rstrip("\n"))
    if not found:
        return None
    text = found.group(3).strip()
    may_change = text.startswith("!")
    if may_change:
        text = text[1:].strip()
    folder = ""
    at = re.search(r"\s@\s*(\S.*)$", text)
    if at:
        folder, text = at.group(1).strip(), text[: at.start()].strip()
    return {"lead": found.group(1), "mark": found.group(2), "task": text, "folder": folder, "may_change": may_change}


def jobs() -> list[tuple[int, dict[str, Any]]]:
    """Every job in the list with the number of its line."""
    try:
        lines = QUEUE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [(i, job) for i, job in ((i, parse(ln)) for i, ln in enumerate(lines)) if job and job["task"]]


def _write_private(path: Path, text: str, *, append: bool = False) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    fd = os.open(str(path), flags, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def add(task: str, folder: str = "", may_change: bool = False) -> str:
    task = " ".join(task.split())
    if not task:
        return "Give the job in words."
    head = "" if QUEUE.exists() else "# Jobs for Nalu to work through while you are away. `nalu night` runs them.\n# A leading ! lets a job change files and run commands in its folder without asking.\n\n"
    _write_private(QUEUE, head + f"- [ ] {'! ' if may_change else ''}{task}" + (f" @ {folder}" if folder else "") + "\n", append=True)
    return f"Added. {sum(1 for _, j in jobs() if j['mark'] == ' ')} waiting in {QUEUE}."


def _mark(index: int, mark: str) -> None:
    """Sets the box of one line. The file is read again first, so jobs added meanwhile are kept."""
    try:
        lines = QUEUE.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return
    if index < len(lines):
        found = _LINE.match(lines[index].rstrip("\n"))
        if found:
            lines[index] = f"{found.group(1)}[{mark}] {found.group(3)}\n"
            _write_private(QUEUE, "".join(lines), append=False)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "job"


def run_one(job: dict[str, Any], cli: list[str], seconds: int = JOB_SECONDS) -> dict[str, Any]:
    """Runs one job through Nalu itself and says how it went."""
    raw_folder = str(job.get("folder") or "").strip()
    folder = Path(os.path.expanduser(raw_folder)).resolve() if raw_folder else Path.home().resolve()
    if not folder.is_dir():
        return {"ok": False, "state": "no folder", "reply": f"The folder {folder} does not exist.", "seconds": 0, "changed": []}
    if job.get("may_change"):
        if not raw_folder or folder == Path.home().resolve():
            return {"ok": False, "state": "refused", "reply": "Refused unattended --yes job without an explicit project folder (home directory ~ is not allowed).", "seconds": 0, "changed": []}
        try:
            import nalu_workspace_agent as ws_agent
            safe, why = ws_agent.is_safe_target_path(folder)
            if not safe:
                return {"ok": False, "state": "refused", "reply": f"Refused unattended --yes job in unsafe folder {folder}: {why}", "seconds": 0, "changed": []}
        except Exception:
            pass
    task_str = str(job.get("task") or "")
    prompt_args = [f"--print={task_str}"] if task_str.startswith("-") else ["-p", task_str]
    cmd = [*cli, *prompt_args, "--output-format", "json", "--cwd", str(folder)] + (["--yes"] if job.get("may_change") else [])
    began = time.monotonic()
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=seconds, stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1", "NALU_UNATTENDED": "1"})
    except subprocess.TimeoutExpired:
        return {"ok": False, "state": "took too long", "reply": f"Stopped after {seconds // 60} minutes without finishing.", "seconds": seconds, "changed": []}
    except OSError as err:
        return {"ok": False, "state": "could not start", "reply": str(err), "seconds": 0, "changed": []}
    took = round(time.monotonic() - began)
    result = _result(done.stdout)
    if not result:
        return {"ok": False, "state": "no answer", "reply": (done.stdout or done.stderr).strip()[-1500:], "seconds": took, "changed": []}
    return {"ok": bool(result.get("ok")), "state": str(result.get("state") or ("done" if result.get("ok") else "not done")), "reply": str(result.get("reply") or result.get("error") or "").strip(),
            "seconds": took, "changed": [str(c) for c in result.get("changed") or []][:50]}


def _result(out: str) -> dict[str, Any]:
    """The result object in what Nalu printed: on one line, or set out over many."""
    text = out.strip()
    for start in [i for i, ch in enumerate(text) if ch == "{" and (i == 0 or text[i - 1] == "\n")][::-1]:
        try:
            got = json.loads(text[start:])
            if isinstance(got, dict) and "ok" in got:
                return got
        except ValueError:
            continue
    return {}


def night(cli: list[str], watch: bool = False, say=print, pause: float = 60.0, limit: int = 0) -> int:
    """Works through the waiting jobs. With watch it then waits for new ones until it is stopped."""
    REPORTS.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(REPORTS, 0o700)
    except OSError:
        pass
    folder = REPORTS / datetime.now().strftime("%Y-%m-%d")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    rows: list[str] = []
    count = 0
    try:
        while True:
            waiting = [(i, j) for i, j in jobs() if j["mark"] == " "]
            if not waiting:
                if not watch:
                    break
                time.sleep(pause)
                continue
            index, job = waiting[0]
            count += 1
            say(f"  {count}. {job['task'][:90]}")
            out = run_one(job, cli)
            _mark(index, "x" if out["ok"] else "!")
            name = f"{len(list(folder.glob('[0-9]*.md'))) + 1:02d}-{_slug(job['task'])}.md"
            _write_private(
                folder / name,
                f"# {job['task']}\n\n- Folder: {job['folder'] or '~'}\n- May change files: {'yes' if job['may_change'] else 'no (look and answer only)'}\n- Result: {out['state']} in {out['seconds']} s\n"
                + (f"- Changed: {', '.join(out['changed'])}\n" if out["changed"] else "") + f"\n{out['reply'] or '(no answer)'}\n",
            )
            rows.append(f"- {'done' if out['ok'] else 'NOT DONE (' + out['state'] + ')'}: {job['task'][:100]} ({out['seconds']} s) -> {name}")
            say(f"     {'done' if out['ok'] else 'not done: ' + out['state']} in {out['seconds']} s")
            _write_private(
                folder / "summary.md",
                f"# Nalu's work, {folder.name}\n\n{sum(1 for r in rows if r.startswith('- done'))} of {len(rows)} done.\n\n" + "\n".join(rows) + "\n",
            )
            if limit and count >= limit:
                break
    except KeyboardInterrupt:
        say("  Stopped.")
    say(f"  {sum(1 for r in rows if r.startswith('- done'))} of {len(rows)} done. Reports: {folder}" if rows else "  Nothing is waiting. Add a job with: nalu queue add \"...\"")
    return 0


def show() -> list[tuple[str, str]]:
    """The list for showing: (state, text)."""
    return [({" ": "waiting", "x": "done", "X": "done", "!": "not done"}[j["mark"]], ("! " if j["may_change"] else "") + j["task"] + (f" @ {j['folder']}" if j["folder"] else "")) for _, j in jobs()]


def cli_command() -> list[str]:
    return [sys.executable, "-B", str(Path(__file__).with_name("nalu_cli.py"))]
