"""Key transitions from a Windows console, without hooks or synthetic input.

ABI definitions follow Microsoft's INPUT_RECORD/KEY_EVENT_RECORD documentation:
https://learn.microsoft.com/windows/console/input-record-str
https://learn.microsoft.com/windows/console/key-event-record-str
https://learn.microsoft.com/windows/console/readconsoleinput
https://learn.microsoft.com/windows/console/getnumberofconsoleinputevents
https://learn.microsoft.com/windows/console/setconsolemode
"""
from __future__ import annotations

import ctypes
import sys
from types import TracebackType
from typing import Any, Protocol


# Fixed-width Windows types also keep fake-reader tests ABI-correct on other OSes.
BOOL = ctypes.c_int32
WORD = ctypes.c_uint16
DWORD = ctypes.c_uint32
HANDLE = ctypes.c_void_p

KEY_EVENT = 0x0001
ENHANCED_KEY = 0x0100
VK_PACKET = 0x00E7  # IME/paste text injected as characters, never a button
STD_INPUT_HANDLE = 0xFFFFFFF6
ENABLE_PROCESSED_INPUT = 0x0001
ENABLE_LINE_INPUT = 0x0002
ENABLE_ECHO_INPUT = 0x0004
ENABLE_QUICK_EDIT_MODE = 0x0040
ENABLE_EXTENDED_FLAGS = 0x0080
ENABLE_VIRTUAL_TERMINAL_INPUT = 0x0200


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_int16), ("Y", ctypes.c_int16)]


class _CHAR_UNION(ctypes.Union):
    # WCHAR is one UTF-16 code unit, not the host's possibly 32-bit c_wchar.
    _fields_ = [("UnicodeChar", ctypes.c_uint16), ("AsciiChar", ctypes.c_char)]


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", BOOL), ("wRepeatCount", WORD),
        ("wVirtualKeyCode", WORD), ("wVirtualScanCode", WORD),
        ("uChar", _CHAR_UNION), ("dwControlKeyState", DWORD),
    ]


class MOUSE_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("dwMousePosition", COORD), ("dwButtonState", DWORD),
        ("dwControlKeyState", DWORD), ("dwEventFlags", DWORD),
    ]


class WINDOW_BUFFER_SIZE_RECORD(ctypes.Structure):
    _fields_ = [("dwSize", COORD)]


class MENU_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("dwCommandId", ctypes.c_uint32)]


class FOCUS_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bSetFocus", BOOL)]


class _EVENT_UNION(ctypes.Union):
    _fields_ = [
        ("KeyEvent", KEY_EVENT_RECORD), ("MouseEvent", MOUSE_EVENT_RECORD),
        ("WindowBufferSizeEvent", WINDOW_BUFFER_SIZE_RECORD),
        ("MenuEvent", MENU_EVENT_RECORD), ("FocusEvent", FOCUS_EVENT_RECORD),
    ]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", WORD), ("Event", _EVENT_UNION)]


class ConsoleInputError(RuntimeError):
    """Interactive input cannot be safely opened, read, or restored."""


class ConsoleEventReader(Protocol):
    """Injectable lifecycle; read returns at most max_events INPUT_RECORDs."""

    def open(self) -> None: ...
    def read(self, max_events: int) -> list[INPUT_RECORD]: ...
    def close(self) -> None: ...


def _validate_limit(max_events: int) -> None:
    if type(max_events) is not int or not 1 <= max_events <= 256:
        raise ValueError("max_events must be an integer between 1 and 256")


