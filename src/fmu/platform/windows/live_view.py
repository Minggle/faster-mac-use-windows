# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 lifan-builds. Section 7 attribution terms in ATTRIBUTION.md.
"""Win32 Live View. Never activates a window or injects global input."""
from __future__ import annotations
import ctypes as c
from ctypes import wintypes as w
import json
import os
import queue
from pathlib import Path
import time
import threading
import traceback
from PIL import Image, ImageDraw, ImageFont
from fmu.platform.windows.status import WindowsStatusNotifier, state_dir, read_json, update_json
from fmu.platform.windows.ipc import WindowsFileLock
from fmu.prefs import load_prefs, prefs_path

LRESULT = c.c_ssize_t
WNDPROC = c.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, c.c_size_t, c.c_ssize_t)


class WNDCLASS(c.Structure):
    _fields_ = [('style', w.UINT), ('proc', WNDPROC), ('clsExtra', c.c_int), ('winExtra', c.c_int),
                ('instance', w.HINSTANCE), ('icon', w.HICON), ('cursor', w.HANDLE), ('brush', w.HBRUSH),
                ('menu', w.LPCWSTR), ('name', w.LPCWSTR)]


class PAINT(c.Structure):
    _fields_ = [('dc', w.HDC), ('erase', w.BOOL), ('rect', w.RECT), ('restore', w.BOOL),
                ('incUpdate', w.BOOL), ('reserved', c.c_byte * 32)]


class BITMAPINFO(c.Structure):
    _fields_ = [('size', w.DWORD), ('width', w.LONG), ('height', w.LONG), ('planes', w.WORD),
                ('bits', w.WORD), ('compression', w.DWORD), ('imageSize', w.DWORD),
                ('xppm', w.LONG), ('yppm', w.LONG), ('used', w.DWORD), ('important', w.DWORD)]


class NOTIFYICON(c.Structure):
    _fields_ = [('size', w.DWORD), ('hwnd', w.HWND), ('id', w.UINT), ('flags', w.UINT),
                ('callback', w.UINT), ('icon', w.HICON), ('tip', w.WCHAR * 128),
                ('state', w.DWORD), ('stateMask', w.DWORD), ('info', w.WCHAR * 256),
                ('version', w.UINT), ('infoTitle', w.WCHAR * 64), ('infoFlags', w.DWORD),
                ('guid', c.c_byte * 16), ('balloonIcon', w.HICON)]


def bind(dll, name, args, result):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


