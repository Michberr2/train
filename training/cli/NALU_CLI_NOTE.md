# Nalu CLI + 31 Obliterated Models — Quick Copy-Paste Note

> **Nalu** runs an **always-on lightning-fast parallel multi-agent swarm** (`/swarm`), streams **live thoughts, agent steps & answers** (press **`Esc`** anytime to cancel!), lets you tie **1 or multiple local OBLITERATED / Abliterated / Heretic models** (with their own agents & sub-swarms!) in `/model` & `/swarm`, connects **GitHub, Vercel & every Claude/Codex CLI + MCP integration** (`/connect`, `/github`, `/vercel`), gives you **complete Claude Code + Codex CLI `/` command parity & `/harness` switching**, ships **NaluLang v3**, and includes Nalu's own private local database, vector store, and WAL memory. 100% local — zero cloud AI APIs.

---

## 1. Download & Install (Every Computer)

### macOS (Apple Silicon M1–M5 & Intel Mac)
**One-line install (no manual clone needed):**
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash
```
**One-line install + automatic portable starter models (recommended for a fresh Mac):**
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
```
**Or from a cloned repo:**
```bash
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli && bash ~/nalu-cli/training/cli/install/install.sh --model portable
```

### Windows 10 / 11 (Dell, HP, Lenovo, Surface, Custom PC — x64 & ARM64)
*(Installs `nalu.cmd` & `nalu-obl.cmd` + auto-detects NVIDIA CUDA 13.5/12.4 + `cudart` DLLs, Vulkan, CPU, or ARM64. Works in PowerShell even under default `Restricted` execution policy, Command Prompt, and Git Bash.)*

**PowerShell one-liner (no manual clone needed):**
```powershell
irm https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.ps1 | iex
```
**PowerShell from cloned repo (with starter laptop models):**
```powershell
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git "$env:USERPROFILE\nalu-cli"; powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Model portable
```
**Windows Command Prompt (`cmd.exe`):**
```cmd
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git "%USERPROFILE%\nalu-cli" && "%USERPROFILE%\nalu-cli\training\cli\install\install.cmd" -Model portable
```

### Linux & WSL2 (Ubuntu, Debian, Fedora, Arch, Dell XPS Linux, Servers)
**One-line install:**
```bash
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --model portable
```
**Or from cloned repo:**
```bash
git clone -b nalu-studio-and-test-studio https://github.com/Michberr2/train.git ~/nalu-cli && bash ~/nalu-cli/training/cli/install/install.sh --model portable
```

### Universal Python `pip` / `uv` Install (Any OS with Python 3.10+)
**Direct from GitHub (bundles CLI + Always-On Swarm + Connections Hub + Harness Picker + NaluLang v3 + Local Vector/DB + `teacher_hub` + 31-model registry + `nalu-obl`):**
```bash
pip install "git+https://github.com/Michberr2/train.git@nalu-studio-and-test-studio#subdirectory=training/cli"
```
**From local repo checkout (wheel or editable):**
```bash
pip install ./training/cli          # self-contained wheel (all 29 CLI modules + 21 nalulang v3 modules + registry + nalu-obl)
pip install -e ./training/cli       # editable dev install inside cloned repo
```
> **Ensure `llama-server` is installed when using `pip`:**
> - **macOS:** `brew install llama.cpp`
> - **Windows:** `winget install ggml.llamacpp`
> - **Linux / WSL:** `curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash`

---

## 2. Updating, Upgrading, Rollback & Uninstall

All updates strictly preserve your downloaded models (`~/.nalu/models/`), private memory (`chat_memory.sqlite`), local databases/vector stores (`stores/`), and settings (`harness.json`, `swarm.json`, `cli.json`).

### Built-in CLI Update Commands (Any OS)
```bash
nalu version                   # Show version, install type (repo/standalone/pip), Python, llama-server & ready models
nalu update --check            # Check if a newer release is available (safe offline)
nalu update --dry-run          # Preview exact update steps without changing anything
nalu update                    # Auto-detects install type (git pull --ff-only / installer --update / pip --upgrade)
nalu update --llama            # Update llama-server (brew / winget / GitHub release)
nalu update --models           # Show starter & coding model pack download/refresh commands
nalu update --rollback         # Safely restore the previous working CLI snapshot (.cli-last-good)
```
*(Inside a running `nalu` session, run `/version` or `/update`.)*

