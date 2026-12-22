# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Real Live View acceptance. Dedicated desktop ONLY."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import sys
import time
import unittest
from pathlib import Path

_BENCHMARKS_DIR = Path(__file__).resolve().parent.parent / "benchmarks"
if str(_BENCHMARKS_DIR) not in sys.path:
    sys.path.insert(0, str(_BENCHMARKS_DIR))

from e2e_harness import E2EEnv, WinGuiPair, runtime_session, E2EFixtureServer
from fmu.platform.windows.status import WindowsStatusNotifier, state_dir, read_json
from guard import BackgroundIntrusionGuard
from fmu.stop_control import is_user_stopped


def setUpModule():
    if os.environ.get('FMU_INTERACTIVE_TEST_DESKTOP')!='1':
        raise RuntimeError('Live View acceptance requires a dedicated test desktop')


def until(predicate):
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        if predicate():return
        time.sleep(.05)
    raise AssertionError('Live View state did not converge')


class WindowsLiveViewTests(unittest.TestCase):
    def test_real_native_preview_controls_and_shutdown_preserve_focus(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'1','FMU_PREVIEW':'1'}), WinGuiPair(), runtime_session() as rt:
            notifier=WindowsStatusNotifier()
            u=ctypes.WinDLL('user32')
            u.SendMessageW.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t]
            u.SendMessageW.restype=ctypes.c_ssize_t
            u.IsWindow.argtypes=[wintypes.HWND];u.IsWindow.restype=wintypes.BOOL
            hwnd=0
            try:
                with BackgroundIntrusionGuard() as guard:
                    notifier.status_action({'liveView':True})
                    until(lambda:read_json(state_dir()/'helper.json').get('visible'))
                    hwnd=int(read_json(state_dir()/'helper.json')['hwnd'])
                    self.assertEqual(u.SendMessageW(hwnd,0x21,0,0),3)
                    out=rt.execute({'surface':'app','app':'FMU E2E Target App','steps':[{'op':'click','name':'Submit Action'}]})
                    self.assertNotIn('Error:',out)
                    until(lambda:(state_dir()/'native-preview.png').is_file())
                    self.assertGreater((state_dir()/'native-preview.png').stat().st_size,1024)
                    until(lambda:not read_json(state_dir()/'helper.json').get('previewError'))
                    until(lambda:read_json(state_dir()/'helper.json').get('target')=='FMU E2E Target App'
                          and read_json(state_dir()/'helper.json').get('previewPath'))
                    from fmu.platform.windows.screenshot import capture_window_png
                    destination=Path('reports/live-view-ci')
                    destination.mkdir(parents=True,exist_ok=True)
                    capture_window_png(hwnd,str(destination/'native-preview-panel.png'))
                    # Match the rendered preview to the real source pixels.
                    # OCR cannot reliably read controls shrunk into a compact panel.
                    from PIL import Image, ImageChops, ImageStat
                    preview=read_json(state_dir()/'helper.json')['previewPath']
                    with Image.open(preview) as source, Image.open(destination/'native-preview-panel.png') as panel:
                        expected=source.convert('RGB')
                        expected.thumbnail((416,200))
                        actual=panel.convert('RGB').crop((12,62,12+expected.width,62+expected.height))
                        self.assertLess(max(ImageStat.Stat(ImageChops.difference(actual,expected)).mean),5)
                    self.assertIn('Submit',rt.execute({'surface':'app','app':'FMU E2E Target App'}))
                    # Exercise actual window message hit-testing, not notifier mocks.
                    u.SendMessageW(hwnd,0x202,0,(315<<16)|40)
                    until(is_user_stopped)
                    u.SendMessageW(hwnd,0x202,0,(315<<16)|40)
                    until(lambda:not is_user_stopped())
                    u.SendMessageW(hwnd,0x202,0,(315<<16)|210)
                    until(lambda:read_json(state_dir()/'helper.json').get('menuOpen'))
                    capture_window_png(hwnd,str(destination/'controls.png'))
                    u.SendMessageW(hwnd,0x202,0,(186<<16)|100)
                    until(lambda:read_json(state_dir()/'helper.json').get('sessionCount')==0)
                    capture_window_png(hwnd,str(destination/'sessions.png'))
                    u.SendMessageW(hwnd,0x202,0,(315<<16)|210)
                    until(lambda:not read_json(state_dir()/'helper.json').get('menuOpen'))
                    notifier.status_action({'highlightWindow':True})
                    notifier.status_action({'toggleZoom':True})
                    until(lambda:read_json(state_dir()/'helper.json').get('width')==660)
                    capture_window_png(hwnd,str(destination/'native-preview-zoom.png'))
                    notifier.status_action({'liveView':False})
                    until(lambda:not read_json(state_dir()/'helper.json').get('visible'))
                    notifier.status_action({'liveView':True})
                    until(lambda:read_json(state_dir()/'helper.json').get('visible'))
                    u.SendMessageW(hwnd,0x202,0,(465<<16)|580)
                    until(lambda:not u.IsWindow(hwnd))
                self.assertTrue(guard.stop().passed_background_invariant,guard.stop())
            finally:
                notifier.status_action({'quitUi':True})
                if hwnd:until(lambda:not u.IsWindow(hwnd))
                until(lambda:not read_json(state_dir()/'helper.json').get('ready'))

    def test_real_headless_browser_supplies_preview_frames(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1','FMU_HUD':'1','FMU_PREVIEW':'1'}), WinGuiPair(), E2EFixtureServer() as server, runtime_session() as rt:
            notifier=WindowsStatusNotifier()
            try:
                with BackgroundIntrusionGuard() as guard:
                    notifier.status_action({'liveView':True})
                    tab=rt.cua.createBrowserTab('headless',server.url('/forms'))
                    tab.fill('Full Name','Live View proof').diff()
                    until(lambda:notifier.preview_image_path().is_file())
                    self.assertGreater(notifier.preview_image_path().stat().st_size,1024)
                    self.assertEqual(read_json(state_dir()/'status.json')['surface'],'web')
                    until(lambda:read_json(state_dir()/'helper.json').get('target')=='127.0.0.1/forms'
                          and read_json(state_dir()/'helper.json').get('previewPath'))
                    destination=Path('reports/live-view-ci')
                    destination.mkdir(parents=True,exist_ok=True)
                    notifier.status_action({'dumpUiSnapshots':str(destination/'browser')})
                    tab.close()
                self.assertTrue(guard.stop().passed_background_invariant,guard.stop())
            finally:
                notifier.status_action({'quitUi':True})
                until(lambda:not read_json(state_dir()/'helper.json').get('ready'))


if __name__=='__main__':unittest.main(verbosity=2)
