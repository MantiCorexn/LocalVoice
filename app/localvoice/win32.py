"""Windows integration through the plain Win32 API (ctypes, no extra packages).

Security design
- The shortcut uses RegisterHotKey. Windows delivers ONLY that key combination
  to LocalVoice. There is no global keyboard hook, so the app never sees any
  other keystroke you type (unlike most dictation tools, which install a hook).
- Text is typed with SendInput(KEYEVENTF_UNICODE). The clipboard is never read
  or overwritten, and Enter/Tab are never sent, so a dictation can't submit a
  form or send a chat message on its own.
- Esc is registered only while a dictation is in progress, then released.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"

# ---- INPUT structures (explicit widths: identical layout on every platform) ----
_ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32), ("mouseData", ctypes.c_uint32),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", _ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16), ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32), ("dwExtraInfo", _ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_uint32), ("wParamL", ctypes.c_uint16), ("wParamH", ctypes.c_uint16)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _INPUTUNION)]


INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_ESCAPE = 0x1B
VK_MASK = 0xE8  # unassigned key: stops a lone Alt/Win release from opening menus/Start
MOD_ALT, MOD_WIN, MOD_NOREPEAT = 0x0001, 0x0008, 0x4000
WM_HOTKEY = 0x0312
WM_APP = 0x8000
_EXTRA = 0x4C56  # tags LocalVoice's own synthetic input ("LV")


def build_unicode_inputs(text: str) -> list[INPUT]:
    """KEYDOWN/KEYUP pairs for every UTF-16 code unit (handles accents and emoji)."""
    events = []
    for ch in text:
        if ch in "\r\n\t":
            ch = " "  # never press Enter or Tab inside the user's app
        if not ch.isprintable() and ch != " ":
            continue
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):
            unit = data[i] | (data[i + 1] << 8)
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
                inp = INPUT(type=INPUT_KEYBOARD)
                inp.ki = KEYBDINPUT(0, unit, flags, 0, _EXTRA)
                events.append(inp)
    return events


if IS_WINDOWS:
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                    wintypes.UINT, wintypes.UINT]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wintypes.UINT
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi32.GetTokenInformation.restype = wintypes.BOOL


def _key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def _send(events: list[INPUT]) -> int:
    if not events:
        return 0
    arr = (INPUT * len(events))(*events)
    return int(user32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))


def send_mask_key() -> None:
    """Inject an unassigned key so releasing Alt/Win doesn't open a menu or Start."""
    if not IS_WINDOWS:
        return
    down, up = INPUT(type=INPUT_KEYBOARD), INPUT(type=INPUT_KEYBOARD)
    down.ki = KEYBDINPUT(VK_MASK, 0, 0, 0, _EXTRA)
    up.ki = KEYBDINPUT(VK_MASK, 0, KEYEVENTF_KEYUP, 0, _EXTRA)
    _send([down, up])


def wait_for_modifiers_released(timeout: float = 3.0) -> None:
    """Typing while Ctrl/Alt are still held would trigger app shortcuts instead."""
    if not IS_WINDOWS:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any(_key_down(vk) for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            return
        time.sleep(0.015)


def type_text(text: str) -> bool:
    """Type text into whatever window has keyboard focus. Returns False on failure."""
    if not IS_WINDOWS:
        return False
    events = build_unicode_inputs(text)
    batch = 64  # small batches so slow apps (browsers, Electron) keep up
    for i in range(0, len(events), batch):
        chunk = events[i:i + batch]
        if _send(chunk) != len(chunk):
            log.warning("SendInput was blocked (error %s)", ctypes.get_last_error())
            return False
        time.sleep(0.004)
    return True


def foreground_pid() -> int:
    if not IS_WINDOWS:
        return 0
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


# Windows' own desktop, taskbar and Start/search surfaces: no text box to type into.
_SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                  "NotifyIconOverflowWindow", "TopLevelWindowForOverflowXamlIsland",
                  "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow"}


def foreground_class() -> str:
    if not IS_WINDOWS:
        return ""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def typing_blocker() -> str | None:
    """Why text can't be typed into the active window right now, or None if it can."""
    if not IS_WINDOWS:
        return None
    if not user32.GetForegroundWindow():
        return "none"
    if foreground_pid() == os.getpid():
        return "own"
    if foreground_class() in _SHELL_CLASSES:
        return "shell"
    if target_is_admin_window():
        return "admin"
    return None


def is_elevated(pid: int | None = None):
    """True/False if we can tell whether a process runs as admin, None if unknown."""
    if not IS_WINDOWS:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION, TOKEN_QUERY, TokenElevation = 0x1000, 0x0008, 20
    proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid or os.getpid())
    if not proc:
        return None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            elevated, size = wintypes.DWORD(0), wintypes.DWORD(0)
            if not advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(elevated),
                                                ctypes.sizeof(elevated), ctypes.byref(size)):
                return None
            return bool(elevated.value)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(proc)


