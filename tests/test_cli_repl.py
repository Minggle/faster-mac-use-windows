# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""REPL command-line inputs and daemon requests."""

import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
from unittest.mock import Mock, patch

import pytest

from fmu import cli, cua_runtime


@pytest.fixture
def runtime():
    rt = cua_runtime.FasterMacUseRuntime()
    yield rt
    rt.shutdown()
    rt.browser._cmd_q.put(None)


@pytest.mark.parametrize("method", ["eval", "text"])
def test_repl_assert_uses_returned_page_value(runtime, method):
    tab = Mock()
    getattr(tab, method + "Value").return_value = False
    runtime._repl_env["tab"] = tab
    with pytest.raises(AssertionError):
        runtime.execute_repl_code(f'assert tab.{method}("false")')


def test_repl_keeps_object_key_around_nested_comprehension(runtime):
    code = "obj = {values: [i for i in range(3)]}; return obj['values']"
    assert runtime.execute_repl_code(code) == "[0, 1, 2]"


def test_repl_join_preserves_generator_argument(runtime):
    code = 'chunk = [1, 2]; return "&".join(f"post_ids[]={i}" for i in chunk)'
    assert runtime.execute_repl_code(code) == "post_ids[]=1&post_ids[]=2"
    assert runtime.execute_repl_code('return [1, 2].join("&")') == "1&2"


def test_repl_chained_assignment_evaluates_once(runtime):
    make = Mock(return_value=42)
    runtime._repl_env["make"] = make
    assert runtime.execute_repl_code("a = b = make(); return a + b") == "84"
    make.assert_called_once_with()


def test_repl_string_literals_are_not_rewritten_twice(runtime):
    assert runtime.execute_repl_code('return "__STR_1__" + "!"') == "__STR_1__!"


@pytest.mark.parametrize("partial", ["", '{"runtimeVersion":', ConnectionResetError()])
def test_daemon_exit_during_handshake(partial):
    with patch.object(cli.socket, "socket") as sock:
        conn = sock.return_value.__enter__.return_value
        conn.makefile.return_value.__enter__.return_value.readline.side_effect = [partial]
        assert cli._daemon_handshake("fixture.sock", False) == (None, None)


