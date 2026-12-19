"""A tray icon (bottom right of the screen) so Beige can keep watching your
printers after its window is closed. Plain Windows calls, nothing to install.
Menu: Open Beige Slicer, Quit."""
import ctypes
import threading
from ctypes import wintypes

WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING = 0
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x100, 0x2
ID_OPEN, ID_QUIT = 1, 2
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128)]


class Tray:
    def __init__(self, icon_path, tip, on_open, on_quit):
        self.icon_path, self.tip = str(icon_path), tip
        self.on_open, self.on_quit = on_open, on_quit
        self.hwnd = None
        self.ready = threading.Event()
        self.ok = False
        self._proc = WNDPROC(self._wndproc)        # kept alive on purpose
        self.thread = threading.Thread(target=self._run, name="tray", daemon=True)

    def start(self):
        self.thread.start()
        self.ready.wait(5)
        return self.ok

    def stop(self):
        if self.hwnd:
            ctypes.windll.user32.PostMessageW(self.hwnd, WM_DESTROY, 0, 0)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        u = ctypes.windll.user32
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        u.DefWindowProcW.restype = LRESULT
        if msg == WM_TRAY:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self.on_open()
            elif lparam == WM_RBUTTONUP:
                menu = u.CreatePopupMenu()
                u.AppendMenuW(menu, MF_STRING, ID_OPEN, "Open Beige Slicer")
                u.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit (stops the Discord posts)")
                pt = wintypes.POINT()
                u.GetCursorPos(ctypes.byref(pt))
                u.SetForegroundWindow(hwnd)
                cmd = u.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
                u.DestroyMenu(menu)
                if cmd == ID_OPEN:
                    self.on_open()
                elif cmd == ID_QUIT:
                    self.on_quit()
            return 0
        if msg == WM_DESTROY:
            u.PostQuitMessage(0)
            return 0
        return u.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self):
        u, k, s = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.shell32
        try:
            k.GetModuleHandleW.restype = wintypes.HINSTANCE
            hinst = k.GetModuleHandleW(None)
            wc = WNDCLASS()
            wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._proc, hinst, "BeigeSlicerTray"
            u.RegisterClassW(ctypes.byref(wc))
            u.CreateWindowExW.restype = wintypes.HWND
            u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                          wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
            self.hwnd = u.CreateWindowExW(0, "BeigeSlicerTray", "Beige Slicer", 0, 0, 0, 0, 0, None, None, hinst, None)
            u.LoadImageW.restype = wintypes.HANDLE
            icon = u.LoadImageW(None, self.icon_path, 1, 16, 16, 0x10)      # IMAGE_ICON, from file
            nid = NOTIFYICONDATA()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
            nid.hWnd, nid.uID, nid.uFlags = self.hwnd, 1, NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage, nid.hIcon, nid.szTip = WM_TRAY, icon, self.tip[:127]
            self.nid = nid
            self.ok = bool(s.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        except Exception:
            self.ok = False
        self.ready.set()
        if not self.ok:
            return
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        s.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
