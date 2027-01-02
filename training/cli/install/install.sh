#!/usr/bin/env bash
# Nalu CLI + 31 Obliterated Models Universal Installer (macOS Apple Silicon/Intel & Linux/WSL)
#
# Usage (from cloned repo):
#   bash training/cli/install/install.sh
#   bash training/cli/install/install.sh --model portable
#   bash training/cli/install/install.sh --update
#   bash training/cli/install/install.sh --uninstall
#   bash training/cli/install/install.sh --prefix "$HOME/.nalu" --bin-dir "$HOME/.local/bin"
#   bash training/cli/install/install.sh --standalone --skip-llama --no-path-edit
#
# Usage (one-liner from GitHub):
#   curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash
set -euo pipefail

NALU_HOME="${NALU_HOME:-$HOME/.nalu}"
BIN_DIR="${NALU_BIN_DIR:-$HOME/.local/bin}"
REPO_URL="${NALU_REPO_URL:-https://github.com/Michberr2/train.git}"
REPO_BRANCH="${NALU_REPO_BRANCH:-nalu-studio-and-test-studio}"
DOWNLOAD_MODEL=""
SKIP_LLAMA=0
NO_PATH_EDIT=0
STANDALONE="${NALU_STANDALONE:-0}"
UPDATE_MODE=0
UNINSTALL_MODE=0
PURGE_DATA=0
DRY_RUN=0

need_arg() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "Option $1 requires a value." >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) need_arg "$@"; NALU_HOME="$2"; shift 2 ;;
    --prefix=*) NALU_HOME="${1#*=}"; shift ;;
    --bin-dir) need_arg "$@"; BIN_DIR="$2"; shift 2 ;;
    --bin-dir=*) BIN_DIR="${1#*=}"; shift ;;
    --model) need_arg "$@"; DOWNLOAD_MODEL="$2"; shift 2 ;;
    --model=*) DOWNLOAD_MODEL="${1#*=}"; shift ;;
    --branch) need_arg "$@"; REPO_BRANCH="$2"; shift 2 ;;
    --branch=*) REPO_BRANCH="${1#*=}"; shift ;;
    --standalone) STANDALONE=1; shift ;;
    --update|--upgrade) UPDATE_MODE=1; shift ;;
    --uninstall) UNINSTALL_MODE=1; shift ;;
    --purge) PURGE_DATA=1; shift ;;
    --skip-llama) SKIP_LLAMA=1; shift ;;
    --no-path-edit) NO_PATH_EDIT=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help)
      cat <<'HELP'
Nalu CLI Universal Installer (macOS Apple Silicon/Intel & Linux/WSL)

Options:
  --prefix <dir>      Install home (default: ~/.nalu)
  --bin-dir <dir>     Executable bin dir (default: ~/.local/bin)
  --model <id|pack>   Also download starter model (micro, compact, portable, coding-pack, etc.)
  --branch <name>     Git branch to fetch when installing remotely
  --standalone        Run installed CLI copy inside --prefix instead of linking to repo checkout
  --update            Snapshot current CLI to .cli-last-good and update CLI while preserving user data
  --uninstall         Remove CLI and launchers (preserves models, memory & stores unless --purge)
  --purge             With --uninstall: also remove models, memory, stores, and config in --prefix
  --skip-llama        Do not install llama.cpp automatically
  --no-path-edit      Do not modify ~/.zshrc, ~/.bashrc, or ~/.profile
  --dry-run           Print planned steps without modifying system files
HELP
      exit 0
      ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

sh_quote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

OS="$(uname -s)"
ARCH="$(uname -m)"

