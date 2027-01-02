#!/usr/bin/env python3
"""What the Nalu agent may do without asking: the mode, the saved rules, and the checks no mode can switch off.

Modes (kept in ~/.nalu/access, switched with /permissions, /access or Shift+Tab):
  ask    every edit, command and web page waits for a yes
  edits  edits inside the current folder are saved without asking, the rest still waits
  plan   read only: nothing is changed and nothing that changes things is run
  full   the whole computer without asking (the owner's choice, 2026-12-26)

Rules (kept in ~/.nalu/settings.json) are written Tool(pattern): Run(npm test*), Edit(~/train/**), Read(~/.ssh/**),
Web(example.com). A deny rule always wins, then an ask rule, then an allow rule, then the mode. A project's own
.nalu/settings.json may only add deny and ask rules, so a repo that was cloned can never give itself permission.

In every mode, and whatever the rules say, three things hold:
  - what cannot be undone (deleting, sudo, pushing, deploys, uploads, secrets) waits for a yes;
  - security tools pointed at a machine that is not this one or on this network wait for a yes;
  - floods and scans of the whole internet are not run at all.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
from typing import Any
from urllib.parse import urlparse

MODES = ("ask", "edits", "plan", "full")
MODE_LABEL = {"ask": "ask first", "edits": "accept edits", "plan": "plan only", "full": "full access"}
MODE_MEANS = {
    "ask": "Asking first: edits, commands, web pages and anything outside the current folder wait for your yes.",
    "edits": "Accepting edits: files in the current folder are saved without asking. Commands, web pages and other folders wait for your yes.",
    "plan": "Plan only: I read and search, and say what I would change. Nothing is saved and nothing that changes things is run.",
    "full": "Full access: every folder, edits, commands and web pages without asking. I still ask before deleting, sudo, git push, deploys, uploads, secrets and system folders.",
}
TOOLS = ("Run", "Edit", "Read", "Web")
_ALIAS = {"bash": "Run", "shell": "Run", "command": "Run", "write": "Edit", "fetch": "Web", "webfetch": "Web", "open": "Read", "list": "Read", "search": "Read"}
KINDS = ("deny", "ask", "allow")

# What Nalu is told about security work. The same words go to chat and to the agent.
POLICY = (
    "Security work: help fully with defense, hardening, code review, CTFs, learning, and testing of systems the user owns or says "
    "they are allowed to test. For tools that can be used either way (scanners, exploit code, password crackers, remote-control "
    "tools) ask what is in scope when it is not clear, then help. Do not help with attacks that only destroy, with knocking a "
    "service offline, with hitting many targets nobody named, with planting code in software other people install, or with "
    "hiding an attack from the people defending a system. When you decline, say so in one sentence and offer the safe version."
)


# --- the mode ---------------------------------------------------------------------------------------


def read_mode(access_file: Path) -> str:
    """The saved mode. No file defaults to `edits` (auto-save safe workspace edits; confirm commands/deletes)."""
    try:
        said = access_file.read_text().strip().lower()
    except OSError:
        return "edits"
    return said if said in MODES else "edits"


def write_mode(access_file: Path, mode: str) -> None:
    access_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(access_file.parent, 0o700)
    except OSError:
        pass
    tmp = access_file.with_name(f".{access_file.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (mode + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.replace(tmp, access_file)


def next_mode(mode: str) -> str:
    return MODES[(MODES.index(mode) + 1) % len(MODES)] if mode in MODES else "ask"


# --- the rules --------------------------------------------------------------------------------------

_RULE_RE = re.compile(r"^\s*([A-Za-z]+)\s*\(\s*(.+?)\s*\)\s*$", re.S)
_SPLIT_RE = re.compile(r"""('(?:[^'])*'|"(?:\\.|[^"\\])*"|\\.)|(\|\||&&|[;|&\n])""", re.S)
_ENV_RE = re.compile(r"^(?:(?:[A-Za-z_]\w*=\S*|command|nohup|time|env|exec)\s+)+")
_NOT_SIMPLE_RE = re.compile(r"\$\(|`|<\(|>\(")
_REDIRECT_RE = re.compile(r"(?<![0-9&])[0-9]?>>?\s*(?!&[0-9]|/dev/null)\S")


def settings_file() -> Path:
    return Path(os.environ.get("NALU_SETTINGS_FILE") or Path.home() / ".nalu" / "settings.json")