### Platform Installer Update & Uninstall Commands
**macOS & Linux / WSL:**
```bash
# Update standalone install (saves rollback snapshot first, preserves models/memory/stores):
curl -fsSL https://raw.githubusercontent.com/Michberr2/train/nalu-studio-and-test-studio/training/cli/install/install.sh | bash -s -- --update

# Uninstall CLI & launchers (KEEPS your models, memory, and private stores safe):
bash ~/nalu-cli/training/cli/install/install.sh --uninstall

# Full wipe (also deletes ~/.nalu models, memory, stores & config):
bash ~/nalu-cli/training/cli/install/install.sh --uninstall --purge
```
**Windows PowerShell / CMD:**
```powershell
# Update standalone install (preserves models, memory, stores & settings):
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Update
# Or from CMD:
training\cli\install\install.cmd -Update

# Uninstall CLI & launchers (KEEPS your models, memory, and stores):
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Uninstall
# Full wipe (also deletes %USERPROFILE%\.nalu):
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\nalu-cli\training\cli\install\install.ps1" -Uninstall -Purge
```
**Python `pip`:**
```bash
pip install --upgrade "git+https://github.com/Michberr2/train.git@nalu-studio-and-test-studio#subdirectory=training/cli"
pip uninstall nalu-cli
```

---

## 3. Open `nalu`, Tie Models in `/model`, Use Presets & Download

### Open Nalu (always starts on Nalu Primary solo up front)
```bash
nalu
```

### Inside `nalu` — `/model` Studio Commands
```text
/model                                   # Open 31-model table + interactive picker (type numbers or IDs!)
/model tie coder_opus                    # Tie 1 flagship obliterated coder to Nalu primary
/model tie coder_opus coder_30b critic   # Tie MULTIPLE models (architect + coder + cross-family critic)
/model tie compact gemma_cpu llama_cpu   # Tie multiple CPU-safe cross-family models (any laptop!)
/model tie 1,2,7                         # Tie by catalog numbers (spaces, commas, or `+` all work)
/model untie critic                      # Detach one tied model
/model solo                              # Reset back to Nalu primary ONLY
```

### Instant Presets & Fusion Modes
```text
/model preset coding        # Flagship coding stack (coder_opus + coder_30b + critic/devstral)
/model preset coding-cpu    # Laptop / CPU-safe coding + review stack (compact + gemma_cpu + llama_cpu)
/model preset max           # Maximum 4-model cross-family council (Opus + Nemotron 74B + Qwen4 + Critic)
/model preset portable      # Ultra-lightweight 2.5–5.4 GB laptop stack (8–16 GB RAM)
/model preset council-cpu   # Cross-family CPU-safe council
/model preset research      # Deep math/systems stack (NemoChonk 95B + Nemotron 74B + Critic)
/model preset vision        # Multimodal UI screenshot audit + coding stack

/model mode auto            # Adaptive fusion (default — smart coding blueprint + review, skips trivial greetings)
/model mode architect       # Tied coding specialist plans first, Nalu builds & synthesizes
/model mode council         # All tied models collaborate sequentially, Nalu synthesizes best answer
/model mode verify          # Nalu drafts, tied critic hunts bugs, Nalu auto-repairs
/model mode direct          # Pass through straight to primary

/model save coding          # Save your custom tied stack
/model load coding          # Reload your saved stack anytime
/model verbose              # Toggle showing raw tied-specialist notes
```

### Download Any of the 31 Obliterated Models (or Starter Packs)
```bash
nalu model download portable          # 5 compact laptop models (micro, qwen25_coder_7b_obl, compact, gemma_cpu, llama_cpu)
nalu model download coding-pack       # Top SWE coding models (compact, coder7b, devstral24b, coder30b, coder_opus, agentic)
nalu model download all-cpu           # All CPU-safe obliterated models
nalu model download obliterated-top   # Flagship multimodal + SWE heavyweights
nalu model download devstral_24b_obl  # Any single model by ID, alias, or number (e.g. `devstral`, `coder32b`, `17`)
```

