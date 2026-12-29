#!/usr/bin/env python3
"""Joins this Mac's Nalu memory to the one shared by texts, calls and the phone app. Off until `/memory share`.

The user signs in to their own Nalu account; the password is typed hidden, sent once to n4lu.ai and never kept. Only the
session key is saved, in a private file. After each chat a separate process sends what is new and fetches the rest, so
nothing here can slow an answer or stop one. Lines that look like secrets were already left out when the chat was saved.
"""
from __future__ import annotations

import fcntl
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import nalu_memory as memory

SITE = "https://n4lu.ai"


def _key_file() -> Path:
    return memory.FILE.with_name(memory.FILE.stem + "_line.json")


def _read() -> dict[str, Any]:
    try:
        kept = json.loads(_key_file().read_text(encoding="utf-8"))
        return kept if isinstance(kept, dict) and kept.get("token") else {}
    except (OSError, ValueError):
        return {}


def _write(kept: dict[str, Any]) -> None:
    file = _key_file()
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    part = file.with_suffix(f".{os.getpid()}.part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(kept, out)
    os.replace(part, file)


def post(path: str, body: dict[str, Any], token: str = "") -> tuple[int, dict[str, Any]]:
    """Status 0 means the site could not be reached."""
    headers = {"Content-Type": "application/json", "User-Agent": "nalu-cli", **({"Authorization": f"Bearer {token}"} if token else {})}
    try:
        with urlopen(Request(SITE + path, json.dumps(body).encode(), headers), timeout=20) as res:
            status, raw = res.status, res.read(2_000_000)
    except HTTPError as exc:
        status, raw = exc.code, exc.read(20_000)
    except OSError:
        return 0, {}
    try:
        reply = json.loads(raw)
    except ValueError:
        reply = {}
    return status, reply if isinstance(reply, dict) else {}


def is_shared() -> bool:
    return bool(_read())


def share(ask: Callable[[str], str] | None, ask_hidden: Callable[[str], str] = getpass.getpass) -> str:
    if is_shared():
        return "Already sharing with your texts, calls and phone app. /memory unshare stops it."
    if ask is None:
        return "Run nalu-obl in a terminal, then type /memory share, so you can sign in."
    print("\n  From now on, new chats and jobs here, code details included, are also saved to your Nalu account online.")
    print("  Your password is typed hidden, goes only to n4lu.ai, and is not kept.\n")
    email = ask("  Nalu account email (empty to stop): ").strip()
    if not email:
        return "Nothing changed. Memory stays only on this Mac."
    body = {"action": "signin", "email": email, "password": ask_hidden("  Password (hidden): ")}
    status, reply = post("/api/auth", body)
    if reply.get("mfaRequired"):
        body["otp"] = ask("  6-digit code from your authenticator app: ").strip()
        status, reply = post("/api/auth", body)
    body.clear()
    if status != 200 or not reply.get("token"):
        return "n4lu.ai could not be reached. Nothing changed." if not status else f"Not signed in: {str(reply.get('error') or f'the site answered {status}')[:200]} Nothing changed."
    _write({"token": reply["token"], "sent": memory.newest(), "since": 0})
    said = sync()
    return "Shared with your texts, calls and phone app from now on. /memory unshare stops it." + (f" First try: {said}" if said else "")


def unshare() -> str:
    kept = _read()
    if not kept:
        return "Memory is already only on this Mac."
    post("/api/auth", {"action": "signout"}, kept["token"])
    _key_file().unlink(missing_ok=True)
    return "Stopped. New chats stay on this Mac. What was already shared is still in your Nalu account."


def sync() -> str:
    """Sends what is new here and brings in what was said elsewhere. Returns what went wrong, or nothing."""
    if not _read():
        return ""
    lock = os.open(_key_file().with_suffix(".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for _ in range(20):
            kept = _read()  # again inside the lock: another window may just have sent these
            if not kept:
                return ""
            mac = kept.setdefault("mac", os.urandom(4).hex())
            rows = memory.after(int(kept.get("sent") or 0), limit=10)
            turns = []
            for rowid, asked, answered, kind in rows:
                name = f"cli-{mac}-{rowid}"
                turns.append({"id": f"{name}-a", "role": "user", "content": ("Remember that " + asked if kind == "fact" else asked)[:1000]})
                if answered:
                    turns.append({"id": f"{name}-b", "role": "assistant", "content": answered[:1500]})
            status, reply = post("/api/mobile-tracking", {"action": "line", "channel": "cli", "turns": turns, "since": kept.get("since") or 0}, kept["token"])
            if status == 401:
                _key_file().unlink(missing_ok=True)
                return "Your Nalu sign-in has ended. /memory share signs in again."
            if status != 200 or reply.get("ok") is not True or not isinstance(reply.get("turns"), list):
                return "the shared memory did not answer; it is tried again after the next chat."
            heard = [t for t in reply["turns"] if isinstance(t, dict) and isinstance(t.get("content"), str) and isinstance(t.get("at"), (int, float))]
            memory.save_heard([t for t in heard if not str(t.get("id")).startswith(f"cli-{mac}-")])
            kept["sent"] = rows[-1][0] if rows else kept.get("sent") or 0
            kept["since"] = max([kept.get("since") or 0, *(t["at"] for t in heard)])
            if not _read():
                return ""  # unshared meanwhile
            _write(kept)
            if len(rows) < 10:
                return ""
        return ""
    finally:
        os.close(lock)


def sync_soon() -> None:
    """In a process of its own, so a one-line command can end at once."""
    if is_shared():
        subprocess.Popen([sys.executable, "-B", __file__], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "NALU_MEMORY_FILE": str(memory.FILE)})


if __name__ == "__main__":
    sync()