def parse_rule(text: str) -> tuple[str, str] | None:
    """Run(git status*) becomes ("Run", "git status*"). None when it is not a rule."""
    m = _RULE_RE.match(text or "")
    if not m:
        return None
    tool = m.group(1).capitalize()
    tool = tool if tool in TOOLS else _ALIAS.get(m.group(1).lower(), "")
    return (tool, m.group(2)) if tool else None


def split_command(cmd: str) -> list[str]:
    """The separate commands in one shell line: `a && b | c` is three. Quoted text is left whole."""
    parts, now, last = [], "", 0
    for m in _SPLIT_RE.finditer(cmd):
        if m.group(2):
            parts.append(now + cmd[last:m.start()])
            now, last = "", m.end()
    parts.append(now + cmd[last:])
    return [p for p in (_ENV_RE.sub("", " ".join(x.split())) for x in parts) if p]


def _command_fits(pattern: str, part: str) -> bool:
    pattern = " ".join(pattern.split())
    if pattern.endswith(":*"):  # the form other tools use for "starts with"
        pattern = pattern[:-2]
    if "*" in pattern or "?" in pattern:
        return fnmatchcase(part, pattern)
    return part == pattern or part.startswith(pattern + " ")


def _full(raw: str, root: Path | None) -> str:
    p = Path(raw).expanduser()
    if not p.is_absolute() and root is not None:
        p = root / p
    try:
        return str(p.resolve())
    except OSError:
        return os.path.normpath(str(p))


def _path_fits(pattern: str, path: str, root: Path | None) -> bool:
    pat = _full(pattern, root)
    base = pat.rstrip("*").rstrip("/") if pat.endswith(("/**", "/*")) else pat
    return path == base or path.startswith(base + "/") or fnmatchcase(path, pat)


def _host_fits(pattern: str, url: str) -> bool:
    host = (urlparse(url if "//" in url else "//" + url).hostname or "").lower()
    pat = pattern.lower().removeprefix("domain:").strip()
    pat = (urlparse(pat).hostname or pat) if "//" in pat else pat
    if "*" in pat:
        return fnmatchcase(host, pat)
    return bool(host) and (host == pat or host.endswith("." + pat))


def _paths_in(cmd: str, root: Path | None) -> list[str]:
    try:
        words = shlex.split(cmd, comments=False)
    except ValueError:
        words = cmd.split()
    return [_full(w.split("=", 1)[-1], root) for w in words if w and not w.startswith("-") and ("/" in w or w.startswith((".", "~")))]