# Handle --uninstall cleanly without requiring Python
if [[ "$UNINSTALL_MODE" -eq 1 ]]; then
  echo ""
  echo "================================================================"
  echo "  Nalu CLI Uninstaller ($OS / $ARCH)"
  echo "================================================================"
  if [[ "$DRY_RUN" -eq 1 ]]; then
    echo "[dry-run] Would remove launchers: $BIN_DIR/nalu and $BIN_DIR/nalu-obl"
    echo "[dry-run] Would remove CLI files: $NALU_HOME/cli and $NALU_HOME/.cli-last-good"
    if [[ "$PURGE_DATA" -eq 1 ]]; then
      echo "[dry-run] Would purge all user data in: $NALU_HOME"
    else
      echo "[dry-run] Would preserve models/, chat_memory.sqlite, stores/, harness.json, swarm.json, cli.json in: $NALU_HOME"
    fi
    exit 0
  fi
  rm -f "$BIN_DIR/nalu" "$BIN_DIR/nalu-obl"
  rm -rf "$NALU_HOME/cli" "$NALU_HOME/.cli-last-good"
  if [[ "$PURGE_DATA" -eq 1 ]]; then
    rm -rf "$NALU_HOME"
    echo "[ok] Removed Nalu CLI, launchers, and all data in $NALU_HOME (--purge)."
  else
    echo "[ok] Removed Nalu CLI and launchers ($BIN_DIR/nalu, $BIN_DIR/nalu-obl)."
    echo "[ok] Preserved your models, memory, private stores, and settings in $NALU_HOME."
    echo "     Pass --uninstall --purge if you also want to delete $NALU_HOME."
  fi
  exit 0
fi

echo ""
echo "================================================================"
if [[ "$UPDATE_MODE" -eq 1 ]]; then
  echo "  Nalu CLI Updater ($OS / $ARCH)"
else
  echo "  Nalu CLI + 31 Obliterated Models Installer ($OS / $ARCH)"
fi
echo "================================================================"

# 1. Locate Python 3.10+
pick_python() {
  for cand in "${NALU_PYTHON:-}" python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    [[ -n "$cand" ]] || continue
    if [[ -x "$cand" && ! -d "$cand" ]]; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        printf '%s\n' "$cand"
        return 0
      fi
    elif command -v "$cand" >/dev/null 2>&1; then
      if "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        command -v "$cand"
        return 0
      fi
    fi
  done
  return 1
}

PY_BIN="$(pick_python || true)"
if [[ -z "$PY_BIN" ]]; then
  echo "Python 3.10+ is required."
  if [[ "$OS" == "Darwin" ]] && command -v brew >/dev/null 2>&1; then
    echo "Installing Python via Homebrew..."
    [[ "$DRY_RUN" -eq 1 ]] || brew install python@3.12
    PY_BIN="$(pick_python || true)"
  elif command -v apt-get >/dev/null 2>&1; then
    echo "Install Python 3.10+: sudo apt-get update && sudo apt-get install -y python3" >&2
    exit 1
  else
    echo "Install Python 3.10+ from https://www.python.org/downloads/ and re-run." >&2
    exit 1
  fi
fi
echo "[ok] Python: $PY_BIN ($("$PY_BIN" --version 2>&1))"

# 2. Locate source files (local repo if present, else sparse git clone or HTTPS tarball fallback)
SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

LOCAL_CLI_SRC=""
LOCAL_HUB_SRC=""
if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/../nalu_cli.py" ]]; then
  LOCAL_CLI_SRC="$(cd "$SCRIPT_DIR/.." && pwd)"
  if [[ -f "$LOCAL_CLI_SRC/../assist/uncensored_teachers/teacher_hub.py" ]]; then
    LOCAL_HUB_SRC="$(cd "$LOCAL_CLI_SRC/../assist/uncensored_teachers" && pwd)"
  fi
fi

