# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""REPL command-line inputs and daemon requests."""

import io
import sys
from unittest.mock import patch

import pytest

from fmu import cli


@pytest.fixture
def daemon():
    with patch.object(cli, "execute_via_daemon", return_value="result") as execute:
        yield execute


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
