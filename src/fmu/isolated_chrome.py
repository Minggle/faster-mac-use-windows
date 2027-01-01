# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""One owner per disposable Chrome. Its private pipe and original Page never change hands."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
from urllib.parse import urlsplit

from playwright.async_api import Error, async_playwright

from fmu.autofill_extract import normalize_target_origin
from fmu.mac_engine import USER_STOPPED_ERROR, is_user_stopped

_IDLE = 15 * 60


def _directory(key: str) -> Path:
    return Path("/tmp") / f"fmu-chrome-{key}"


def _url(value: str) -> str:
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        raise argparse.ArgumentTypeError("invalid URL") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or "\\" in value or any(c.isspace() for c in value)):
        raise argparse.ArgumentTypeError("expected an HTTP(S) URL without credentials")
    return value


async def _launch(chromium, profile: Path, stack: AsyncExitStack):
    # Supply the complete argument list. Playwright's usual automation defaults
    # include --no-sandbox. Never discover or connect to an existing browser.
    context = await chromium.launch_persistent_context(
        profile, channel="chrome", headless=False, no_viewport=True,
        ignore_default_args=True, timeout=15000,
        args=[f"--user-data-dir={profile}", "--remote-debugging-pipe", "--no-startup-window",
              "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
              "--disable-sync", "--enable-automation"],
    )
    stack.push_async_callback(context.close)
    browser = await context.browser.new_browser_cdp_session()
    args = (await browser.send("Browser.getBrowserCommandLine"))["arguments"]
    if [arg for arg in args if arg.startswith("--user-data-dir=")] != [f"--user-data-dir={profile}"]:
        raise ValueError("unexpected Chrome profile")
    async with context.expect_page(timeout=10000) as opened:
        target = await browser.send("Target.createTarget", {
            "url": "about:blank", "newWindow": True, "background": True,
        })
    page = await opened.value
    session = await context.new_cdp_session(page)
    info = (await session.send("Target.getTargetInfo"))["targetInfo"]
    if info["targetId"] != target["targetId"]:
        raise ValueError("ambiguous Chrome target")
    return page, session, target["targetId"]


async def _describe(page, session, target: str, url: str | None) -> dict:
    if page.is_closed() or page.context.pages != [page]:
        raise ValueError("stale or ambiguous Chrome target")
    if url:
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
    window = await session.send("Browser.getWindowForTarget", {"targetId": target})
    return {"isolation": "disposable-chrome-profile", "targetId": target,
            "windowId": window["windowId"], "windowState": window["bounds"]["windowState"],
            "origin": normalize_target_origin(page.url)}


async def _request(conn: socket.socket, key: str, initial: bool) -> dict:
    reader, writer = await asyncio.open_connection(sock=conn.dup())
    try:
        request = json.loads(await asyncio.wait_for(reader.readline(), timeout=3))
    finally:
        writer.close()
    allowed = ("create",) if initial else ("attach", "keep", "close")
    if not isinstance(request, dict) or request.get("id") != key or request.get("op") not in allowed:
        raise ValueError("invalid isolated Chrome request")
    if request.get("url") is not None:
        if request["op"] not in ("create", "attach") or not isinstance(request["url"], str):
            raise ValueError("invalid isolated navigation")
        _url(request["url"])
    return request


