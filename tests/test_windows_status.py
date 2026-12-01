# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Status contract tests without creating visible windows."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from e2e_harness import E2EEnv
from fmu.platform.windows.status import WindowsStatusNotifier, state_dir, read_json, update_json
from fmu.prefs import load_prefs
from fmu.stop_control import engage_user_stop, clear_user_stop, is_user_stopped


class WindowsStatusTests(unittest.TestCase):
    def test_controls_persist_and_never_claim_a_suppressed_window_is_visible(self):
        with E2EEnv(env_overrides={'FMU_MENUBAR':'1', 'FMU_HUD':'0'}):
            notifier=WindowsStatusNotifier()
            self.assertIn('liveView=false',notifier.status_action({'statusBar':True}))
            out=notifier.status_action({'liveView':True})
            self.assertIn('liveView=true',out)
            self.assertIn('visible=false',out)
            self.assertTrue(load_prefs()['liveView'])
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


if __name__=='__main__':unittest.main(verbosity=2)