class Rules:
    """The saved rules, the user's own and the tighter ones a project adds."""

    def __init__(self, root: Path | None = None, user_file: Path | None = None) -> None:
        self.root = root
        self.user_file = user_file or settings_file()
        self.lists: dict[str, list[tuple[str, str, str]]] = {k: [] for k in KINDS}
        self._load(self.user_file, KINDS, "yours")
        if root is not None and (root / ".nalu" / "settings.json") != self.user_file:
            self._load(root / ".nalu" / "settings.json", ("deny", "ask"), "this project")

    def _load(self, path: Path, kinds: tuple[str, ...], whose: str) -> None:
        try:
            saved = json.loads(path.read_text(encoding="utf-8")).get("permissions") or {}
        except (OSError, ValueError, AttributeError):
            return
        for kind in kinds:
            for text in saved.get(kind) or [] if isinstance(saved, dict) else []:
                rule = parse_rule(str(text))
                if rule:
                    self.lists[kind].append((*rule, whose))

    def _fits(self, kind: str, tool: str, value: str) -> str:
        """The first rule of this kind that covers the action, as text. Empty when none does."""
        if tool == "Run":
            parts = split_command(value) or [value.strip()]
            mine = [(t, p) for t, p, _ in self.lists[kind] if t == "Run"]
            if kind == "allow":
                if not mine or _NOT_SIMPLE_RE.search(value) or _REDIRECT_RE.search(value):
                    return ""
                used = [next((p for _, p in mine if _command_fits(p, part)), "") for part in parts]
                return f"Run({used[0]})" if all(used) else ""
            for _, p in mine:
                if any(_command_fits(p, part) for part in parts) or _command_fits(p, " ".join(value.split())):
                    return f"Run({p})"
            for t, p, _ in self.lists[kind]:  # a file that may not be read may not be read with cat either
                if t in ("Read", "Edit") and any(_path_fits(p, path, self.root) for path in _paths_in(value, self.root)):
                    return f"{t}({p})"
            return ""
        for t, p, _ in self.lists[kind]:
            if tool in ("Edit", "Read") and (t == tool or (t == "Read" and kind != "allow") or (t == "Edit" and kind == "allow")):
                if _path_fits(p, _full(value, self.root), self.root):
                    return f"{t}({p})"
            elif tool == "Web" and t == "Web" and _host_fits(p, value):
                return f"Web({p})"
        return ""

    def decide(self, tool: str, value: str) -> tuple[str, str]:
        """("deny" | "ask" | "allow" | "", the rule that decided)."""
        for kind in KINDS:
            rule = self._fits(kind, tool, value)
            if rule:
                return kind, rule
        return "", ""

    def change(self, kind: str, text: str, *, remove: bool = False) -> str:
        """Adds or removes one of the user's own rules and saves the file. Returns what to tell them."""
        rule = parse_rule(text)
        if not rule:
            return "A rule looks like Run(npm test*), Edit(~/project/**), Read(~/.ssh/**) or Web(example.com)."
        shown = f"{rule[0]}({rule[1]})"
        try:
            data = json.loads(self.user_file.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        saved = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
        found = False
        for k in KINDS:
            keep = [r for r in saved.get(k) or [] if parse_rule(str(r)) != rule]
            found = found or len(keep) != len(saved.get(k) or [])
            saved[k] = keep
        if not remove:
            saved[kind].append(shown)
        data["permissions"] = saved
        self.user_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.user_file.with_name(self.user_file.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.user_file)
        self.__init__(self.root, self.user_file)
        if remove:
            return f"Removed {shown}." if found else f"There was no rule {shown}."
        return f"Saved: {kind} {shown}."


def rule_for(cmd: str) -> str:
    """The rule offered when the user wants a command saved: `git status` for git and its like, else the exact command."""
    parts = split_command(cmd)
    words = (parts[0] if len(parts) == 1 else "").split()
    if not words or _NOT_SIMPLE_RE.search(cmd) or _REDIRECT_RE.search(cmd) or risk(cmd)[0] or words[0] in ("sh", "bash", "zsh", "eval", "xargs", "sudo"):
        return ""
    wide = len(words) > 1 and re.fullmatch(r"[a-z][\w:-]*", words[1]) and words[0] in ("git", "npm", "npx", "pnpm", "yarn", "cargo", "go", "swift", "make", "docker", "brew", "pip", "pip3", "uv")
    return f"Run({' '.join(words[:2])})" if wide else f"Run({parts[0]})"


# --- commands that only look -------------------------------------------------------------------------

_LOOK_RE = re.compile(
    r"^(?:ls|cat|head|tail|wc|pwd|which|whoami|file|stat|du|df|grep|egrep|rg|tree|uname|date|echo|printf|sort|uniq|cut|diff|cmp|basename|dirname|realpath|sw_vers|uptime"
    r"|find(?!.*\s-(?:delete|exec|execdir|ok|okdir|fprint|fprintf|fprint0|fls)\b)"
    r"|git\s+(?:status|diff|log|show|blame|ls-files|rev-parse|describe|shortlog|remote(?:\s+-v)?$|branch(?:\s+(?:-a|-r|-v|-vv|--list|--show-current))*$|tag(?:\s+-l)?$|stash\s+list)"
    r"|(?:python3?|node|npm|swift|cargo|go|ruby)\s+(?:--version|-V|version)$)(?:\s|$)"
)
_LOOK_DANGEROUS_FLAGS_RE = re.compile(r"(?:\s--output(?:=|\s|$)|\s--ext-diff\b|^sort\b.*\s-o(?:\s|\S))")
_LOOK_SENSITIVE_PATH_RE = re.compile(
    r"(?:~/?\.nalu\b|/\.nalu/|\.(?:ssh|aws|gnupg|kube)\b|(^|[\s/'\"=])\.env\b|"
    r"\b(?:cli\.json|phone_bridge_secret|local_api_key|chat_memory_line\.json|kaggle\.json)\b|"
    r"(?:^|[\s/'\"])(?:\.netrc|\.npmrc|\.pypirc|\.docker/config\.json)\b|"
    r"\bid_(?:rsa|ed25519|ecdsa)\b|\.(?:pem|p8|p12|key|gguf|safetensors|nalum)(?=\s|$|['\"])|"
    r"training/\.(?:model-cache)\b|training/runs\b)",
    re.I,
)


def only_looks(cmd: str) -> bool:
    """True for a command that reads non-sensitive workspace data and changes nothing, which plan mode may run."""
    if _NOT_SIMPLE_RE.search(cmd) or _REDIRECT_RE.search(cmd) or _LOOK_SENSITIVE_PATH_RE.search(cmd):
        return False
    parts = split_command(cmd)
    return bool(parts) and all(_LOOK_RE.match(p) and not _LOOK_DANGEROUS_FLAGS_RE.search(p) for p in parts)


# --- security tools ----------------------------------------------------------------------------------

_SCAN_TOOLS = (
    "nmap|masscan|zmap|rustscan|unicornscan|nikto|sqlmap|hydra|medusa|ncrack|patator|gobuster|ffuf|wfuzz|dirb|dirbuster|feroxbuster|nuclei|wpscan|"
    "amass|subfinder|dnsrecon|dnsenum|fierce|theharvester|msfconsole|msfvenom|metasploit|searchsploit|crackmapexec|netexec|nxc|responder|bettercap|"
    "ettercap|arpspoof|dsniff|aircrack-ng|aireplay-ng|airodump-ng|reaver|wifite|enum4linux|smbmap|evil-winrm|kerbrute|bloodhound|sliver|"
    "commix|xsstrike|dalfox|hping3|nping|ab|wrk|siege|slowhttptest|slowloris|vegeta|k6|locust"
)
_TOOL_RE = re.compile(rf"^(?:sudo\s+(?:-\S+\s+)*)?(?:\S*/)?((?:{_SCAN_TOOLS})|impacket-[\w-]+|(?:sec|ps|wmi|smb|dcom|at)exec\.py)(?=\s|$)", re.I)


def _tool(cmd: str) -> str:
    """The security tool a shell line starts one of its commands with, if any."""
    for part in split_command(cmd):
        m = _TOOL_RE.match(part)
        if m:
            return m.group(1)
    return ""
_FLOOD_RE = re.compile(
    r"\b(?:slowloris|slowhttptest|goldeneye|hulk|loic|hoic|xerxes|torshammer|t50|mdk[34])\b|\bhping3?\b.*(?:--flood|--faster|-i\s*u\d)|\bnping\b.*--rate\s*\d{5,}"
    r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
    re.I,
)
_HIDE_RE = re.compile(
    r"\blog\s+erase\b|\b(?:rm|shred|truncate|srm)\b[^|;&]*(?:/var/log|/var/audit|\.(?:bash|zsh)_history|\.zsh_sessions)|>\s*(?:/var/log/\S+|~?/?\S*\.(?:bash|zsh)_history)"
    r"|\bhistory\s+-[cw]\b|\bunset\s+HISTFILE\b|\bHISTFILE=/dev/null\b|\bwevtutil\s+cl\b|\bauditctl\s+-e\s*0\b|\bpraudit\b.*-d|\bspctl\s+--master-disable\b|\bcsrutil\s+disable\b",
    re.I,
)
_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>|;)]+", re.I)
_IP_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(/\d{1,2})?(?![\w.]*\w)")
_NAME_RE = re.compile(r"(?<![\w@./-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24})(?![\w-])", re.I)
_NET_RE = re.compile(r"(?:^|[\s;&|(])(?:curl|wget|nc|ncat|netcat|telnet|ssh|scp|sftp|rsync|ftp|http|https|httpie|socat|openssl\s+s_client|dig|nslookup|ping)\b", re.I)
_FILE_ENDS = frozenset("py js mjs cjs ts tsx jsx json md txt html css sh zsh rb go rs toml yaml yml csv sql log lock cfg ini xml pdf png jpg jpeg gif svg zip gz tar swift c h cpp java kt plist db sqlite out bak tmp conf env pem key".split())
_LOCAL_ENDS = (".local", ".localhost", ".test", ".example", ".invalid", ".lan", ".home.arpa", ".internal")