### Launch Directly With Tied Models, Swarm Modes, Harnesses, or Tiny-RAM Mode
```bash
nalu --tie compact,gemma_cpu
nalu --swarm-mode race --tie compact,gemma_cpu                 # Race models in parallel — streams first clean winner in ms!
nalu --tie-swarm compact:coder:2 --tie-swarm gemma_cpu:critic:1 --cwd /path/to/repo
nalu --harness codex --effort high --cwd /path/to/repo
nalu --harness claude --plan --cwd /path/to/repo -p "Design a safe migration plan for auth"
nalu --tie compact,gemma_cpu --fast -p "Quick summary of this function"
NALU_TINY_MODE=1 nalu                 # Enables Q8_0 KV cache + flash attention + mmap weight streaming + smart partial GPU layers for tiny RAM/VRAM
```

---

## 4. Always-On Parallel Swarm (`/swarm`) & Universal Connections (`/connect`, `/github`, `/vercel`)

### Always-On Lightning-Fast Swarm (`/swarm` or `nalu swarm`)
Nalu never works as a single slow lone agent — by default a coordinated **4-worker parallel swarm** (`scout`, `architect`, `coder`, `critic`) runs concurrently across multi-port warm local servers (`:18099`, `:18117`, `:18125`, `:18126`) + a `<250ms` local AST repo scout. Every `/model tie` stays automatically synced with `/swarm`.
```bash
nalu swarm status                                     # Show active swarm workers, mode & warm ports
nalu swarm mode parallel                              # Fan workers out concurrently (default)
nalu swarm mode race                                  # Race workers in parallel & return the first clean winner in ms!
nalu swarm mode pipeline                              # Staged scout -> architect -> coder -> critic
nalu swarm tie compact --role coder --workers 2       # Tie a model WITH a 2-worker coding sub-swarm!
nalu swarm tie gemma_cpu --role critic --github alice/reviews --account alice  # Tie a model + its OWN GitHub!
nalu swarm untie gemma_cpu                            # Detach a worker/sub-swarm
nalu swarm attach codex --role reviewer --github org/repo --account bob        # Attach external CLI + its own GitHub
nalu swarm attach http://127.0.0.1:8090 --role coder  # Attach any local loopback OpenAI server (SSRF-guarded!)
nalu swarm github                                     # List every worker & its bound GitHub (repo/account/branch)
nalu swarm github coder alice/app --account alice --branch dev  # Bind any worker to its own GitHub independently
nalu swarm github coder clear                         # Clear only that worker's GitHub binding
nalu swarm preset coding                              # Presets: fast | coding | council | race | max
nalu swarm scout                                      # Run instant local AST repo & dead-code scout (<250ms)
nalu swarm reset                                      # Restore default always-on 4-worker swarm
```
*(Inside `nalu`, run any of these with `/swarm ...`!)*

### Universal Connections Hub (`/connect`, `/github`, `/vercel`, `/git`)
Connect **13 developer CLIs** (`github`, `vercel`, `cloudflare`, `supabase`, `neon`, `docker`, `fly`, `railway`, `aws`, `stripe`, `gcloud`, `hf`, `nalu`) and **16 MCP integrations** (`github`, `vercel`, `cloudflare`, `linear`, `sentry`, `slack`, `notion`, `figma`, `supabase`, `neon`, `stripe`, `postgres`, `filesystem`, `playwright`, `context7`, `fetch`) — or import your existing Claude Code, Codex CLI, and Cursor MCPs in one command (with automatic secret redaction!).
```bash
# Unified Connections Dashboard & MCP Import:
nalu connect status                                   # Live status of all 13 CLI providers + configured MCP servers
nalu connect list                                     # List all 13 CLI providers & 16 ready-to-connect MCP integrations
nalu connect import --dry-run                         # Preview importing MCPs from Claude Code, Codex CLI & Cursor
nalu connect import                                   # Import external MCPs into ~/.nalu/mcp.json (redacts inline secrets!)
nalu connect add-mcp linear                           # Add any built-in MCP connector cleanly (or custom URL/command)
nalu connect remove-mcp linear                        # Disconnect an MCP server

# GitHub Repo Connection (`/github` & `/git` — including independent per-agent GitHubs!):
nalu github status                                    # Check gh login, git origin, branch, dirty files & open PRs
nalu github agents  |  nalu github accounts           # List every agent's bound GitHub & all signed-in gh accounts
nalu github login [--agent coder --account alice]     # Sign in via `gh auth login` (optionally bind account to an agent)
nalu github repos [--agent coder]                     # List GitHub repos (folder default or agent's own account)
nalu github connect owner/repo                        # Safely link current folder to GitHub `origin`
nalu github connect alice/app --agent coder --account alice --branch dev  # Bind an agent without touching `origin`!
nalu github clone owner/repo                          # Clone a GitHub repo & switch right into it
nalu github pr list [--agent coder]                   # List, view, or create PRs (confirmation-gated, scopes to agent)
nalu github push [--agent coder]                      # Safe confirmation-gated push (never force-pushes; zero stored tokens)
# Inside nalu: /git status | /git diff | /git log | /git commit "msg" | /git push

# Vercel Connection (`/vercel` — protects release repos automatically!):
nalu vercel status                                    # Check `vercel whoami` & linked project info
nalu vercel login  |  nalu vercel link                # Sign in or link current folder to a Vercel project
nalu vercel ls     |  nalu vercel env                 # List deployments or environment variables
nalu vercel deploy                                    # Confirmation-gated (automatically blocks direct prod on deploy.sh repos!)
```
*(Inside `nalu`, use `/connect ...`, `/github ...`, `/vercel ...`, and `/git ...`.)*

