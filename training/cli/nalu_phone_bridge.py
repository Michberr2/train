#!/usr/bin/env python3
"""Nalu Local Phone (SMS + Voice Call) AI & Task Execution Bridge.

Connects your verified Telnyx SMS & Voice endpoints (`/api/sms`, `/api/voice`) to the
EXACT SAME local Nalu AI (`nalu_fast_backend.py`) and local Nalu CLI task tools on your Mac.

Security invariants:
  - Listens on loopback `127.0.0.1:8794` only (optional user-started `cloudflared` HTTPS tunnel).
  - Constant-time Bearer token check (`~/.nalu/phone_bridge_secret`, chmod 0600, or NALU_LOCAL_AI_SECRET).
  - Refuses execution unless `ownerVerified: true`.
  - Strictly defensive local tasks only (status, git, verify, 4-lens review, defensive sec-audit,
    remember note, local Tethered Mesh goal dispatch, and direct local Nalu AI Q&A).
  - Never initiates unsolicited texts or calls; outbound SMS/calls require explicit user invocation.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CLI_DIR = Path(__file__).resolve().parent
TRAINING = CLI_DIR.parent
REPO = TRAINING.parent
RUNS = TRAINING / "runs"

if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import nalu_agent_tools as tools  # noqa: E402
import nalu_code_engine as code_eng  # noqa: E402
import nalu_fast_backend as fast_cpu  # noqa: E402
import nalu_security_audit as sec_audit  # noqa: E402

DEFAULT_BRIDGE_PORT = int(os.environ.get("NALU_PHONE_BRIDGE_PORT", "8796"))
DEFAULT_TETHER_HUB = os.environ.get("NALU_TETHER_HUB", "http://127.0.0.1:8792")
SECRET_FILE = Path.home() / ".nalu" / "phone_bridge_secret"
AUDIT_LOG = Path.home() / ".nalu" / "phone_audit.jsonl"
TELNYX_API = "https://api.telnyx.com/v2"
E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")


def load_repo_env() -> dict[str, str]:
    """Load merged process env + repo .env.local without ever printing secret values."""
    merged: dict[str, str] = {}
    env_file = REPO / ".env.local"
    if env_file.is_file():
        try:
            for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = raw.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, v = ln.split("=", 1)
                merged[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass
    for k, v in os.environ.items():
        if v:
            merged[k] = v
    return merged


def get_or_create_bridge_secret() -> str:
    env = load_repo_env()
    for k in ("NALU_LOCAL_AI_SECRET", "NALU_AGENT_SECRET"):
        val = (env.get(k) or "").strip()
        if len(val) >= 16:
            return val
    SECRET_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(SECRET_FILE.parent, 0o700)
    if SECRET_FILE.is_file():
        os.chmod(SECRET_FILE, 0o600)
        tok = SECRET_FILE.read_text(encoding="utf-8").strip()
        if len(tok) >= 16:
            return tok
    tok = secrets.token_urlsafe(32)
    fd = os.open(str(SECRET_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (tok + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(SECRET_FILE, 0o600)
    return tok


def _append_audit(entry: dict[str, Any]) -> None:
    try:
        AUDIT_LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(AUDIT_LOG.parent, 0o700)
        line = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry}) + "\n"
        fd = os.open(str(AUDIT_LOG), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            os.close(fd)
    except Exception:
        pass


def _read_live_training_summary() -> str:
    for run_name in (
        "nalu-pod-v8-350m-pretrain-v1",
        "nalu-pod-v7-1b-pretrain-v1",
        "nalu-pod-v5-pathb-pretrain-v1",
    ):
        p = RUNS / run_name / "status.json"
        if p.is_file():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                step = d.get("step")
                max_steps = d.get("maxSteps")
                loss = d.get("loss")
                state = d.get("state", "unknown")
                if step is not None:
                    return f"{run_name}: {state}, step {step}/{max_steps}, loss {loss}"
            except Exception:
                pass
    return "Training idle."


def _tether_request(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"{DEFAULT_TETHER_HUB.rstrip('/')}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urlopen(req, timeout=4) as resp:
            return json.loads(resp.read(500_000).decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _fit_channel_reply(text: str, channel: str) -> str:
    clean = re.sub(r"\*\*|__|```[\w]*|```|`", "", text).strip()
    clean = re.sub(r"\s+", " ", clean)
    limit = 420 if channel == "sms" else 520
    if len(clean) <= limit:
        return clean
    cut = clean[:limit]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "))
    return cut[: end + 1] if end > limit // 3 else cut[: limit - 1].rstrip() + "…"


def execute_owner_message(
    message: str,
    *,
    channel: str = "sms",
    sender: str = "",
    environment: str = "",
    history: list[dict[str, str]] | None = None,
    owner_verified: bool = False,
    ai_runner: Any | None = None,
) -> dict[str, Any]:
    """Execute a verified owner SMS/voice request using Nalu's local CLI tools and local AI."""
    if not owner_verified:
        return {"ok": False, "error": "Owner phone verification required."}

    raw = (message or "").strip()
    if not raw:
        return {"ok": True, "reply": "Nalu is online on your Mac. Tell me a task or question.", "executedTask": None, "pod": "local-nalu"}

    low = raw.lower()
    executed_task: str | None = None
    reply = ""

    # 1. Live training & Mac system status
    if re.fullmatch(r"(?:status|training|training status|how(?:'s| is) training\??|system status)", low):
        executed_task = "status"
        t_sum = _read_live_training_summary()
        tether = _tether_request("/api/tether/status")
        if tether.get("summary"):
            s = tether["summary"]
            mesh_str = f"Mesh: {s.get('onlineDevices', 0)} online, {s.get('tasks', {}).get('verified', 0)} verified tasks."
        else:
            mesh_str = "Mesh hub offline."
        reply = f"{t_sum}. {mesh_str}"

    # 2. Git workspace status
    elif re.fullmatch(r"(?:git|git status|what changed\??)", low):
        executed_task = "git_status"
        g = tools.git_status_summary(str(REPO))
        lines = [ln for ln in (g.get("status") or "").splitlines() if ln.strip()]
        reply = f"Git workspace ({REPO.name}): {len(lines)} modified/untracked item(s)." if lines else f"Git workspace ({REPO.name}) is clean."

    # 3. Workspace verification (syntax + defensive security + git)
    elif low == "verify" or low.startswith("verify "):
        executed_task = "verify"
        rel = raw.split(None, 1)[1].strip() if " " in raw else "training/cli"
        target = (REPO / rel).resolve()
        if not str(target).startswith(str(REPO.resolve())):
            reply = "Blocked: verify target must stay inside your train workspace."
        else:
            rep = code_eng.verify_workspace(target)
            syn = rep.get("syntax", {})
            counts = rep.get("security", {}).get("counts", {})
            reply = (
                f"Verify {'PASS' if rep.get('ok') else 'FAIL'} on {rel}: "
                f"{syn.get('checked', 0)} file(s) syntax-checked ({len(syn.get('errors', []))} errors), "
                f"security CRITICAL={counts.get('CRITICAL', 0)} HIGH={counts.get('HIGH', 0)}."
            )

    # 4. Strictly defensive local security audit
    elif low in ("sec-audit", "security audit") or low.startswith(("sec-audit ", "security audit ")):
        executed_task = "sec_audit"
        rest = re.sub(r"^(?:sec-audit|security audit)\s*", "", raw, flags=re.I).strip() or "training/cli"
        target = (REPO / rest).resolve()
        if not str(target).startswith(str(REPO.resolve())):
            reply = "Blocked: defensive audit target must stay inside your train workspace."
        else:
            rep = sec_audit.scan_path(target)
            c = rep.get("counts", {})
            reply = (
                f"Defensive audit ({rest}, {rep.get('filesScanned', 0)} files): "
                f"CRITICAL={c.get('CRITICAL', 0)}, HIGH={c.get('HIGH', 0)}, MEDIUM={c.get('MEDIUM', 0)}, LOW={c.get('LOW', 0)}."
            )

    # 5. 4-Lens code review
    elif low == "review" or low.startswith("review "):
        executed_task = "review"
        rel = raw.split(None, 1)[1].strip() if " " in raw else "training/cli"
        target = (REPO / rel).resolve()
        if not str(target).startswith(str(REPO.resolve())):
            reply = "Blocked: review target must stay inside your train workspace."
        else:
            rep = code_eng.multi_angle_static_review(target)
            lenses = rep.get("lenses", {})
            syn_ok = lenses.get("1_correctness_syntax", {}).get("ok", False)
            sec_c = lenses.get("2_defensive_security", {}).get("counts", {})
            arch_n = len(lenses.get("3_architecture_maintainability", {}).get("notes", []))
            reply = f"4-Lens review ({rel}): syntax={'PASS' if syn_ok else 'FAIL'}, sec HIGH={sec_c.get('HIGH', 0)}, arch notes={arch_n}."

    # 6. Dispatch a goal to local Tethered Ensemble Mesh
    elif re.match(r"^(?:dispatch|run task|task|goal)\s*[: ]\s*(.+)$", raw, flags=re.I):
        executed_task = "tether_goal"
        goal = re.sub(r"^(?:dispatch|run task|task|goal)\s*[: ]\s*", "", raw, flags=re.I).strip()
        res = _tether_request("/api/tether/goal", {"goal": goal})
        if res.get("ok") or res.get("goalId") or res.get("id"):
            gid = res.get("goalId") or res.get("id") or "queued"
            reply = f"Dispatched to your local Nalu mesh ({gid}): {goal[:160]}"
        else:
            reply = f"Could not dispatch to local mesh ({res.get('error', 'hub unreachable')})."

    # 7. Save note / memory locally
    elif re.match(r"^(?:remember|note)\s*[: ]\s*(.+)$", raw, flags=re.I):
        executed_task = "remember"
        fact = re.sub(r"^(?:remember|note)\s*[: ]\s*", "", raw, flags=re.I).strip()
        r = tools.manage_style("remember", None, fact)
        reply = f"Saved to your local Nalu memory: {fact[:180]}" if r.get("ok") else f"Could not save note: {r.get('error', 'error')}"

    # 8. General conversation / coding / design / marketing via exact same warm local Nalu AI
    else:
        style_hint = (
            "Reply in 1-2 crisp plain-text sentences under 300 characters for SMS. No markdown."
            if channel == "sms"
            else "Reply in 1-2 natural spoken sentences for voice. No markdown or symbols."
        )
        env_ctx = f" Active environment: {environment}." if environment else ""
        sys_prompt = (
            f"You are Nalu running locally on the owner's Mac, answering over {channel}. "
            f"Live training: {_read_live_training_summary()}.{env_ctx} {style_hint}"
        )
        msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for turn in (history or [])[-6:]:
            role = turn.get("role")
            content = str(turn.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                msgs.append({"role": role, "content": content[:800]})
        msgs.append({"role": "user", "content": raw})

        if ai_runner is not None:
            ai_res = ai_runner(msgs)
        else:
            srv = fast_cpu.ensure_warm_cpu_server(role="auto", reasoning_budget=0)
            ai_res = fast_cpu.stream_chat_completion(
                srv["url"],
                msgs,
                role=srv["role"],
                max_tokens=180 if channel == "sms" else 220,
                temperature=0.45,
            )
        reply = str(ai_res.get("reply") or "").strip()
        pod = str(ai_res.get("pod") or "micro@cpu")
        final_reply = _fit_channel_reply(reply, channel)
        _append_audit({"channel": channel, "sender": sender[-4:] if sender else "", "task": None, "pod": pod})
        return {"ok": True, "reply": final_reply, "executedTask": None, "pod": pod}

    final_reply = _fit_channel_reply(reply, channel)
    _append_audit({"channel": channel, "sender": sender[-4:] if sender else "", "task": executed_task, "pod": "local-tools"})
    return {"ok": True, "reply": final_reply, "executedTask": executed_task, "pod": "local-tools"}


def _telnyx_env_status() -> dict[str, Any]:
    env = load_repo_env()
    key = (env.get("TELNYX_API_KEY") or "").strip()
    from_num = (env.get("TELNYX_FROM_NUMBER") or env.get("TELNYX_PHONE_NUMBER") or "").strip()
    conn_id = (env.get("TELNYX_CONNECTION_ID") or env.get("TELNYX_APPLICATION_SID") or "").strip()
    raw_allow = (env.get("NALU_SMS_ALLOW") or env.get("NALU_OWNER_PHONE") or "").strip()
    allowed = [s.strip() for s in raw_allow.split(",") if E164_RE.match(s.strip())]
    return {
        "configured": bool(key),
        "fromNumber": from_num if E164_RE.match(from_num) else None,
        "hasVoiceConnection": bool(conn_id),
        "ownerOnlyLocked": True,
        "allowedNumbersCount": len(allowed),
        "allowedNumbersMasked": [f"{n[:4]}...{n[-4:]}" for n in allowed],
        "bridgePort": DEFAULT_BRIDGE_PORT,
        "bridgeRunning": probe_bridge_health(DEFAULT_BRIDGE_PORT),
    }


def probe_bridge_health(port: int = DEFAULT_BRIDGE_PORT) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=0.6) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read(10_000).decode("utf-8", errors="replace"))
            return bool(data.get("ok") and data.get("service") == "nalu-phone-bridge")
    except Exception:
        return False


