# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Run on an idle, unlocked Mac only. See PROTOCOL.md before collecting rows."""

import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import random
import re
import signal
import subprocess
import sys
import tempfile
import time

import tiktoken

HERE = Path(__file__).resolve().parent
RECIPES = HERE.parents[1] / "examples/cookbook"
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(RECIPES))
from guard import human_hid_interacted_recently  # noqa: E402
import client  # noqa: E402
import native  # noqa: E402
import orders  # noqa: E402

TASKS = ("form", "edit", "export")
ARMS = ("fmu", "driver")
PHASES = ("cold", "warm")


def schedule(seeds):
    rng = random.Random(414)
    for seed in range(seeds):
        for task in TASKS:
            for arm in rng.sample(ARMS, 2):
                yield seed, task, arm


@contextmanager
def deadline():
    def expired(*_):
        raise TimeoutError("30s budget")

    old = signal.signal(signal.SIGALRM, expired)
    signal.alarm(30)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class Session:
    def __init__(self, request, arm):
        self.request, self.arm = request, arm
        self.turns = []

    def call(self, name, **args):
        if len(self.turns) >= 16:
            raise RuntimeError("call budget")
        if self.arm == "driver":
            args["session"] = "orders"
        result = self.request("tools/call", {"name": name, "arguments": args})
        text = "\n".join(b["text"] for b in result["content"] if b["type"] == "text")
        payload = result.get("structuredContent", text)
        self.turns.append(
            (compact(args), payload if isinstance(payload, str) else compact(payload))
        )
        if result.get("isError") or text.startswith("Error:") or "! errors:" in text:
            raise RuntimeError(text[:220])
        return payload

    def setup(self, task):
        if self.arm == "fmu":
            if task == "edit":
                self.call("cua", code="return 1")
            else:
                self.call(
                    "cua",
                    code="tab=cua.createBrowserTab('headless','about:blank'); return tab.snapshot()",
                )
            return
        self.call("start_session")
        if task == "edit":
            return
        pid = self.call(
            "browser_prepare", allow_launch=True, profile={"mode": "isolated_new"}
        )["prepared_pid"]
        for _ in range(10):
            wins = self.call("list_windows", pid=pid)["windows"]
            if wins:
                break
            time.sleep(0.2)
        if len(wins) != 1:
            raise RuntimeError("isolated browser window unavailable")
        bound = self.call("get_browser_state", pid=pid, window_id=wins[0]["window_id"])
        if bound["binding_quality"] != "exact" or len(bound["tabs"]) != 1:
            raise RuntimeError("ambiguous binding")
        self.tab = dict(target_id=bound["target_id"], tab_id=bound["tabs"][0]["tab_id"])

    def form(self, url, value):
        if self.arm == "fmu":
            self.call("cua", code=f"return tab.goto('{url}').snapshot(full=True)")
            text = self.call(
                "cua",
                code=f"return tab.fill('Filter','{value}').click('Review').waitFor('Ready').diff()",
            )
        else:
            self.call("browser_navigate", url=url, **self.tab)

            def snapshot():
                return self.call(
                    "get_browser_state",
                    include_snapshot=True,
                    snapshot_format="semantic_v2",
                    **self.tab,
                )

            def ref(label):
                return next(x["ref"] for x in snapshot()["refs"] if x["name"] == label)

            self.call(
                "browser_type",
                ref=ref("Filter"),
                text=str(value),
                replace=True,
                **self.tab,
            )
            self.call("browser_click", ref=ref("Review"), **self.tab)
            for _ in range(5):
                text = snapshot()["outline"]
                if "Ready" in text:
                    break
                time.sleep(0.05)
        match = re.search(r"Ready (T\d+)", text)
        if not match:
            raise RuntimeError("missing rendered ticket")
        return match[1]

    def save(self, binary, pid, wid, ticket):
        if self.arm == "fmu":
            self.call("cua", **native.batch(binary.name, ticket))
        else:
            window = dict(pid=pid, window_id=wid)

            def token(label):
                state = self.call(
                    "get_window_state",
                    **window,
                    include_screenshot=False,
                    tree_format="elements",
                )
                return next(
                    e["element_token"] for e in state["elements"] if e["label"] == label
                )

            self.call(
                "set_value", **window, element_token=token("Ticket"), value=ticket
            )
            self.call("click", **window, element_token=token("Save"))

    def close(self, task):
        self.turns = []
        if self.arm == "driver":
            self.call("end_session")
        elif task != "edit":
            self.call("cua", code="return tab.close()")


def tokens(turns, encode):
    history = inputs = outputs = 0
    for args, result in turns:
        sent, got = len(encode(args)), len(encode(result))
        inputs += history + sent
        outputs += got
        history += sent + got
    return dict(calls=len(turns), input_tokens=inputs, payload_tokens=outputs)


def execute(session, task, server, value, binary, native_target):
    pid, wid, receipt = native_target
    ticket = server.ticket
    if task != "edit":
        ticket = session.form(server.url, value)
        if not server.order or server.order["id"] != value or ticket != server.ticket:
            raise RuntimeError("web receipt mismatch")
    if task != "form":
        session.save(binary, pid, wid, ticket)
        for _ in range(25):
            if receipt.exists():
                break
            time.sleep(0.02)
        if not receipt.exists() or receipt.read_text() != server.ticket:
            raise RuntimeError("native receipt mismatch")