class NativeConsoleReader:
    """Read bounded batches from stdin; api injection never needs a real console.

    Use via WindowsConsoleInput so mode restoration also covers failed opens.
    The standard handle is borrowed, and must not be closed or flushed here.
    """

    def __init__(self, *, api: Any | None = None) -> None:
        self._api = api
        self._handle: int | None = None
        self._original_mode: int | None = None

    def _bind(self) -> None:
        try:
            if self._api is None:
                if sys.platform != "win32":
                    raise ConsoleInputError("ReadConsoleInputW requires a real Windows terminal")
                self._api = ctypes.WinDLL("kernel32", use_last_error=True)
            signatures = {
                "GetStdHandle": ([DWORD], HANDLE),
                "GetConsoleMode": ([HANDLE, ctypes.POINTER(DWORD)], BOOL),
                "SetConsoleMode": ([HANDLE, DWORD], BOOL),
                "GetNumberOfConsoleInputEvents": ([HANDLE, ctypes.POINTER(DWORD)], BOOL),
                "ReadConsoleInputW": ([HANDLE, ctypes.POINTER(INPUT_RECORD), DWORD,
                                       ctypes.POINTER(DWORD)], BOOL),
            }
            for name, (argtypes, restype) in signatures.items():
                function = getattr(self._api, name)
                function.argtypes = argtypes
                function.restype = restype
        except (AttributeError, OSError, TypeError) as exc:
            raise ConsoleInputError(f"Windows console input API unavailable (ReadConsoleInputW): {exc}") from exc

    def _check(self, operation: str, *args: Any, detail: str = "") -> Any:
        try:
            result = getattr(self._api, operation)(*args)
        except (AttributeError, OSError, TypeError, ValueError) as exc:
            raise ConsoleInputError(f"Windows console input: {operation}{detail} failed: {exc}") from exc
        if not result:
            code = getattr(ctypes, "get_last_error", lambda: 0)()
            raise ConsoleInputError(
                f"Windows console input: {operation}{detail} failed (Windows error {code}); "
                "a real Windows console input buffer is required")
        return result

    def open(self) -> None:
        if self._original_mode is not None:
            raise ConsoleInputError("Windows console input is already open")
        self._bind()
        handle = self._check("GetStdHandle", STD_INPUT_HANDLE)
        if handle in {-1, ctypes.c_void_p(-1).value}:
            raise ConsoleInputError("Windows console input: GetStdHandle returned an invalid handle")
        mode = DWORD()
        self._check("GetConsoleMode", handle, ctypes.byref(mode))
        # GetConsoleMode also accepts output handles; validate an INPUT buffer.
        available = DWORD()
        self._check("GetNumberOfConsoleInputEvents", handle, ctypes.byref(available))
        self._handle = handle
        self._original_mode = mode.value
        configured = (mode.value | ENABLE_EXTENDED_FLAGS | ENABLE_PROCESSED_INPUT) & ~(
            ENABLE_LINE_INPUT | ENABLE_ECHO_INPUT | ENABLE_QUICK_EDIT_MODE |
            ENABLE_VIRTUAL_TERMINAL_INPUT)
        self._check("SetConsoleMode", handle, configured)

    def read(self, max_events: int) -> list[INPUT_RECORD]:
        _validate_limit(max_events)
        if self._original_mode is None:
            raise ConsoleInputError("Windows console input must be open before reading")
        available = DWORD()
        self._check("GetNumberOfConsoleInputEvents", self._handle, ctypes.byref(available))
        length = min(available.value, max_events)
        if not length:
            return []
        buffer = (INPUT_RECORD * length)()
        received = DWORD()
        # ReadConsoleInputW blocks on an empty queue: only read known events.
        # This reader must be the sole consumer of the console input buffer.
        self._check("ReadConsoleInputW", self._handle, buffer, length, ctypes.byref(received))
        if not 1 <= received.value <= length:
            raise ConsoleInputError("Windows console input: ReadConsoleInputW returned an invalid record count")
        return list(buffer[:received.value])

    def close(self) -> None:
        if self._original_mode is not None:
            try:
                self._check("SetConsoleMode", self._handle, self._original_mode,
                            detail=" (restoring input mode)")
            finally:
                self._handle = None
                self._original_mode = None


class WindowsConsoleInput:
    """Context-managed commands: poll() yields up/ok/down/quit once per key hold.

    Inject a ConsoleEventReader for deterministic tests. Repeats, including an
    aggregated wRepeatCount, never rearm a key: only its key-up does. At most
    max_events (default 64, maximum 256) are read per poll. Batched down/up records
    are processed in order, not guessed to be synthetic from their read timing.
    Terminals must preserve physical key-up/repeat information.
    """

    def __init__(self, *, reader: ConsoleEventReader | None = None, max_events: int = 64) -> None:
        _validate_limit(max_events)
        self._reader = reader if reader is not None else NativeConsoleReader()
        self._max_events = max_events
        self._held: set[tuple[int, int, int]] = set()
        self._opened = False

    def __enter__(self) -> WindowsConsoleInput:
        if self._opened:
            raise ConsoleInputError("Windows console input is already open")
        try:
            self._reader.open()
        except BaseException:
            self._reader.close()
            raise
        self._opened = True
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        try:
            self._reader.close()
        finally:
            self._opened = False
            self._held.clear()

    def poll(self) -> list[str]:
        if not self._opened:
            raise ConsoleInputError("Windows console input must be open before polling")
        records = self._reader.read(self._max_events)
        commands: list[str] = []
        for record in records:
            if record.EventType != KEY_EVENT:
                continue
            event = record.Event.KeyEvent
            if event.wVirtualKeyCode == VK_PACKET:
                continue
            physical_key = (event.wVirtualKeyCode, event.wVirtualScanCode,
                            event.dwControlKeyState & ENHANCED_KEY)
            if not event.bKeyDown:
                self._held.discard(physical_key)
                continue
            if physical_key in self._held or not event.wRepeatCount:
                continue
            self._held.add(physical_key)
            command = {"u": "up", "o": "ok", " ": "ok", "d": "down", "q": "quit"}.get(
                chr(event.uChar.UnicodeChar).lower())
            if command:
                commands.append(command)
                if command == "quit":
                    break
        return commands