def send_sms_via_telnyx(to: str, message: str) -> dict[str, Any]:
    """Explicitly send an SMS via Telnyx (only when directly invoked by the owner)."""
    to = to.strip()
    message = message.strip()
    if not E164_RE.match(to):
        return {"ok": False, "error": "Destination phone must be E.164 format (+1XXXXXXXXXX)."}
    if not message or len(message) > 1000:
        return {"ok": False, "error": "Message text is required (1-1000 chars)."}
    env = load_repo_env()
    key = (env.get("TELNYX_API_KEY") or "").strip()
    from_num = (env.get("TELNYX_FROM_NUMBER") or env.get("TELNYX_PHONE_NUMBER") or "").strip()
    if not key or not E164_RE.match(from_num):
        return {"ok": False, "error": "TELNYX_API_KEY and TELNYX_PHONE_NUMBER must be configured."}
    req = Request(
        f"{TELNYX_API}/messages",
        data=json.dumps({"from": from_num, "to": to, "text": message}).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            _append_audit({"channel": "cli-sms-send", "toLast4": to[-4:]})
            return {"ok": True, "id": (data.get("data") or {}).get("id"), "from": from_num, "to": to}
    except HTTPError as exc:
        return {"ok": False, "error": f"Telnyx HTTP {exc.code}"}
    except URLError as exc:
        return {"ok": False, "error": f"Telnyx unreachable: {exc.reason}"}


def initiate_signed_call_via_telnyx(to: str, goal: str = "", origin: str = "https://n4lu.ai") -> dict[str, Any]:
    """Explicitly place an HMAC-signed outbound Telnyx voice call (only when directly invoked by owner)."""
    to = to.strip()
    goal = goal.strip()[:300]
    if not E164_RE.match(to):
        return {"ok": False, "error": "Destination phone must be E.164 format (+1XXXXXXXXXX)."}
    env = load_repo_env()
    key = (env.get("TELNYX_API_KEY") or "").strip()
    from_num = (env.get("TELNYX_FROM_NUMBER") or env.get("TELNYX_PHONE_NUMBER") or "").strip()
    conn_id = (env.get("TELNYX_CONNECTION_ID") or env.get("TELNYX_APPLICATION_SID") or "").strip()
    sign_secret = (env.get("NALU_AGENT_SECRET") or env.get("NALU_SESSION_SECRET") or key).strip()
    if not key or not E164_RE.match(from_num) or not conn_id:
        return {"ok": False, "error": "TELNYX_API_KEY, TELNYX_PHONE_NUMBER, and TELNYX_APPLICATION_SID are required."}
    exp = str(int(time.time()) + 600)
    payload = f"outbound-call|{to}|{goal}|{exp}".encode("utf-8")
    sig = base64.urlsafe_b64encode(hmac.new(sign_secret.encode("utf-8"), payload, hashlib.sha256).digest()).rstrip(b"=").decode("ascii")
    qs = {"exp": exp, "sig": sig}
    if goal:
        qs["goal"] = goal
    texml_url = f"{origin.rstrip('/')}/api/voice?{urlencode(qs)}"
    req = Request(
        f"{TELNYX_API}/texml/calls/{conn_id}",
        data=json.dumps({"From": from_num, "To": to, "Url": texml_url}).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
            d = data.get("data") or {}
            _append_audit({"channel": "cli-call", "toLast4": to[-4:]})
            return {"ok": True, "callSid": d.get("sid") or d.get("call_control_id"), "from": from_num, "to": to, "goal": goal}
    except HTTPError as exc:
        return {"ok": False, "error": f"Telnyx HTTP {exc.code}"}
    except URLError as exc:
        return {"ok": False, "error": f"Telnyx unreachable: {exc.reason}"}


def serve_bridge(port: int = DEFAULT_BRIDGE_PORT, *, tunnel: bool = False) -> int:
    """Start the authenticated local Nalu Phone Bridge on 127.0.0.1:port."""
    secret = get_or_create_bridge_secret()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, code: int, obj: dict[str, Any]) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send(200, {"ok": True, "service": "nalu-phone-bridge", "port": port})
                return
            self._send(404, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/api/phone/execute":
                self._send(404, {"ok": False, "error": "Not found"})
                return
            auth = (self.headers.get("Authorization") or "").strip()
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if not token or not hmac.compare_digest(token, secret):
                self._send(401, {"ok": False, "error": "Unauthorized"})
                return
            try:
                raw_len = int(self.headers.get("Content-Length") or "0")
                if raw_len < 0 or raw_len > 100_000:
                    raise ValueError("Content-Length out of range")
                body = json.loads(self.rfile.read(raw_len).decode("utf-8"))
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except Exception:
                self._send(400, {"ok": False, "error": "Invalid JSON"})
                return
            if not body.get("ownerVerified"):
                self._send(403, {"ok": False, "error": "Owner verification required"})
                return
            try:
                res = execute_owner_message(
                    str(body.get("message") or ""),
                    channel=str(body.get("channel") or "sms"),
                    sender=str(body.get("sender") or ""),
                    environment=str(body.get("environment") or ""),
                    history=body.get("history") if isinstance(body.get("history"), list) else None,
                    owner_verified=True,
                )
                self._send(200 if res.get("ok") else 400, res)
            except Exception as exc:
                self._send(500, {"ok": False, "error": str(exc)})

    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    cf_proc = None
    print(f"Nalu Local Phone Bridge listening on http://127.0.0.1:{port} (Bearer secret stored at {SECRET_FILE})", flush=True)
    if tunnel:
        cf = shutil.which("cloudflared")
        if cf:
            cf_proc = subprocess.Popen(
                [cf, "tunnel", "--url", f"http://127.0.0.1:{port}"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            print("Starting cloudflared HTTPS tunnel for Vercel /api/sms & /api/voice...", flush=True)
            if cf_proc.stdout is not None:
                t0 = time.monotonic()
                while time.monotonic() - t0 < 12.0:
                    ln = cf_proc.stdout.readline()
                    if not ln:
                        break
                    m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", ln)
                    if m:
                        print(f"HTTPS Bridge URL: {m.group(0)}", flush=True)
                        print("Set NALU_LOCAL_AI_URL to that URL and NALU_LOCAL_AI_SECRET to your bridge secret in Vercel.", flush=True)
                        break
        else:
            print("cloudflared not found (install via `brew install cloudflared` for remote HTTPS tunnel).", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if cf_proc is not None and cf_proc.poll() is None:
            cf_proc.terminate()
            try:
                cf_proc.wait(timeout=3)
            except Exception:
                cf_proc.kill()
                try:
                    cf_proc.wait(timeout=2)
                except Exception:
                    pass
    return 0


if __name__ == "__main__":
    raise SystemExit(serve_bridge())
