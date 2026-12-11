# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Optional local reCAPTCHA image-grid solving (free, no solver API key).

Enable with `fmu setup --captcha-vision`.

FMU owns the real Chrome tab and trusted input; tile selection is delegated to
vision-ai-recaptcha-solver's YOLO models running in an isolated venv worker
(captcha_vision_worker.py), so FMU itself stays dependency-free. Install with:

  uv venv --python 3.12 ~/.fmu/captcha-vision
  uv pip install --python ~/.fmu/captcha-vision/bin/python vision-ai-recaptcha-solver==1.0.5 ultralytics==8.4.219

or point FMU_CAPTCHA_VISION_PYTHON at another interpreter with those packages.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

VENV_DIR = Path.home() / ".fmu" / "captcha-vision"
PACKAGES = ("vision-ai-recaptcha-solver==1.0.5", "ultralytics==8.4.219")
DETECTION_MODEL_URL = "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo12x.pt"
_WORKER = Path(__file__).with_name("captcha_vision_worker.py")
_lock = threading.Lock()
_proc: subprocess.Popen[str] | None = None


def vision_python() -> str:
    env = os.environ.get("FMU_CAPTCHA_VISION_PYTHON", "").strip()
    if env:
        return env if Path(env).exists() else ""
    py = VENV_DIR / "bin" / "python"
    return str(py) if py.exists() and any((VENV_DIR / "lib").glob("python3*/site-packages/vision_ai_recaptcha_solver")) else ""


def install_captcha_vision(dry_run: bool = False) -> list[str]:
    """Create the isolated venv, install pinned packages, and prefetch both models."""
    py = VENV_DIR / "bin" / "python"
    cmds = [
        ["uv", "venv", "-q", "--python", "3.12", str(VENV_DIR)],
        ["uv", "pip", "install", "-q", "--python", str(py), *PACKAGES],
        ["curl", "-fsSL", "-o", str(VENV_DIR / "models" / "yolo12x.pt"), DETECTION_MODEL_URL],
        [str(py), "-c", "from vision_ai_recaptcha_solver.detector.yolo_detector import YOLODetector as D; D._download_model(D.get_model_path()) if not D.get_model_path().exists() else None"],
    ]
    if dry_run:
        return [" ".join(c) for c in cmds]
    (VENV_DIR / "models").mkdir(parents=True, exist_ok=True)
    for c in cmds:
        if (c[0] == "uv" and c[1] == "venv" and py.exists()) or (c[0] == "curl" and Path(c[3]).exists()):
            continue
        subprocess.run(
            c,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    return [str(VENV_DIR)]


def vision_available() -> bool:
    return bool(vision_python())


def _worker() -> subprocess.Popen[str]:
    global _proc
    if _proc is not None and _proc.poll() is None:
        return _proc
    log_dir = Path.home() / ".fmu" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    py = vision_python()
    proc = subprocess.Popen(
        [py, str(_WORKER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=open(log_dir / "captcha-vision.log", "a"),
        text=True,
        bufsize=1,
        cwd=str(Path(py).resolve().parent.parent),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
    )
    line = proc.stdout.readline() if proc.stdout else ""
    if not line or not json.loads(line).get("ready"):
        proc.kill()
        raise RuntimeError("captcha-vision worker failed to start (see ~/.fmu/logs/captcha-vision.log)")
    _proc = proc
    return proc


def _round(title: str, keyword: str, on_call: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    proc = _worker()
    assert proc.stdin and proc.stdout
    proc.stdin.write(json.dumps({"op": "round", "title": title, "keyword": keyword}) + "\n")
    proc.stdin.flush()
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("captcha-vision worker exited mid-round")
        msg = json.loads(line)
        if msg.get("done"):
            return msg
        proc.stdin.write(json.dumps({"result": on_call(msg)}) + "\n")
        proc.stdin.flush()


def _trace(row: dict[str, Any]) -> None:
    path = Path.home() / ".fmu" / "logs" / "captcha-vision-rounds.jsonl"
    if path.exists() and path.stat().st_size > 1_000_000:
        path.replace(path.with_suffix(".jsonl.1"))
    with open(path, "a") as fh:
        fh.write(json.dumps({"ts": round(time.time(), 1), **row}) + "\n")


def solve_recaptcha_grid(
    read_frame: Callable[[], dict[str, Any]],
    click: Callable[[float, float], None],
    solved: Callable[[], bool],
    deadline: float,
    max_rounds: int = 16,
) -> dict[str, Any]:
    """Drive reCAPTCHA image-grid rounds until solved, blocked, or out of time."""
    rounds: list[str] = []

    def on_call(msg: dict[str, Any]) -> Any:
        if msg.get("call") == "image_urls":
            return read_frame().get("imgs") or []
        if msg.get("call") == "click":
            tiles = read_frame().get("tiles") or []
            for cell in msg.get("cells") or []:
                if 0 < cell <= len(tiles):
                    click(float(tiles[cell - 1]["x"]), float(tiles[cell - 1]["y"]))
        return True

    with _lock:
        for _ in range(max_rounds):
            if time.monotonic() > deadline:
                break
            st = read_frame()
            if st.get("blocked"):
                return {"solved": False, "rounds": rounds, "detail": f"reCAPTCHA refused challenges: {st['blocked'][:120]}"}
            if not st.get("imageselect"):
                return {"solved": solved(), "rounds": rounds, "detail": "no image challenge visible"}
            r0 = time.monotonic()
            res = _round(str(st.get("title") or ""), str(st.get("keyword") or ""), on_call)
            rounds.append(f"{res.get('type')}:{res.get('action')}:{len(res.get('clicked') or [])}")
            _trace({"keyword": st.get("keyword"), "title": str(st.get("title") or "")[:80], "errors": st.get("errors"), **{k: res.get(k) for k in ("type", "action", "clicked", "detail")}, "round_ms": round((time.monotonic() - r0) * 1000)})
            st = read_frame()
            target = st.get("verify") if res.get("action") == "verify" else st.get("reload")
            if target:
                click(float(target["x"]), float(target["y"]))
            end = time.monotonic() + 3.0
            while time.monotonic() < end:
                time.sleep(0.4)
                if solved():
                    return {"solved": True, "rounds": rounds, "detail": ""}
    return {"solved": solved(), "rounds": rounds, "detail": "round budget exhausted"}