---

## 5. Complete Claude Code & Codex `/` Commands + `/harness` Picker

All `/` commands work seamlessly for **both Nalu solo AND all 31 tied obliterated models** (and inline **`@path/to/file`** mentions automatically load referenced files safely into context!).

### Execution Harnesses (`/harness` or `nalu harness`)
| Harness | Style | Best For |
|---|---|---|
| `nalu` | **Nalu Native** (default) | Balanced direct edit, auto-test, diff review & plain English |
| `codex` | **Codex Style** | Diff-first patch flow, `suggest`/`auto-edit`/`full-auto` approvals, sandboxed commands |
| `claude` | **Claude Code Style** | Plan-first option, `default`/`acceptEdits`/`plan`/`bypassPermissions`, effort levels |
| `grok` | **Grok Build Style** | Fast direct repo fixer, minimal chatter, immediate edit + test loop |
| `council` | **Obliterated Council** | Multi-model architect + coder + cross-family adversarial critic on every edit |

```text
/harness                         # Show active harness & all 5 built-in harnesses
/harness codex                   # Switch to Codex style (or: nalu, claude, grok, council)
/harness bridge                  # Detect installed claude/codex/grok CLIs & project guide files locally
```

### Full Plain-English `/` Command Reference
```text
# Harnesses, Swarm, Models & Speed
/swarm [status|tie|attach|mode]  # Always-on parallel swarm (tie models/sub-swarms, attach CLIs, race/parallel)
/harness [name|list|bridge]      # Switch execution harness (nalu | codex | claude | grok | council)
/model [tie|untie|solo|preset]   # Tie 1 or many obliterated models to Nalu primary (syncs with /swarm)
/plan [on|off|<task>]            # Read-only Plan Mode (analyzes & plans with zero file edits)
/approvals [mode]                # ask/suggest | auto-edit/acceptEdits | full-auto/yolo | read-only/plan
/permissions [mode]  |  /mode    # Same approval posture switcher (Claude/Codex aliases supported)
/effort [low|medium|high|max]    # Reasoning depth & step budget (alias: /think)
/fast [on|off]                   # Toggle instant low-latency primary mode

# Connections (GitHub, Vercel, Cloud CLIs & MCPs)
/connect [status|list|import]    # All 13 developer CLIs + 16 MCP connectors + Claude/Codex/Cursor import
/github [status|login|repos|pr]  # Connect/clone GitHub repos, PRs & safe confirmation-gated push
/vercel [status|login|link|ls]   # Vercel status, project link, deployments, env & guarded deploy
/git [status|diff|log|commit]    # Quick git status, diff, log, confirmation-gated commit & push

# Conversations, Context & Export
/compact [focus]                 # Lossless context compression (optional focus topic, e.g. /compact auth bug)
/clear  |  /new                  # Start a fresh conversation cleanly
/sessions  |  /resume [id|--last]# List & resume earlier conversations
/fork [name]                     # Branch the current talk into a new saved session
/rename <title>                  # Give the current session a memorable name
/context                         # Visual context-window usage bar & token breakdown
/copy [code]                     # Copy last reply (or last code block) to system clipboard
/export [file]                   # Export full conversation to Markdown or JSON

# Repo Editing, Diffs, Review & Safety
/cd <path>  |  /repo <path>      # Switch active repository/folder anywhere on disk
/add-dir <path|list|remove>      # Add extra readable/editable folders to your workspace
/diff  |  /changes               # Codex/Claude-style numbered diffs + Changes Summary Card
/undo  |  /rewind [all|last|N]   # Undo edits (including restoring Trash-deleted files!)
/review [target]                 # Local 4-lens + tied cross-family code review
/security-review                 # Deterministic + AI defensive security review
/verify [target]                 # Syntax checks across languages + security + tests
/init                            # Generate a clean NALU.md guide (reads CLAUDE.md/AGENTS.md/GROK.md)
/sandbox [on|off]                # Enforce strict workspace folder containment
/vim [on|off]                    # Toggle vim-style input mode

# System, Stats, Extensions & Tools
/status                          # Active harness, models, approvals, effort, RAM/GPU, port/ctx, folder & branch
/cost  |  /stats                 # Live local usage stats (turns, tokens, speed, $0.00 local)
/doctor                          # Full checkup (Python, llama-server, RAM/GPU, models, compilers, store)
/version  |  /update             # Show version or safely update/rollback Nalu CLI
/config [get|set|reset]          # View or change persistent plain-English settings
/tasks  |  /bg                   # Inspect running local model servers & background tasks
/hooks                           # Manage pre_edit, post_edit, pre_run, post_run hooks
/mcp  |  /skills  |  /agents     # Inspect local MCP servers, skills (.nalu/.claude/.agents) & agents
/help  |  /?  |  /quit  |  /exit # Grouped help or exit cleanly
```
*(Useful CLI aliases too: `nalu exec "fix bug"` == `nalu -p "fix bug"`, `nalu harness codex`, `nalu fork my-branch`, `nalu init`, `nalu cost`, `nalu review`.)*

