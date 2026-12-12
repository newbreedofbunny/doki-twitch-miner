"""
System tray icon (the area by the clock), using only Windows' own API through ctypes.

The icon belongs to a small invisible window with its own thread, so it keeps answering clicks whatever the
Tk window is doing. Clicks are passed on through `on_event`, which is called on that thread: hand them over
to Tk (App.emit) rather than touching widgets there.
"""

import ctypes
import sys
import threading
from ctypes import wintypes

SUPPORTED = sys.platform == "win32"
WINDOW_CLASS = "DokiTwitchMiner.Tray"  # a second copy of the app finds the running one by this name
ICON_ID = 1

WM_DESTROY, WM_CLOSE, WM_CONTEXTMENU, WM_USER, WM_APP = 0x0002, 0x0010, 0x007B, 0x0400, 0x8000
WM_ICON = WM_APP + 1                   # something happened on the icon
WM_OPEN = WM_APP + 2                   # sent by a second copy of the app: show your window
NIN_SELECT, NIN_KEYSELECT, NIN_BALLOONUSERCLICK = WM_USER, WM_USER + 1, WM_USER + 5
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x01, 0x02, 0x04, 0x10, 0x80
NIIF_USER, NIIF_LARGE_ICON = 0x04, 0x20
NOTIFYICON_VERSION_4 = 4
MF_STRING, MF_SEPARATOR = 0x0, 0x800
TPM_RIGHTBUTTON, TPM_BOTTOMALIGN, TPM_RETURNCMD = 0x0002, 0x0020, 0x0100
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXICON, SM_CXSMICON = 11, 49


def fit(text, size):
    """`text` cut to what fits a Windows text field of `size` characters (an emoji takes two of them)."""
    raw = text.encode("utf-16-le", "replace")
    return raw[:2 * (size - 1)].decode("utf-16-le", "ignore")


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16), ("hBalloonIcon", wintypes.HICON),
    ]


