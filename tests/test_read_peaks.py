# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from fmu import peaks, telemetry
from fmu.browser_session import BrowserTabSession
from fmu.cua_runtime import FasterMacUseRuntime, TabHandle


@pytest.fixture
def runtime():
    rt = FasterMacUseRuntime()
    try:
        yield rt
    finally:
        rt.shutdown()


def test_text_reads_order_caps_barriers_and_first_error(runtime, monkeypatch):
    run = runtime.execute_repl_code
    run('t = cua.createBrowserTab("headless", "data:text/html,<p id=a>first</p><p id=b>second</p>")')
    browser = runtime.browser
    calls = Mock(wraps=browser._eval_batch_handling_navigation)
    monkeypatch.setattr(browser, "_eval_batch_handling_navigation", calls)
    a, b = 'print(t.textValue("#a"))', 't.textValue("#b")'
    assert run("\n".join([a, b, b, a])) == "first\nsecond\nsecond\nfirst"
    assert calls.call_count == 1
    assert [x["selector"] for x in calls.call_args.args[1]["steps"]] == ["#a", "#b", "#b", "#a"]
    monkeypatch.setenv("FMU_MAX_EVAL_CHARS", "3")
    assert run(a + "\n" + b) == run(a) + "\n" + run(b)
    monkeypatch.delenv("FMU_MAX_EVAL_CHARS")
    calls.reset_mock()
    assert run(a + '\nx = t.textValue("#b")\nprint(t.textValue("#a" if x == "second" else "#b"))') == "first\nfirst"
    assert [len(c.args[1]["steps"]) for c in calls.call_args_list] == [1, 1, 1]
    assert run(a + '\nt.evalValue("document.querySelector(\'#a\').innerText = \'after\'; void 0")\n' + a) == "first\nafter"
    run("""t.evalValue("window.seen=0; Object.defineProperty(document.querySelector('#b'),'innerText',{get(){window.seen++;return 'late'}}); void 0")""")
    missing = 't.textValue("#missing")'
    with pytest.raises(RuntimeError) as single:
        run(missing)
    with pytest.raises(RuntimeError) as batch:
        run("\n".join([a, missing, b, 't.evalValue("window.seen=10")']))
    assert str(batch.value) == str(single.value)
    assert run('t.evalValue("window.seen")') == "0"


@pytest.mark.parametrize("replacement", [{"chrome_tab_id": 23}, {"profile_id": "other"}, {"window_id": 90}])
def test_stale_chrome_stays_serial_and_stops_at_same_target(runtime, monkeypatch, replacement):
    b = runtime.browser
    monkeypatch.setattr(b, "_is_session_alive", lambda sess: True)
    monkeypatch.setattr(b._ext_bridge, "_resolve_client_for_profile", lambda profile: None)
    for name, expected in [("a", 11), ("b", 22), ("c", 33)]:
        tab = TabHandle(runtime, name, mode="extension", chrome_tab_id=expected,
                        profile="pinned", window_id=80, defer_init=True)
        tab._uninitialized = False
        runtime._repl_env[name] = tab
        page = SimpleNamespace(chrome_tab_id=expected, profile_id="pinned", window_id=80)
        if name == "b":
            vars(page).update(replacement)
        session = BrowserTabSession(b, name, page, None, is_extension=True)
        session.enable_background_focus_emulation = Mock()
        session.ensure_runtime = Mock()
        b._tabs[name] = session
    reads = [f'{name}.textValue("#x")' for name in "abc"]
    with patch.object(b, "_create_tab_inner", side_effect=AssertionError), patch.object(
        b, "_check_chrome_target", wraps=b._check_chrome_target
    ) as checked, patch.object(
        b, "_eval_batch_handling_navigation", return_value={"rawEvalValues": ["first"]}
    ) as evaluate:
        with pytest.raises(ValueError) as one:
            runtime.execute_repl_code(reads[1])
        checked.reset_mock()
        with pytest.raises(ValueError) as many:
            runtime.execute_repl_code("\n".join(reads))
        assert str(one.value) == str(many.value)
        assert [c.args[1:] for c in checked.call_args_list] == [(11, "pinned", 80), (22, "pinned", 80)]
        assert evaluate.call_count == 1
        assert evaluate.call_args.args[0] is b._tabs["a"]
    b._tabs.clear()


def test_replaced_queued_page_never_rebinds(runtime):
    b = runtime.browser
    b._tabs["t1"] = object()
    with patch.object(b, "_create_tab_inner", side_effect=AssertionError):
        with pytest.raises(ValueError, match="original tab"):
            b.evaluate_value("", session="t1", mode="headless", text_reads=(object(), ["#a", "#b"]))
    b._tabs.clear()


def test_anonymous_windows_match_only_same_process_and_expire(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr(peaks, "time", SimpleNamespace(monotonic=clock, process_time=lambda: 1, time_ns=lambda: 100_000_000_000))
    sampler = peaks.Peaks()
    browser = SimpleNamespace(_pw_driver_pid=1, _pw_driver_start=1)
    canary = "https://private.invalid/title?otp=123456#secret"
    def tick(interval):
        if clock.return_value == 104:
            return True
        if clock.return_value == 102:
            with pytest.raises(ValueError), sampler.request():
                telemetry.record_perf_event({"ops": ["text", "text", canary], "agent": canary,
                                             "target": canary, "errors": [canary]}, sync=True)
                raise ValueError(canary)
        clock.return_value += interval
        return False
    snapshots = [{(11, 2, 0): 0, (22, 7, 0): 0}, {(11, 2, 0): 100, (22, 8, 0): 9999, (33, 101, 0): 100}, {}]
    with patch.object(peaks, "_tree", side_effect=snapshots), patch.object(telemetry, "_append_line"), sampler.request():
        sampler.sample(browser, SimpleNamespace(wait=tick))
    rows = sampler.report()
    assert canary not in json.dumps(rows)
    assert rows[0]["matched"] == rows[0]["born"] == 1 and rows[1]["matched"] == 0
    assert rows[0]["jobs"][0]["id"] == rows[1]["jobs"][1]["id"]
    assert rows[1]["jobs"][0]["ops"] == {"text": 2, "other": 1}
    assert rows[1]["jobs"][0]["id"] != rows[0]["jobs"][0]["id"]
    assert rows[0]["jobs"][0]["id"] != sampler.report()[0]["jobs"][0]["id"]
    assert telemetry.peak_counts.get() is None
    clock.return_value += 300
    assert sampler.report() == []