---

## 6. Edit Any Repo Anywhere & Inspect Codex/Claude-Style Diffs

Nalu edits **any git or non-git repository anywhere on disk** (including nested `src/` plain folders) and automatically reads **`GROK.md`**, **`AGENTS.md`**, **`CLAUDE.md`**, **`NALU.md`**, and **`.cursorrules`**. Every edit prints **line-numbered unified diffs**, verifies syntax + tests, runs tied-model blueprints/escalation/adversarial diff audit, and prints a **Changes Summary Card** (`M`/`A`/`D`, `+N -M`).

```bash
# Edit any repo autonomously (with inline @file mention support too!):
nalu --cwd /path/to/any-repo --tie compact,gemma_cpu -y -p "Fix all failing tests in @src/pricing.py and delete dead code"

# Inspect Codex/Claude-style diffs & revert edits (including Trash-deleted files!):
nalu --cwd /path/to/any-repo diff          # or inside nalu: /diff  or  /changes
nalu --cwd /path/to/any-repo undo          # or inside nalu: /undo  or  /rewind

# Direct Obliterated Model CLI (`nalu-obl`):
nalu-obl --list
nalu-obl -m compact "Write a Python LRU cache with O(1) get/put"
nalu-obl --tie compact,gemma_cpu --harness grok --cwd /path/to/repo -y "Fix failing tests"
nalu-obl -m vision_cpu --image screenshot.png "Audit layout spacing"
```

---

## 7. NaluLang v3, Private Database & Vector Store, and Memory (Plain English)

### NaluLang v3 (`.nalu`) — Native AI Speed, Binary WASM, Formal Verification, Tiny-Hardware Models & Language Builder
Official ecosystem file types: **`.nalu`** (source), **`nalu.toml`** (project manifest + `NALU.md` / `AGENTS.md`), **`.nalum`** (quantized `mmap` model weights), and **`.naludef`** (custom language spec).

