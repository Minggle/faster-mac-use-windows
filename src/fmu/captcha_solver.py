# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Optional third-party CAPTCHA solver-service integration for FMU.

Same architecture cloud-browser products use: when an interactive challenge
renders, extract the sitekey, submit a solving task with the user's own API
key, inject the returned token into the same page, and resume the flow.

Supported providers (all speak the anti-captcha createTask/getTaskResult API;
none of them solve hCaptcha any more):

- capsolver   (CAPSOLVER_API_KEY / FMU_CAPTCHA_API_KEY)
- 2captcha    (TWOCAPTCHA_API_KEY / CAPTCHA2_API_KEY / FMU_CAPTCHA_API_KEY)
- anticaptcha (ANTICAPTCHA_API_KEY / FMU_CAPTCHA_API_KEY)
- capmonster  (CAPMONSTER_API_KEY / FMU_CAPTCHA_API_KEY)

Config resolution order:
1. ``~/.fmu/captcha_solver.json`` -> {"provider": "capsolver", "api_key": "..."}
2. ``FMU_CAPTCHA_SOLVER`` env (provider name) + provider key env /
   ``FMU_CAPTCHA_API_KEY``.
3. Any provider-specific key env present -> that provider is used.

Nothing here bypasses a site's access controls on its own: tokens are solved
and paid for by the user's chosen third-party service and injected into the
same session, the same flow browser-use documents for self-managed solvers.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

_SOLVER_TIMEOUT_S = 150.0
_FIRST_POLL_DELAY_S = 3.0
_POLL_INTERVAL_S = 2.0

# Task names follow each provider's current docs (Dec 2026). hCaptcha is gone
# from all four providers; CapSolver/CapMonster also dropped FunCaptcha. A
# Cloudflare *challenge page* needs cf_clearance, not a widget token, so it is
# left to FMU's trusted checkbox click.
_TASK_TYPES: dict[str, dict[str, str]] = {
    "capsolver": {
        "recaptcha": "ReCaptchaV2TaskProxyLess",
        "recaptcha_enterprise": "ReCaptchaV2EnterpriseTaskProxyLess",
        "cloudflare_turnstile": "AntiTurnstileTaskProxyLess",
    },
    "2captcha": {
        "recaptcha": "RecaptchaV2TaskProxyless",
        "recaptcha_enterprise": "RecaptchaV2EnterpriseTaskProxyless",
        "cloudflare_turnstile": "TurnstileTaskProxyless",
        "funcaptcha": "FunCaptchaTaskProxyless",
    },
    "anticaptcha": {
        "recaptcha": "RecaptchaV2TaskProxyless",
        "recaptcha_enterprise": "RecaptchaV2EnterpriseTaskProxyless",
        "cloudflare_turnstile": "TurnstileTaskProxyless",
        "funcaptcha": "FunCaptchaTaskProxyless",
    },
    "capmonster": {
        "recaptcha": "RecaptchaV2Task",
        "recaptcha_enterprise": "RecaptchaV2EnterpriseTask",
        "cloudflare_turnstile": "TurnstileTask",
    },
}

# Optional page parameters (FMU name -> provider field) that raise token acceptance.
_EXTRA_FIELDS: dict[str, dict[str, str]] = {
    "capsolver": {"dataS": "recaptchaDataSValue", "sa": "pageAction"},
    "2captcha": {"dataS": "recaptchaDataSValue", "action": "action", "cdata": "data"},
    "anticaptcha": {"dataS": "recaptchaDataSValue"},
    "capmonster": {"dataS": "recaptchaDataSValue", "action": "pageAction", "cdata": "data"},
}

_API_HOSTS = {
    "capsolver": "https://api.capsolver.com",
    "2captcha": "https://api.2captcha.com",
    "anticaptcha": "https://api.anti-captcha.com",
    "capmonster": "https://api.capmonster.cloud",
}

