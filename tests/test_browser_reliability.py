# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.

import threading
from unittest.mock import Mock

import pytest

from fmu.browser_engine import BrowserEngine
from fmu.browser_session import BrowserTabSession
from fmu.cua_runtime import CuaNamespace, TabHandle
from fmu.ext_bridge import ExtensionWebSocketBridge, _BridgeClient


@pytest.fixture
def browser():
    engine = BrowserEngine()
    yield engine
    engine._cmd_q.put(None)
    engine._worker.join(timeout=2)


def test_reopen_keeps_tabs_closed_during_rpc(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("FMU_CLOSED_TABS_LOG", str(tmp_path / "history"))
    browser._record_closed_tabs([{"tabId": 7, "url": "https://a.example"}])

    def reopen(*args, **kwargs):
        browser._record_closed_tabs([{"tabId": 8, "url": "https://b.example"}])
        return {"tabId": 9}

    bridge = Mock(call_rpc=reopen)
    monkeypatch.setattr(browser, "_require_ext_bridge", lambda: bridge)
    assert browser.reopen_last_closed_tab()["tabId"] == 9
    assert [t["tabId"] for t in browser.list_closed_tabs()] == [8]


def test_preview_failure_does_not_strand_worker(browser):
    started = threading.Event()
    release = threading.Event()

    def preview():
        started.set()
        release.wait(2)
        raise IndexError("preview frame missing")

    browser._cmd_q.put((preview, None, None))
    assert started.wait(2)
    done, result = threading.Event(), []
    browser._cmd_q.put((lambda: 42, done, result))
    release.set()
    assert done.wait(2)
    assert result == [42, None]


def test_playwright_eviction_keeps_disconnected_extension_tabs(browser):
    browser._ext_bridge_inst = Mock()
    browser._ext_bridge_inst.is_connected.return_value = False
    browser._tabs["chrome"] = BrowserTabSession(browser, "chrome", Mock(), None, is_extension=True)
    browser._tabs["headless"] = BrowserTabSession(browser, "headless", Mock(), None)
    browser._evict_dead_browser()
    assert list(browser._tabs) == ["chrome"]


@pytest.mark.parametrize("scope", ["agent", "cursor"])
def test_retry_evicts_only_failed_agents_default_tab(browser, monkeypatch, scope):
    browser._tabs.update({"t1": object(), "writer:t1": object()})
    run = Mock(side_effect=[RuntimeError("No tab with id 17"), "retried"])
    monkeypatch.setattr(browser, "_execute_batch_inner", run)
    assert browser._execute_batch_with_retry({scope: "writer"}) == "retried"
    assert list(browser._tabs) == ["t1"]


def test_closed_tab_stops_navigation_retry(monkeypatch):
    page = Mock(chrome_tab_id=17)
    page.is_closed.return_value = False
    page.evaluate.side_effect = RuntimeError("Execution context was destroyed")
    page._bridge.call_rpc.return_value = {"found": False}
    session = BrowserTabSession(None, "t1", page, None, is_extension=True)
    monkeypatch.setattr("fmu.browser_session.time.sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="Tab 17 was closed"):
        session.ensure_runtime(force=True)
    assert page.evaluate.call_count == 1


def test_reload_invalidates_page_runtime(browser):
    url = "https://example.org/"
    page = Mock(url=url)
    session = BrowserTabSession(browser, "t1", page, None, last_url=url)
    session.ensure_runtime()
    session._on_playwright_main_nav(page.main_frame)
    session.ensure_runtime()
    assert page.evaluate.call_count == 2


def test_toolbar_action_uses_live_tab_id(browser, monkeypatch):
    page = Mock(chrome_tab_id=17, url="https://example.org/")
    browser._tabs["t1"] = BrowserTabSession(browser, "t1", page, None, is_extension=True)
    runtime = Mock(browser=browser)
    tab = TabHandle(runtime, "t1", defer_init=True)
    monkeypatch.setattr(browser, "execute_batch", Mock())
    monkeypatch.setattr(browser, "get_live_tab_url", lambda tid: page.url)
    CuaNamespace(runtime).triggerExtensionAction("demo", tab)
    browser.execute_batch.assert_called_with(
        {"triggerExtensionAction": {"id": "demo", "chromeTabId": 17, "url": page.url}}
    )


def test_disconnect_during_default_profile_wait(monkeypatch):
    monkeypatch.setattr("fmu.ext_bridge.get_profile_prefs", lambda: ("away", {}))
    monkeypatch.setattr(ExtensionWebSocketBridge, "_start_server", lambda self: None)
    bridge = ExtensionWebSocketBridge(preferred_port=0)
    client = _BridgeClient("c1", Mock())
    client.profile_id = "here"
    client.hello_info = {"profileId": "here"}
    bridge._seen_profile_ids.update({"here", "away"})
    with pytest.raises(ConnectionError, match="No MV3 extension connected"):
        bridge._pick_default_client([client], wait_for_configured_s=0.01)


def test_bridge_routes_only_after_hello(monkeypatch):
    monkeypatch.setattr(ExtensionWebSocketBridge, "_start_server", lambda self: None)
    bridge = ExtensionWebSocketBridge(preferred_port=0)
    sock = Mock()
    sock.recv.return_value = b"GET /ext HTTP/1.1\r\nSec-WebSocket-Key: test\r\n\r\n"
    snapshots = []

    def receive(*args, **kwargs):
        snapshots.append((bridge.is_connected(), [c.profile_id for c in bridge._snapshot_clients()]))
        if len(snapshots) == 1:
            return 1, b'{"type":"hello","profileId":"work"}'
        return 8, b""

    monkeypatch.setattr(bridge, "_read_ws_message", receive)
    bridge._handle_client(sock)
    assert snapshots == [(False, []), (True, ["work"])]
    assert not bridge.is_connected()
