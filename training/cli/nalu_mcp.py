"""Tools from outside programs, over the Model Context Protocol (stdio).

Only your own file counts: ~/.nalu/mcp.json. A project folder cannot add a server, so opening someone else's project
never starts their program. The file looks like:

    {"servers": {"files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}}}

Nothing here is used unless that file names a server.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any

HOME_DIR = Path(os.environ.get("NALU_HOME") or Path.home() / ".nalu")
PROTOCOL = "2025-06-18"
START_SECONDS = 25.0
CALL_SECONDS = 90.0


def _servers(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("servers") or data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}
    return {str(name): spec for name, spec in servers.items() if isinstance(spec, dict) and isinstance(spec.get("command"), str) and spec["command"].strip() and not spec.get("disabled")}


def config() -> dict[str, dict[str, Any]]:
    """Your own servers from ~/.nalu/mcp.json, then any the program that started Nalu lends for this run
    (NALU_MCP_EXTRA names its file; the desktop app lends its computer tools this way). Your own names win."""
    found = _servers(HOME_DIR / "mcp.json")
    extra = os.environ.get("NALU_MCP_EXTRA", "").strip()
    if extra:
        for name, spec in _servers(Path(extra)).items():
            found.setdefault(name, spec)
    return found


class McpError(RuntimeError):
    pass


class Server:
    def __init__(self, name: str, spec: dict[str, Any], cwd: Path | None = None) -> None:
        self.name = name
        self.spec = spec
        self.cwd = cwd
        self.proc: subprocess.Popen[str] | None = None
        self.tools: list[dict[str, Any]] = []
        self._next = 0
        self._inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._lock = threading.Lock()

    def start(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            return
        env = {**os.environ, **{str(k): str(v) for k, v in (self.spec.get("env") or {}).items()}}
        args = [self.spec["command"], *[str(a) for a in self.spec.get("args") or []]]
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, cwd=str(self.cwd) if self.cwd else None, start_new_session=True)
        except OSError as exc:
            raise McpError(f"{self.name} did not start: {exc}") from exc
        self._inbox = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self._inbox), daemon=True).start()
        self._request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "nalu", "version": "3"}}, START_SECONDS)
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        listed = self._request("tools/list", {}, START_SECONDS)
        self.tools = [t for t in listed.get("tools") or [] if isinstance(t, dict) and isinstance(t.get("name"), str)]

    @staticmethod
    def _read(proc: subprocess.Popen[str], inbox: queue.Queue[dict[str, Any] | None]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                inbox.put(msg)
        inbox.put(None)

    def _send(self, msg: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise McpError(f"{self.name} is not running")
        try:
            self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except OSError as exc:
            raise McpError(f"{self.name} stopped: {exc}") from exc

    def _request(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._lock:
            self._next += 1
            mine = self._next
            self._send({"jsonrpc": "2.0", "id": mine, "method": method, "params": params})
            import time

            end = time.monotonic() + timeout
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    raise McpError(f"{self.name} did not answer {method} within {timeout:.0f} seconds")
                try:
                    msg = self._inbox.get(timeout=left)
                except queue.Empty:
                    continue
                if msg is None:
                    raise McpError(f"{self.name} ended before it answered {method}")
                if "method" in msg and "id" in msg:  # the server asks us for something: we offer nothing
                    self._send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
                    continue
                if msg.get("id") != mine:
                    continue
                if msg.get("error"):
                    raise McpError(str((msg["error"] or {}).get("message") or msg["error"]))
                result = msg.get("result")
                return result if isinstance(result, dict) else {}

    def call(self, tool: str, args: dict[str, Any]) -> str:
        self.start()
        result = self._request("tools/call", {"name": tool, "arguments": args}, CALL_SECONDS)
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict):
                parts.append(str(item.get("text")) if item.get("type") == "text" else f"({item.get('type')} content, not shown)")
        text = "\n".join(parts).strip()
        if not text and result.get("structuredContent") is not None:
            text = json.dumps(result["structuredContent"], ensure_ascii=False)
        return ("The tool reported an error:\n" if result.get("isError") else "") + (text or "(no output)")

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            if proc.poll() is None:
                proc.terminate()  # only the process this object started
            proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        finally:
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass


_LIVE: dict[str, Server] = {}


def server(name: str, cwd: Path | None = None) -> Server | None:
    """The running server of that name, started on first use. None when your file does not name it."""
    spec = config().get(name)
    if spec is None:
        return None
    if name not in _LIVE:
        _LIVE[name] = Server(name, spec, cwd)
        if len(_LIVE) == 1:
            atexit.register(stop_all)
    return _LIVE[name]


def stop_all() -> None:
    for live in list(_LIVE.values()):
        live.stop()
    _LIVE.clear()


def describe(cwd: Path | None = None, limit: int = 1800) -> tuple[str, list[str]]:
    """What the model is told about your servers: one line per tool. Also the problems met while starting them."""
    lines: list[str] = []
    problems: list[str] = []
    for name in config():
        live = server(name, cwd)
        if live is None:
            continue
        try:
            live.start()
        except McpError as exc:
            problems.append(str(exc))
            continue
        for tool in live.tools:
            props = ((tool.get("inputSchema") or {}).get("properties") or {}) if isinstance(tool.get("inputSchema"), dict) else {}
            about = " ".join(str(tool.get("description") or "").split())[:110]
            example = json.dumps({k: ("..." if (v or {}).get("type", "string") == "string" else 0) for k, v in list(props.items())[:8]})
            lines.append(json.dumps({"tool": "mcp", "server": name, "name": tool["name"], "args": example}) + f"  ({about})")
    text = "\n".join(lines)
    return (text[:limit] + ("\n(more tools not listed)" if len(text) > limit else "")), problems