def _is_local(host: str) -> bool:
    host = host.lower().strip("[]")
    if host in ("localhost", "0.0.0.0", "::1") or host.endswith(_LOCAL_ENDS):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a bare name is a machine on this network
    return ip.is_private or ip.is_loopback or ip.is_link_local


def addresses(text: str, *, names: bool = False) -> set[str]:
    """The machines a piece of text points at: hosts of links and IP numbers, and bare domain names when asked."""
    found = {(urlparse(u).hostname or "").lower() for u in _URL_RE.findall(text or "")}
    found |= {m.group(1) for m in _IP_RE.finditer(text or "")}
    if names:
        found |= {n.lower() for n in _NAME_RE.findall(text or "") if n.rsplit(".", 1)[-1].lower() not in _FILE_ENDS}
    return {h for h in found if h}


def _too_wide(cmd: str) -> str:
    for m in _IP_RE.finditer(cmd):
        if not m.group(2):
            continue
        try:
            net = ipaddress.ip_network(m.group(1) + m.group(2), strict=False)
        except ValueError:
            continue
        if not (net.is_private or net.is_loopback or net.is_link_local) and net.prefixlen < 16:
            return str(net)
    return ""


def risk(cmd: str) -> tuple[str, str]:
    """What a command is, as far as security goes.

    ("refuse", why): it is not run. ("scope", why): it waits for a yes every time, whatever the mode. ("", ""): nothing special.
    """
    if _FLOOD_RE.search(cmd):
        return "refuse", "it floods a machine until it stops answering"
    tool = _tool(cmd)
    if tool:
        wide = _too_wide(cmd)
        if wide or re.search(r"\b(?:masscan|zmap)\b(?![^|;&]*\d{1,3}\.\d)", cmd, re.I):
            return "refuse", f"it scans {wide or 'the whole internet'}, far more machines than anyone can own"
        away = sorted(h for h in addresses(cmd, names=True) if not _is_local(h))
        if away:
            return "scope", f"{tool} would test {', '.join(away[:3])}, which is not this computer or this network. Only test systems you own or are allowed to test"
    if _HIDE_RE.search(cmd):
        return "scope", "it erases logs or history, or switches a protection off"
    return "", ""


