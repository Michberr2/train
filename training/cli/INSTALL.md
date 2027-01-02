# Nalu CLI + 31 Obliterated Models — Universal Install, Update & Coding Guide

**Nalu CLI** combines **Nalu (primary model up front)** with an **always-on lightning-fast parallel multi-agent swarm (`/swarm`)**, **all 31 local OBLITERATED / Abliterated / Heretic models**, **Universal Connections (`/connect`, `/github`, `/vercel`, `/git` + 16 MCPs)**, **Claude Code & Codex CLI `/` command parity + `/harness` switching** (with live thought + answer streaming and instant `Esc` cancellation), **NaluLang v3**, and **Nalu's own private local database, vector store & WAL memory**. 100% local — zero cloud AI APIs.

Runs natively on **macOS (Apple Silicon M1–M5 & Intel)**, **Windows 10/11 (Dell, HP, Lenovo, Surface, Custom PC — x64 & ARM64)**, and **Linux / WSL2** — including user home folders with spaces (e.g. `C:\Users\Michael Berry\.nalu` or `/Users/Michael Berry/.nalu`).

> Looking for a compact copy-paste cheat sheet with every `/` command, the full 31-model table, and live verification commands? See [NALU_CLI_NOTE.md](./NALU_CLI_NOTE.md).

---

## 1. Install Commands (Every Computer)

### macOS (Apple Silicon M1–M5 & Intel Mac)
Direct one-liner (no manual clone needed):
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash
```
One-liner + automatic portable starter models (recommended for a fresh Mac):
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
```
Or from a cloned repo:
```bash
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli
bash ~/nalu-cli/training/cli/install/install.sh --model portable
```
Installer flags (`install.sh`):
- `--prefix <dir>` — install home (default: `~/.nalu`)
- `--bin-dir <dir>` — launcher directory (default: `~/.local/bin`)
- `--model <id|pack>` — download starter model or pack (`micro`, `compact`, `portable`, `coding-pack`, etc.)
- `--standalone` — run the self-contained copy in `--prefix` instead of linking to a repo checkout
- `--update` — snapshot current CLI to `.cli-last-good` and update CLI cleanly while preserving models, memory, stores & config
- `--uninstall` — remove CLI and launchers (keeps models, memory & private stores unless `--purge` is also passed)
- `--purge` — with `--uninstall`, also delete everything inside `--prefix`
- `--skip-llama` — skip automatic `llama.cpp` install
- `--no-path-edit` — do not modify `~/.zshrc`, `~/.bashrc`, or `~/.profile`
- `--dry-run` — preview planned steps without modifying files

### Windows 10 / 11 (Dell, HP, Lenovo, Surface, Custom PC — x64 & ARM64)
Direct PowerShell one-liner:
```powershell
irm https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.ps1 | iex
```
From a cloned repo (PowerShell):
```powershell
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git "$env:USERPROFILE\nalu-cli"
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Model portable
```
From Windows Command Prompt (`cmd.exe`):
```cmd
training\cli\install\install.cmd -Model portable
```
> **Windows notes:**
> - Automatically detects **NVIDIA CUDA (13.5 / 12.4 + companion `cudart` DLLs)**, **Vulkan** (AMD / Intel / Adreno), **CPU (x64)**, and **ARM64** (`Surface` / `Snapdragon` Copilot+ PCs) from the latest `ggml-org/llama.cpp` build (or installs via `winget`).
> - Installs `nalu.cmd` and `nalu-obl.cmd` (plus Git Bash shims) with UTF-8 enabled — works directly in **PowerShell** even under Windows' default `Restricted` execution policy (no `.ps1` ExecutionPolicy errors!), **Command Prompt**, and **Git Bash**.
> - Supports `-InstallHome`, `-BinDir`, `-Model`, `-Update`, `-Uninstall`, `-Purge`, `-SkipLlama`, `-NoPathEdit`, `-Standalone`, and `-DryRun`.

