# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Status contract tests without creating visible windows."""
import json
import unittest
import time
import os
from concurrent.futures import ThreadPoolExecutor
from e2e_harness import E2EEnv, E2EFixtureServer, run_cli
from fmu.platform.windows.status import WindowsStatusNotifier, state_dir, read_json, update_json
from fmu.prefs import load_prefs
from fmu.stop_control import engage_user_stop, clear_user_stop, is_user_stopped


class WindowsStatusTests(unittest.TestCase):
    def test_menu_sessions_close_only_owned_tabs_and_quit_runtime(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'0'}) as env, E2EFixtureServer() as server:
            notifier=WindowsStatusNotifier()
            self.assertEqual(notifier.status_action({'menuAction':'Agent Sessions'}),'[]')
            try:
                # Give the real test daemon a stable harness identity even on
                # CI, where the process tree contains no installed Agent app.
                entry=env.root/'antigravity_fixture.py'
                entry.write_text(
                    'from fmu import cua_runtime, cli\n'
                    'from fmu.sessions import CallerIdentity, proc_info\n'
                    f'host=proc_info({os.getpid()})\n'
                    'cua_runtime.resolve_caller=lambda pid,label=None: '
                    'CallerIdentity("Antigravity",host.pid,host.start,label or "ui-menu-test")\n'
                    'cli.main()\n',encoding='utf8')
                from fmu.cli import execute_via_daemon
                result=execute_via_daemon({'sessionLabel':'ui-menu-test','code':
                    f'let t = await cua.createBrowserTab("headless", "{server.url("/forms")}"); return await t.snapshot();'},entry)
                self.assertNotIn('Error:',result)
                sessions=json.loads(notifier.status_action({'menuAction':'Agent Sessions'}))
                target=next(s for s in sessions if 'ui-menu-test' in s['label'])
                self.assertEqual(target['tabs'],1)
                notifier.status_action({'menuAction':'Close Session '+target['id']})
                sessions=json.loads(notifier.status_action({'menuAction':'Agent Sessions'}))
                self.assertEqual(next(s for s in sessions if s['id']==target['id'])['tabs'],0)
                notifier.status_action({'menuAction':'Quit fmu'})
                self.assertFalse(load_prefs()['liveView'])
                from fmu.platform import get_platform_backend
                ipc=get_platform_backend().make_runtime_ipc()
                deadline=time.monotonic()+8
                while ipc.is_daemon_running() and time.monotonic()<deadline:
                    time.sleep(.05)
                self.assertFalse(ipc.is_daemon_running())
            finally:
                run_cli('--shutdown',env=env)

    def test_controls_persist_and_never_claim_a_suppressed_window_is_visible(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1', 'FMU_HUD':'0', 'FMU_PREVIEW':'1'}):
            notifier=WindowsStatusNotifier()
            from fmu.browser_engine import _preview_enabled
            self.assertFalse(_preview_enabled())
            self.assertIn('liveView=false',notifier.status_action({'statusBar':True}))
            out=notifier.status_action({'liveView':True})
            self.assertIn('liveView=true',out)
            self.assertIn('visible=false',out)
            self.assertTrue(load_prefs()['liveView'])
            self.assertTrue(_preview_enabled())
            notifier.status_action({'toggleZoom':True})
            self.assertTrue(load_prefs()['liveZoom'])
            self.assertIn('stopped=true',engage_user_stop())
            self.assertTrue(is_user_stopped())
            self.assertIn('stopped=false',clear_user_stop())
            notifier.status_action({'menuAction':'Live View'})
            self.assertFalse(load_prefs()['liveView'])
            self.assertIn('Error:',notifier.status_action({'menuAction':'not-real'}))
            self.assertFalse((state_dir()/'helper.json').exists())

    def test_status_updates_export_real_metadata_and_preview(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1', 'FMU_HUD':'0'}) as env:
            notifier=WindowsStatusNotifier()
            from PIL import Image
            image=notifier.preview_image_path()
            image.parent.mkdir(parents=True,exist_ok=True)
            Image.new('RGB',(40,30),'green').save(image)
            notifier.notify_status('working',{'surface':'web','target':'localhost','agent':'alpha','previewPath':str(image)})
            notifier.notify_status('done',{'op':'click'})
            output=env.root/'snapshot'
            notifier.status_action({'dumpUiSnapshots':str(output)})
            self.assertEqual((output/'preview.jpg').read_bytes(),image.read_bytes())
            self.assertEqual(json.loads((output/'status.json').read_text())['agent'],'alpha')
            self.assertIn('localhost',notifier.status_action({'statusBar':True}))

    def test_atomic_updates_preserve_concurrent_keys(self):
        with E2EEnv():
            path=state_dir()/'parallel.json'
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda n:update_json(path,{str(n):n}),range(16)))
            self.assertEqual(read_json(path),{str(n):n for n in range(16)})

    def test_target_changes_clear_previous_preview_errors_and_cursor(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'0'}):
            notifier=WindowsStatusNotifier()
            notifier.notify_status('working',{'surface':'app','target':'old','targetHwnd':123,
                'targetPid':456,'previewPath':'old.png','previewError':'closed','cursorX':20})
            notifier.notify_status('working',{'surface':'app','target':'new',
                'previewPath':'','previewError':''})
            data=read_json(state_dir()/'status.json')
            self.assertEqual(data['previewPath'],'')
            self.assertEqual(data['previewError'],'')
            notifier.notify_status('working',{'surface':'web','target':'browser',
                'previewPath':None,'cursorX':None})
            data=read_json(state_dir()/'status.json')
            self.assertEqual(data['targetHwnd'],0)
            self.assertEqual(data['targetPid'],0)
            self.assertIsNone(data['previewPath'])
            self.assertIsNone(data['cursorX'])

    def test_shared_notifier_clears_native_error_before_browser_preview(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'0'}):
            notifier=WindowsStatusNotifier()
            notifier.notify_status('error',{'surface':'app','target':'closed app',
                'targetHwnd':123,'targetPid':456,'previewError':'Window minimized',
                'previewPath':'old.png','cursorX':20,'cursorY':30,'highlightUntil':9999999999})
            from fmu.stop_control import notify_menubar_status
            notify_menubar_status('working',surface='web',target='new browser')
            data=read_json(state_dir()/'status.json')
            self.assertEqual(data['previewError'],'')
            self.assertIsNone(data['previewPath'])
            self.assertIsNone(data['cursorX'])
            self.assertEqual(data['highlightUntil'],0)
            notify_menubar_status('frame',surface='web',target='new browser',preview_path='new.jpg')
            notify_menubar_status('done',surface='web',target='new browser')
            self.assertEqual(read_json(state_dir()/'status.json')['previewPath'],'new.jpg')

    def test_browser_frame_paths_keep_session_agent(self):
        import base64
        import io
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        from PIL import Image
        from fmu.browser_engine import BrowserEngine

        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'0','FMU_PREVIEW':'1'}):
            notifier=WindowsStatusNotifier()
            notifier.status_action({'liveView':True})
            stream=io.BytesIO()
            Image.new('RGB',(100,80),'green').save(stream,format='JPEG')
            encoded=base64.b64encode(stream.getvalue()).decode()
            session=SimpleNamespace(is_extension=True,_raw_page=SimpleNamespace(chrome_tab_id=42),
                preview_agent='antigravity3',last_url='http://localhost/test',last_vw=100,
                last_vh=80,last_preview_path=None)
            engine=BrowserEngine.__new__(BrowserEngine)
            engine._state_lock=threading.Lock()
            engine._tabs={'antigravity3:t1':session}
            engine._on_extension_event({'type':'screencastFrame','tabId':42,'data':encoded})
            self.assertEqual(read_json(state_dir()/'status.json')['agent'],'antigravity3')
            engine._apply_inline_preview(session,{'jpeg':encoded})
            self.assertEqual(read_json(state_dir()/'status.json')['agent'],'antigravity3')
            with patch('fmu.browser_engine.notify_menubar_status') as publish:
                engine._on_extension_event({'type':'screencastFrame','tabId':999,'data':encoded})
                publish.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
