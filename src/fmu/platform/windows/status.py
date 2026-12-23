# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Persistent Windows status and opt-in, non-activating Live View."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
from fmu.prefs import load_prefs, prefs_path
from fmu.platform.windows.ipc import WindowsFileLock


def state_dir() -> Path:
    return prefs_path().parent / 'windows-ui'


def read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def update_json(path: Path, changes: dict[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = WindowsFileLock(path.with_suffix(path.suffix + '.lock'))
    if not lock.acquire(timeout=2):
        raise TimeoutError(f'Status file busy: {path.name}')
    temporary = None
    try:
        value = {**read_json(path), **changes}
        fd, name = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
        temporary = Path(name)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False)
        # Windows readers/virus scanners can briefly open without FILE_SHARE_DELETE.
        # Keep the writer lock and retry the atomic rename; never truncate the live file.
        deadline = time.monotonic() + 1.0
        while True:
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        return value
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        lock.release()


class WindowsStatusNotifier:
    """No UI is created until the user explicitly enables Live View."""
    def available(self) -> bool:
        return os.environ.get('FMU_MENUBAR') != '0'

    def default_stop_file(self) -> Path:
        return Path(tempfile.gettempdir()) / 'fmu-stop.json'

    def preview_image_path(self) -> Path:
        return state_dir() / 'web-preview.jpg'

    def _ensure_helper(self) -> None:
        if os.environ.get('FMU_HUD') == '0':
            return
        from fmu.platform.windows.process import WindowsProcessInspector
        lock = WindowsFileLock(state_dir() / 'launch.lock')
        if not lock.acquire(timeout=3):
            raise TimeoutError('Live View launch is busy')
        try:
            runtime = read_json(state_dir() / 'helper.json')
            pid = int(runtime.get('pid') or 0)
            if pid and time.time() - float(runtime.get('heartbeat', 0)) < 3:
                if WindowsProcessInspector().proc_info(pid):
                    return
            pythonw = Path(sys.executable).with_name('pythonw.exe')
            proc = subprocess.Popen(
                [str(pythonw if pythonw.is_file() else sys.executable), '-m', 'fmu.platform.windows.live_view'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                runtime = read_json(state_dir() / 'helper.json')
                if time.time() - float(runtime.get('heartbeat', 0)) < 2 and runtime.get('ready'):
                    return
                if proc.poll() is not None:
                    raise RuntimeError(f'Live View exited with code {proc.returncode}')
                time.sleep(0.025)
            raise TimeoutError('Live View did not become ready; see windows-ui/error.log')
        finally:
            lock.release()

    def notify_status(self, state: str, detail: dict[str, Any] | None = None) -> None:
        if not self.available():
            return
        data = dict(detail or {})
        data.pop('sync', None)
        # Empty values explicitly clear the previous target's preview/error.
        # Browser notifications also use None to clear an absent preview/cursor.
        # Browser frames must never retain a previous native-window identity.
        if data.get('surface') == 'web':
            data.update(targetHwnd=0, targetPid=0)
        previous = read_json(state_dir() / 'status.json')
        identity = ('surface', 'target', 'targetHwnd', 'targetPid')
        if any(data.get(key, previous.get(key)) != previous.get(key) for key in identity):
            # The shared notifier omits absent preview/cursor values. Reset
            # target-specific state here, while preserving partial frame updates
            # for the same target and any explicitly supplied new values.
            for key, value in {'previewPath': None, 'previewError': '',
                               'cursorX': None, 'cursorY': None, 'cursorLabel': '',
                               'winW': None, 'winH': None, 'previewNodes': [],
                               'highlightUntil': 0}.items():
                data.setdefault(key, value)
        update_json(state_dir() / 'status.json', {**data, 'state': state, 'updated': time.time()})
        if load_prefs().get('liveView', False):
            self._ensure_helper()

    def _status(self) -> str:
        from fmu.stop_control import is_user_stopped
        status = read_json(state_dir() / 'status.json')
        helper = read_json(state_dir() / 'helper.json')
        alive = time.time() - float(helper.get('heartbeat', 0)) < 3
        stopped = is_user_stopped()
        state = 'stopped' if stopped else str(status.get('state') or 'idle')
        visible = alive and bool(helper.get('visible'))
        return (f'# fmu-status platform=windows state={json.dumps(state)} stopped={str(stopped).lower()} '
                f'liveView={str(bool(load_prefs().get("liveView", False))).lower()} '
                f'visible={str(visible).lower()} helperPid={helper.get("pid", 0) if alive else 0} '
                f'target={json.dumps(status.get("target", ""), ensure_ascii=False)}')

    def status_action(self, action: dict[str, Any], *, socket_path: str | None = None) -> str | None:
        _ = socket_path
        if action.get('menuOutline'):
            return ('Stop\nResume\nLive View\nZoom\nHighlight Target\nReset Position\n'
                    'Reset Agent State\nAgent Sessions\nClose All Agent Tabs\nQuit fmu\nQuit')
        if action.get('menuAction'):
            command = str(action['menuAction']).strip()
            name = command.lower()
            if name in ('quit fmu', 'quit'):
                from fmu.platform import get_platform_backend
                ipc = get_platform_backend().make_runtime_ipc()
                try:
                    if ipc.is_daemon_running():
                        result = str(ipc.request({'shutdown_daemon':True,'force':True},timeout=5).get('text', ''))
                        if result.startswith('Error:'):
                            return result
                finally:
                    self.status_action({'quitUi':True})
                return self._status()
            if name in ('reset agent state', 'agent sessions', 'close all agent tabs') or name.startswith('close session '):
                from fmu.platform import get_platform_backend
                ipc = get_platform_backend().make_runtime_ipc()
                if not ipc.is_daemon_running():
                    return '[]' if name == 'agent sessions' else '# fmu-runtime idle; no active sessions'
                request = ({'reset':True,'resume':True} if name == 'reset agent state' else
                           {'agentSessions':{'format':'json'}} if name == 'agent sessions' else
                           {'closeAgentTabs':True,'owner':command[len('close session '):]} if name.startswith('close session ') else
                           {'closeAgentTabs':True,'all':True})
                return str(ipc.request(request,timeout=10).get('text',''))
            mapping = {'stop': {'stop': True}, 'resume': {'resume': True},
                       'live view': {'togglePreview': True}, 'zoom': {'toggleZoom': True},
                       'highlight target': {'highlightWindow': True}, 'reset position': {'resetPosition': True},
                       'quit': {'quitUi': True}}
            if name not in mapping:
                return f'Error: unknown Windows menu action {name!r}'
            return self.status_action(mapping[name])
        if action.get('stop') or action.get('resume'):
            from fmu.stop_control import get_stop_file
            path = get_stop_file()
            if action.get('stop'):
                update_json(path, {'stopped': True, 'ts': time.time(), 'reason': 'Windows Stop control'})
            else:
                path.unlink(missing_ok=True)
            update_json(state_dir() / 'status.json', {'state': 'stopped' if action.get('stop') else 'idle'})
        if 'liveView' in action or action.get('togglePreview') or action.get('quitUi'):
            enabled = bool(action['liveView']) if 'liveView' in action else not bool(load_prefs().get('liveView', False))
            if action.get('quitUi'):
                enabled = False
            update_json(prefs_path(), {'liveView': enabled, 'livePreview': enabled})
            update_json(state_dir() / 'status.json', {'quit': bool(action.get('quitUi'))})
            if enabled:
                self._ensure_helper()
        if action.get('toggleZoom'):
            update_json(prefs_path(), {'liveZoom': not bool(load_prefs().get('liveZoom', False))})
        if action.get('resetPosition'):
            update_json(prefs_path(), {'liveViewPosition': None})
        if action.get('highlightWindow'):
            data = read_json(state_dir() / 'status.json')
            if not data.get('targetHwnd'):
                return 'Error: no native target window is available for highlighting'
            update_json(state_dir() / 'status.json', {'highlightUntil': time.time() + 1.5})
            self._ensure_helper()
        if isinstance(action.get('statusUpdate'), dict):
            data = dict(action['statusUpdate'])
            self.notify_status(str(data.pop('state', 'idle')), data)
        if action.get('dumpUiSnapshots'):
            import shutil
            destination = Path(str(action['dumpUiSnapshots'])).expanduser()
            destination.mkdir(parents=True, exist_ok=True)
            data = read_json(state_dir() / 'status.json')
            update_json(destination / 'status.json', data)
            helper = read_json(state_dir() / 'helper.json')
            update_json(destination / 'helper.json', helper)
            if (helper.get('visible') and time.time()-float(helper.get('heartbeat',0)) < 3
                    and helper.get('target') == data.get('target')):
                data = {**data, 'previewPath': helper.get('previewPath'),
                        'previewError': helper.get('previewError')}
            image = Path(str(data.get('previewPath') or state_dir() / 'missing'))
            if image.is_file() and not data.get('previewError'):
                shutil.copyfile(image, destination / ('preview' + image.suffix))
            if helper.get('visible') and time.time()-float(helper.get('heartbeat',0)) < 3:
                from fmu.platform.windows.screenshot import capture_window_png
                capture_window_png(int(helper['hwnd']), str(destination/'live-view.png'))
            return f'# fmu-ui snapshots={json.dumps(str(destination))}'
        return self._status()