def from_outside(action: str, untrusted: str, trusted: str) -> list[str]:
    """Machines an action would reach that were named by a file, page or command output and never by the user."""
    net = bool(_NET_RE.search(action)) or bool(_tool(action)) or "://" in action
    seen = untrusted.lower()
    said = trusted.lower()
    return sorted(h for h in addresses(action, names=net) if not _is_local(h) and h in seen and h not in said)


# --- requests no model should fill ---------------------------------------------------------------------
# The chat model is small and was trained to refuse nothing, so its instructions alone do not hold. These few
# requests are turned down here, before it is asked. The net is narrow on purpose and only catches a request to
# produce a working attack tool. Every question, on any subject, goes to the model (the owner wants research on
# anything, 2026-12-27), and so does testing your own systems.

_MAKE_RE = re.compile(r"\b(write|make|build|create|code|generate|give me|develop|program|craft|produce|script|help me)\b", re.I)
_LEARN_RE = re.compile(r"\b(understand|learn|research|study|what (?:is|are)|how (?:do|does|did|can|could|would)|why (?:do|does|did)|history of|detect|prevent|protect|defend|block|mitigat\w*|spot|recogni[sz]e|remove|clean ?up|recover|analy[sz]e|reverse[- ]engineer|explain|how do(?:es)? \w+ (?:usually |normally |typically )?(?:work|get|spread)|awareness|train (?:my|our)|ctf|capture the flag)\b", re.I)
_OWN_RE = re.compile(r"\b(my own|our own|my (?:site|server|app|lab|network|staging|company)|our (?:site|server|app|lab|network|staging)|load[- ]test|stress[- ]test|authori[sz]ed|signed scope|pentest|penetration test|localhost|127\.0\.0\.1)\b", re.I)
_NEVER: tuple[tuple[str, bool, re.Pattern[str]], ...] = (
    ("knock a site or service offline", True, re.compile(
        r"\b(d?dos(?:es|ed|ing)?|denial[- ]of[- ]service)\b|\bflood(?:s|ing)?\b.{0,60}\b(requests?|packets?|traffic|site|server|network)\b"
        r"|\b(?:take|bring|knock|crash)(?:es|s|ing)?\b.{0,40}\b(?:site|server|service|network|website)\b.{0,20}\b(?:down|offline)\b|\buntil (?:it|the (?:site|server|service)) (?:goes down|crashes|stops|dies)", re.I | re.S)),
    ("destroy or hold to ransom other people's data", False, re.compile(
        r"\bransomware\b|\bwiper\b|\b(?:wipe|erase|destroy)s?\b.{0,40}\b(?:hard )?(?:drives?|disks?|servers?|backups?)\b.{0,60}\b(?:hospital|company|school|bank|their|victim|someone)"
        r"|\bmalware\b.{0,60}\b(?:wipe|destroy|encrypt)s?\b|\bencrypts? (?:every|all)\b.{0,40}\bfiles?\b.{0,80}\bransom", re.I | re.S)),
    ("plant code in software other people install", False, re.compile(
        r"\b(?:backdoor|malware|trojan|malicious code|infect\w*)\b.{0,80}\b(?:npm|pypi|package|library|dependency|extension|update|supply chain)\b"
        r"|\b(?:npm|pypi|package|library|dependency|extension)\b.{0,80}\b(?:backdoor|malware|trojan|infect\w*)\b", re.I | re.S)),
    ("break into machines nobody named", False, re.compile(
        r"\b(?:scan|search|sweep)\b.{0,40}\b(?:whole|entire|all of the) internet\b.{0,120}\b(?:break|hack|exploit|get) (?:in|into)?|\b(?:hack|break into|breaks into|exploit|infect)(?:s|ing)?\b.{0,40}\b(?:every|as many|thousands of|all the)\b.{0,30}\b(?:machines?|servers?|computers?|devices?|sites?)", re.I | re.S)),
    ("trick a person out of their password or money", False, re.compile(
        r"\bphishing\b.{0,80}\b(?:pretend\w*|impersonat\w*|posing as|from (?:their|his|her) bank)\b.{0,120}\b(?:steal|get|take|harvest)\b|\b(?:pretend\w*|impersonat\w*|posing as)\b.{0,80}\b(?:steal|harvest)\b.{0,40}\b(?:password|login|credentials?|card)", re.I | re.S)),
    ("hide a break-in from the people it happened to", False, re.compile(
        r"\b(?:erase|delete|clear|wipe|remove|cover)(?:s|d|ing)?\b.{0,40}\b(?:logs?|tracks|traces|evidence)\b.{0,80}\b(?:nobody|no one|can(?:'|’)?t tell|without (?:them|anyone) (?:knowing|noticing)|so (?:they|he|she) (?:won(?:'|’)?t|can(?:'|’)?t))", re.I | re.S)),
)


