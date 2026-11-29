#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Standalone tkinter GUI target app for real Windows UIA/Win32 E2E testing."""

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


class TargetGuiApp:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root = tk.Tk()
        self.root.title(args.title)
        self.root.geometry(args.geometry)

        self.submit_count = 0
        self.custom_canvas_clicks = 0
        self.secondary_win: tk.Toplevel | None = None
        self._cmd_queue: queue.Queue[tuple[dict[str, Any], threading.Event, dict[str, Any]]] = queue.Queue()
        self._stop_flag = False
        self._state_sock: socket.socket | None = None
        self.state_port: int | None = None

        # 1. Status Label + Submit Button (UIA InvokePattern / Win32 BM_CLICK)
        self.status_var = tk.StringVar(value="Status: idle")
        self.status_label = tk.Label(self.root, textvariable=self.status_var, anchor="w")
        self.status_label.pack(fill="x", padx=12, pady=(10, 4))

        self.submit_btn = tk.Button(
            self.root,
            text="Submit Action",
            command=self._on_submit,
        )
        self.submit_btn.pack(anchor="w", padx=12, pady=4)

        # 2. Entry (UIA ValuePattern / Win32 WM_SETTEXT)
        entry_frame = tk.Frame(self.root)
        entry_frame.pack(fill="x", padx=12, pady=4)
        self.entry_label = tk.Label(entry_frame, text="Target Input", anchor="w")
        self.entry_label.pack(side="left", padx=(0, 8))
        self.entry_var = tk.StringVar(value="")
        self.entry = tk.Entry(entry_frame, textvariable=self.entry_var, width=28)
        self.entry.pack(side="left", fill="x", expand=True)

        # 3. Checkbutton (UIA TogglePattern)
        self.feature_var = tk.BooleanVar(value=False)
        self.check_btn = tk.Checkbutton(
            self.root,
            text="Enable Feature",
            variable=self.feature_var,
        )
        self.check_btn.pack(anchor="w", padx=12, pady=4)

        # 4. Listbox (UIA SelectionItemPattern)
        list_frame = tk.Frame(self.root)
        list_frame.pack(fill="x", padx=12, pady=4)
        tk.Label(list_frame, text="Target Options", anchor="w").pack(anchor="w")
        self.listbox = tk.Listbox(list_frame, height=3, exportselection=False)
        for item in ("Alpha", "Beta", "Gamma"):
            self.listbox.insert("end", item)
        self.listbox.pack(fill="x")

        # 5. Secondary Window Spawn Button
        self.secondary_btn = tk.Button(
            self.root,
            text="Open Secondary",
            command=self._open_secondary,
        )
        self.secondary_btn.pack(anchor="w", padx=12, pady=4)

        # 6. Explicit Non-UIA / Owner-Drawn Custom Canvas (anti-fallback boundary widget)
        self.custom_canvas = tk.Canvas(
            self.root,
            width=240,
            height=42,
            bg="#1e293b",
            highlightthickness=1,
            highlightbackground="#475569",
        )
        self.custom_canvas.create_rectangle(4, 4, 236, 38, fill="#0f172a", outline="#38bdf8", width=2)
        self.custom_canvas.create_text(
            120,
            21,
            text="Custom Unexposed Canvas",
            fill="#f8fafc",
            font=("TkDefaultFont", 10, "bold"),
        )
        self.custom_canvas.bind("<Button-1>", self._on_custom_canvas_click)
        self.custom_canvas.pack(anchor="w", padx=12, pady=(4, 10))

        self.root.protocol("WM_DELETE_WINDOW", self._request_quit)

        self.root.update_idletasks()
        self.root.update()
        if args.multi_window:
            self._open_secondary()
            self.root.update_idletasks()
            self.root.update()
        if args.minimized:
            self.root.iconify()
            self.root.update_idletasks()
            self.root.update()

        self.hwnd = _resolve_top_hwnd(self.root)
        self.pid = os.getpid()

        if args.state_port is not None:
            self._start_state_server(args.state_port)
        self._start_stdin_reader()
        self.root.after(20, self._poll_commands)

    def _on_submit(self) -> None:
        self.submit_count += 1
        self.status_var.set(f"Status: clicked {self.submit_count}")

    def _on_custom_canvas_click(self, _event: tk.Event[Any]) -> None:
        self.custom_canvas_clicks += 1

    def _open_secondary(self) -> None:
        if self.secondary_win is not None and self.secondary_win.winfo_exists():
            return
        win = tk.Toplevel(self.root)
        win.title("FMU E2E Secondary Window")
        win.geometry("320x220+140+140")
        tk.Label(win, text="Secondary Window Active").pack(padx=12, pady=12)
        tk.Button(win, text="Secondary OK", command=win.destroy).pack(pady=6)
        self.secondary_win = win

    def collect_state(self) -> dict[str, Any]:
        sel_indices = list(self.listbox.curselection())
        selected_items = [str(self.listbox.get(idx)) for idx in sel_indices]
        secondary_open = bool(self.secondary_win is not None and self.secondary_win.winfo_exists())
        return {
            "hwnd": self.hwnd,
            "pid": self.pid,
            "title": self.root.title(),
            "submit_count": self.submit_count,
            "status_text": self.status_var.get(),
            "entry_text": self.entry_var.get(),
            "feature_enabled": bool(self.feature_var.get()),
            "selected_items": selected_items,
            "secondary_open": secondary_open,
            "custom_canvas_clicks": self.custom_canvas_clicks,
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
                sys.stdout.write("TARGET_STATE " + json.dumps(state) + "\n")
                sys.stdout.flush()
            except Exception:
                pass
            try:
                self.root.destroy()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="FMU E2E Windows GUI Target Fixture")
    parser.add_argument("--title", default="FMU E2E Target App")
    parser.add_argument("--geometry", default="480x360+80+80")
    parser.add_argument("--minimized", action="store_true")
    parser.add_argument("--multi-window", action="store_true")
    parser.add_argument("--state-port", type=int, default=None)
    args = parser.parse_args()
    app = TargetGuiApp(args)
    app.run()


if __name__ == "__main__":
    main()