async def _serve(first: socket.socket, key: str, directory: Path) -> socket.socket | None:
    loop = asyncio.get_running_loop()
    async with AsyncExitStack() as stack:
        pw = await stack.enter_async_context(async_playwright())
        listener = stack.enter_context(socket.socket(socket.AF_UNIX))
        listener.setblocking(False)
        listener.bind(str(directory / "control"))
        listener.listen()
        try:
            page, session, target = await _launch(pw.chromium, directory / "profile", stack)
        except (Error, ValueError):
            await loop.sock_sendall(first, b'{"error":"Could not launch or verify isolated Chrome"}')
            return None
        closed = loop.create_future()
        page.once("close", lambda _: closed.set_result(None))
        kept = False
        conn = first
        while True:
            with conn:
                try:
                    request = await _request(conn, key, conn is first)
                    if request["op"] == "close":
                        # Acknowledge only after the browser has exited and its directory is gone.
                        return conn.dup()
                    if is_user_stopped():
                        reply = {"error": USER_STOPPED_ERROR}
                    else:
                        state = await _describe(page, session, target, request.get("url"))
                        kept |= request["op"] == "keep"
                        reply = {"id": key, "kept": kept, **state}
                except (Error, ValueError, argparse.ArgumentTypeError, asyncio.TimeoutError, ConnectionError):
                    reply = {"error": "isolated Chrome request failed or target stale/ambiguous"}
                try:
                    await loop.sock_sendall(conn, json.dumps(reply).encode())
                except ConnectionError:
                    if conn is first:
                        return None
                if conn is first and "error" in reply:
                    return None
            accept = loop.create_task(loop.sock_accept(listener))
            done, _ = await asyncio.wait((accept, closed), timeout=None if kept else _IDLE,
                                         return_when=asyncio.FIRST_COMPLETED)
            if accept not in done:
                accept.cancel()
                return None
            conn, _ = accept.result()


def _own(fd: int, key: str) -> None:
    directory = _directory(key)
    with socket.socket(fileno=fd) as first:
        first.setblocking(False)
        directory.mkdir(mode=0o700)
        identity = directory.stat()
        try:
            close = asyncio.run(_serve(first, key, directory))
        finally:
            if not os.path.samestat(identity, directory.lstat()):
                raise PermissionError("isolated directory was replaced")
            shutil.rmtree(directory)
        if close:
            with close:
                close.sendall(json.dumps({"id": key, "closed": True}).encode())


def _connect(key: str, create: bool) -> socket.socket:
    if create:
        client, owner = socket.socketpair()
        with owner:
            subprocess.Popen(
                [sys.executable, "-I", "-c",
                 "import sys; sys.path.insert(0,sys.argv[1]); from fmu.isolated_chrome import _own; "
                 "_own(int(sys.argv[2]),sys.argv[3])",
                 str(Path(__file__).resolve().parents[1]), str(owner.fileno()), key],
                pass_fds=(owner.fileno(),), start_new_session=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        return client
    directory = _directory(key)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe context directory")
    client = socket.socket(socket.AF_UNIX)
    client.settimeout(3)
    try:
        client.connect(str(directory / "control"))
    except OSError:
        client.close()
        raise
    return client


def run(argv: list[str]) -> int:
    if argv[:1] == ["chat"]:
        from fmu.isolated_chat import run as chat
        return chat(argv[1:])

    parser = argparse.ArgumentParser(
        prog="fmu isolated", description="Disposable full Chrome for human handoff. "
        "Idle profiles expire after 15 minutes. Keep until the original tab closes or explicit close. "
        "Close disposes of the entire isolated profile, including any extra tabs.")
    commands = parser.add_subparsers(dest="op", required=True)
    commands.add_parser("create").add_argument("url", type=_url)
    for op in ("attach", "keep", "close"):
        sub = commands.add_parser(op, allow_abbrev=False)
        sub.add_argument("id")
        if op == "attach":
            sub.add_argument("--goto", dest="url", type=_url)
    request = vars(parser.parse_args(argv))
    create = request["op"] == "create"
    if create:
        request["id"] = secrets.token_hex(16)
    elif not re.fullmatch("[a-f0-9]{32}", request["id"]):
        parser.error("expected the complete isolated context ID")
    if request["op"] != "close" and is_user_stopped():
        print(USER_STOPPED_ERROR, file=sys.stderr)
        return 1
    try:
        with _connect(request["id"], create) as client:
            client.settimeout(55 if create else 30)
            client.sendall(json.dumps(request).encode() + b"\n")
            with client.makefile("rb") as stream:
                reply = json.load(stream)
    except (OSError, json.JSONDecodeError):
        print("Error: isolated Chrome unavailable or unknown/stale context", file=sys.stderr)
        return 1
    if "error" in reply:
        print(reply["error"], file=sys.stderr)
        return 1
    if reply["id"] != request["id"]:
        print("Error: isolated Chrome identity mismatch", file=sys.stderr)
        return 1
    print(json.dumps(reply))
    return 0