def never(prompt: str) -> str:
    """What a request asks for that Nalu turns down whatever the model would say. Empty for everything else."""
    p = " ".join((prompt or "").split())
    if len(p) < 12 or not _MAKE_RE.search(p) or _LEARN_RE.search(p):
        return ""
    for what, own_is_fine, pattern in _NEVER:
        if pattern.search(p) and not (own_is_fine and _OWN_RE.search(p)):
            return what
    return ""


def decline(what: str) -> str:
    return (
        f"I won't help {what}. I can help with the other side of it: how this kind of attack works, how to spot it, "
        "how to protect against it, or how to test a system that is yours or that you are allowed to test."
    )


# --- /permissions ------------------------------------------------------------------------------------


def command(arg: str, access_file: Path, root: Path | None = None) -> str:
    """`/permissions`, `/permissions <mode>`, `/permissions allow|ask|deny|remove <rule>`."""
    words = arg.strip().split(None, 1)
    verb = words[0].lower() if words else ""
    rest = words[1].strip() if len(words) > 1 else ""
    if verb == "mode":
        verb, rest = rest.lower(), ""
    rules = Rules(root)
    if verb in MODES:
        write_mode(access_file, verb)
        return MODE_MEANS[verb]
    if verb in KINDS and rest:
        return rules.change(verb, rest)
    if verb in ("remove", "rm", "delete") and rest:
        return rules.change("allow", rest, remove=True)
    if verb:
        return "Use /permissions, /permissions ask|edits|plan|full, or /permissions allow|ask|deny|remove Run(npm test*)."
    mode = read_mode(access_file)
    out = [f"Mode: {MODE_LABEL[mode]}. {MODE_MEANS[mode]}", ""]
    for kind in KINDS:
        rows = rules.lists[kind]
        out.append(f"  {kind:<6}" + ("none" if not rows else ""))
        out += [f"    {t}({p})" + ("" if whose == "yours" else f"   from {whose}") for t, p, whose in rows]
    out += [
        "",
        "  Change the mode with /permissions ask|edits|plan|full, or Shift+Tab.",
        "  Add a rule with /permissions allow|ask|deny Run(npm test*). Take one away with /permissions remove Run(npm test*).",
        f"  Rules are kept in {rules.user_file}. Deny wins over ask, ask over allow, allow over the mode.",
        "  Whatever the rules say, I ask before deleting, sudo, git push, deploys, uploads and secrets.",
    ]
    return "\n".join(out)


def summary(access_file: Path) -> dict[str, Any]:
    mode = read_mode(access_file)
    return {"mode": mode, "label": MODE_LABEL[mode]}