class LiveView:
    def __init__(self):
        self.u = c.WinDLL('user32', use_last_error=True)
        self.g = c.WinDLL('gdi32', use_last_error=True)
        self.k = c.WinDLL('kernel32', use_last_error=True)
        self.shell = c.WinDLL('shell32', use_last_error=True)
        u, g = self.u, self.g
        bind(self.k, 'GetModuleHandleW', [w.LPCWSTR], w.HMODULE)
        bind(u, 'SetProcessDpiAwarenessContext', [c.c_void_p], w.BOOL)(c.c_void_p(-4))
        bind(u, 'RegisterClassW', [c.POINTER(WNDCLASS)], w.ATOM)
        bind(u, 'CreateWindowExW', [w.DWORD,w.LPCWSTR,w.LPCWSTR,w.DWORD,c.c_int,c.c_int,c.c_int,c.c_int,w.HWND,w.HMENU,w.HINSTANCE,c.c_void_p], w.HWND)
        bind(u, 'DefWindowProcW', [w.HWND,w.UINT,c.c_size_t,c.c_ssize_t], LRESULT)
        bind(u, 'ShowWindow', [w.HWND,c.c_int], w.BOOL)
        bind(u, 'SetWindowPos', [w.HWND,w.HWND,c.c_int,c.c_int,c.c_int,c.c_int,w.UINT], w.BOOL)
        bind(u, 'DestroyWindow', [w.HWND], w.BOOL)
        bind(u, 'IsWindow', [w.HWND], w.BOOL)
        bind(u, 'GetWindowRect', [w.HWND,c.POINTER(w.RECT)], w.BOOL)
        bind(u, 'GetWindowThreadProcessId', [w.HWND,c.POINTER(w.DWORD)], w.DWORD)
        bind(u, 'SetTimer', [w.HWND,c.c_size_t,w.UINT,c.c_void_p], c.c_size_t)
        bind(u, 'KillTimer', [w.HWND,c.c_size_t], w.BOOL)
        bind(u, 'InvalidateRect', [w.HWND,c.POINTER(w.RECT),w.BOOL], w.BOOL)
        bind(u, 'BeginPaint', [w.HWND,c.POINTER(PAINT)], w.HDC)
        bind(u, 'EndPaint', [w.HWND,c.POINTER(PAINT)], w.BOOL)
        bind(u, 'GetMessageW', [c.POINTER(w.MSG),w.HWND,w.UINT,w.UINT], w.BOOL)
        bind(u, 'TranslateMessage', [c.POINTER(w.MSG)], w.BOOL)
        bind(u, 'DispatchMessageW', [c.POINTER(w.MSG)], LRESULT)
        bind(u, 'LoadIconW', [w.HINSTANCE,c.c_void_p], w.HICON)
        bind(u, 'SystemParametersInfoW', [w.UINT,w.UINT,c.c_void_p,w.UINT], w.BOOL)
        bind(u, 'SetWindowRgn', [w.HWND,w.HANDLE,w.BOOL], c.c_int)
        bind(u, 'FillRect', [w.HDC,c.POINTER(w.RECT),w.HBRUSH], c.c_int)
        bind(g, 'CreateSolidBrush', [w.DWORD], w.HBRUSH)
        bind(g, 'DeleteObject', [w.HANDLE], w.BOOL)
        bind(g, 'CreateRectRgn', [c.c_int,c.c_int,c.c_int,c.c_int], w.HANDLE)
        bind(g, 'CombineRgn', [w.HANDLE,w.HANDLE,w.HANDLE,c.c_int], c.c_int)
        bind(g, 'StretchDIBits', [w.HDC,*([c.c_int]*8),c.c_void_p,c.POINTER(BITMAPINFO),w.UINT,w.DWORD], c.c_int)
        bind(self.shell, 'Shell_NotifyIconW', [w.DWORD,c.POINTER(NOTIFYICON)], w.BOOL)
        self.notifier = WindowsStatusNotifier()
        self.frame = None
        self.size = (440, 350)
        self.buttons = []
        self.visible = False
        self.pinned_visible = False
        self.moving = False
        self.menu_open = False
        self.menu_version = 0
        self.action_result = ''
        self.session_items = None
        self.session_page = 0
        self.action_pending = False
        self.action_results = queue.Queue()
        self.highlight = None
        self.last_native = 0.0
        self.native_target = None
        self.native_preview = {}
        self.instance = self.k.GetModuleHandleW(None)
        self.callback = WNDPROC(self.window_proc)
        cls = WNDCLASS(0, self.callback, 0, 0, self.instance, None, None, None, None, 'FmuWindowsLiveView')
        if not u.RegisterClassW(c.byref(cls)):
            raise c.WinError(c.get_last_error())
        # NOACTIVATE | TOOLWINDOW. No WS_VISIBLE: first show is explicit SW_SHOWNOACTIVATE.
        self.hwnd = u.CreateWindowExW(0x08000080, cls.name, 'FMU Live View', 0x80000000,
                                     0, 0, *self.size, None, None, self.instance, None)
        if not self.hwnd:
            raise c.WinError(c.get_last_error())
        self.tray = NOTIFYICON()
        self.tray.size = c.sizeof(NOTIFYICON)
        self.tray.hwnd, self.tray.id, self.tray.flags, self.tray.callback = self.hwnd, 1, 7, 0x8001
        self.tray.icon = u.LoadIconW(None, c.c_void_p(32512))
        self.tray.tip = 'FMU: left click preview; right click controls'
        self.tray_added = bool(self.shell.Shell_NotifyIconW(0, c.byref(self.tray)))
        u.SetTimer(self.hwnd, 1, 200, None)
        self.tick()

    def tick(self):
        # Workers perform IPC only; the window thread owns all rendered state.
        while True:
            try:
                command, result, menu_version = self.action_results.get_nowait()
            except queue.Empty:
                break
            self.action_pending = False
            if command != 'Quit fmu' and menu_version != self.menu_version:
                continue
            self.action_result = result
            if self.menu_open and command == 'Agent Sessions':
                try:
                    rows = json.loads(result)
                    if not isinstance(rows, list):
                        raise ValueError('Invalid session list')
                    self.session_items = rows
                    self.session_page = 0
                    self.action_result = f'{len(rows)} sessions'
                except (ValueError, TypeError):
                    self.action_result = result if result.startswith('Error:') else 'Error: invalid session list'
            elif command.startswith('Close Session '):
                self.session_items = None
        prefs = load_prefs()
        data = read_json(state_dir() / 'status.json')
        if data.get('quit'):
            self.u.DestroyWindow(self.hwnd)
            return
        live_enabled = bool(prefs.get('liveView', False))
        state = str(data.get('state') or 'idle').lower()
        updated = float(data.get('updated') or 0.0)
        age = (time.time() - updated) if updated > 0 else 9999.0
        try:
            hold_s = max(0.5, float(os.environ.get('FMU_ACTIVE_HOLD_SEC', '12.0')))
        except ValueError:
            hold_s = 12.0
        try:
            inflight_s = max(1.0, float(os.environ.get('FMU_MAX_INFLIGHT_SEC', '20.0')))
        except ValueError:
            inflight_s = 20.0
        active_run = (
            (state in ('working', 'frame', 'running', 'active') and age < inflight_s)
            or (state == 'done' and age < hold_s)
        )
        always_visible = os.environ.get('FMU_LIVE_VIEW_ALWAYS_VISIBLE') == '1'
        show = self.menu_open or (live_enabled and (active_run or self.pinned_visible or always_visible))
        width, height = (660, 500) if prefs.get('liveZoom') else (440, 350)
        work = w.RECT()
        self.u.SystemParametersInfoW(48, 0, c.byref(work), 0)
        position = prefs.get('liveViewPosition')
        x, y = (work.right-width-20, work.bottom-height-20)
        if isinstance(position, list) and len(position) == 2:
            x, y = int(position[0]), int(position[1])
        x = max(work.left, min(x, work.right-width))
        y = max(work.top, min(y, work.bottom-height))
        self.size = width, height
        if not self.moving:
            self.u.SetWindowPos(self.hwnd, w.HWND(-1), x, y, width, height, 0x10)
        if show != self.visible:
            self.u.ShowWindow(self.hwnd, 4 if show else 0)
            self.visible = show
        # Capture only the explicitly selected native target. No restoring/minimizing/focusing.
        target = (data.get('targetHwnd'), data.get('targetPid')) if data.get('surface') == 'app' else None
        if target != self.native_target:
            self.native_target = target
            self.native_preview = {}
            self.last_native = 0.0
        if show and target and target[0] and time.monotonic()-self.last_native > 0.5:
            self.last_native = time.monotonic()
            try:
                from fmu.platform.windows.screenshot import capture_window_png
                hwnd = int(data['targetHwnd'])
                pid = w.DWORD()
                self.u.GetWindowThreadProcessId(hwnd, c.byref(pid))
                if pid.value != int(data.get('targetPid', 0)):
                    raise RuntimeError('Target window closed or changed')
                # The runtime owns native-preview.png; avoid two writers sharing it.
                path, _, _ = capture_window_png(hwnd, str(state_dir() / 'native-live-preview.png'))
                self.native_preview = {'previewPath': path, 'previewError': ''}
            except Exception as exc:
                self.native_preview = {'previewPath': '', 'previewError': str(exc)}
        data.update(self.native_preview)
        if show:
            self.render(data, width, height)
            self.u.InvalidateRect(self.hwnd, None, False)
        self.update_highlight(data)
        update_json(state_dir() / 'helper.json', {'ready': True, 'pid': os.getpid(), 'hwnd': int(self.hwnd),
                    'heartbeat': time.time(), 'visible': self.visible, 'tray': self.tray_added,
                    'width': width, 'height': height,
                    'target': data.get('target',''), 'previewPath': data.get('previewPath',''),
                    'menuOpen': self.menu_open, 'actionPending': self.action_pending,
                    'actionResult': self.action_result,
                    'sessionCount': len(self.session_items) if self.session_items is not None else None,
                    'previewError': data.get('previewError', '')})

    def render(self, data, width, height):
        image = Image.new('RGB', (width,height), '#111827')
        draw = ImageDraw.Draw(image)
        fonts = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
        font_path = fonts / ('msyh.ttc' if (fonts/'msyh.ttc').is_file() else 'segoeui.ttf')
        font = ImageFont.truetype(str(font_path), 15) if font_path.is_file() else ImageFont.load_default()
        from fmu.stop_control import is_user_stopped
        stopped = is_user_stopped()
        draw.text((12,8), 'FMU Live View  |  '+('STOPPED' if stopped else str(data.get('state','idle'))), font=font, fill='#f8fafc')
        draw.text((12,32), str(data.get('target','Waiting for an operation'))[:65], font=font, fill='#cbd5e1')
        box=(12,62,width-12,height-88)
        preview = Path(str(data.get('previewPath') or state_dir()/'missing'))
        if not self.menu_open and preview.is_file() and not data.get('previewError'):
            try:
                with Image.open(preview) as source:
                    source=source.convert('RGB')
                    source.thumbnail((box[2]-box[0],box[3]-box[1]))
                    image.paste(source,(box[0],box[1]))
                    if data.get('cursorX') is not None and data.get('winW'):
                        cx=box[0]+int(float(data['cursorX'])*source.width/float(data['winW']))
                        cy=box[1]+int(float(data.get('cursorY',0))*source.height/float(data.get('winH') or 1))
                        draw.ellipse((cx-5,cy-5,cx+5,cy+5),outline='#34d399',width=2)
            except OSError:
                pass
        elif not self.menu_open:
            draw.text((16,85), str(data.get('previewError') or 'Waiting for preview')[:65], font=font, fill='#94a3b8')
        draw.text((12,height-78), (self.action_result or f'{data.get("agent","default")}  {data.get("op","")}')[:70], font=font, fill='#94a3b8')
        self.buttons=[]
        if self.menu_open:
            entries=[(title,'menu:'+title) for title in ['Live View','Highlight Target','Reset Position','Reset Agent State','Agent Sessions','Close All Agent Tabs']]
            if self.session_items is not None:
                entries=[('Back to controls','back')]
                start=self.session_page*4
                entries += [(str(item.get('label','Agent'))[:32]+f' ({item.get("tabs",0)} tabs) — Close',
                             'menu:Close Session '+str(item['id'])) for item in self.session_items[start:start+4]]
                if len(self.session_items)>4:entries.append(('Next sessions','nextSessions'))
            for index,(title,command) in enumerate(entries):
                rect=(12,62+index*28,width-12,86+index*28)
                draw.rounded_rectangle(rect,4,fill='#334155')
                draw.text((24,rect[1]+2),title,font=font,fill='white')
                self.buttons.append((rect,command))
        for index,(title,action) in enumerate([('Resume' if stopped else 'Stop','resume' if stopped else 'stop'),('Zoom','toggleZoom'),('Menu','menu'),('Hide','hide'),('Quit','quitUi')]):
            left=12+index*((width-24)//5)
            rect=(left,height-48,left+(width-36)//5,height-14)
            draw.rounded_rectangle(rect,5,fill='#b91c1c' if title=='Stop' else '#334155')
            draw.text((left+12,height-43),title,font=font,fill='white')
            self.buttons.append((rect,action))
        self.frame=image.tobytes('raw','BGRX')

    def update_highlight(self, data):
        active=float(data.get('highlightUntil') or 0)>time.time()
        if not active:
            if self.highlight:
                self.u.DestroyWindow(self.highlight);self.highlight=None
            return
        from fmu.platform.windows.screenshot import get_window_bounds
        try:
            hwnd = int(data['targetHwnd'])
            pid = w.DWORD()
            self.u.GetWindowThreadProcessId(hwnd, c.byref(pid))
            if not pid.value or pid.value != int(data.get('targetPid', 0)):
                raise RuntimeError('Target window closed or changed')
            x,y,width,height=get_window_bounds(hwnd)
        except Exception:
            if self.highlight:
                self.u.DestroyWindow(self.highlight);self.highlight=None
            return
        if not self.highlight:
            self.highlight=self.u.CreateWindowExW(0x080000A0,'FmuWindowsLiveView','FMU Target Highlight',0x80000000,x,y,width,height,None,None,self.instance,None)
        outer=self.g.CreateRectRgn(0,0,width,height);inner=self.g.CreateRectRgn(3,3,width-3,height-3)
        self.g.CombineRgn(outer,outer,inner,4);self.g.DeleteObject(inner)
        if not self.u.SetWindowRgn(self.highlight,outer,True):self.g.DeleteObject(outer)
        self.u.SetWindowPos(self.highlight,w.HWND(-1),x,y,width,height,0x10|0x40)

    def window_proc(self, hwnd, msg, wp, lp):
        try:
            if msg==0x21: return 3  # MA_NOACTIVATE, including mouse clicks on controls.
            if msg==0x84 and hwnd==getattr(self,'hwnd',None):
                rect=w.RECT();self.u.GetWindowRect(hwnd,c.byref(rect))
                screen_y=c.c_short((lp>>16)&65535).value
                return 2 if screen_y-rect.top < 56 else 1  # draggable header
            if msg==0x231:
                self.moving=True;return 0
            if msg==0x232:
                rect=w.RECT();self.u.GetWindowRect(hwnd,c.byref(rect))
                update_json(prefs_path(),{'liveViewPosition':[rect.left,rect.top]})
                self.moving=False;return 0
            if msg==0x14: return 1
            if msg in (0x317,0x318) and self.frame:
                self.paint_frame(wp)
                return 0
            if msg==0x113:
                self.tick();return 0
            if msg==0xF:
                paint=PAINT();dc=self.u.BeginPaint(hwnd,c.byref(paint))
                try:
                    if hwnd==getattr(self,'highlight',None):
                        brush=self.g.CreateSolidBrush(0x0099DD33)
                        self.u.FillRect(dc,c.byref(paint.rect),brush);self.g.DeleteObject(brush)
                    elif self.frame:
                        self.paint_frame(dc)
                finally:self.u.EndPaint(hwnd,c.byref(paint))
                return 0
            if msg==0x202:
                x,y=lp&65535,(lp>>16)&65535
                for rect,action in self.buttons:
                    if rect[0]<=x<=rect[2] and rect[1]<=y<=rect[3]:
                        if action=='menu':
                            self.menu_open=not self.menu_open
                            self.menu_version+=1
                            self.session_items=None
                            self.action_result=''
                        elif action=='back':self.session_items=None
                        elif action=='nextSessions':
                            self.session_page=(self.session_page+1)%max(1,(len(self.session_items)+3)//4)
                        elif action.startswith('menu:'):
                            self.start_action(action[5:])
                        elif action=='quitUi':
                            self.start_action('Quit fmu')
                        else:
                            if action=='hide':
                                self.menu_open=False
                                self.pinned_visible=False
                                self.menu_version+=1
                            self.notifier.status_action({'liveView':False} if action=='hide' else {action:True})
                        self.tick();break
                return 0
            if msg==0x8001:
                if lp==0x202:
                    if load_prefs().get('liveView', False):
                        self.pinned_visible = not self.pinned_visible
                    else:
                        self.pinned_visible = True
                        self.notifier.status_action({'liveView':True})
                elif lp==0x205:
                    self.menu_open=not self.menu_open
                    self.menu_version+=1
                    self.session_items=None
                self.tick();return 0
            if msg==0x10:
                self.menu_open=False
                self.pinned_visible=False
                self.menu_version+=1
                self.notifier.status_action({'liveView':False});self.u.ShowWindow(hwnd,0);self.visible=False;return 0
            if msg==2 and hwnd==getattr(self,'hwnd',None):
                self.u.KillTimer(hwnd,1)
                if self.tray_added:self.shell.Shell_NotifyIconW(2,c.byref(self.tray))
                if self.highlight:self.u.DestroyWindow(self.highlight);self.highlight=None
                self.u.PostQuitMessage(0);return 0
        except Exception:
            (state_dir()/'error.log').write_text(traceback.format_exc(),encoding='utf8')
        return self.u.DefWindowProcW(hwnd,msg,wp,lp)

    def start_action(self, command):
        if self.action_pending:
            return
        self.action_pending = True
        self.action_result = 'Working...'
        menu_version = self.menu_version

        def perform():
            try:
                result = str(self.notifier.status_action({'menuAction': command}))
            except Exception as exc:
                result = f'Error: {exc}'
            self.action_results.put((command, result, menu_version))

        threading.Thread(target=perform, daemon=True).start()

    def paint_frame(self, dc):
        width,height=self.size
        info=BITMAPINFO(c.sizeof(BITMAPINFO),width,-height,1,32,0,width*height*4,0,0,0,0)
        buf=c.create_string_buffer(self.frame)
        self.g.StretchDIBits(dc,0,0,width,height,0,0,width,height,buf,c.byref(info),0,0x00CC0020)

    def run(self):
        msg=w.MSG()
        while self.u.GetMessageW(c.byref(msg),None,0,0)>0:
            self.u.TranslateMessage(c.byref(msg));self.u.DispatchMessageW(c.byref(msg))


def main():
    lock=WindowsFileLock(state_dir()/'helper.lock')
    if not lock.acquire(timeout=0):return
    try:
        LiveView().run()
    except Exception:
        (state_dir()/'error.log').write_text(traceback.format_exc(),encoding='utf8')
        raise
    finally:
        update_json(state_dir()/'helper.json',{'ready':False,'visible':False,'heartbeat':0,'pid':0})
        lock.release()


if __name__=='__main__':main()