_KEY_ENVS = {
    "capsolver": ("CAPSOLVER_API_KEY",),
    "2captcha": ("TWOCAPTCHA_API_KEY", "CAPTCHA2_API_KEY", "TWO_CAPTCHA_API_KEY"),
    "anticaptcha": ("ANTICAPTCHA_API_KEY", "ANTI_CAPTCHA_API_KEY"),
    "capmonster": ("CAPMONSTER_API_KEY", "CAP_MONSTER_API_KEY"),
}

_CONFIG_PATH = Path.home() / ".fmu" / "captcha_solver.json"
_cached_config: dict[str, str] | None | bool = None


class CaptchaSolverError(RuntimeError):
    pass


def _read_config_file() -> dict[str, str]:
    try:
        if _CONFIG_PATH.is_file():
            data = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if v}
    except (OSError, ValueError):
        pass
    return {}


def get_solver_config(*, refresh: bool = False) -> dict[str, str] | None:
    """Return {"provider", "api_key"} when a solver service is configured."""
    global _cached_config
    if _cached_config is not None and not refresh:
        return _cached_config if _cached_config else None
    cfg: dict[str, str] | None = None
    file_cfg = _read_config_file()
    provider = str(file_cfg.get("provider") or os.environ.get("FMU_CAPTCHA_SOLVER") or "").strip().lower()
    api_key = str(file_cfg.get("api_key") or "").strip()
    host_override = str(file_cfg.get("api_host") or os.environ.get("FMU_CAPTCHA_SOLVER_HOST") or "").strip().rstrip("/")
    if provider and provider in _API_HOSTS and api_key:
        cfg = {"provider": provider, "api_key": api_key}
    elif provider and provider in _API_HOSTS:
        for env in (*_KEY_ENVS.get(provider, ()), "FMU_CAPTCHA_API_KEY"):
            if os.environ.get(env, "").strip():
                cfg = {"provider": provider, "api_key": os.environ[env].strip()}
                break
    if cfg is None:
        for cand, envs in _KEY_ENVS.items():
            key = next((os.environ[e].strip() for e in envs if os.environ.get(e, "").strip()), "")
            if key:
                cfg = {"provider": cand, "api_key": key}
                break
        if cfg is None and os.environ.get("FMU_CAPTCHA_API_KEY", "").strip():
            cfg = {"provider": "capsolver", "api_key": os.environ["FMU_CAPTCHA_API_KEY"].strip()}
    if cfg is not None and host_override:
        cfg = {**cfg, "api_host": host_override}
    _cached_config = cfg if cfg else False
    return cfg


def solver_configured() -> bool:
    return get_solver_config() is not None


def _api_host(provider: str) -> str:
    cfg = get_solver_config()
    if cfg and cfg.get("api_host"):
        return str(cfg["api_host"])
    return _API_HOSTS[provider]


def _post_json(url: str, payload: dict[str, Any], timeout_s: float = 30.0) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            data = json.loads(exc.read().decode("utf-8", "replace"))
        except ValueError:
            raise CaptchaSolverError(f"solver API request failed: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise CaptchaSolverError(f"solver API request failed: {exc}") from exc
    if not isinstance(data, dict):
        raise CaptchaSolverError("solver API returned a non-object response")
    err_id = data.get("errorId")
    if err_id not in (None, 0, "0"):
        desc = data.get("errorDescription") or data.get("errorCode") or "unknown error"
        raise CaptchaSolverError(f"solver API error {err_id}: {desc}")
    return data


def solver_supports(kind: str) -> bool:
    cfg = get_solver_config()
    return bool(cfg and str(kind or "").lower() in _TASK_TYPES.get(cfg["provider"], {}))


def get_balance() -> float:
    cfg = get_solver_config()
    if not cfg:
        raise CaptchaSolverError("no CAPTCHA solver API key configured")
    data = _post_json(f"{_api_host(cfg['provider'])}/getBalance", {"clientKey": cfg["api_key"]})
    return float(data.get("balance") or 0.0)


def configure_solver(provider: str, api_key: str) -> float:
    """Validate a key with the provider's getBalance and persist it (0600)."""
    global _cached_config
    provider = provider.strip().lower()
    if provider not in _API_HOSTS:
        raise CaptchaSolverError(f"unknown provider {provider!r}; choose one of {', '.join(_API_HOSTS)}")
    previous = _cached_config
    _cached_config = {"provider": provider, "api_key": api_key.strip()}
    try:
        balance = get_balance()
    except CaptchaSolverError:
        _cached_config = previous
        raise
    _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(_CONFIG_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"provider": provider, "api_key": api_key.strip()}, fh)
    os.chmod(_CONFIG_PATH, 0o600)
    return balance


