"""Project scaffolding, readable examples, and safe bundle/auto-deploy for NaluLang."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from .ast_nodes import NaluLangError
from .compiler import build_file, compile_source, find_toolchain, normalize_target

PROVIDERS = ("local", "docker", "cloudflare", "vercel", "fly")

EXAMPLES: dict[str, dict[str, str]] = {
    "linear_train": {
        "title": "AI Linear Trainer (gradient descent + dot + mse)",
        "code": """# Train a fast linear predictor y = dot(w, x) + b
fn predict(w: tensor, x: tensor, b: float) -> float {
    return dot(w, x) + b
}

tensor w = zeros(3)
let b: float = 0.0
tensor x = vec([1.0, 2.0, 3.0])
let target: float = 14.0

train 400 lr 0.02 {
    let pred = predict(w, x, b)
    let err = pred - target
    for i in 0..3 {
        w[i] = w[i] - lr * err * x[i]
    }
    b = b - lr * err
}

let final_pred = predict(w, x, b)
let loss = mse(final_pred, target)
print("Prediction:", final_pred)
print("Loss:", loss)
print("Weights:", w)
""",
    },
    "matrix_net": {
        "title": "Small Neural Layer (matmul + relu + sigmoid + mse)",
        "code": """# Forward pass and training step using built-in tensor math
tensor weights = matrix([[0.5, -0.2, 0.3], [0.1, 0.4, -0.1]])
tensor inputs = vec([2.0, 1.0, 3.0])
tensor expected = vec([1.0, 0.5])

let hidden = relu(matmul(weights, inputs))
let probs = sigmoid(hidden)
let loss = mse(probs, expected)

print("Hidden:", hidden)
print("Probs:", probs)
print("MSE:", loss)
""",
    },
    "knowledge_app": {
        "title": "Local Knowledge App (built-in Nalu store + functions)",
        "code": """# Save and search local facts with zero external databases
fn greet(name: str) -> str {
    return "Hello, " + name + "!"
}

store "docs" save("shipping", "Standard shipping takes 2 days.")
store "docs" save("refund", "Full refunds are available within 30 days.")

