# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Faster Mac Use; Section 7 attribution terms in ATTRIBUTION.md.
"""Offline isolation boundaries. The opt-in two-window proof is verify_isolated_chrome.py."""

import asyncio
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock, Mock

import pytest

from fmu import isolated_chrome as isolated


def test_invalid_requests_never_start_chrome(monkeypatch, capsys):
    connect = Mock(side_effect=AssertionError)
    monkeypatch.setattr(isolated, "_connect", connect)
    for argv in (["create", "file:///tmp/test"], ["create", "https://user:private@localhost"],
                 ["attach", "../target"], ["keep", "a" * 31], ["close", "a" * 32, "b" * 32],
                 ["attach", "a" * 32, "--goto", "javascript:alert(1)"]):
        with pytest.raises(SystemExit) as exc:
            isolated.run(argv)
        assert exc.value.code == 2
    assert "private" not in capsys.readouterr().err
    monkeypatch.setattr(isolated, "is_user_stopped", lambda: True)
    assert isolated.run(["create", "http://127.0.0.1/"]) == 1
    assert "[USER_STOPPED]" in capsys.readouterr().err


def test_unknown_and_redirected_directories_cannot_close_another_context(tmp_path, monkeypatch):
    monkeypatch.setattr(isolated, "_directory", lambda key: tmp_path / key)
    monkeypatch.setattr(isolated.socket, "socket", Mock(side_effect=AssertionError))
    key = "a" * 32
    assert isolated.run(["attach", key]) == 1
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    (tmp_path / key).symlink_to(other)
    assert isolated.run(["close", key]) == 1
    assert other.exists()


def test_launch_checks_private_profile_before_opening_window(tmp_path):
    chromium = Mock(launch_persistent_context=AsyncMock())
    context = chromium.launch_persistent_context.return_value
    browser = context.browser.new_browser_cdp_session.return_value
    browser.send.return_value = {"arguments": ["--user-data-dir=/unrelated"]}

    async def launch():
        async with AsyncExitStack() as stack:
            await isolated._launch(chromium, tmp_path, stack)

    with pytest.raises(ValueError, match="profile"):
        asyncio.run(launch())
    opts = chromium.launch_persistent_context.call_args.kwargs
    assert opts["channel"] == "chrome" and not opts["headless"] and opts["ignore_default_args"]
    assert "--remote-debugging-pipe" in opts["args"]
    assert not any(arg.startswith(("--remote-debugging-port", "--no-sandbox", "--incognito"))
                   for arg in opts["args"])
    browser.send.assert_awaited_once_with("Browser.getBrowserCommandLine")
    context.close.assert_awaited_once()


def test_exact_page_and_redacted_origin():
    page = Mock(goto=AsyncMock(), url="http://127.0.0.1:8080/private?data=secret#fragment")
    page.is_closed.return_value = False
    session = AsyncMock()
    session.send.return_value = {"windowId": 17, "bounds": {"windowState": "normal"}}
    for pages in ([], [Mock()], [page, Mock()]):
        page.context.pages = pages
        with pytest.raises(ValueError, match="ambiguous"):
            asyncio.run(isolated._describe(page, session, "original", "http://127.0.0.1/"))
    page.goto.assert_not_awaited()
    page.context.pages = [page]
    result = asyncio.run(isolated._describe(page, session, "original", None))
    assert result["origin"] == "http://127.0.0.1:8080" and "secret" not in str(result)
    session.send.assert_awaited_once_with("Browser.getWindowForTarget", {"targetId": "original"})