if SUPPORTED:
    # Own handles to the DLLs: argument types set here don't affect other users of ctypes.windll.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    def _declare(dll, name, restype, *argtypes):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = restype, argtypes

    _H, _U, _I, _B = wintypes.HWND, wintypes.UINT, ctypes.c_int, wintypes.BOOL
    _declare(kernel32, "GetModuleHandleW", wintypes.HMODULE, wintypes.LPCWSTR)
    _declare(shell32, "Shell_NotifyIconW", _B, wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
    _declare(user32, "RegisterClassW", wintypes.ATOM, ctypes.POINTER(WNDCLASSW))
    _declare(user32, "UnregisterClassW", _B, wintypes.LPCWSTR, wintypes.HINSTANCE)
    _declare(user32, "RegisterWindowMessageW", _U, wintypes.LPCWSTR)
    _declare(user32, "CreateWindowExW", _H, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
             _I, _I, _I, _I, _H, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
    _declare(user32, "DefWindowProcW", ctypes.c_ssize_t, _H, _U, wintypes.WPARAM, wintypes.LPARAM)
    _declare(user32, "GetMessageW", _I, ctypes.POINTER(wintypes.MSG), _H, _U, _U)
    _declare(user32, "DispatchMessageW", ctypes.c_ssize_t, ctypes.POINTER(wintypes.MSG))
    _declare(user32, "PostMessageW", _B, _H, _U, wintypes.WPARAM, wintypes.LPARAM)
    _declare(user32, "PostQuitMessage", None, _I)
    _declare(user32, "FindWindowW", _H, wintypes.LPCWSTR, wintypes.LPCWSTR)
    _declare(user32, "GetWindowThreadProcessId", wintypes.DWORD, _H, ctypes.POINTER(wintypes.DWORD))
    _declare(user32, "AllowSetForegroundWindow", _B, wintypes.DWORD)
    _declare(user32, "SetForegroundWindow", _B, _H)
    _declare(user32, "GetSystemMetrics", _I, _I)
    _declare(user32, "LoadImageW", wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPCWSTR, _U, _I, _I, _U)
    _declare(user32, "DestroyIcon", _B, wintypes.HICON)
    _declare(user32, "GetCursorPos", _B, ctypes.POINTER(wintypes.POINT))
    _declare(user32, "CreatePopupMenu", wintypes.HMENU)
    _declare(user32, "AppendMenuW", _B, wintypes.HMENU, _U, ctypes.c_size_t, wintypes.LPCWSTR)
    _declare(user32, "SetMenuDefaultItem", _B, wintypes.HMENU, _U, _U)
    _declare(user32, "TrackPopupMenu", _I, wintypes.HMENU, _U, _I, _I, _I, _H, wintypes.LPVOID)
    _declare(user32, "DestroyMenu", _B, wintypes.HMENU)


def open_running_copy():
    """Ask the copy of the app that's already running to show its window. False if it has no tray window."""
    if not SUPPORTED:
        return False
    hwnd = user32.FindWindowW(WINDOW_CLASS, None)
    if not hwnd:
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    user32.AllowSetForegroundWindow(pid.value)  # we were just started by the user, so it's ours to give away
    return bool(user32.PostMessageW(hwnd, WM_OPEN, 0, 0))


class TrayIcon:
    """show() / hide() the icon, set_tip() its tooltip, notify() for a notification, close() when done.

    menu() -> [(key, label) or None for a line, ...], asked for each time the menu opens; the first entry is
    the default one. on_event(key) gets the chosen key, or "open" for a click on the icon or a notification."""

    def __init__(self, icon_file, menu, on_event):
        self.icon_file, self.menu, self.on_event = icon_file, menu, on_event
        self.visible = False
        self.tip = ""
        self.hwnd = None
        self._icons = []
        self._lock = threading.Lock()   # show / hide come from Tk's thread, re-adding from the icon's
        self._ready = threading.Event()
        self._thread = None
        if SUPPORTED:
            self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
            self._thread.start()
            self._ready.wait(5)

    # -- called from the app ---------------------------------------------------
    def show(self, tip):
        """Add the icon. False if Windows wouldn't take it, e.g. while the taskbar is still starting."""
        with self._lock:
            self.tip = tip
            if not self.visible and self.hwnd:
                self.visible = self._add()
            return self.visible

    def set_tip(self, tip):
        with self._lock:
            if tip != self.tip:
                self.tip = tip
                if self.visible:
                    self._notify(NIM_MODIFY, self._data(NIF_TIP | NIF_SHOWTIP))

    def notify(self, title, text):
        """A Windows notification from the icon."""
        with self._lock:
            if not self.visible:
                return False
            data = self._data(NIF_INFO)
            data.szInfoTitle, data.szInfo = fit(title, 64), fit(text, 256)
            data.dwInfoFlags = NIIF_USER | NIIF_LARGE_ICON
            data.hBalloonIcon = self._icons[1]
            return self._notify(NIM_MODIFY, data)

    def hide(self):
        with self._lock:
            if self.visible:
                self._notify(NIM_DELETE, self._data(0))
                self.visible = False

    def close(self):
        """Remove the icon and end its thread."""
        self.hide()
        if self._thread and self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self._thread.join(2)

    # -- helpers -----------------------------------------------------------------
    def _data(self, flags):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd, data.uID, data.uFlags = self.hwnd, ICON_ID, flags
        data.uCallbackMessage = WM_ICON
        data.hIcon = self._icons[0]
        data.szTip = fit(self.tip, 128)
        return data

    @staticmethod
    def _notify(action, data):
        return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

    def _add(self):
        data = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
        # When the PC is busy Windows can add the icon yet report a timeout: changing it then works.
        if not self._notify(NIM_ADD, data) and not self._notify(NIM_MODIFY, data):
            return False
        data.uVersion = NOTIFYICON_VERSION_4
        self._notify(NIM_SETVERSION, data)
        return True

    # -- the icon's own thread ---------------------------------------------------
    def _run(self):
        instance = kernel32.GetModuleHandleW(None)
        proc = WNDPROC(self._on_message)  # must outlive the window
        cls = WNDCLASSW()
        cls.lpfnWndProc, cls.hInstance, cls.lpszClassName = proc, instance, WINDOW_CLASS
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        user32.RegisterClassW(ctypes.byref(cls))
        self._icons = [user32.LoadImageW(None, self.icon_file, IMAGE_ICON, size, size, LR_LOADFROMFILE)
                       for size in (user32.GetSystemMetrics(SM_CXSMICON), user32.GetSystemMetrics(SM_CXICON))]
        # A normal (never shown) window, not a message-only one: those don't hear "TaskbarCreated".
        self.hwnd = user32.CreateWindowExW(0, WINDOW_CLASS, None, 0, 0, 0, 0, 0, None, None, instance, None)
        self._ready.set()
        if self.hwnd:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.DispatchMessageW(ctypes.byref(msg))
        self.hwnd = None
        user32.UnregisterClassW(WINDOW_CLASS, instance)
        for icon in self._icons:
            if icon:
                user32.DestroyIcon(icon)

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_ICON:
                event = lparam & 0xFFFF
                if event in (NIN_SELECT, NIN_KEYSELECT, NIN_BALLOONUSERCLICK):
                    self.on_event("open")
                elif event == WM_CONTEXTMENU:
                    self._open_menu(hwnd)
                return 0
            if msg == WM_OPEN:
                self.on_event("open")
                return 0
            if msg == self._taskbar_created:  # Explorer restarted: every icon is gone, so add ours again
                with self._lock:
                    if self.visible:
                        self._add()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:  # never let an error escape into Windows
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _open_menu(self, hwnd):
        items = self.menu()
        menu = user32.CreatePopupMenu()
        for i, item in enumerate(items, 1):
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                user32.AppendMenuW(menu, MF_STRING, i, item[1])
        user32.SetMenuDefaultItem(menu, 1, 0)  # bold: what a click on the icon does
        at = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(at))
        user32.SetForegroundWindow(hwnd)  # or the menu wouldn't close when clicking elsewhere
        chosen = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
                                       at.x, at.y, 0, hwnd, None)
        user32.DestroyMenu(menu)
        if chosen:
            self.on_event(items[chosen - 1][0])