let greeting = greet("Nalu")
let answer = store "docs" find("how long is shipping")
print(greeting)
print("Found:", answer)
""",
    },
}

_APP_TEMPLATE = EXAMPLES["knowledge_app"]["code"]
_TRAIN_TEMPLATE = EXAMPLES["linear_train"]["code"]


def _safe_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-")
    return slug or "nalu-app"


def _assert_safe_out_dir(out_dir: Path) -> None:
    """Prevent ever overwriting n4lu.com / repo production deployment files."""
    resolved = out_dir.resolve()
    # Refuse repo root that holds Nalu's own production deploy.sh + api/.
    if (resolved / "deploy.sh").is_file() and (resolved / "api").is_dir():
        raise NaluLangError(
            f"Refused to write deployment files into repository root '{resolved}'.",
            hint="Choose a dedicated output folder such as './dist-deploy' so production files are never touched.",
            phase="Deploy",
        )
    # Refuse repo api/ directory AND any nested path inside it.
    for ancestor in (resolved, *resolved.parents):
        if ancestor.name == "api" and (ancestor.parent / "deploy.sh").is_file():
            raise NaluLangError(
                f"Refused to write deployment files inside repository 'api/' directory ('{resolved}').",
                hint="Choose a dedicated output folder outside the repository's api/ directory.",
                phase="Deploy",
            )
    if (resolved / "api").is_dir() and (resolved / "vercel.json").is_file() and (resolved / "package.json").is_file():
        pkg_text = ""
        try:
            pkg_text = (resolved / "package.json").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
        if "n4lu" in pkg_text.lower() or (resolved / "deploy.sh").is_file():
            raise NaluLangError(
                f"Refused to overwrite existing site configuration in '{resolved}'.",
                hint="Pass --out with a fresh subfolder for your NaluLang bundle.",
                phase="Deploy",
            )


def init_project(
    folder: str | Path,
    template: str = "train",
    name: str | None = None,
    *,
    force: bool = False,
) -> dict[str, object]:
    """Scaffold a clean, beginner-friendly starter NaluLang project."""
    tpl = (template or "train").strip().lower()
    if tpl not in ("train", "app"):
        raise NaluLangError(
            f"Unknown project template '{template}'.",
            hint="Choose --template train (AI training starter) or --template app (app + local store starter).",
            phase="Init",
        )
    root = Path(folder).expanduser().resolve()
    proj_name = _safe_slug(name or root.name)
    root.mkdir(parents=True, exist_ok=True)

    main_file = root / "main.nalu"
    toml_file = root / "nalu.toml"
    meta_file = root / "nalu.json"
    nalu_md = root / "NALU.md"
    agents_md = root / "AGENTS.md"
    readme_file = root / "README.txt"

    if not force and main_file.exists():
        raise NaluLangError(
            f"'{main_file}' already exists.",
            hint="Choose a new folder or pass force=True to replace it.",
            phase="Init",
        )

    code = _TRAIN_TEMPLATE if tpl == "train" else _APP_TEMPLATE
    main_file.write_text(code, encoding="utf-8")

    default_target = "c" if tpl == "train" else "js"
    toml_file.write_text(
        f'[project]\n'
        f'name = "{proj_name}"\n'
        f'version = "0.1.0"\n'
        f'template = "{tpl}"\n'
        f'entry = "main.nalu"\n'
        f'default_target = "{default_target}"\n\n'
        f'[verify]\n'
        f'strict_effects = true\n'
        f'contracts = true\n',
        encoding="utf-8",
    )

    meta = {
        "name": proj_name,
        "template": tpl,
        "entry": "main.nalu",
        "defaultTarget": default_target,
    }
    meta_file.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    guide = (
        f"# {proj_name} — NaluLang v3 Guide\n\n"
        f"- Entry file: `main.nalu` (manifest: `nalu.toml`)\n"
        f"- Official file types: `.nalu` (code), `nalu.toml` (manifest), `.nalum` (quantized mmap weights), `.naludef` (custom language spec)\n"
        f"- Check & verify: `nalu lang check main.nalu` / `nalu lang verify main.nalu`\n"
        f"- Run & test: `nalu lang run main.nalu` / `nalu lang test main.nalu`\n"
        f"- Format: `nalu lang fmt main.nalu --write`\n"
        f"- Targets: `c`, `cpp`, `rust`, `js`, `ts`, `python`, `wasm`\n"
    )
    nalu_md.write_text(guide, encoding="utf-8")
    agents_md.write_text(guide, encoding="utf-8")

    readme = f"""{proj_name} — NaluLang v3 Starter ({tpl})
========================================

What is inside:
  main.nalu   Your program in plain, readable NaluLang.
  nalu.toml   Official project manifest.
  NALU.md     Project guide for humans and AI coding agents.
  AGENTS.md   Agent instructions for coding tools.

Quick commands (run inside this folder):
  1. Check types, side effects, and contracts:
       nalu lang check main.nalu
       nalu lang verify main.nalu

  2. Run at full native C speed (or WebAssembly):
       nalu lang run main.nalu --target c
       nalu lang run main.nalu --target wasm

  3. Run tests & format code:
       nalu lang test main.nalu
       nalu lang fmt main.nalu --write

  4. Compare speed across native C/C++/Rust vs JS/Python:
       nalu lang bench main.nalu
       nalu lang bench --vs-native 256

  5. Package a ready-to-deploy bundle (safe dry-run by default):
       nalu lang deploy main.nalu --provider local
       nalu lang deploy main.nalu --provider docker
       nalu lang deploy main.nalu --provider cloudflare
       nalu lang deploy main.nalu --provider vercel
       nalu lang deploy main.nalu --provider fly
