#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Standalone tkinter foreground distraction app for zero-focus/zero-cursor-drift E2E tests."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import queue
import socket
import sys
import threading
import tkinter as tk
from typing import Any


def _resolve_top_hwnd(widget: tk.Tk) -> int:
    inner = int(widget.winfo_id())
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            ga_root = 2
            top = int(user32.GetAncestor(ctypes.c_void_p(inner), ga_root) or 0)
            if top:
                return top
            parent = int(user32.GetParent(ctypes.c_void_p(inner)) or 0)
            if parent:
                return parent
        except Exception:
            pass
    return inner


class DistractionGuiApp:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root = tk.Tk()
        self.root.title(args.title)
        self.root.geometry(args.geometry)

        self.key_events = 0
        self.mouse_events = 0
        self._cmd_queue: queue.Queue[tuple[dict[str, Any], threading.Event, dict[str, Any]]] = queue.Queue()
        self._stop_flag = False
        self._state_sock: socket.socket | None = None
        self.state_port: int | None = None

        self.header = tk.Label(
            self.root,
            text="FMU E2E Foreground Distraction Window",
            font=("TkDefaultFont", 12, "bold"),
            anchor="w",
        )
        self.header.pack(fill="x", padx=16, pady=(14, 8))

        # Neutral area for safe OS cursor anchoring before BackgroundIntrusionGuard starts
        self.anchor_zone = tk.Label(
            self.root,
            text="Neutral Anchor Zone — Keep Foreground Focus & Cursor Steady",
            bg="#e2e8f0",
            fg="#0f172a",
            width=64,
            height=8,
            relief="solid",
            bd=1,
        )
        self.anchor_zone.pack(fill="both", expand=True, padx=16, pady=8)

        entry_row = tk.Frame(self.root)
        entry_row.pack(fill="x", padx=16, pady=(4, 18))
        tk.Label(entry_row, text="Protected Input:", anchor="w").pack(side="left", padx=(0, 8))
        self.entry = tk.Entry(entry_row, width=42)
        self.entry.insert(0, "KEEP_UNTOUCHED")
        self.entry.pack(side="left", fill="x", expand=True)

        self.entry.bind("<Key>", self._on_key_event)
        self.root.bind("<Button-1>", self._on_mouse_event)
        self.root.protocol("WM_DELETE_WINDOW", self._request_quit)

        self.root.lift()
        self.entry.focus_force()
        self.root.update_idletasks()
        self.root.update()

        self.hwnd = _resolve_top_hwnd(self.root)
        self.pid = os.getpid()

        if args.state_port is not None:
            self._start_state_server(args.state_port)
        self._start_stdin_reader()
        self.root.after(20, self._poll_commands)

    def _on_key_event(self, _event: tk.Event[Any]) -> None:
        self.key_events += 1

    def _on_mouse_event(self, _event: tk.Event[Any]) -> None:
        self.mouse_events += 1

    def collect_state(self) -> dict[str, Any]:
        focused_widget = self.root.focus_get()
        focused = focused_widget is self.entry
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "title": self.root.title(),
            "text": self.entry.get(),
            "focused": focused,
            "key_events": self.key_events,
            "mouse_events": self.mouse_events,
        }

    def _request_quit(self) -> None:
        self._stop_flag = True
        try:
            self.root.quit()
        except Exception:
            pass

    def _handle_command(self, req: dict[str, Any]) -> dict[str, Any]:
        ev = threading.Event()
        box: dict[str, Any] = {}
        self._cmd_queue.put((req, ev, box))
        ev.wait(timeout=3.0)
        return box

    def _poll_commands(self) -> None:
        while not self._cmd_queue.empty():
            req, ev, box = self._cmd_queue.get_nowait()
            cmd = str(req.get("cmd") or "get_state")
            try:
                if cmd == "ping":
                    box["result"] = {"ok": True}
                elif cmd == "get_state":
                    box["result"] = self.collect_state()
                elif cmd == "quit":
                    box["result"] = self.collect_state()
                    self._stop_flag = True
                    self.root.after(10, self._request_quit)
                else:
                    box["error"] = f"unknown command: {cmd}"
            except Exception as exc:
                box["error"] = str(exc)
            finally:
                ev.set()
        if not self._stop_flag:
            self.root.after(20, self._poll_commands)

    def _start_stdin_reader(self) -> None:
        def _reader() -> None:
            while not self._stop_flag:
                try:
                    line = sys.stdin.readline()
                except Exception:
                    break
                if not line:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                    if not isinstance(req, dict):
                        req = {"cmd": "get_state"}
                except ValueError:
                    req = {"cmd": "get_state"}
                resp = self._handle_command(req)
                sys.stdout.write("CMD_RESP " + json.dumps(resp) + "\n")
                sys.stdout.flush()
                if req.get("cmd") == "quit":
                    break

        threading.Thread(target=_reader, daemon=True).start()

    def _start_state_server(self, port: int) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(8)
        self._state_sock = srv
        self.state_port = int(srv.getsockname()[1])

        def _serve() -> None:
            while not self._stop_flag:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    break
                try:
                    data = conn.recv(4096).decode("utf-8", errors="replace").strip()
                    req = json.loads(data) if data else {"cmd": "get_state"}
                    if not isinstance(req, dict):
                        req = {"cmd": "get_state"}
                    resp = self._handle_command(req)
                    conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
                except Exception as exc:
                    try:
                        conn.sendall((json.dumps({"error": str(exc)}) + "\n").encode("utf-8"))
                    except OSError:
                        pass
                finally:
                    conn.close()

        threading.Thread(target=_serve, daemon=True).start()

    def run(self) -> None:
        ready_parts = [f"READY hwnd={self.hwnd} pid={self.pid}"]
        if self.state_port is not None:
            ready_parts.append(f"state_port={self.state_port}")
        sys.stdout.write(" ".join(ready_parts) + "\n")
        sys.stdout.flush()
        try:
            self.root.mainloop()
        finally:
            self._stop_flag = True
            if self._state_sock is not None:
                try:
                    self._state_sock.close()
                except OSError:
                    pass
            try:
                state = self.collect_state()
                clean_text = str(state["text"]).replace("\r", " ").replace("\n", " ")
                focused_str = "true" if state["focused"] else "false"
                sys.stdout.write(
                    f"DISTRACTION_STATE text={clean_text} focused={focused_str} key_events={state['key_events']}\n"
                )
                sys.stdout.flush()
            except Exception:
                pass
            try:
                self.root.destroy()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="FMU E2E Windows GUI Distraction Fixture")
    parser.add_argument("--title", default="FMU E2E Foreground Distraction")
    parser.add_argument("--geometry", default="760x540+30+30")
    parser.add_argument("--state-port", type=int, default=None)
    args = parser.parse_args()
    app = DistractionGuiApp(args)
    app.run()


if __name__ == "__main__":
    main()