Supports `struct`, `enum`, `match`, multi-file `import "mod.nalu"`, Rattle-class mathematical contracts (`requires` / `ensures`), Blood-class typed side effects (`pure fn`, `uses [io, store, ai, net, fs]`), built-in `test` & `property` blocks, AI tensor primitives (`matmul`, `rmsnorm`, `softmax`, `linear_relu`, `quantize`, `qmatmul`, `train`), and compiles cleanly to **C, C++, Rust, WebAssembly (`.wasm`), JavaScript, TypeScript, and Python**:

```bash
# 1. Start, format, check, verify, test, compile & run a .nalu project:
nalu lang init my-project --template train       # Creates main.nalu, nalu.toml, NALU.md & AGENTS.md (or --template app)
nalu lang fmt my-project/main.nalu --write       # Canonical formatter (preserves short human comments; --check for CI)
nalu lang check my-project/main.nalu             # Static type & typed-effect checker in plain English
nalu lang verify my-project/main.nalu            # Formal contract & safety proof checker (catches counterexamples!)
nalu lang test my-project/main.nalu              # Run built-in test & property blocks natively
nalu lang run my-project/main.nalu               # Compile & run natively (or --target cpp|rust|wasm|js|python)
nalu lang build my-project/main.nalu --target wasm   # Pure-stdlib binary .wasm + .wat + Node/browser ESM loader
nalu lang deploy my-project/main.nalu --provider docker --out ./dist   # Safe deploy bundle (dry-run by default)

# 2. Honest head-to-head native AI benchmark & language comparison:
nalu lang bench --vs-native 256                  # Apple Silicon AMX / SIMD fused AI vs std C, C++, Rust, JS, Python
nalu lang compare                                # Honest feature matrix: NaluLang v3 vs Blood, Rattle, C, C++, Rust, Python

# 3. Tiny-Hardware Large-Model Engine (run HUGE models on tiny CPUs & GPUs via 1.58-bit Ternary / Q4 + mmap streaming):
nalu lang tiny-plan --params 70B --ram 8GB --vram 4GB   # Exact FP32/Q4/1.58-bit/mmap RAM plan + NALU_TINY_MODE command
nalu lang tiny-bench --layers 8 --dim 512               # Real native C .nalum mmap streaming + BitNet 1.58-bit + Tiny LoRA bench

# 4. Language Builder Kit & VS Code / Cursor / Antigravity IDE Support:
nalu lang create-lang mylang --style english --out ./mylang   # Generates .naludef spec, compiler, starter code & tests
nalu lang run-custom ./mylang/mylang.naludef ./mylang/hello.mylang --target c   # Compile & run your own language natively!
nalu lang install-ide --out ./nalu-vscode-ext    # Generate complete VS Code / Cursor / Antigravity syntax & snippet extension
```
*(Inside `nalu`, run any of these with `/lang ...`, e.g. `/lang verify main.nalu` or `/lang compare`.)*

### Private Local Database & Vector Store (`nalu db`, `nalu vector`)
Nalu's own built-in local database and semantic search engine — **zero third-party DB accounts or cloud vendors**. Every signed-in Nalu account gets a private isolated vault under `~/.nalu/stores/<account>/`.
```bash
# Simple structured tables (saved locally on your computer):
nalu db status                                         # Check account isolation & store folder
nalu db create shop items                              # Create database "shop" with table "items"
nalu db put shop items '{"name":"Widget","price":19}'  # Save a record
nalu db query shop items --where name=Widget           # Filter & list records
nalu db export shop ./shop-backup.json                 # Export a portable backup

# Search notes & docs by meaning (hybrid keyword + 192-dim float32 vector search):
nalu vector create notes                               # Create a collection named "notes"
nalu vector add notes "Shipping takes 2 business days" # Add text (auto-deduplicated)
nalu vector search notes "delivery time" --top 3       # Finds it by meaning even with different words!
nalu vector export notes ./notes.jsonl                 # Portable backup
```
*(Inside `nalu`, use `/db ...` and `/vector ...`.)*

