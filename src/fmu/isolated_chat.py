# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Private controls for a kept Chrome. The original owner still owns the only browser pipe."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
from urllib.parse import urlsplit

from fmu.autofill_extract import normalize_target_origin
from fmu.isolated_chrome import _connect, _directory
from fmu.mac_engine import USER_STOPPED_ERROR, is_user_stopped
from fmu.sessions import peer_pid, proc_info


def _parse(op, data):
    required = {"id", "target", "origin"}
    if op != "inspect":
        required.add("ref")
    if op in ("fill", "check", "send"):
        required.add("draft")
    if op == "send":
        required.add("proof")
    optional = {"frame"}
    if op == "inspect":
        optional.add("match")
    if (not isinstance(data, dict) or not required <= data.keys() <= required | optional
            or any(not isinstance(v, str) or not v.strip() for v in data.values())
            or not re.fullmatch("[a-f0-9]{32}", data["id"])
            or not re.fullmatch("[A-Fa-f0-9]{32}", data["target"])
            or any(not re.fullmatch("[a-f0-9]{64}", data[k]) for k in ("ref", "proof") if k in data)):
        raise ValueError("invalid private input")
    for origin in {data["origin"], data.get("frame", data["origin"])}:
        if (normalize_target_origin(origin) != origin or
                (not origin.startswith("https://") and urlsplit(origin).hostname not in ("127.0.0.1", "::1"))):
            raise ValueError("invalid origin")
    return data


def _owner(binding):
    key = binding["id"]
    with _connect(key, False) as client:
        owner = peer_pid(client)
        client.sendall(json.dumps({"op": "attach", "id": key}).encode() + b"\n")
        with client.makefile("rb") as stream:
            reply = json.load(stream)
    if (reply.get("id") != key or reply.get("targetId") != binding["target"]
            or reply.get("origin") != binding["origin"] or reply.get("kept") is not True):
        raise ValueError("target mismatch")
    lock = os.readlink(_directory(key) / "profile/SingletonLock")
    chrome = proc_info(int(lock.rsplit("-", 1)[-1]))
    driver = chrome and proc_info(chrome.ppid)
    if not driver or chrome.name != "Google Chrome" or driver.name != "node" or driver.ppid != owner:
        raise ValueError("owner mismatch")
    return chrome


def _read(proc):
    if not select.select([proc.stdout], [], [], 30)[0]:
        proc.kill()
        raise TimeoutError
    return json.loads(proc.stdout.readline())


def _chat(op, request):
    chrome = _owner(request)
    root = _directory(request["id"])
    helper = Path(__file__).with_name("native") / "isolated_chat.swift"
    # Serialize check/use across independent clients. Store no page text or drafts.
    with (root / "chat.key").open("a+b") as key:
        fcntl.flock(key, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not key.tell():
            key.write(secrets.token_bytes(32))
            key.flush()
        key.seek(0)
        # Compile once per disposable context, without replacing or restarting fmu-ax.
        binary = root / ("chat-" + hashlib.sha256(helper.read_bytes()).hexdigest())
        if not binary.exists():
            staging = root / "chat.build"
            subprocess.run(["/usr/bin/swiftc", str(helper), "-o", str(staging)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            staging.replace(binary)
            if _owner(request) != chrome or is_user_stopped():
                raise ValueError("target changed")
        msg = dict(request, pid=chrome.pid, op=op, secret=key.read().hex())
        with subprocess.Popen([str(binary)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            result = _read(proc)
            if result.get("ready"):
                if _owner(request) != chrome or is_user_stopped():
                    raise ValueError("target changed")
                # Never replay a press or fill, even if Chrome has not updated AX yet.
                token = request["proof"] if op == "send" else request["ref"]
                (root / f"chat.used.{op}.{token}").touch(exist_ok=False)
                proc.stdin.write("go\n")
                proc.stdin.flush()
                result = _read(proc)
            return result


def run(argv):
    parser = argparse.ArgumentParser(prog="fmu isolated chat", allow_abbrev=False,
        description="Private JSON on stdin only. Supply id, target, origin and optional frame origin. "
                    "Inspect accepts a literal match. Actions require the current frame ref. "
                    "Fill/check/send require draft. Send also requires proof from check and --confirm-send.")
    operations = ("inspect", "launcher", "history", "fill", "check", "send")
    parser.add_argument("op", choices=operations)
    parser.add_argument("--confirm-send", action="store_true")
    # argparse includes rejected values in its diagnostics. Keep private data out of errors.
    if any(value not in (*operations, "--confirm-send", "-h", "--help") for value in argv):
        parser.error("provide binding and content through private stdin only")
    args = parser.parse_args(argv)
    if (args.op == "send") != args.confirm_send or sys.stdin.isatty():
        print("Private stdin required. Only send requires --confirm-send.", file=sys.stderr)
        return 2
    if is_user_stopped():
        print(USER_STOPPED_ERROR, file=sys.stderr)
        return 1
    try:
        request = _parse(args.op, json.load(sys.stdin))
        result = _chat(args.op, request)
    except (ValueError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        print("Isolated chat unavailable, invalid binding or consumed approval.", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return int("error" in result)