@contextmanager
def sentinel(root):
    binary = root / "sentinel"
    subprocess.run(["swiftc", HERE / "Sentinel.swift", "-o", binary], check=True)
    with subprocess.Popen(
        [binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as proc:

        def send(line):
            print(line, file=proc.stdin, flush=True)
            report = json.loads(proc.stdout.readline())
            if "error" in report:
                raise InterruptedError(report["error"])
            return report

        try:
            time.sleep(0.7)
            yield send
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.terminate()


def driver_environment(root):
    home = root / "driver"
    temp = home / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    return dict(
        HOME=str(home),
        CFFIXED_USER_HOME=str(home),
        TMPDIR=str(temp) + "/",
        CUA_DRIVER_RS_HOME=str(home / ".cua-driver"),
        XDG_CONFIG_HOME=str(home / ".config"),
        PATH="/usr/bin:/bin:/usr/sbin:/sbin",
    )


def measure(row, send, action):
    if human_hid_interacted_recently(1):
        raise InterruptedError("physical user input")
    row["restore_before_job"] = send("foreground")["restored"]
    if row["restore_before_job"]:
        time.sleep(0.45)
    row["setup_inputs"] = send("start")["setup_inputs"]
    start = time.perf_counter()
    try:
        with deadline():
            action()
        row["status"] = "complete"
    except (
        RuntimeError,
        LookupError,
        StopIteration,
        TimeoutError,
        EOFError,
        subprocess.SubprocessError,
    ) as error:
        row.update(status="failed", error=str(error) or type(error).__name__)
    finally:
        row["ms"] = round((time.perf_counter() - start) * 1000, 2)
        time.sleep(0.08)
        row.update(send("stop"))


def repeat_reads(server, root, send, emit, encode, seeds):
    if server.order is None or not server.trace:
        raise RuntimeError("form prerequisite missing")

    def run(*args):
        return subprocess.check_output(
            ["fmu", *args], env=orders.environment(root), text=True, timeout=15
        )

    orders.learn(server, root, run)
    for seed in range(seeds):
        for phase in ("first", "second"):
            row = dict(seed=seed, task="repeat", arm="fmu", phase=phase)
            count = server.reads

            def read():
                cmd = ["site", "127.0.0.1", "orders", "--json"]
                out = run(*cmd)
                data = json.loads(out)
                row["engine_ms"] = data["ms"]
                row.update(tokens([(compact(cmd), out)], encode))
                if (
                    data["tier"] != "http"
                    or data["data"] != [server.order]
                    or server.reads != count + 1
                ):
                    raise RuntimeError("HTTP receipt mismatch")

            measure(row, send, read)
            emit(row)


def run(driver, seeds, output):
    if human_hid_interacted_recently(3):
        raise InterruptedError("requires an idle Mac")
    encode = tiktoken.get_encoding("o200k_base").encode_ordinary

    def emit(row):
        print(compact(row), file=output, flush=True)
        print(
            row["seed"],
            row["task"],
            row["arm"],
            row["phase"],
            row["status"],
            row.get("ms"),
            row.get("error", ""),
            flush=True,
        )
        if row.get("interrupted"):
            raise InterruptedError("operator input in sentinel")

    with tempfile.TemporaryDirectory(dir="/tmp") as tmp, orders.fixture() as server:
        root = Path(tmp)
        binary = native.build(root)
        env = orders.environment(root)
        denv = driver_environment(root)
        subprocess.run([driver, "telemetry", "disable"], env=denv, cwd=root, check=True)
        with sentinel(root) as send:
            for seed, task, arm in schedule(seeds):
                command = (
                    ["fmu", "mcp"]
                    if arm == "fmu"
                    else [driver, "mcp", "--direct", "--text-only"]
                )
                try:
                    with ExitStack() as stack:
                        start = time.perf_counter()
                        try:
                            with deadline():
                                request, info, tools = stack.enter_context(
                                    client.connect(
                                        command, env if arm == "fmu" else denv
                                    )
                                )
                                print(arm, info["version"], len(tools), flush=True)
                                session = Session(request, arm)
                                session.setup(task)
                                stack.callback(session.close, task)
                                target = (
                                    stack.enter_context(native.launch(binary))
                                    if task != "form"
                                    else (None, None, None)
                                )
                        except (
                            RuntimeError,
                            KeyError,
                            TimeoutError,
                            EOFError,
                        ) as error:
                            for phase in PHASES:
                                emit(
                                    dict(
                                        seed=seed,
                                        task=task,
                                        arm=arm,
                                        phase=phase,
                                        status="unavailable",
                                        error=str(error),
                                    )
                                )
                            continue
                        setup = round((time.perf_counter() - start) * 1000, 2)
                        for phase in PHASES:
                            row = dict(
                                seed=seed,
                                task=task,
                                arm=arm,
                                phase=phase,
                                setup_ms=setup,
                            )
                            value = 42 + 2 * seed + int(phase == "warm")
                            server.order = None
                            server.ticket = f"T{value * 7 + 11}"
                            if target[2]:
                                target[2].unlink(missing_ok=True)
                            session.turns = []
                            measure(
                                row,
                                send,
                                lambda: execute(
                                    session, task, server, value, binary, target
                                ),
                            )
                            row.update(tokens(session.turns, encode))
                            emit(row)
                finally:
                    if arm == "fmu":
                        subprocess.run(["fmu", "--shutdown"], env=env, check=True)
            repeat_reads(server, root, send, emit, encode, seeds)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("driver", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--pilot", action="store_true", help="one unscored seed")
    options = parser.parse_args()
    with options.output.open("x") as stream:
        run(options.driver.resolve(), 1 if options.pilot else 10, stream)