def target_is_admin_window() -> bool:
    """Windows blocks typing from a normal app into an admin window (UIPI)."""
    pid = foreground_pid()
    if not pid or pid == os.getpid():
        return False
    if is_elevated() is True:
        return False  # we are elevated too, nothing is blocked
    return is_elevated(pid) is not False  # unknown => most likely elevated


_mutex = None


def acquire_single_instance(name: str) -> bool:
    """Per-user named mutex; False if another copy is already running."""
    global _mutex
    if not IS_WINDOWS:
        return True
    _mutex = kernel32.CreateMutexW(None, False, f"Local\\{name}-single-instance")
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


# ---- autostart (HKCU Run key: per-user, no admin) -------------------------------
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launch_command() -> str:
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(candidate):
            exe = candidate
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run.pyw")
    return f'"{exe}" "{script}" --background'


def set_autostart(name: str, enabled: bool) -> None:
    if not IS_WINDOWS:
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def get_autostart(name: str) -> bool:
    if not IS_WINDOWS:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return value == launch_command()
    except OSError:
        return False


def play_sound(path: str) -> None:
    if not IS_WINDOWS:
        return
    import winsound

    try:
        winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except RuntimeError:
        pass


# ---- global shortcut -------------------------------------------------------------
class HotkeyListener(threading.Thread):
    """Owns the hotkey registration on a dedicated thread with its own message loop.

    on_press()            -> shortcut went down
    on_release(seconds)   -> main key released (seconds = how long it was held)
    on_cancel()           -> Esc pressed during a dictation
    on_registered(ok, msg)
    """

    ID_MAIN, ID_ESC = 1, 2
    _SET, _ESC_ON, _ESC_OFF, _QUIT = WM_APP + 1, WM_APP + 2, WM_APP + 3, WM_APP + 4

    def __init__(self, vk, mods, on_press, on_release, on_cancel, on_registered):
        super().__init__(name="hotkey", daemon=True)
        self.vk, self.mods = vk, mods
        self.on_press, self.on_release = on_press, on_release
        self.on_cancel, self.on_registered = on_cancel, on_registered
        self.paused = False
        self._tid = 0
        self._ready = threading.Event()

    # -- called from the UI thread --
    def _post(self, msg):
        if self._ready.wait(2.0) and self._tid:
            user32.PostThreadMessageW(self._tid, msg, 0, 0)

    def set_hotkey(self, vk, mods):
        self.vk, self.mods = vk, mods
        self._post(self._SET)

    def enable_escape(self, on: bool):
        self._post(self._ESC_ON if on else self._ESC_OFF)

    def stop(self):
        self._post(self._QUIT)

    # -- hotkey thread --
    def _register(self):
        user32.UnregisterHotKey(None, self.ID_MAIN)
        ok = bool(user32.RegisterHotKey(None, self.ID_MAIN, self.mods | MOD_NOREPEAT, self.vk))
        err = ctypes.get_last_error()
        if ok:
            self.on_registered(True, "")
        elif err == 1409:
            self.on_registered(False, "That shortcut is already used by another app. Pick a different one.")
        else:
            self.on_registered(False, f"Couldn't register the shortcut (error {err}).")

    def _held(self) -> bool:
        """True while the whole shortcut is still held down."""
        if not _key_down(self.vk):
            return False
        if self.mods & 0x0002 and not _key_down(0x11):
            return False
        if self.mods & MOD_ALT and not _key_down(0x12):
            return False
        if self.mods & 0x0004 and not _key_down(0x10):
            return False
        if self.mods & MOD_WIN and not (_key_down(0x5B) or _key_down(0x5C)):
            return False
        return True

    def _wait_release(self, started):
        msg = wintypes.MSG()
        while self._held():
            if user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, 1):  # PM_REMOVE
                if msg.wParam == self.ID_ESC:
                    self.on_cancel()
            if time.monotonic() - started > 600:
                break
            time.sleep(0.01)
        self.on_release(time.monotonic() - started)

    def run(self):
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0x0400, 0x0400, 0)  # create the queue
        self._tid = kernel32.GetCurrentThreadId()
        self._ready.set()
        self._register()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    if msg.wParam == self.ID_MAIN and not self.paused:
                        if self.mods & (MOD_ALT | MOD_WIN):
                            send_mask_key()
                        started = time.monotonic()
                        self.on_press()
                        self._wait_release(started)
                    elif msg.wParam == self.ID_ESC:
                        self.on_cancel()
                elif msg.message == self._SET:
                    self._register()
                elif msg.message == self._ESC_ON:
                    user32.RegisterHotKey(None, self.ID_ESC, MOD_NOREPEAT, VK_ESCAPE)
                elif msg.message == self._ESC_OFF:
                    user32.UnregisterHotKey(None, self.ID_ESC)
                elif msg.message == self._QUIT:
                    break
        except Exception:
            log.exception("Hotkey thread crashed")
        finally:
            user32.UnregisterHotKey(None, self.ID_MAIN)
            user32.UnregisterHotKey(None, self.ID_ESC)