def submit_task(kind: str, sitekey: str, pageurl: str, *, enterprise: bool = False, extra: dict[str, Any] | None = None) -> str:
    """Create a solving task and return the task id."""
    cfg = get_solver_config()
    if not cfg:
        raise CaptchaSolverError("no CAPTCHA solver API key configured")
    provider = cfg["provider"]
    kind_norm = str(kind or "").lower()
    task_key = "recaptcha_enterprise" if enterprise and kind_norm == "recaptcha" else kind_norm
    task_type = _TASK_TYPES.get(provider, {}).get(task_key)
    if not task_type:
        raise CaptchaSolverError(f"provider {provider} does not support {kind_norm or 'this captcha'}")
    if not sitekey:
        raise CaptchaSolverError("no sitekey found on the page")
    task: dict[str, Any] = {
        "type": task_type,
        "websiteURL": pageurl,
        "websiteKey": sitekey,
    }
    for src, dst in _EXTRA_FIELDS.get(provider, {}).items():
        val = (extra or {}).get(src)
        if val:
            task[dst] = val
    if provider == "capsolver" and kind_norm == "cloudflare_turnstile":
        meta = {k: v for k, v in (("action", (extra or {}).get("action")), ("cdata", (extra or {}).get("cdata"))) if v}
        if meta:
            task["metadata"] = meta
    data = _post_json(f"{_api_host(provider)}/createTask", {"clientKey": cfg["api_key"], "task": task})
    task_id = data.get("taskId") or data.get("task_id")
    if not task_id:
        raise CaptchaSolverError(f"solver API returned no task id: {str(data)[:200]}")
    return str(task_id)


def poll_task(task_id: str, *, timeout_s: float = _SOLVER_TIMEOUT_S) -> str:
    """Poll a solver task until ready; return the solution token."""
    cfg = get_solver_config()
    if not cfg:
        raise CaptchaSolverError("no CAPTCHA solver API key configured")
    provider = cfg["provider"]
    deadline = time.monotonic() + max(5.0, float(timeout_s))
    url = f"{_api_host(provider)}/getTaskResult"
    time.sleep(_FIRST_POLL_DELAY_S)
    while time.monotonic() < deadline:
        data = _post_json(url, {"clientKey": cfg["api_key"], "taskId": task_id})
        status = str(data.get("status") or "").lower()
        if status == "failed":
            raise CaptchaSolverError(f"solver task {task_id} failed: {data.get('errorDescription') or data.get('errorCode') or 'unknown'}")
        if status == "ready":
            solution = data.get("solution") or {}
            if isinstance(solution, dict):
                for key in ("gRecaptchaResponse", "token", "cfTurnstileResponse", "text", "answer"):
                    val = solution.get(key)
                    if isinstance(val, str) and len(val) > 10:
                        return val
                for val in solution.values():
                    if isinstance(val, str) and len(val) > 30:
                        return val
            raise CaptchaSolverError(f"solver returned ready status without a usable token: {str(solution)[:200]}")
        time.sleep(_POLL_INTERVAL_S)
    raise CaptchaSolverError(f"solver task {task_id} timed out after {timeout_s:.0f}s")


def solve_token(
    kind: str,
    sitekey: str,
    pageurl: str,
    *,
    enterprise: bool = False,
    timeout_s: float = _SOLVER_TIMEOUT_S,
    extra: dict[str, Any] | None = None,
) -> str:
    """End-to-end: submit a solving task and wait for the token."""
    task_id = submit_task(kind, sitekey, pageurl, enterprise=enterprise, extra=extra)
    return poll_task(task_id, timeout_s=timeout_s)
