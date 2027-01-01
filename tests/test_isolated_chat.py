# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""No browser needed. The opt-in native proof lives in verify_isolated_chat.py."""

import io
import json
import sys
from unittest.mock import Mock

import pytest

from fmu import isolated_chat as chat
from fmu.sessions import ProcInfo

BINDING = {"id": "1" * 32, "target": "A" * 32, "origin": "https://example.test"}
DRAFT = dict(BINDING, ref="2" * 64, draft="Synthetic only")
SEND = dict(DRAFT, proof="3" * 64)


@pytest.mark.parametrize("op,data", [
    ("inspect", dict(BINDING, id="1")),
    ("inspect", dict(BINDING, origin="http://example.test")),
    ("inspect", dict(BINDING, frame="https://example.test/path")),
    ("inspect", dict(BINDING, selector="button")),
    ("history", BINDING), ("launcher", DRAFT), ("fill", dict(DRAFT, draft="")),
    ("check", SEND), ("send", DRAFT),
])
def test_invalid_input_stops_before_attach(op, data, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    monkeypatch.setattr(chat, "_owner", Mock(side_effect=AssertionError))
    assert chat.run([op] + (["--confirm-send"] if op == "send" else [])) == 1
    out, err = capsys.readouterr()
    assert not out and "Synthetic" not in err and BINDING["id"] not in err


def test_send_needs_explicit_confirmation(monkeypatch):
    monkeypatch.setattr(chat, "_owner", Mock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(SEND)))
    assert chat.run(["send"]) == 2
    assert chat.run(["fill", "--confirm-send"]) == 2


def test_owner_requires_kept_target_and_exact_process_chain(monkeypatch):
    from unittest.mock import MagicMock
    sock = MagicMock()
    sock.__enter__.return_value = sock
    reply = dict(BINDING, targetId=BINDING["target"], kept=True)
    sock.makefile.side_effect = lambda *_: io.BytesIO(json.dumps(reply).encode())
    monkeypatch.setattr(chat, "_connect", lambda *_: sock)
    monkeypatch.setattr(chat, "peer_pid", lambda _: 11)
    monkeypatch.setattr(chat.os, "readlink", lambda _: "host-13")
    procs = {13: ProcInfo(13, 12, "Google Chrome", 1), 12: ProcInfo(12, 11, "node", 1)}
    monkeypatch.setattr(chat, "proc_info", procs.get)
    assert chat._owner(BINDING) == procs[13]
    for key, val in [("kept", False), ("targetId", "B" * 32), ("origin", "https://other.test")]:
        original = reply[key]
        reply[key] = val
        with pytest.raises(ValueError):
            chat._owner(BINDING)
        reply[key] = original
    procs[12] = ProcInfo(12, 99, "node", 1)
    with pytest.raises(ValueError):
        chat._owner(BINDING)


def test_one_use_even_if_response_lost(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    owner = ProcInfo(13, 12, "Google Chrome", 1)
    monkeypatch.setattr(chat, "_owner", lambda _: owner)
    monkeypatch.setattr(chat, "_directory", lambda _: tmp_path)
    monkeypatch.setattr(chat.subprocess, "run", lambda *a, **kw: (tmp_path / "chat.build").touch())
    child = MagicMock()
    monkeypatch.setattr(chat.subprocess, "Popen", child)
    replies = Mock(side_effect=[{"ready": True}, TimeoutError, {"ready": True}])
    monkeypatch.setattr(chat, "_read", replies)
    with pytest.raises(TimeoutError):
        chat._chat("send", SEND)
    with pytest.raises(FileExistsError):
        chat._chat("send", SEND)
    assert "Synthetic" not in str(child.call_args)
    writes = child.return_value.__enter__.return_value.stdin.write.call_args_list
    assert sum(call.args == ("go\n",) for call in writes) == 1
    assert all(b"Synthetic" not in item.read_bytes() for item in tmp_path.iterdir())