### How Nalu Memory Works (`/memory`)
Nalu keeps a private local notebook on your computer (`~/.nalu/chat_memory.sqlite`, SQLite WAL mode).
- **Save a note in plain English:** say `remember that my database is Postgres` or `remember that I prefer short bullet answers`.
- **Automatic conflict updates:** if you later say `remember that my database is SQLite`, Nalu updates the old note cleanly instead of keeping contradicting facts.
- **Folder-aware hybrid recall:** prioritizes memories from your current folder and matches both exact keywords and meaning.
- **Strict secret protection:** passwords, API keys, tokens, `.env` assignments, `Authorization:` headers, and private keys are automatically blocked and never saved.
```text
/memory                         # See your saved notes and recent talks
/memory here                    # See memories saved in the current folder
/memory find database           # Search your memories by keyword or meaning
/memory forget postgres         # Delete matching memories
/memory export ~/nalu-mem.json  # Back up your memories to a file
/memory import ~/nalu-mem.json  # Restore memories from a backup
/memory off  |  /memory on      # Pause or resume saving new memories
/memory clear                   # Wipe all local memory
```

---

## 8. Complete 31-Model Obliterated / Abliterated / Heretic Quick-Reference

### Ready on Disk (`#1`–`#16` — Instant Tie)

| # | Model ID | Device | Size | Code | Aliases | Best For |
|---:|---|---|---:|:---:|---|---|
| 1 | `coder_30b` | GPU | 25.09 GB | 10/10 | `coder30b`, `qwen3coder` | Blazing 30.5B-A3B Q6_K MoE SWE coder (TS/Py/Rust) |
| 2 | `coder_opus` | GPU | 32.80 GB | 10/10 | `opus`, `coderopus` | 79.7B MoE Opus-4.6 distilled coding & architecture flagship |
| 3 | `qwen4_obliterated` | GPU | 32.90 GB | 10/10 | `qwen4`, `q4obl` | Official OBLITERATUS Qwen4-35B-A3B Q4_K_M (1M ctx) |
| 4 | `glimmer_30b` | GPU | 15.69 GB | 9/10 | `glimmer`, `muse` | Apache-2.0 30B Meta Muse Glimmer 1.5 coding & agents |
| 5 | `precision` | GPU | 20.89 GB | 9/10 | `qwen38`, `27b` | Dense 27B high-precision coding, math & derivations |
| 6 | `agentic_obliterated` | GPU + Vision | 23.36 GB | 9/10 | `agentic`, `mythos` | OBLITERATUS 27B Mythos-Class Agentic + Vision tool-use |
| 7 | `critic` | GPU | 23.47 GB | 9/10 | `gemma31b`, `reviewer` | Cross-family Google Gemma-4 31B adversarial code critic |
| 8 | `nemotron_74b` | GPU + Vision | 23.75 GB | 9/10 | `nemotron`, `bolt` | NVIDIA 74B-A9B Hybrid Mamba-Transformer MoE + Vision |
| 9 | `fast` | GPU | 28.76 GB | 9/10 | `qwen4fast`, `q4fast` | 35B MoE (3B active, 1M ctx) long-repo reader & coder |
| 10 | `frontier` | GPU | 32.33 GB | 9/10 | `nemochonk`, `95b` | 95.2B MoE NemoChonk Nano — highest raw systems reasoning |
| 11 | `compact` | **CPU/GPU** | 5.38 GB | 8/10 | `9b`, `ds9b`, `agent9b` | Fast 9B CPU-safe Heretic coding & agentic engine |
| 12 | `vision_omni` | GPU + Vision | 23.83 GB | 8/10 | `gemma26b`, `omni` | Gemma-4 26B-A4B MoE Heretic + Vision UI/layout auditor |
| 13 | `llama_cpu` | **CPU/GPU** | 4.58 GB | 7/10 | `llama`, `llama3` | CPU-safe Meta Llama-3.1 8B cross-family diff critic |
| 14 | `gemma_cpu` | **CPU/GPU** | 4.97 GB | 7/10 | `gemma`, `gemma4` | CPU-safe Google Gemma-4 E4B cross-family code reviewer |
| 15 | `micro` | **CPU/GPU** | 2.59 GB | 6/10 | `4b`, `ds4b`, `fast4b` | Ultra-fast 4B CPU-safe Heretic companion (any laptop) |
| 16 | `vision_cpu` | **CPU/GPU** + Vision | 7.89 GB | 6/10 | `vl`, `vision` | CPU-safe Qwen3-VL 8B screenshot & diagram auditor |

### Downloadable on Demand (`#17`–`#31` — `/model download <id>`)