INSTALL_CLI_DIR="$NALU_HOME/cli"
if [[ "$DRY_RUN" -eq 1 ]]; then
  if [[ "$UPDATE_MODE" -eq 1 ]]; then
    echo "[dry-run] Would snapshot current CLI to: $NALU_HOME/.cli-last-good"
    echo "[dry-run] Would update CLI in: $INSTALL_CLI_DIR (preserving models/, chat_memory.sqlite, stores/, harness.json, swarm.json, cli.json)"
  else
    echo "[dry-run] Would install CLI into: $INSTALL_CLI_DIR"
  fi
  echo "[dry-run] Would install launchers into: $BIN_DIR/nalu and $BIN_DIR/nalu-obl"
  exit 0
fi

mkdir -p "$INSTALL_CLI_DIR" "$BIN_DIR" "$NALU_HOME/models/obliterated"
chmod 700 "$NALU_HOME" 2>/dev/null || true

# Resolve absolute paths cleanly (preserves spaces)
NALU_HOME="$(cd "$NALU_HOME" && pwd)"
BIN_DIR="$(cd "$BIN_DIR" && pwd)"
INSTALL_CLI_DIR="$NALU_HOME/cli"

# Reject newline/carriage-return in install paths
case "$NALU_HOME$BIN_DIR" in
  *$'\n'*|*$'\r'*)
    echo "Install path must not contain newlines." >&2
    exit 2
    ;;
esac