"""
    readme_file.write_text(readme, encoding="utf-8")
    return {
        "ok": True,
        "name": proj_name,
        "template": tpl,
        "folder": str(root),
        "files": [str(main_file), str(toml_file), str(meta_file), str(nalu_md), str(agents_md), str(readme_file)],
    }


@dataclass
class DeployResult:
    ok: bool
    provider: str
    target: str
    out_dir: Path
    files: list[Path] = field(default_factory=list)
    executed: bool = False
    command: list[str] = field(default_factory=list)
    output: str = ""
    message: str = ""


def _dockerfile_for(target: str, app_name: str, src_name: str) -> str:
    if target == "js":
        return (
            "FROM node:20-alpine\n"
            "WORKDIR /app\n"
            "COPY dist/ ./dist/\n"
            f'CMD ["node", "dist/{src_name}"]\n'
        )
    if target == "c":
        return (
            "FROM alpine:3.20 AS builder\n"
            "RUN apk add --no-cache build-base\n"
            "WORKDIR /src\n"
            f"COPY dist/{src_name} .\n"
            f"RUN cc -O3 -std=c99 {src_name} -o {app_name} -lm\n\n"
            "FROM alpine:3.20\n"
            "WORKDIR /app\n"
            f"COPY --from=builder /src/{app_name} ./{app_name}\n"
            f'CMD ["./{app_name}"]\n'
        )
    if target == "cpp":
        return (
            "FROM alpine:3.20 AS builder\n"
            "RUN apk add --no-cache build-base\n"
            "WORKDIR /src\n"
            f"COPY dist/{src_name} .\n"
            f"RUN c++ -O3 -std=c++17 {src_name} -o {app_name}\n\n"
            "FROM alpine:3.20\n"
            "RUN apk add --no-cache libstdc++\n"
            "WORKDIR /app\n"
            f"COPY --from=builder /src/{app_name} ./{app_name}\n"
            f'CMD ["./{app_name}"]\n'
        )
    # rust
    return (
        "FROM rust:1.82-alpine AS builder\n"
        "RUN apk add --no-cache musl-dev\n"
        "WORKDIR /src\n"
        f"COPY dist/{src_name} .\n"
        f"RUN rustc --edition 2021 -C opt-level=3 {src_name} -o {app_name}\n\n"
        "FROM alpine:3.20\n"
        "WORKDIR /app\n"
        f"COPY --from=builder /src/{app_name} ./{app_name}\n"
        f'CMD ["./{app_name}"]\n'
    )


def deploy_project(
    source: str | Path,
    target: str = "js",
    provider: str = "local",
    out_dir: str | Path | None = None,
    execute: bool = False,
) -> DeployResult:
    """Create a self-contained, downloadable deployment bundle (dry-run by default)."""
    src_path = Path(source).expanduser().resolve()
    if not src_path.is_file():
        raise NaluLangError(f"Could not find source file '{source}'.", phase="Deploy")

    prov = (provider or "local").strip().lower()
    if prov not in PROVIDERS:
        raise NaluLangError(
            f"Unknown deploy provider '{provider}'.",
            hint=f"Choose one of: {', '.join(PROVIDERS)}.",
            phase="Deploy",
        )

    t = normalize_target(target)
    if t not in ("js", "c", "cpp", "rust"):
        raise NaluLangError(
            f"Deploy supports targets js, c, cpp, or rust (got '{target}').",
            hint="Use --target js for web/serverless or --target c/cpp/rust for native/Docker.",
            phase="Deploy",
        )

    # Serverless JS edge providers always package the clean JS ES module.
    effective_target = "js" if prov in ("cloudflare", "vercel") else t
    app_name = _safe_slug(src_path.stem)

    bundle_dir = (
        Path(out_dir).expanduser().resolve()
        if out_dir is not None
        else (src_path.parent / f"deploy-{app_name}-{prov}").resolve()
    )
    _assert_safe_out_dir(bundle_dir)

    dist_dir = bundle_dir / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    nalu_code = src_path.read_text(encoding="utf-8")

    # Build the program artifact into dist/.
    if effective_target == "js":
        auto_run = prov in ("local", "docker", "fly")
        compiled = compile_source(nalu_code, target="js", name=app_name, auto_run_js=auto_run)
        js_file = dist_dir / f"{app_name}.mjs"
        js_file.write_text(compiled.code, encoding="utf-8")
        files.append(js_file)
        built_bin: Path | None = None
        dist_src_name = js_file.name
    else:
        can_compile_now = bool(find_toolchain(effective_target))
        built = build_file(
            src_path,
            target=effective_target,
            out=dist_dir / app_name,
            optimize=True,
            compile_native=can_compile_now,
            emit_cargo=(effective_target == "rust"),
        )
        files.append(built.source_path)
        files.extend(built.extra_files)
        if built.binary_path:
            files.append(built.binary_path)
        built_bin = built.binary_path
        dist_src_name = built.source_path.name

    # Generate provider-specific config files.
    deploy_cmd: list[str] = []
    steps_text = ""

    if prov == "local":
        start_sh = bundle_dir / "start.sh"
        start_bat = bundle_dir / "start.bat"
        if effective_target == "js":
            start_sh.write_text(f'#!/usr/bin/env sh\nexec node "$(dirname "$0")/dist/{dist_src_name}" "$@"\n', encoding="utf-8")
            start_bat.write_text(f'@echo off\nnode "%~dp0dist\\{dist_src_name}" %*\n', encoding="utf-8")
            node = find_toolchain("js")
            deploy_cmd = [node or "node", str(dist_dir / dist_src_name)]
        else:
            bin_name = built_bin.name if built_bin else app_name
            start_sh.write_text(f'#!/usr/bin/env sh\nexec "$(dirname "$0")/dist/{bin_name}" "$@"\n', encoding="utf-8")
            start_bat.write_text(f'@echo off\n"%~dp0dist\\{bin_name}" %*\n', encoding="utf-8")
            deploy_cmd = [str(built_bin)] if built_bin else [str(start_sh)]
        try:
            start_sh.chmod(start_sh.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        except OSError:
            pass
        files.extend([start_sh, start_bat])
        steps_text = (
            "Run locally on macOS/Linux:\n"
            "  ./start.sh\n\n"
            "Run locally on Windows:\n"
            "  start.bat\n"
        )

    elif prov == "docker":
        dockerfile = bundle_dir / "Dockerfile"
        dockerignore = bundle_dir / ".dockerignore"
        dockerfile.write_text(_dockerfile_for(effective_target, app_name, dist_src_name), encoding="utf-8")
        dockerignore.write_text(".nalu_store\n*.tmp\n", encoding="utf-8")
        files.extend([dockerfile, dockerignore])
        deploy_cmd = ["docker", "build", "-t", f"{app_name}:latest", "."]
        steps_text = (
            f"Build and run this container anywhere Docker is installed:\n"
            f"  docker build -t {app_name}:latest .\n"
            f"  docker run --rm {app_name}:latest\n"
        )

    elif prov == "cloudflare":
        worker = dist_dir / "worker.mjs"
        worker.write_text(
            f'import {{ run }} from "./{dist_src_name}";\n\n'
            "export default {\n"
            "  async fetch() {\n"
            "    const lines = [];\n"
            "    run((line) => lines.push(line));\n"
            "    return new Response(lines.join(\"\\n\") + \"\\n\", {\n"
            "      headers: { \"content-type\": \"text/plain; charset=utf-8\" },\n"
            "    });\n"
            "  },\n"
            "};\n",
            encoding="utf-8",
        )
        wrangler = bundle_dir / "wrangler.toml"
        wrangler.write_text(
            f'name = "{app_name}"\n'
            'main = "dist/worker.mjs"\n'
            'compatibility_date = "2026-01-01"\n',
            encoding="utf-8",
        )
        files.extend([worker, wrangler])
        deploy_cmd = ["npx", "wrangler", "deploy"]
        steps_text = (
            "Publish to your own Cloudflare Workers account:\n"
            "  npx wrangler login\n"
            "  npx wrangler deploy\n"
        )

    elif prov == "vercel":
        api_dir = bundle_dir / "api"
        api_dir.mkdir(parents=True, exist_ok=True)
        handler = api_dir / "index.mjs"
        handler.write_text(
            f'import {{ run }} from "../dist/{dist_src_name}";\n\n'
            "export default function handler(_req, res) {\n"
            "  const lines = [];\n"
            "  run((line) => lines.push(line));\n"
            "  res.status(200).json({ ok: true, output: lines });\n"
            "}\n",
            encoding="utf-8",
        )
        pkg = bundle_dir / "package.json"
        pkg.write_text(
            json.dumps({"name": app_name, "version": "1.0.0", "private": True, "type": "module"}, indent=2) + "\n",
            encoding="utf-8",
        )
        vjson = bundle_dir / "vercel.json"
        vjson.write_text(
            json.dumps({"version": 2, "rewrites": [{"source": "/", "destination": "/api/index"}]}, indent=2) + "\n",
            encoding="utf-8",
        )
        files.extend([handler, pkg, vjson])
        deploy_cmd = ["npx", "vercel", "deploy"]
        steps_text = (
            "Publish to your own Vercel project (never touches n4lu.com):\n"
            "  npx vercel login\n"
            "  npx vercel deploy\n"
        )

    elif prov == "fly":
        dockerfile = bundle_dir / "Dockerfile"
        dockerfile.write_text(_dockerfile_for(effective_target, app_name, dist_src_name), encoding="utf-8")
        fly_toml = bundle_dir / "fly.toml"
        fly_toml.write_text(
            f'app = "{app_name}"\n'
            'primary_region = "iad"\n\n'
            "[build]\n"
            '  dockerfile = "Dockerfile"\n',
            encoding="utf-8",
        )
        files.extend([dockerfile, fly_toml])
        deploy_cmd = ["flyctl", "deploy"]
        steps_text = (
            "Publish to your own Fly.io account:\n"
            "  flyctl auth login\n"
            "  flyctl launch --no-deploy\n"
            "  flyctl deploy\n"
        )

    readme = bundle_dir / "README.txt"
    readme.write_text(
        f"NaluLang Deployment Bundle: {app_name}\n"
        f"======================================\n"
        f"Source:   {src_path.name}\n"
        f"Target:   {effective_target}\n"
        f"Provider: {prov}\n\n"
        f"This folder is self-contained and safe to zip, share, or deploy.\n"
        f"Nothing was published automatically (safe dry-run mode).\n\n"
        f"{steps_text}",
        encoding="utf-8",
    )
    manifest = bundle_dir / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "name": app_name,
                "source": str(src_path),
                "target": effective_target,
                "provider": prov,
                "files": [str(f.relative_to(bundle_dir)) for f in files],
                "command": deploy_cmd,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    files.extend([readme, manifest])

    # Safe dry-run by default.
    if not execute:
        return DeployResult(
            ok=True,
            provider=prov,
            target=effective_target,
            out_dir=bundle_dir,
            files=files,
            executed=False,
            command=deploy_cmd,
            message=f"Bundle ready in {bundle_dir} (dry-run; nothing published). See README.txt for next steps.",
        )

    # Explicit --execute launch.
    if prov == "local":
        try:
            proc = subprocess.run(
                deploy_cmd,
                cwd=str(bundle_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return DeployResult(
                ok=False,
                provider=prov,
                target=effective_target,
                out_dir=bundle_dir,
                files=files,
                executed=True,
                command=deploy_cmd,
                message="Local bundle run timed out after 30 seconds.",
            )
        return DeployResult(
            ok=(proc.returncode == 0),
            provider=prov,
            target=effective_target,
            out_dir=bundle_dir,
            files=files,
            executed=True,
            command=deploy_cmd,
            output=proc.stdout,
            message=(
                f"Ran local bundle successfully from {bundle_dir}."
                if proc.returncode == 0
                else f"Local run exited with code {proc.returncode}: {proc.stderr.strip()}"
            ),
        )

    tool = deploy_cmd[0] if deploy_cmd else ""
    if not tool or not shutil.which(tool):
        return DeployResult(
            ok=False,
            provider=prov,
            target=effective_target,
            out_dir=bundle_dir,
            files=files,
            executed=False,
            command=deploy_cmd,
            message=(
                f"Bundle is ready in {bundle_dir}, but '{tool}' is not installed on this computer. "
                f"Install '{tool}' and run: {' '.join(deploy_cmd)}"
            ),
        )

    proc = subprocess.run(
        deploy_cmd,
        cwd=str(bundle_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        shell=False,
    )
    return DeployResult(
        ok=(proc.returncode == 0),
        provider=prov,
        target=effective_target,
        out_dir=bundle_dir,
        files=files,
        executed=True,
        command=deploy_cmd,
        output=(proc.stdout + proc.stderr).strip(),
        message=(
            f"Deploy command succeeded for {prov}."
            if proc.returncode == 0
            else f"Deploy command failed for {prov} (exit {proc.returncode})."
        ),
    )
