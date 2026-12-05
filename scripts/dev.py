"""One-command local run (cross-platform, no Docker needed).

    uv run python -m scripts.dev up            # all services + demo seed (+ UI if built/installed)
    uv run python -m scripts.dev up --no-ui
    uv run python -m scripts.dev down          # stop processes started by `up`
    uv run python -m scripts.dev reset         # reseed demo data on a running stack
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
PIDS = ROOT / "data" / "dev.pids"

SERVICES = [  # order matters: dependencies first
    ("mock_tbc", "mock_tbc.app:app", 8001),
    ("notifier", "notifier.app:app", 8005),
    ("payments", "payments.app:app", 8006),
    ("merchants", "merchants.app:app", 8003),
    ("control", "control.app:app", 8002),
    ("agent", "agent.app:app", 8004),
    ("gateway", "gateway.app:app", 8000),  # browser origin: /app, /admin, /lab, /console
]


def _alive(port: int) -> bool:
    try:
        return httpx.get(f"http://localhost:{port}/health", timeout=1).status_code == 200
    except Exception:
        return False


def _wait(port: int, timeout: float = 30) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if _alive(port):
            return True
        time.sleep(0.3)
    return False


def up(no_ui: bool, only: list[str] | None) -> None:
    LOGS.mkdir(exist_ok=True)
    PIDS.parent.mkdir(exist_ok=True)
    pids: dict[str, int] = {}
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    for name, target, port in SERVICES:
        if only and name not in only:
            continue
        if not (ROOT / name / "app.py").exists():
            print(f"  - {name}: not built yet, skipping")
            continue
        if _alive(port):
            print(f"  = {name} already running on :{port}")
            continue
        log = open(LOGS / f"{name}.log", "w", encoding="utf-8")
        p = subprocess.Popen([sys.executable, "-m", "uvicorn", target, "--port", str(port), "--log-level", "warning"],
                             cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        pids[name] = p.pid
        ok = _wait(port)
        print(f"  {'+' if ok else '!'} {name:<10} http://localhost:{port}  (log: logs/{name}.log)")
        if not ok:
            print(f"    {name} failed to start; see logs/{name}.log")
    if not no_ui and (ROOT / "ui" / "package.json").exists() and shutil.which("npm"):
        log = open(LOGS / "ui.log", "w", encoding="utf-8")
        p = subprocess.Popen("npm run dev -- --port 5173", cwd=ROOT / "ui", shell=True, stdout=log, stderr=subprocess.STDOUT)
        pids["ui"] = p.pid
        print("  + ui         http://localhost:5173  (log: logs/ui.log)")
    PIDS.write_text(json.dumps(pids))
    if _alive(8002):
        reset()


def reset() -> None:
    for url in ("http://localhost:8006/demo/reset", "http://localhost:8004/v1/demo/reset"):  # before Control re-seeds cards
        try:
            httpx.post(url, timeout=10)
        except httpx.HTTPError:
            pass
    r = httpx.post("http://localhost:8002/v1/demo/reset", timeout=30)
    print("  demo reset:", r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:200])


def down() -> None:
    if not PIDS.exists():
        print("nothing to stop")
        return
    for name, pid in json.loads(PIDS.read_text()).items():
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            else:
                os.kill(pid, signal.SIGTERM)
            print(f"  stopped {name}")
        except Exception as e:
            print(f"  {name}: {e}")
    PIDS.unlink()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["up", "down", "reset"])
    ap.add_argument("--no-ui", action="store_true")
    ap.add_argument("--only", help="comma-separated services")
    a = ap.parse_args()
    if a.cmd == "up":
        up(a.no_ui, a.only.split(",") if a.only else None)
    elif a.cmd == "down":
        down()
    else:
        reset()


if __name__ == "__main__":
    main()