def test_daemon_lock_still_excludes_newcomers_after_shutdown(tmp_path):
    from fmu.platform.macos import ipc as macos_ipc

    path = tmp_path / "daemon.sock"
    lock = tmp_path / "daemon.sock.lock"
    with lock.open("a") as waiter:
        # serve_runtime_daemon sets FMU_RUNTIME_SOCK for its child processes.
        with patch.dict(os.environ), patch.object(cua_runtime, "FasterMacUseRuntime"), patch.object(macos_ipc.socket, "socket") as sock:
            sock.return_value.accept.side_effect = OSError("server closed")
            cua_runtime.serve_runtime_daemon(str(path))
        fcntl.flock(waiter, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with lock.open("a") as newcomer, pytest.raises(BlockingIOError):
            fcntl.flock(newcomer, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.fixture
def daemon():
    with patch.object(cli, "execute_via_daemon", return_value="result") as execute:
        yield execute


def test_wait_errors_reach_json_cli_and_mcp(monkeypatch, daemon, capsys):
    request = {"code": 'tab.waitForValue("document.querySelector(\'p\')?.textContent", 90000)'}
    assert cli._estimate_request_wait_s(request) >= 90
    assert cli._estimate_request_wait_s({"code": "t.requireWait({'js':'ready()'}, 90000)"}) >= 90
    daemon.return_value = "Error: [WAIT_FAILED] timed out"
    monkeypatch.setattr(sys, "argv", ["fmu", json.dumps(request)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert capsys.readouterr().out.strip() == daemon.return_value
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cua", "arguments": request}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(msg) + "\n"))
    cli._serve_mcp_loop(None)
    assert json.loads(capsys.readouterr().out)["result"]["isError"]


@pytest.mark.parametrize("request_body", [
    {"saveMacro": {"steps": [{"waitFor": {"js": "false", "required": True}}]}},
    {"steps": [{"waitFor": {"required": True, "js": "false"}}, {"eval": "++count"}]},
    {"parallel": [{"steps": [{"op": " wait ", "required": True, "js": "false"}]}]},
])
def test_required_wait_refuses_missing_capability_and_replacement_peer(request_body):
    with patch.object(cli, "_daemon_handshake") as handshake, patch.object(cli.socket, "socket") as sock:
        handshake.return_value = (cli.__version__, None)
        assert "lacks condition waits" in cli.execute_via_daemon(request_body, "fmu")
        sock.assert_not_called()
        handshake.return_value = (cli.__version__, 42)
        with patch("fmu.request.peer_pid", return_value=43):
            assert "changed before dispatch" in cli.execute_via_daemon(request_body, "fmu")
        sock.return_value.sendall.assert_not_called()


@pytest.mark.parametrize("expression", [
    't.waitForValue("undefined", 90000)',
    't.wait_for_value("document.querySelector(\'p\')?.textContent", timeoutMs=90000)',
])
@pytest.mark.parametrize("seconds,reply", [(40, "early"), (90, "ready"), (95, "Error: timed out")])
def test_required_wait_listener_budget(expression, seconds, reply):
    with (
        patch.object(cli, "_daemon_handshake", return_value=(cli.__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(cli.socket, "socket") as sock,
        patch.object(cli.time, "perf_counter", side_effect=[0, seconds]),
    ):
        sock.return_value.recv.side_effect = [TimeoutError(), reply.encode(), b""]
        assert cli.execute_via_daemon({"code": expression}, "fmu") == reply
        sock.return_value.sendall.assert_called_once()


@pytest.mark.parametrize("code", [
    't.wait(30000).requireWait("Ready", 30000).evalValue("++n")',
    't.wait(ms=30000).requireWait("Ready", timeoutMs=30000).evalValue("++n")',
    't.wait(30000).requireWait("Ready", timeout_s=30).evalValue("++n")',
    't.wait(30000).waitForValue("document.querySelector(\'p\')?.textContent", 30000)',
    't.wait(30000).wait_for_value("ready()", timeoutMs=30000)',
    't.waitForEval("ready()", 10000).wait(20000).wait(5000).requireWait("ok", 25000)',
    't.requireWait("Ready", timeoutMs=30000).requireWait("Ready", 30000)',
    'time.sleep(10)\nt.wait(20000).waitForValue("ready()", timeoutMs=30000)',
])
def test_required_wait_mixed_listener_counts_each_wait_once(code):
    assert cli._estimate_request_wait_s({"code": code}) == 60
    with (
        patch.object(cli, "_daemon_handshake", return_value=(cli.__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(cli.socket, "socket") as sock,
        patch.object(cli.time, "perf_counter", side_effect=[0, 60, 65]),
    ):
        sock.return_value.recv.side_effect = [TimeoutError(), TimeoutError(), b"1", b""]
        assert cli.execute_via_daemon({"code": code}, "fmu") == "1"
        sock.return_value.sendall.assert_called_once()


@pytest.mark.parametrize("verb", ["waitFor", "wait_for", "waitfor", "waitUntil", "waituntil", "wait"])
@pytest.mark.parametrize("timeout", [
    {"timeout": 60}, {"timeout_s": 60}, {"timeoutSeconds": 60},
    {"timeout_ms": 60000}, {"timeoutMs": 60000},
])
def test_required_wait_structured_listener_delivers_one_late_reply(verb, timeout):
    step = {verb: {"text": "Ready", "required": True, **timeout}}
    body = {"mode": "headless", "steps": [step, {"eval": "++n"}]}
    payload = (json.dumps(body) + "\n").encode()
    assert cli._estimate_request_wait_s(body) == 60
    with (
        patch.object(cli, "_daemon_handshake", return_value=(cli.__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(cli.socket, "socket") as sock,
        patch.object(cli.time, "perf_counter", side_effect=[0, 50]),
    ):
        sock.return_value.recv.side_effect = [TimeoutError(), b"1", b""]
        assert cli.execute_via_daemon(body, "fmu") == "1"
        sock.return_value.sendall.assert_called_once_with(payload)


def test_required_wait_structured_precedence_defaults_and_sequential_budget():
    from fmu.request import normalize_step_dict

    for required in (False, True):
        for op in (" waitFor ", "wait_for", "waituntil", "wait", "waitForEval", "wait_for_change"):
            for field in ("op", "action"):
                step = {field: op, "js": "ready", "required": required, "captchaHandoff": False}
                for fields, ms in [
                    ({"timeout": "0.25"}, 250), ({"timeout": 120}, 120000), ({"timeout": 121}, 121),
                    ({"timeoutMs": 0, "timeout_s": 60}, 0),
                    ({"timeout_ms": 1500, "timeout_s": 30}, 1500),
                    ({"timeout_s": 2, "timeoutSeconds": 3, "timeout": 4}, 2000),
                ]:
                    raw = {**step, **fields}
                    assert normalize_step_dict(raw)["timeoutMs"] == ms
                    assert cli._estimate_request_wait_s({"steps": [raw]}) == ms / 1000
    steps = [
        {"wait": 30000}, {"sleep": 5000}, {"delay": 2000},
        {"waitFor": {"text": "A", "timeout": 60}, "timeout": 15},
        {"wait": {"js": "ready", "required": True, "timeout_s": 10}},
        {"waitUntil": "B"}, {"wait_for": {"text": "C", "ms": 3000}},
    ]
    assert cli._estimate_request_wait_s({"steps": steps}) == 70
    assert cli._estimate_request_wait_s({"steps": [{"waitFor": {"timeout_s": 140}}]}) == 120
    short = {"op": "waitFor", "text": "Ready", "timeout": 0.25}
    assert cli._estimate_request_wait_s({"steps": [short]}) == 300.25
    assert cli._estimate_request_wait_s({"steps": [{**short, "required": True}]}) == 0.25


@pytest.mark.parametrize("body", [
    {"code": 't.callTool("checked").diff()'},
    {"steps": [{"op": "webmcp", "name": "checked"}]},
    {"code": 'fn=t.requireWait\nfn("Ready", 60000).evalValue("++n")'},
    {"code": 'read=t.wait_for_value\nread("window.ready", 60000)'},
])
def test_required_wait_declared_total_reaches_listener_and_peer_once(body):
    assert cli.listener_timeout_s(body) == 45
    assert cli.listener_timeout_s({**body, "timeout": 90000}) == 180
    req = {**body, "timeout": 90}
    assert cli.listener_timeout_s(req) == 90
    with (
        patch.object(cli, "_daemon_handshake", return_value=(cli.__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(cli.socket, "socket") as sock,
        patch.object(cli.time, "perf_counter", side_effect=[0, 50]),
    ):
        sock.return_value.recv.side_effect = [TimeoutError(), b"1", b""]
        assert cli.execute_via_daemon(req, "fmu") == "1"
        sock.return_value.sendall.assert_called_once_with((json.dumps(req) + "\n").encode())


def test_required_wait_short_listener_and_old_handle_failure():
    for code in ('t.waitForValue("undefined", 60)', 't.wait_for_value("0", timeoutMs=60)', 't.requireWait("ok", 60)'):
        assert cli._estimate_request_wait_s({"code": code}) < 20
    assert cli._estimate_request_wait_s({"code": 't.waitForValue("undefined", dynamic)'}) >= 120
    with (
        patch.object(cli, "_daemon_handshake", return_value=(cli.__version__, 42)),
        patch("fmu.request.peer_pid", return_value=42),
        patch.object(cli.socket, "socket") as sock,
    ):
        for result in ("2", "T42", "Error: 'TabHandle' object has no attribute 'requireWait'"):
            sock.return_value.recv.side_effect = [result.encode(), b""]
            out = cli.execute_via_daemon({"code": "fn()"}, "fmu")
            assert ("[WAIT_FAILED]" in out) if result.startswith("Error") else out == result
        assert sock.return_value.sendall.call_count == 3


def test_inline_code_preserves_js_escapes(monkeypatch, daemon, capsys):
    code = r'''tab.evalValue(r"() => /\d+\s+'quoted'/.test(document.title)")'''
    monkeypatch.setattr(sys, "argv", ["fmu", "repl", code])
    cli.main()
    assert daemon.call_args.args[0] == {"code": code}
    assert capsys.readouterr().out == "result\n"


@pytest.mark.parametrize("args", [["-"], []])
def test_stdin(monkeypatch, daemon, args):
    code = "for i in range(2):\n    print(i)\n"
    monkeypatch.setattr(sys, "argv", ["fmu", "repl", *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(code))
    cli.main()
    assert daemon.call_args.args[0] == {"code": code}


@pytest.mark.parametrize("flag", ["-s", "--session-label"])
def test_utf8_file_and_flags(tmp_path, monkeypatch, daemon, flag):
    script = tmp_path / "my script.py"
    code = "print('你好')\n"
    script.write_text(code, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["fmu", "repl", flag, "My task", f"@{script}", "--timeout", "2.5"])
    cli.main()
    assert daemon.call_args.args[0] == {"code": code, "sessionLabel": "My task", "timeout": 2.5}


@pytest.mark.parametrize("args, stdin", [([""], "ignored"), (["  "], ""), (["-"], "\n"), ([], "")])
def test_empty_code(monkeypatch, daemon, capsys, args, stdin):
    monkeypatch.setattr(sys, "argv", ["fmu", "repl", *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "code cannot be empty" in capsys.readouterr().err
    daemon.assert_not_called()


def test_missing_code_on_tty(monkeypatch, daemon, capsys):
    monkeypatch.setattr(sys, "argv", ["fmu", "repl"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "provide Python code" in capsys.readouterr().err
    daemon.assert_not_called()


@pytest.mark.parametrize("contents", [None, b"\xff", b""])
def test_invalid_script(tmp_path, monkeypatch, daemon, capsys, contents):
    script = tmp_path / "bad.py"
    if contents is not None:
        script.write_bytes(contents)
    monkeypatch.setattr(sys, "argv", ["fmu", "repl", f"@{script}"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    expected = "code cannot be empty" if contents == b"" else str(script)
    assert expected in capsys.readouterr().err
    daemon.assert_not_called()


@pytest.mark.parametrize("reply", [
    "Error: No Chrome tab found with tabId=43",
    "# web tab=t1\n! errors: step 1 (fill): target not found\n= unchanged",
    '# web tab=t1 group="Agent" els=1 crc=7779ee07 seq=2 ms=57.0\n! errors: step 1 (click): target not found (@u1)\n= unchanged (crc=7779ee07, seq=2)',
    "=== [agent-1] ===\n! error: RuntimeError: Form step failed",
])
def test_form_failures_reach_mcp(monkeypatch, daemon, capsys, reply):
    daemon.return_value = reply
    request = {"chromeTabId": 43, "steps": [{"fill": {"selector": "#test", "value": "dummy"}}]}
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cua", "arguments": request}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(msg) + "\n"))
    cli._serve_mcp_loop(None)
    assert json.loads(capsys.readouterr().out)["result"]["isError"]


def test_cookbook_mcp_clients_recover_from_stale_click_is_error(tmp_path):
    root = Path(__file__).resolve().parents[1]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    launcher = bin_dir / "faster-mac-use"
    launcher.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import sys
            sys.path.insert(0, {str(root / "src")!r})
            from unittest.mock import patch
            from fmu import cli

            if sys.argv[1:] == ["--shutdown"]:
                print("# fmu daemon stopped")
                raise SystemExit(0)
            if sys.argv[1:] != ["mcp"]:
                raise SystemExit(f"unexpected args: {{sys.argv[1:]}}")

            clicked_review = False

            def fake_daemon(req, _entry):
                global clicked_review
                code = str(req.get("code") or "")
                if "createBrowserTab" in code:
                    return '# web tab=t1\\n@u1 button "Review"'
                if "tab.click('@u1')" in code:
                    if not clicked_review:
                        clicked_review = True
                        return '# web tab=t1\\n- @u1 button "Review"\\n+ @u2 button "Confirm"'
                    return (
                        '# web tab=t1 group="Agent" els=1 crc=7779ee07 seq=2 ms=57.0\\n'
                        '! errors: step 1 (click): target not found (@u1)\\n'
                        '= unchanged (crc=7779ee07, seq=2)'
                    )
                if "tab.snapshot(full=True)" in code:
                    return '# web tab=t1\\n@u2 button "Confirm"'
                if "tab.click('@u2')" in code:
                    return '# web tab=t1\\n~ @u2 button "Saved"'
                if "tab.close()" in code:
                    return "# web tab=t1 closed"
                raise AssertionError(f"unexpected request: {{req!r}}")

            with patch.object(cli, "execute_via_daemon", side_effect=fake_daemon):
                cli._serve_mcp_loop(None)
            """
        ),
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}

    py_out = subprocess.check_output(
        [sys.executable, str(root / "examples" / "cookbook" / "client.py")],
        env=env,
        text=True,
        timeout=30,
    )
    assert "Recovered @u1 → @u2 Saved" in py_out
    assert "# web tab=t1 closed" in py_out

    node = shutil.which("node")
    if node:
        ver = subprocess.check_output([node, "-p", "process.versions.node"], text=True).strip()
        parts = ver.split(".")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit() and (int(parts[0]), int(parts[1])) >= (22, 6):
            ts_out = subprocess.check_output(
                [node, "--experimental-strip-types", str(root / "examples" / "cookbook" / "client.mts")],
                env=env,
                text=True,
                timeout=30,
            )
            assert "Recovered @u1 → @u2 Saved" in ts_out
            assert "# web tab=t1 closed" in ts_out


@pytest.mark.parametrize("request_body", [
    {"chromeTabId": 43, "steps": [{"op": "fill", "selector": "#test", "value": "dummy"}]},
    {"session": "t1", "steps": [{"fill": {"selector": "#test", "value": "dummy"}}]},
    {"code": "cua.getTab(43).fill('#test', 'dummy').diff()"},
    {"chromeTabId": 43, "prepareAutofill": True},
    {"parallel": [{"autofillPlan": {"chromeTabId": 43}}]},
])
@pytest.mark.parametrize("version", ["1.0.2", cli.__version__])
def test_form_actions_require_capable_daemon(request_body, version):
    with patch.object(cli, "_daemon_handshake", return_value=(version, None)) as handshake, \
            patch.object(cli.socket, "socket") as sock:
        assert "lacks form target binding" in cli.execute_via_daemon(request_body, "fmu")
        assert handshake.call_args.args[1] == "formTargets"
        sock.assert_not_called()
