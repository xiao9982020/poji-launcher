#!/usr/bin/env python3
"""Repeatable refactor baseline for Poji launcher.

Runs the existing test suite, syntax checks, API/catalog inventory checks and
data-hygiene checks. It never edits user data or calls external services.

Usage:
    python scripts/verify_baseline.py
    python scripts/verify_baseline.py --json baseline.json
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS_FILES = (
    "static/js/app.js", "static/js/advanced.js", "static/js/filters.js",
    "static/js/midi.js", "static/js/tv.js", "static/js/radio.js", "static/js/ssh.js",
    "static/js/reminders.js",
    "static/js/plugins.js",
    "static/js/genesis.js",
    "static/js/workflows.js",
    "static/js/devices.js",
    "static/js/compute.js",
)
FORBIDDEN_TRACKED = (
    "data/settings.json", "data/ssh_known_hosts.json", "data/core.sqlite3", "data/iot.local.json", "data/compute.local.json",
    "data/sessions/", "data/stories/",
    "static/assets/uploads/", "static/assets/audio/",
    "runtime/",
)
FORBIDDEN_ALLOW = (".gitkeep",)
REQUIRED_IGNORES = (
    "data/settings.json", "data/sessions/*.json", "data/stories/*.md",
    "data/ssh_known_hosts.json", "data/*.log", "runtime/",
    "data/core.sqlite3*",
)


def run(cmd: list[str], *, cwd: Path = ROOT, timeout: int = 180, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
        env={**os.environ, **(env or {})},
    )


def handler_paths(method: str) -> set[str]:
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    handler = next(c for c in tree.body if isinstance(c, ast.ClassDef) and c.name == "Handler")
    fn = next(m for m in handler.body if isinstance(m, ast.FunctionDef) and m.name == method)
    segment = "\n".join(source.splitlines()[fn.lineno - 1:fn.end_lineno])
    paths: set[str] = set()
    for pattern in (r'path\s*==\s*"([^"]+)"', r'path\.startswith\("([^"]+)"\)'):
        paths.update(re.findall(pattern, segment))
    return {p for p in paths if p.startswith("/api") or p == "/"}


def main() -> int:
    parser = argparse.ArgumentParser(description="Poji launcher refactor baseline")
    parser.add_argument("--json", dest="json_path", default="", help="optional path for a JSON report")
    parser.add_argument("--skip-tests", action="store_true", help="skip unittest (inventory/static checks only)")
    args = parser.parse_args()

    checks: list[dict] = []
    warnings: list[str] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))

    # --- environment / revision ------------------------------------------------
    try:
        branch = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=15).stdout.strip()
        commit = run(["git", "rev-parse", "--short", "HEAD"], timeout=15).stdout.strip()
    except Exception:
        branch, commit = "", ""
    py_version = sys.version.split()[0]
    node = shutil.which("node")
    node_version = run([node, "--version"], timeout=15).stdout.strip() if node else ""
    print(f"Poji baseline | {dt.datetime.now().astimezone().isoformat(timespec='seconds')}")
    print(f"repo={ROOT} branch={branch or '?'} commit={commit or '?'} python={py_version} node={node_version or 'missing'}")
    print("-" * 72)

    # --- syntax ----------------------------------------------------------------
    try:
        modules = [ROOT / name for name in ("app.py", "image_crawler.py", "chat_todo_service.py")]
        modules.extend(sorted((ROOT / "poji").rglob("*.py")))
        for module in modules:
            compile(module.read_text(encoding="utf-8"), str(module.relative_to(ROOT)), "exec")
        add("python syntax (launcher and poji modules)", True, f"{len(modules)} modules")
    except SyntaxError as exc:
        add("python syntax (launcher and poji modules)", False, str(exc))

    if node:
        bad = []
        for rel in JS_FILES:
            cp = run([node, "--check", str(ROOT / rel)], timeout=30)
            if cp.returncode != 0:
                bad.append(rel)
        add(f"node --check ({len(JS_FILES)} frontend scripts)", not bad, "failed: " + ", ".join(bad) if bad else "")
    else:
        warnings.append("node not found; skipped JS syntax checks")

    # --- existing test suite ---------------------------------------------------
    test_count = 0
    if args.skip_tests:
        warnings.append("unittest skipped (--skip-tests)")
    else:
        cp = run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], timeout=240)
        output = (cp.stdout or "") + (cp.stderr or "")
        match = re.search(r"Ran (\d+) tests?", output)
        test_count = int(match.group(1)) if match else 0
        tail = "\n".join(line for line in output.strip().splitlines()[-3:])
        add(f"unittest discover -s tests ({test_count} tests)", cp.returncode == 0, tail if cp.returncode != 0 else "")
        if cp.returncode != 0:
            print(output[-2500:])

    # --- static inventory & hygiene -------------------------------------------
    try:
        sys.path.insert(0, str(ROOT))
        import app  # type: ignore
        routes = {m: handler_paths(m) for m in ("do_GET", "do_POST", "do_DELETE")}
        add(
            "API inventory",
            len(routes["do_GET"]) == 24 and len(routes["do_POST"]) == 31 and len(routes["do_DELETE"]) == 1,
            f"GET={len(routes['do_GET'])} POST={len(routes['do_POST'])} DELETE={len(routes['do_DELETE'])}",
        )
        add(
            "widget/action catalog",
            len(app.WIDGET_ACTIONS) == 10 and len(app.MIDI_STYLES) == 13 and len(app.MIDI_PRESETS) == 27,
            f"widgets={len(app.WIDGET_ACTIONS)} styles={len(app.MIDI_STYLES)} presets={len(app.MIDI_PRESETS)}",
        )
        tv, radio = app.tv_catalog(), app.radio_catalog()
        add(
            "TV/radio catalogs",
            len(tv) == 30 and len(radio["stations"]) == 18 and len(radio["countries"]) == 60 and len(radio["tags"]) == 27,
            f"tv={len(tv)} radio={len(radio['stations'])} countries={len(radio['countries'])} tags={len(radio['tags'])}",
        )
        add("default settings sections", set(app.DEFAULT_SETTINGS) == {
            "models", "search", "imagegen", "crawler", "map", "behavior", "time", "user", "ui", "local_tools",
        })
        add("secret paths", len(app.SECRET_PATHS) == 6)
    except Exception as exc:
        add("app import/inventory", False, f"{type(exc).__name__}: {exc}")

    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    missing_ignores = [p for p in REQUIRED_IGNORES if p not in ignore]
    add("gitignore guards", not missing_ignores, "missing: " + ", ".join(missing_ignores) if missing_ignores else "")

    try:
        tracked = run(["git", "ls-files"], timeout=20).stdout.splitlines()
        leaked = [
            p for p in tracked
            if not any(p.endswith(suffix) for suffix in FORBIDDEN_ALLOW)
            and any(p == f.rstrip("/") or p.startswith(f) for f in FORBIDDEN_TRACKED)
        ]
        add("no private/runtime files tracked", not leaked, "leaked: " + ", ".join(leaked[:8]) if leaked else "")
        temp_tracked = [p for p in tracked if p.endswith(".tmp")]
        add("no .tmp files tracked", not temp_tracked, ", ".join(temp_tracked[:5]) if temp_tracked else "")
    except Exception as exc:
        warnings.append(f"git ls-files skipped: {type(exc).__name__}")

    example_text = (ROOT / "data" / "settings.example.json").read_text(encoding="utf-8")
    example = json.loads(example_text)
    secret_paths = (
        ("models", "chat", "api_key"), ("models", "vision", "api_key"),
        ("search", "api_key"), ("imagegen", "api_key"),
        ("map", "tencent_key"), ("map", "weather_key"),
    )
    populated = []
    for path in secret_paths:
        value = example
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if str(value or "").strip():
            populated.append(".".join(path))
    add("settings.example secret fields are empty", not populated, ", ".join(populated))
    personal = re.findall(r"[A-Za-z]:\\\\Users\\\\[^\"\\\\]+", example_text)
    if personal:
        warnings.append("settings.example.json contains an absolute personal path (audit finding; replace with '' or '~')")
        print(f"[WARN] settings.example.json has personal absolute path(s): {len(personal)}")

    # --- summary ---------------------------------------------------------------
    print("-" * 72)
    failed = [c for c in checks if not c["ok"]]
    print(f"baseline: {len(checks) - len(failed)}/{len(checks)} checks passed; tests={test_count}; warnings={len(warnings)}")
    for warning in warnings:
        print(f"[WARN] {warning}")
    report = {
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "root": str(ROOT), "branch": branch, "commit": commit,
        "python": py_version, "node": node_version, "tests": test_count,
        "checks": checks, "warnings": warnings,
    }
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {args.json_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