# Snapshot current installed CLI before --update so rollback works cleanly
if [[ "$UPDATE_MODE" -eq 1 && -f "$INSTALL_CLI_DIR/nalu_cli.py" ]]; then
  BACKUP_TMP="$NALU_HOME/.cli-last-good.tmp.$$"
  BACKUP_OLD="$NALU_HOME/.cli-last-good.old.$$"
  rm -rf "$BACKUP_TMP" "$BACKUP_OLD"
  mkdir -p "$BACKUP_TMP"
  cp -f "$INSTALL_CLI_DIR"/*.py "$BACKUP_TMP/" 2>/dev/null || true
  cp -f "$INSTALL_CLI_DIR"/*.json "$BACKUP_TMP/" 2>/dev/null || true
  [[ -f "$INSTALL_CLI_DIR/nalu-obl" ]] && cp -f "$INSTALL_CLI_DIR/nalu-obl" "$BACKUP_TMP/nalu-obl"
  if [[ -d "$INSTALL_CLI_DIR/nalulang" ]]; then
    mkdir -p "$BACKUP_TMP/nalulang"
    cp -f "$INSTALL_CLI_DIR/nalulang"/*.py "$BACKUP_TMP/nalulang/" 2>/dev/null || true
  fi
  [[ -d "$NALU_HOME/.cli-last-good" ]] && mv "$NALU_HOME/.cli-last-good" "$BACKUP_OLD"
  mv "$BACKUP_TMP" "$NALU_HOME/.cli-last-good"
  rm -rf "$BACKUP_OLD"
  echo "[ok] Saved pre-update rollback snapshot -> $NALU_HOME/.cli-last-good"
fi

# Clear stale bytecode caches before copying updated CLI files
rm -rf "$INSTALL_CLI_DIR/__pycache__" "$INSTALL_CLI_DIR/nalulang/__pycache__"

if [[ -n "$LOCAL_CLI_SRC" ]]; then
  echo "[ok] Installing from local checkout: $LOCAL_CLI_SRC"
  cp -f "$LOCAL_CLI_SRC"/*.py "$INSTALL_CLI_DIR/"
  if [[ -d "$LOCAL_CLI_SRC/nalulang" ]]; then
    mkdir -p "$INSTALL_CLI_DIR/nalulang"
    cp -f "$LOCAL_CLI_SRC/nalulang"/*.py "$INSTALL_CLI_DIR/nalulang/"
  fi
  cp -f "$LOCAL_CLI_SRC/nalu-obl" "$INSTALL_CLI_DIR/nalu-obl"
  cp -f "$LOCAL_CLI_SRC/obliterated_registry.json" "$INSTALL_CLI_DIR/obliterated_registry.json"
  chmod +x "$INSTALL_CLI_DIR/nalu_cli.py" "$INSTALL_CLI_DIR/nalu-obl" "$INSTALL_CLI_DIR/nalu_start.py"
  if [[ -n "$LOCAL_HUB_SRC" && -f "$LOCAL_HUB_SRC/teacher_hub.py" ]]; then
    cp -f "$LOCAL_HUB_SRC/teacher_hub.py" "$INSTALL_CLI_DIR/teacher_hub.py"
    cp -f "$LOCAL_HUB_SRC/registry.json" "$INSTALL_CLI_DIR/registry.json"
  fi
else
  # Validate remote repo URL (https:// only, no option injection) and branch name
  if [[ "$REPO_URL" == -* || ! "$REPO_URL" =~ ^https://[A-Za-z0-9._:/-]+$ ]]; then
    echo "Invalid NALU_REPO_URL (must be an https:// URL): $REPO_URL" >&2
    exit 2
  fi
  if [[ "$REPO_BRANCH" == -* || "$REPO_BRANCH" == *..* || ! "$REPO_BRANCH" =~ ^[A-Za-z0-9._/-]{1,120}$ ]]; then
    echo "Invalid branch name: $REPO_BRANCH" >&2
    exit 2
  fi
  echo "[..] Fetching Nalu CLI from $REPO_URL ($REPO_BRANCH)..."
  TMP_CLONE="$(mktemp -d)"
  trap 'rm -rf "$TMP_CLONE"' EXIT
  FETCHED_SRC=""
  if command -v git >/dev/null 2>&1; then
    if git clone --depth 1 --filter=blob:none --sparse -b "$REPO_BRANCH" -- "$REPO_URL" "$TMP_CLONE/repo" >/dev/null 2>&1; then
      (
        cd "$TMP_CLONE/repo"
        git sparse-checkout set training/cli training/assist/uncensored_teachers/teacher_hub.py training/assist/uncensored_teachers/registry.json >/dev/null 2>&1
      ) && FETCHED_SRC="$TMP_CLONE/repo"
    fi
  fi
  if [[ -z "$FETCHED_SRC" ]]; then
    echo "[..] Downloading GitHub branch archive fallback..."
    TAR_URL="https://github.com/Michberr2/train/archive/refs/heads/${REPO_BRANCH}.tar.gz"
    "$PY_BIN" - "$TAR_URL" "$TMP_CLONE" <<'PY'
import pathlib, shutil, sys, tarfile, urllib.parse, urllib.request

url, dest = sys.argv[1], pathlib.Path(sys.argv[2])
parsed = urllib.parse.urlparse(url)
if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.username or parsed.password:
    raise SystemExit(f"Refused untrusted archive URL: {url}")

arc = dest / "repo.tar.gz"
req = urllib.request.Request(url, headers={"User-Agent": "nalu-installer"})
with urllib.request.urlopen(req, timeout=60) as resp, arc.open("wb") as fh:
    while chunk := resp.read(1 << 16):
        fh.write(chunk)

root = dest.resolve()
with tarfile.open(arc, "r:gz") as tf:
    for m in tf.getmembers():
        if m.issym() or m.islnk() or not (m.isfile() or m.isdir()):
            continue
        if m.name.startswith("/") or "\\" in m.name:
            continue
        parts = pathlib.PurePosixPath(m.name).parts
        if len(parts) < 2 or ".." in parts:
            continue
        rel = "/".join(parts[1:])
        if not (
            rel.startswith("training/cli/")
            or rel in (
                "training/assist/uncensored_teachers/teacher_hub.py",
                "training/assist/uncensored_teachers/registry.json",
            )
        ):
            continue
        target = (root / pathlib.Path(*parts)).resolve()
        if not target.is_relative_to(root):
            continue
        if m.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            src_fh = tf.extractfile(m)
            if src_fh is not None:
                with src_fh, target.open("wb") as out_fh:
                    shutil.copyfileobj(src_fh, out_fh)
PY
    FETCHED_SRC="$(find "$TMP_CLONE" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  fi
  cp -f "$FETCHED_SRC/training/cli"/*.py "$INSTALL_CLI_DIR/"
  if [[ -d "$FETCHED_SRC/training/cli/nalulang" ]]; then
    mkdir -p "$INSTALL_CLI_DIR/nalulang"
    cp -f "$FETCHED_SRC/training/cli/nalulang"/*.py "$INSTALL_CLI_DIR/nalulang/"
  fi
  cp -f "$FETCHED_SRC/training/cli/nalu-obl" "$INSTALL_CLI_DIR/nalu-obl"
  cp -f "$FETCHED_SRC/training/cli/obliterated_registry.json" "$INSTALL_CLI_DIR/obliterated_registry.json"
  cp -f "$FETCHED_SRC/training/assist/uncensored_teachers/teacher_hub.py" "$INSTALL_CLI_DIR/teacher_hub.py"
  cp -f "$FETCHED_SRC/training/assist/uncensored_teachers/registry.json" "$INSTALL_CLI_DIR/registry.json"
  chmod +x "$INSTALL_CLI_DIR/nalu_cli.py" "$INSTALL_CLI_DIR/nalu-obl" "$INSTALL_CLI_DIR/nalu_start.py"
fi

# Prefer repo venv python if installing from repo checkout and .venv-mlx exists (unless NALU_PYTHON or --standalone/NALU_STANDALONE=1 set)
EXEC_PY="$PY_BIN"
if [[ -z "${NALU_PYTHON:-}" && "$STANDALONE" != "1" && -n "$LOCAL_CLI_SRC" && -x "$LOCAL_CLI_SRC/../.venv-mlx/bin/python" ]]; then
  EXEC_PY="$(cd "$LOCAL_CLI_SRC/.." && pwd)/.venv-mlx/bin/python"
fi

# If installing inside repo checkout with default prefix, point launcher at live repo CLI unless standalone
RUN_CLI_DIR="$INSTALL_CLI_DIR"
if [[ -n "$LOCAL_CLI_SRC" && "$STANDALONE" != "1" && "$NALU_HOME" == "$HOME/.nalu" ]]; then
  RUN_CLI_DIR="$LOCAL_CLI_SRC"
fi

Q_NALU_HOME="$(sh_quote "$NALU_HOME")"
Q_EXEC_PY="$(sh_quote "$EXEC_PY")"
Q_START_PY="$(sh_quote "$RUN_CLI_DIR/nalu_start.py")"

cat > "$BIN_DIR/nalu" <<EOF
#!/usr/bin/env sh
if [ -z "\${NALU_HOME:-}" ]; then
  export NALU_HOME=$Q_NALU_HOME
fi
export PYTHONUTF8="\${PYTHONUTF8:-1}"
exec $Q_EXEC_PY -B $Q_START_PY nalu "\$@"
EOF

cat > "$BIN_DIR/nalu-obl" <<EOF
#!/usr/bin/env sh
if [ -z "\${NALU_HOME:-}" ]; then
  export NALU_HOME=$Q_NALU_HOME
fi
export PYTHONUTF8="\${PYTHONUTF8:-1}"
exec $Q_EXEC_PY -B $Q_START_PY nalu-obl "\$@"
EOF

chmod +x "$BIN_DIR/nalu" "$BIN_DIR/nalu-obl"
echo "[ok] Installed launchers: $BIN_DIR/nalu and $BIN_DIR/nalu-obl"

# 3. Ensure llama-server is available (space-safe detection)
has_llama() {
  if command -v llama-server >/dev/null 2>&1; then
    return 0
  fi
  if [[ -x "$NALU_HOME/bin/llama-server" ]]; then
    return 0
  fi
  local _p
  for _p in "$NALU_HOME"/llama-cpp/*/llama-server; do
    [[ -x "$_p" ]] && return 0
  done
  if [[ -n "$LOCAL_CLI_SRC" ]]; then
    for _p in "$LOCAL_CLI_SRC"/../.llama-cpp-head/*/llama-server; do
      [[ -x "$_p" ]] && return 0
    done
  fi
  return 1
}

if [[ "$SKIP_LLAMA" -eq 0 ]] && ! has_llama; then
  echo "[..] llama-server not found; installing llama.cpp..."
  if [[ "$OS" == "Darwin" ]] && command -v brew >/dev/null 2>&1; then
    brew install llama.cpp || true
  elif command -v brew >/dev/null 2>&1; then
    brew install llama.cpp || true
  fi
  if ! has_llama; then
    echo "[..] Fetching latest official prebuilt llama.cpp release for $OS/$ARCH..."
    "$PY_BIN" - "$NALU_HOME/llama-cpp" "$OS" "$ARCH" <<'PY' || true
import json, os, pathlib, re, shutil, subprocess, sys, tarfile, tempfile, urllib.parse, urllib.request, zipfile

dest = pathlib.Path(sys.argv[1]).resolve()
os_name, arch = sys.argv[2], sys.argv[3]
dest.mkdir(parents=True, exist_ok=True)


def verify_github_https_url(url: str) -> str:
    if not url or any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in url):
        raise ValueError(f"Invalid download URL: {url!r}")
    p = urllib.parse.urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme != "https" or p.username or p.password:
        raise ValueError(f"Download URL must be HTTPS without credentials: {url!r}")
    if host != "github.com" and not host.endswith(".githubusercontent.com"):
        raise ValueError(f"Refused non-GitHub release host: {host!r}")
    return url


def safe_extract_zip(arch_file: pathlib.Path, target_dir: pathlib.Path) -> None:
    root = target_dir.resolve()
    with zipfile.ZipFile(arch_file) as zf:
        for zi in zf.infolist():
            mode = (zi.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue  # reject symlinks in zip
            name = zi.filename.replace("\\", "/")
            if name.startswith("/"):
                raise ValueError(f"Refused absolute zip entry: {zi.filename!r}")
            parts = pathlib.PurePosixPath(name).parts
            if not parts or ".." in parts:
                raise ValueError(f"Refused unsafe zip entry: {zi.filename!r}")
            out_path = (root / pathlib.Path(*parts)).resolve()
            if not out_path.is_relative_to(root):
                raise ValueError(f"Zip-slip blocked: {zi.filename!r}")
            if zi.is_dir():
                out_path.mkdir(parents=True, exist_ok=True)
            else:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(zi, "r") as src_fh, out_path.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)
                if mode and (mode & 0o111):
                    out_path.chmod(0o755)


def safe_extract_tar(arch_file: pathlib.Path, target_dir: pathlib.Path) -> None:
    root = target_dir.resolve()
    pending_symlinks: list[tuple[pathlib.Path, str]] = []
    with tarfile.open(arch_file) as tf:
        for m in tf.getmembers():
            if m.islnk():
                continue  # reject hardlinks
            if m.name.startswith("/") or "\\" in m.name:
                raise ValueError(f"Refused absolute tar entry: {m.name!r}")
            parts = pathlib.PurePosixPath(m.name).parts
            if not parts or ".." in parts:
                raise ValueError(f"Refused unsafe tar entry: {m.name!r}")
            out_path = (root / pathlib.Path(*parts)).resolve()
            if not out_path.is_relative_to(root):
                raise ValueError(f"Tar-slip blocked: {m.name!r}")
            if m.isdir():
                out_path.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                out_path.parent.mkdir(parents=True, exist_ok=True)
                src_fh = tf.extractfile(m)
                if src_fh is not None:
                    with src_fh, out_path.open("wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
                if m.mode & 0o111:
                    out_path.chmod(0o755)
            elif m.issym():
                # Allow only intra-archive relative shared-library symlinks (e.g. libllama.dylib -> libllama.0.dylib)
                if m.linkname.startswith("/") or "\\" in m.linkname:
                    continue
                link_target = (out_path.parent / m.linkname).resolve()
                if link_target.is_relative_to(root):
                    pending_symlinks.append((out_path, m.linkname))
    for link_path, link_target in pending_symlinks:
        link_path.parent.mkdir(parents=True, exist_ok=True)
        if not link_path.exists() and not link_path.is_symlink():
            os.symlink(link_target, link_path)


def detect_linux_cuda() -> tuple[int, int] | None:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        out = subprocess.run([smi], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", out)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return None


def wanted_patterns() -> list[str]:
    if os_name == "Darwin":
        return ["macos-arm64"] if arch == "arm64" else ["macos-x64"]
    if arch in ("x86_64", "amd64"):
        pats: list[str] = []
        cuda = detect_linux_cuda()
        if cuda:
            if cuda >= (13, 5):
                pats.append("ubuntu-cuda-13.5-x64")
            if cuda >= (12, 8):
                pats.append("ubuntu-cuda-12.8-x64")
        pats.append("ubuntu-x64")
        return pats
    pats = []
    cuda = detect_linux_cuda()
    if cuda and cuda >= (13, 5):
        pats.append("ubuntu-cuda-13.5-arm64")
    pats.append("ubuntu-arm64")
    return pats


req = urllib.request.Request(
    "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=15",
    headers={"User-Agent": "nalu-installer"},
)
releases = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
patterns = wanted_patterns()

chosen_rel = None
picked = None
picked_pat = ""
for rel in releases:
    if rel.get("draft"):
        continue
    assets = [
        a for a in (rel.get("assets") or [])
        if a["name"].startswith("llama-")
        and (a["name"].endswith(".tar.gz") or a["name"].endswith(".zip"))
    ]
    for pat in patterns:
        needle = f"-bin-{pat}."
        hit = next((a for a in assets if needle in a["name"].lower()), None)
        if hit:
            chosen_rel, picked, picked_pat = rel, hit, pat
            break
    if picked:
        break

if not picked or not chosen_rel:
    hint = "brew install llama.cpp" if os_name == "Darwin" else "build/install llama.cpp from https://github.com/ggml-org/llama.cpp/releases"
    print(f"[warn] No prebuilt llama.cpp archive matched {patterns}. Install manually: {hint}")
    raise SystemExit(0)

tag = str(chosen_rel.get("tag_name") or "").strip()
if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", tag) or ".." in tag:
    raise SystemExit(f"[warn] Refused unsafe release tag: {tag!r}")
out_dir = (dest / tag).resolve()
if not out_dir.is_relative_to(dest):
    raise SystemExit(f"[warn] Refused release path outside {dest}")
out_dir.mkdir(parents=True, exist_ok=True)


def download_and_extract(asset: dict, target_dir: pathlib.Path) -> None:
    url = verify_github_https_url(str(asset.get("browser_download_url") or ""))
    safe_name = pathlib.Path(str(asset.get("name") or "archive.tar.gz")).name
    with tempfile.TemporaryDirectory() as td:
        arch_file = pathlib.Path(td) / safe_name
        print(f"[..] Downloading {url}")
        dl_req = urllib.request.Request(url, headers={"User-Agent": "nalu-installer"})
        with urllib.request.urlopen(dl_req, timeout=180) as resp, arch_file.open("wb") as fh:
            verify_github_https_url(resp.geturl())
            while chunk := resp.read(1 << 16):
                fh.write(chunk)
        if arch_file.suffix == ".zip":
            safe_extract_zip(arch_file, target_dir)
        else:
            safe_extract_tar(arch_file, target_dir)


download_and_extract(picked, out_dir)

# For CUDA builds on Linux, also fetch matching cudart companion runtime archive if provided
if "cuda-" in picked_pat:
    cudart = next(
        (
            a for a in (chosen_rel.get("assets") or [])
            if a["name"].startswith("cudart-llama")
            and f"-bin-{picked_pat}." in a["name"].lower()
            and (a["name"].endswith(".tar.gz") or a["name"].endswith(".zip"))
        ),
        None,
    )
    if cudart:
        download_and_extract(cudart, out_dir)

# Flatten nested directory (e.g. llama-b13895/ or build/bin/) into out_dir so llama-server sits at out_dir/llama-server
for srv in out_dir.rglob("llama-server"):
    if not srv.is_file():
        continue
    srv.chmod(0o755)
    if srv.parent != out_dir:
        for item in list(srv.parent.iterdir()):
            target = out_dir / item.name
            if not target.exists() and not target.is_symlink():
                shutil.move(str(item), str(target))
    print(f"[ok] Installed llama-server ({picked_pat}) -> {out_dir / 'llama-server'}")
    break
PY
  fi
elif [[ "$SKIP_LLAMA" -eq 1 ]]; then
  echo "[ok] Skipping llama-server install (--skip-llama)."
else
  echo "[ok] llama-server already present."
fi

# 4. Ensure BIN_DIR is on PATH in shell profile (skip for --no-path-edit or temp test prefixes)
if [[ "$NO_PATH_EDIT" -eq 0 \
   && "$BIN_DIR" != /tmp/* \
   && "$BIN_DIR" != /private/tmp/* \
   && "$BIN_DIR" != /var/folders/* \
   && "$BIN_DIR" != /private/var/folders/* ]]; then
  case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
      case "${SHELL:-}" in
        */zsh) PROFILE="$HOME/.zshrc" ;;
        */bash)
          if [[ "$OS" == "Darwin" && -f "$HOME/.bash_profile" ]]; then
            PROFILE="$HOME/.bash_profile"
          else
            PROFILE="$HOME/.bashrc"
          fi
          ;;
        *)
          if [[ "$OS" == "Darwin" ]]; then
            PROFILE="$HOME/.zshrc"
          else
            PROFILE="$HOME/.profile"
          fi
          ;;
      esac
      if [[ ! -f "$PROFILE" ]] || ! grep -Fq "$BIN_DIR" "$PROFILE" 2>/dev/null; then
        ESCAPED_BIN="${BIN_DIR//\\/\\\\}"
        ESCAPED_BIN="${ESCAPED_BIN//\"/\\\"}"
        ESCAPED_BIN="${ESCAPED_BIN//\$/\\\$}"
        ESCAPED_BIN="${ESCAPED_BIN//\`/\\\`}"
        printf '\n# Nalu CLI\nexport PATH="%s:$PATH"\n' "$ESCAPED_BIN" >> "$PROFILE"
        echo "[ok] Added $BIN_DIR to PATH in $PROFILE"
      fi
      ;;
  esac
fi

# 5. Optional starter model download
if [[ -n "$DOWNLOAD_MODEL" ]]; then
  echo "[..] Downloading starter model(s): $DOWNLOAD_MODEL"
  "$BIN_DIR/nalu" model download "$DOWNLOAD_MODEL"
fi

echo ""
echo "================================================================"
if [[ "$UPDATE_MODE" -eq 1 ]]; then
  echo "  Nalu CLI updated! Models, memory, stores & settings preserved."
else
  echo "  Nalu CLI is ready!"
fi
echo "================================================================"
echo "  Open Nalu (Nalu primary solo up front):   nalu"
echo "  Tie 1 or multiple obliterated models:     /model"
echo "  Pick execution harness (Codex/Claude):    /harness"
echo "  Check version / update anytime:           nalu version  |  nalu update"
echo "  Health check:                             nalu doctor"
echo ""
"$BIN_DIR/nalu" --version || true