| # | Model ID | Device | Size | Code | Aliases | Best For |
|---:|---|---|---:|:---:|---|---|
| 17 | `devstral_24b_obl` | GPU | 14.33 GB | 10/10 | `devstral`, `swe24b` | Mistral Devstral-Small-2 24B dedicated SWE-agent |
| 18 | `agent22_27b_obl` | GPU | 16.81 GB | 10/10 | `agent22`, `obl22` | OBLITERATED22-AGENT 27B Q4_K_M (fits 24 GB GPUs) |
| 19 | `qwen25_coder_32b_obl` | GPU | 19.85 GB | 10/10 | `coder32b` | Dense 32B abliterated Qwen2.5-Coder (clean multi-lang diffs) |
| 20 | `qwen25_coder_14b_obl` | GPU | 8.99 GB | 9/10 | `coder14b` | 14B abliterated Qwen2.5-Coder sweet spot for 16–24 GB |
| 21 | `deepseek_coder_v2_lite_obl` | GPU | 10.37 GB | 9/10 | `dscoder`, `v2lite` | 16B MoE (2.4B active) DeepSeek-Coder-V2 (300+ langs) |
| 22 | `glimmer_30b_obl` | GPU | 16.94 GB | 9/10 | `glimmer-obl`, `muse-obl` | Official OBLITERATED Meta Muse Glimmer 1.5 30B (1M ctx) |
| 23 | `deepseek_r1_32b_obl` | GPU | 19.85 GB | 9/10 | `r1-32b`, `r1` | Dense 32B DeepSeek-R1 deep bug & algorithm reasoner |
| 24 | `qwen25_coder_7b_obl` | **CPU/GPU** | 4.68 GB | 8/10 | `coder7b` | Dedicated 7B OBLITERATED coder for any 8–16 GB laptop |
| 25 | `cyber_ornith_9b_obl` | **CPU/GPU** | 5.63 GB | 8/10 | `cyber`, `ornith` | 9B OBLITERATED systems, security audit & low-level coding |
| 26 | `qwen35_9b_obl` | **CPU/GPU** | 5.63 GB | 8/10 | `qwen35-9b`, `q35-9b` | Official OBLITERATUS Qwen3.5-9B (262K ctx, CPU-safe) |
| 27 | `gemma4_12b_obl` | **CPU/GPU** | 7.38 GB | 8/10 | `gemma12b`, `g4-12b` | Official OBLITERATUS Gemma-4 12B cross-family reviewer |
| 28 | `deepseek_r1_14b_obl` | GPU | 8.99 GB | 8/10 | `r1-14b`, `dsr1-14b` | 14B DeepSeek-R1 abliterated root-cause debugger |
| 29 | `moonlight_16b_obl` | GPU | 10.54 GB | 8/10 | `moonlight`, `kimi16b` | Moonshot Muon-trained 16B-A3B MoE OBLITERATED coder |
| 30 | `glm4_9b_obl` | **CPU/GPU** | 6.17 GB | 7/10 | `glm4`, `glm` | Independent Zhipu GLM-4 9B cross-family verifier |
| 31 | `qwen3_4b_obl` | **CPU/GPU** | 2.50 GB | 6/10 | `qwen3-4b`, `q3-4b` | Ultra-light 2.5 GB OBLITERATUS Qwen3-4B (8 GB laptops) |

---

## 9. Verification & Live Smoke-Test Commands

```bash
# 1. Check version, update readiness, Python, llama-server, RAM/GPU & models:
nalu version
nalu doctor
nalu update --dry-run

# 2. Check always-on swarm, connections, harnesses & 31 obliterated models:
nalu swarm status
nalu connect status
nalu github status
nalu vercel status
nalu harness list
nalu model list
nalu-obl --list

# 3. Verify NaluLang v3, Local DB & Vector Store:
nalu lang compare
nalu lang tiny-plan --params 70B --ram 8GB --vram 4GB
nalu lang bench --vs-native 128
nalu db status
nalu vector status

# 4. Live solo & tied coding synthesis tests:
nalu --no-tools -p "Reply with one concise sentence explaining Python's GIL."
nalu --tie compact,gemma_cpu --no-tools -p "Write a bug-free binary search in Python handling empty arrays and duplicates."

# 5. Full unit & integration test suite (from repo root):
PYTHONPATH=training/cli training/.venv-mlx/bin/python -m unittest discover -s training/cli/tests -v
```