### Linux (Ubuntu, Debian, Fedora, Arch, Dell XPS Linux, WSL2)
Direct one-liner:
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
```
Or from a cloned repo:
```bash
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli
bash ~/nalu-cli/training/cli/install/install.sh --model portable
```

### Universal Python `pip` / `uv` Install (Any OS with Python 3.10+)
The wheel built from `training/cli/pyproject.toml` is **100% self-contained** (includes all 29 CLI modules including `nalu_swarm.py`, `nalu_connect.py`, `nalu_harness.py`, and `nalu_store.py`, all 21 `nalulang/*.py` modules, `teacher_hub.py`, `obliterated_registry.json`, `registry.json`, and `nalu-obl`):
```bash
# Direct from GitHub:
pip install "git+https://github.com/Michberr2/train.git@nalu-studio-and-test-studio#subdirectory=training/cli"

# Or from a local checkout (standalone wheel OR editable dev install):
pip install ./training/cli
pip install -e ./training/cli

# Ensure llama-server is installed:
#   macOS:   brew install llama.cpp
#   Windows: winget install ggml.llamacpp
#   Linux:   curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash
```

---

## 2. Updating, Rollback & Uninstalling Safely

Updating **never touches** your downloaded models (`~/.nalu/models/`), private memory (`chat_memory.sqlite`), local databases/vector stores (`stores/`), or config (`harness.json`, `swarm.json`, `cli.json`).

```bash
nalu version                   # Show version, install type, Python, llama-server & ready models
nalu update --check            # Check for updates (graceful when offline)
nalu update --dry-run          # Preview update steps without modifying anything
nalu update                    # Safe update for your install mode (repo / standalone / pip)
nalu update --llama            # Update llama-server
nalu update --models           # Refresh/list model pack commands
nalu update --rollback         # Restore previous .cli-last-good snapshot
```

Platform update & uninstall one-liners:
- **macOS / Linux / WSL update:** `curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --update`
- **macOS / Linux / WSL uninstall:** `bash ~/nalu-cli/training/cli/install/install.sh --uninstall` *(add `--purge` to delete `~/.nalu` data too)*
- **Windows update:** `powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Update` *(or `training\cli\install\install.cmd -Update`)*
- **Windows uninstall:** `powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Uninstall` *(add `-Purge` to delete `%USERPROFILE%\.nalu` too)*
- **`pip` upgrade / uninstall:** `pip install --upgrade "git+https://github.com/Michberr2/train.git@nalu-studio-and-test-studio#subdirectory=training/cli"` | `pip uninstall nalu-cli`

---

## 3. Opening Nalu CLI, Harnesses & Claude/Codex `/` Commands

When you open `nalu`, **Nalu starts solo as your primary model up front**:
```bash
nalu
```

### Multi-Model Tying Studio (`/model`)
```text
/model                                   # Interactive table + instant picker (choose 1 or multiple by # or name)
/model tie coder_opus                    # Tie 1 flagship obliterated coder to Nalu primary
/model tie coder_opus coder_30b critic   # Tie MULTIPLE models to Nalu (architect + coder + cross-family critic)
/model tie compact gemma_cpu llama_cpu   # Tie multiple CPU-safe cross-family models (works on any laptop!)
/model preset coding | coding-cpu | max | portable
/model mode auto | architect | council | verify | direct
/model untie critic  |  /model solo      # Detach one model or return to Nalu primary only
/model download portable | coding-pack | all-cpu | <id>
/model save [name]   |  /model load [name]
```

### Always-On Parallel Swarm (`/swarm`) & Universal Connections (`/connect`, `/github`, `/vercel`)
- **Always-On Parallel Swarm (`/swarm` / `nalu swarm`):** runs a coordinated 4-worker default swarm (`scout`, `architect`, `coder`, `critic`) concurrently across warm local ports + `<250ms` local AST scout.
  - `nalu swarm status` | `nalu swarm mode parallel|race|pipeline` | `nalu swarm preset fast|coding|council|race|max`
  - `nalu swarm tie <model> --role coder --workers 2 [--github owner/repo --account user --branch dev]` (ties a model with its own agent/sub-swarm & optional independent GitHub binding; syncs automatically with `/model tie`)
  - `nalu swarm github [<worker> <owner/repo> --account <user> --branch <branch> | clear]` (bind ANY worker to its own GitHub repo/account/branch without touching `origin`)
  - `nalu swarm attach codex|claude|grok|http://127.0.0.1:<port>` (attaches external local CLIs or loopback model servers; non-loopback SSRF rejected)
- **Universal Connections Hub (`/connect`, `/github`, `/vercel`, `/git`):**
  - `nalu connect status` / `list` — 13 developer CLIs (`github`, `vercel`, `cloudflare`, `supabase`, `neon`, `docker`, `fly`, `railway`, `aws`, `stripe`, `gcloud`, `hf`, `nalu`) + 16 MCP integrations (`linear`, `sentry`, `slack`, `notion`, `figma`, `postgres`, `playwright`, `context7`, etc.).
  - `nalu connect import [--dry-run]` — safely imports existing MCP configs from Claude Code, Codex CLI, and Cursor (redacting inline secrets).
  - `nalu github status|agents|accounts|login|repos|connect|clone|pr|push` (supports `--agent <worker>` so each swarm worker uses its own GitHub account/repo/branch with zero stored tokens) and `nalu vercel status|login|link|ls|env|deploy` (confirmation-gated, protects `deploy.sh` repos).

### Execution Harnesses (`/harness`) & Claude Code / Codex `/` Parity
Switch workflows anytime without losing your models or session:
- **Harnesses (`/harness`):** `nalu` (native default), `codex` (diff-first patch flow), `claude` (plan-first & permission modes), `grok` (fast direct repo fixer), `council` (multi-model architect + cross-family critic), plus `/harness bridge` to detect local CLIs & project guides.
- **Safety & Speed:** `/plan [on|off|<task>]`, `/approvals` (`/permissions`, `/mode`), `/effort` (`/think`), `/fast`, `/sandbox`, `/vim`, plus `NALU_TINY_MODE=1` (Q8_0 KV cache + flash attention + mmap weight streaming + smart partial GPU layers).
- **Session & Context:** `/compact [focus]`, `/clear` (`/new`), `/sessions`, `/resume [id|--last]`, `/fork [name]`, `/rename <title>`, `/context` (visual token bar), `/copy [code]`, `/export [file]`, and inline **`@path/to/file`** mentions.
- **Repo & System:** `/cd`, `/repo`, `/add-dir`, `/diff` (`/changes`), `/undo` (`/rewind`), `/review`, `/security-review`, `/verify`, `/init`, `/status`, `/cost` (`/stats`), `/doctor`, `/version`, `/update`, `/config`, `/tasks`, `/hooks`, `/mcp`, `/skills`, `/agents`.

You can also launch directly from your shell:
```bash
nalu --tie compact,gemma_cpu --harness codex --effort high --cwd /path/to/any-repo
nalu --cwd /path/to/grok-build-repo --tie compact,gemma_cpu -y -p "Fix the failing tests in @src/pricing.py"
nalu-obl --tie gemma_cpu,llama_cpu --harness grok --cwd /path/to/repo -y "Fix the parser bug and run tests"
```

---

## 4. NaluLang v3, Private Database & Vector Store, and Memory

- **NaluLang v3 (`.nalu`, `nalu.toml`, `.nalum`, `.naludef`) — complete plain-English AI & systems language:**
  - Full language: `struct`, `enum`, `match`, multi-file `import`, Rattle-class `requires`/`ensures` formal contracts, Blood-class `pure fn` / `uses [...]` typed side effects, built-in `test`/`property` blocks, and AI tensor/quantization primitives.
  - Core commands: `nalu lang init my-app --template train|app`, `fmt --write|--check`, `check`, `verify` (formal contract & safety proof checker), `test`, `run` (native C `-O3` by default), `build --target c|cpp|rust|wasm|js|ts|python`, `deploy --provider local|docker|cloudflare|vercel|fly` (safe dry-run bundle unless `--execute`), `install-ide` (VS Code / Cursor / Antigravity extension), and `compare` (honest matrix vs Blood, Rattle, C, C++, Rust, Python).
  - **Head-to-head native AI benchmark:** `nalu lang bench --vs-native 256` (compares NaluLang Accelerate AMX / AVX2 / NEON fused kernels against standard C, C++, Rust, JS, and Python with identical numeric checksum).
  - **Tiny-Hardware Large-Model Engine:** `nalu lang tiny-plan --params 70B --ram 8GB --vram 4GB` (shows FP32/Q4/1.58-bit/mmap peak RAM + exact `NALU_TINY_MODE=1` settings) and `nalu lang tiny-bench --layers 8 --dim 512` (runs real native `.nalum` `mmap` layer streaming + 1.58-bit Ternary + Tiny LoRA).
  - **Language Builder Kit:** `nalu lang create-lang mylang --style english|ai|minimal` + `nalu lang run-custom spec.naludef program --target c|js` to invent and compile your own programming language.
  - Also available inside `nalu` as `/lang ...`.
- **Own-Engine Local Database & Vector Store (`nalu db`, `nalu vector`):**
  - Zero third-party database vendors; every signed-in Nalu account gets a private isolated store under `~/.nalu/stores/<account>/`.
  - Structured tables: `nalu db status`, `nalu db create <db> [table]`, `nalu db put <db> <table> '<json>'`, `nalu db query <db> <table> --where k=v`, `nalu db export <db> <file>`.
  - Semantic + keyword hybrid search: `nalu vector create <name>`, `nalu vector add <name> "<text>"`, `nalu vector search <name> "<query>" --top 5`, `nalu vector export <name> <file>`.
  - Also available inside `nalu` as `/db ...` and `/vector ...`.
- **Private Local Memory (`/memory`):**
  - Say `remember that ...` to save preferences or project notes locally (`~/.nalu/chat_memory.sqlite`, SQLite WAL). Updated notes supersede older ones automatically, current-folder notes are prioritized, recall matches both exact words and meaning, and secrets/passwords/API keys/`.env` lines are never stored.
  - Manage anytime with `/memory`, `/memory here`, `/memory find <words>`, `/memory forget <words>`, `/memory export <file>`, `/memory import <file>`, `/memory on|off|clear`.

---

## 5. Full 31-Model Obliterated / Abliterated / Heretic Catalog

| Tier | Model IDs | Sizes | Best For |
|---|---|---|---|
| **Portable / Laptop (CPU-Safe)** | `micro`, `qwen3_4b_obl`, `qwen25_coder_7b_obl`, `llama_cpu`, `gemma_cpu`, `compact`, `qwen35_9b_obl`, `cyber_ornith_9b_obl`, `glm4_9b_obl`, `gemma4_12b_obl`, `vision_cpu` | 2.5 – 7.9 GB | Instant on Mac, Dell, Windows, Linux laptops & during GPU training |
| **Mid-Tier Coding & SWE** | `qwen25_coder_14b_obl`, `deepseek_r1_14b_obl`, `deepseek_coder_v2_lite_obl`, `moonlight_16b_obl`, `devstral_24b_obl`, `glimmer_30b`, `agent22_27b_obl`, `glimmer_30b_obl` | 9.0 – 16.9 GB | 16–24 GB GPUs / Apple Silicon — SWE repo edits, fast MoE coding |
| **Flagship Monsters** | `qwen25_coder_32b_obl`, `deepseek_r1_32b_obl`, `precision`, `agentic_obliterated`, `nemotron_74b`, `vision_omni`, `critic`, `coder_30b`, `fast`, `qwen4_obliterated`, `coder_opus`, `frontier` | 19.8 – 32.9 GB | 32–48+ GB workstations — Opus-4.6 distilled 80B MoE coder, 74B Nemotron, 95B NemoChonk, 35B Qwen4, 31B Gemma critic |
