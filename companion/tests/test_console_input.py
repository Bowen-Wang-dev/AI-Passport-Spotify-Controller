"""Offline console regressions: native calls and keyboard records are always fakes."""
import ctypes
import importlib
import json
import sys
from types import SimpleNamespace

import pytest

from passport_companion import cli
from passport_companion.service import Companion


class Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Reader:
    def __init__(self, records=()):
        self.records = list(records)
        self.opened = 0
        self.closed = 0
        self.requests = []

    def open(self):
        self.opened += 1

    def read(self, limit):
        self.requests.append(limit)
        result, self.records = self.records[:limit], self.records[limit:]
        return result

    def close(self):
        self.closed += 1


@pytest.fixture
def ci():
    return importlib.import_module("passport_companion.console_input")


def key(ci, char="u", *, down=True, repeat=1, virtual=None, scan=0, flags=0):
    record = ci.INPUT_RECORD()
    record.EventType = 1
    event = record.Event.KeyEvent
    event.bKeyDown = down
    event.wRepeatCount = repeat
    event.wVirtualKeyCode = ord(char.upper()) if virtual is None else virtual
    event.wVirtualScanCode = scan
    event.uChar.UnicodeChar = ord(char)
    event.dwControlKeyState = flags
    return record


def other(ci, kind):
    record = ci.INPUT_RECORD()
    record.EventType = kind
    return record


@pytest.mark.parametrize("release,expected", [
    (False, ["seek_zero"]),
    (True, ["seek_zero", "previous"]),
])
def test_interactive_hold_never_becomes_previous_but_two_presses_do(
        monkeypatch, capsys, release, expected):
    # The old getwch path cannot distinguish a held U from another press.
    # Repeats are 90 ms apart, deliberately longer than the 40 ms debounce.
    clock = Clock()
    schedule = [(0.0, True, "u"), (0.09, True, "u")]
    if release:
        schedule += [(0.12, False, "u"), (0.18, True, "u")]
    schedule += [(0.23, True, "q")]
    legacy = [(at, char) for at, down, char in schedule if down]

    def legacy_getwch():
        return legacy.pop(0)[1]

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(
        kbhit=lambda: bool(legacy and legacy[0][0] <= clock.now),
        getwch=legacy_getwch))
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(cli.time, "sleep", clock.sleep)
    services = []

    def service_factory(spotify, **kwargs):
        service = Companion(spotify, clock=clock.monotonic, **kwargs)
        services.append(service)
        return service

    monkeypatch.setattr(cli, "Companion", service_factory)
    readers = []

    def keyboard_factory():
        module = importlib.import_module("passport_companion.console_input")

        class TimedReader(Reader):
            def read(self, limit):
                if schedule and schedule[0][0] <= clock.now:
                    _, down, char = schedule.pop(0)
                    return [key(module, char, down=down)]
                return []

        reader = TimedReader()
        readers.append(reader)
        return module.WindowsConsoleInput(reader=reader)

    monkeypatch.setattr(cli, "WindowsConsoleInput", keyboard_factory, raising=False)
    assert cli.main(["--mock", "--json", "watch", "--interactive",
                     "--count", "1", "--interval", "0.5"]) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [row["action"] for row in rows
            if "action" in row and row.get("event") != "seek_observation"] == expected
    assert all(row["observed"] for row in rows if row.get("event") == "seek_observation")
    assert readers and readers[0].closed == 1
    assert services[0].spotify.snapshot().track is None  # service closed on Q


def test_native_struct_layout_matches_windows_headers(ci):
    assert ctypes.sizeof(ci.COORD) == 4
    assert ctypes.sizeof(ci.KEY_EVENT_RECORD) == 16
    assert ctypes.sizeof(ci.MOUSE_EVENT_RECORD) == 16
    assert ctypes.sizeof(ci.WINDOW_BUFFER_SIZE_RECORD) == 4
    assert ctypes.sizeof(ci.MENU_EVENT_RECORD) == 4
    assert ctypes.sizeof(ci.FOCUS_EVENT_RECORD) == 4
    assert ctypes.sizeof(ci.INPUT_RECORD) == 20
    assert ctypes.alignment(ci.INPUT_RECORD) == 4
    assert ci.INPUT_RECORD.EventType.offset == 0
    assert ci.INPUT_RECORD.Event.offset == 4
    assert [(name, getattr(ci.KEY_EVENT_RECORD, name).offset) for name in (
        "bKeyDown", "wRepeatCount", "wVirtualKeyCode", "wVirtualScanCode",
        "uChar", "dwControlKeyState")] == [
            ("bKeyDown", 0), ("wRepeatCount", 4), ("wVirtualKeyCode", 6),
            ("wVirtualScanCode", 8), ("uChar", 10), ("dwControlKeyState", 12)]
    assert ctypes.sizeof(dict(ci.KEY_EVENT_RECORD._fields_)["uChar"]) == 2
    assert ctypes.sizeof(dict(ci.INPUT_RECORD._fields_)["Event"]) == 16


def test_down_repeat_up_down_across_polls_and_repeat_counts(ci):
    reader = Reader([key(ci, repeat=8), key(ci), key(ci, repeat=20),
                     key(ci, down=False), key(ci, repeat=3), key(ci, down=False)])
    with ci.WindowsConsoleInput(reader=reader, max_events=1) as keyboard:
        assert [keyboard.poll() for _ in range(6)] == [
            ["up"], [], [], [], ["up"], []]
    assert reader.opened == reader.closed == 1
    assert reader.requests == [1] * 6


@pytest.mark.parametrize("char,expected", [
    ("u", "up"), ("U", "up"), ("o", "ok"), ("O", "ok"),
    (" ", "ok"), ("d", "down"), ("D", "down"), ("q", "quit"), ("Q", "quit"),
])
def test_button_mapping_and_held_repeats(ci, char, expected):
    reader = Reader([key(ci, char, repeat=5), key(ci, char)])
    with ci.WindowsConsoleInput(reader=reader) as keyboard:
        assert keyboard.poll() == [expected]


def test_release_uses_physical_key_not_translated_character(ci):
    reader = Reader([key(ci, "U", scan=22, flags=0x10),
                     key(ci, "\0", down=False, virtual=ord("U"), scan=22),
                     key(ci, "u", scan=22)])
    with ci.WindowsConsoleInput(reader=reader) as keyboard:
        assert keyboard.poll() == ["up", "up"]


def test_unrelated_events_do_not_rearm_held_key(ci):
    records = [key(ci)] + [other(ci, kind) for kind in (2, 4, 8, 16, 16, 0xFFFF)]
    records += [key(ci), key(ci, down=False), key(ci)]
    with ci.WindowsConsoleInput(reader=Reader(records)) as keyboard:
        assert keyboard.poll() == ["up", "up"]


def test_extended_keys_and_unknown_characters_are_not_commands(ci):
    records = [key(ci, "\0", virtual=0x26, flags=0x100),
               key(ci, "\xe0", virtual=0x27, flags=0x100),
               key(ci, "x"), key(ci, "\x1b", virtual=0x1B), key(ci, "o")]
    with ci.WindowsConsoleInput(reader=Reader(records)) as keyboard:
        assert keyboard.poll() == ["ok"]


def test_quit_stops_commands_later_in_same_batch(ci):
    with ci.WindowsConsoleInput(reader=Reader([key(ci, "q"), key(ci, "d")])) as keyboard:
        assert keyboard.poll() == ["quit"]


def test_nonkey_flood_is_bounded_and_commands_are_not_lost(ci):
    reader = Reader([other(ci, 2) for _ in range(6)] + [key(ci, "o")])
    with ci.WindowsConsoleInput(reader=reader, max_events=3) as keyboard:
        assert keyboard.poll() == []
        assert keyboard.poll() == []
        assert keyboard.poll() == ["ok"]
        assert keyboard.poll() == []
    assert reader.requests == [3] * 4


@pytest.mark.parametrize("limit", [0, -1, 257, True, 1.5])
def test_invalid_batch_limits_rejected(ci, limit):
    with pytest.raises(ValueError, match="max_events"):
        ci.WindowsConsoleInput(reader=Reader(), max_events=limit)


def test_poll_requires_open_context(ci):
    keyboard = ci.WindowsConsoleInput(reader=Reader())
    with pytest.raises(ci.ConsoleInputError, match="open"):
        keyboard.poll()
    with keyboard:
        assert keyboard.poll() == []
    with pytest.raises(ci.ConsoleInputError, match="open"):
        keyboard.poll()


@pytest.mark.parametrize("stage", ["open", "read", "body"])
def test_cleanup_on_reader_or_body_error(ci, stage):
    reader = Reader()

    def fail(*args):
        raise ci.ConsoleInputError("injected input error")

    if stage in {"open", "read"}:
        setattr(reader, stage, fail)
    with pytest.raises(ci.ConsoleInputError, match="injected input error"):
        with ci.WindowsConsoleInput(reader=reader) as keyboard:
            if stage == "body":
                fail()
            keyboard.poll()
    assert reader.closed == 1


class Function:
    def __init__(self, function):
        self.function = function
        self.argtypes = None
        self.restype = None

    def __call__(self, *args):
        return self.function(*args)


class NativeAPI:
    def __init__(self, records=(), *, handle=123, fail=None):
        self.records = list(records)
        self.handle = handle
        self.fail = fail
        self.mode = 0x02FF
        self.modes = []
        self.read_lengths = []
        self.count_calls = 0
        self.return_count = None
        self.GetStdHandle = Function(self.get_handle)
        self.GetConsoleMode = Function(self.get_mode)
        self.SetConsoleMode = Function(self.set_mode)
        self.GetNumberOfConsoleInputEvents = Function(self.get_count)
        self.ReadConsoleInputW = Function(self.read)

    def get_handle(self, standard):
        assert standard == 0xFFFFFFF6
        return self.handle

    def get_mode(self, handle, mode):
        assert handle == self.handle
        ctypes.cast(mode, ctypes.POINTER(ctypes.c_uint32))[0] = self.mode
        return self.fail != "GetConsoleMode"

    def set_mode(self, handle, mode):
        assert handle == self.handle
        self.modes.append(mode)
        return not (self.fail == "SetConsoleMode" and len(self.modes) == 1)

    def get_count(self, handle, count):
        assert handle == self.handle
        self.count_calls += 1
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = len(self.records)
        return self.fail != "GetNumberOfConsoleInputEvents"

    def read(self, handle, buffer, length, count):
        assert handle == self.handle
        self.read_lengths.append(length)
        if self.fail == "ReadConsoleInputW":
            return 0
        records, self.records = self.records[:length], self.records[length:]
        for index, record in enumerate(records):
            buffer[index] = record
        ctypes.cast(count, ctypes.POINTER(ctypes.c_uint32))[0] = (
            len(records) if self.return_count is None else self.return_count)
        return 1


def test_native_signatures_mode_and_bounded_nonblocking_read(ci):
    api = NativeAPI([key(ci), key(ci, down=False), key(ci)])
    with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api), max_events=2) as keyboard:
        assert keyboard.poll() == ["up"]
        assert keyboard.poll() == ["up"]
        assert keyboard.poll() == []
    configured, restored = api.modes
    assert configured & 0x0080  # extended flags required to disable Quick Edit
    assert configured & 0x0001  # processed input keeps Ctrl+C handling
    assert not configured & (0x0002 | 0x0004 | 0x0040 | 0x0200)
    assert configured & (0x0008 | 0x0010 | 0x0020) == api.mode & (0x0008 | 0x0010 | 0x0020)
    assert restored == api.mode
    assert api.read_lengths == [2, 1]  # never invoke blocking read on an empty queue
    assert api.GetStdHandle.argtypes == [ctypes.c_uint32]
    assert api.GetStdHandle.restype is ctypes.c_void_p
    assert api.GetConsoleMode.argtypes == [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    assert api.GetNumberOfConsoleInputEvents.argtypes == api.GetConsoleMode.argtypes
    assert api.SetConsoleMode.argtypes == [ctypes.c_void_p, ctypes.c_uint32]
    assert api.ReadConsoleInputW.argtypes == [ctypes.c_void_p, ctypes.POINTER(ci.INPUT_RECORD),
                                             ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    assert all(getattr(api, name).restype is ctypes.c_int32 for name in (
        "GetConsoleMode", "SetConsoleMode", "GetNumberOfConsoleInputEvents", "ReadConsoleInputW"))


@pytest.mark.parametrize("handle", [None, 0, -1, ctypes.c_void_p(-1).value])
def test_native_invalid_handles_rejected_without_mode_change(ci, handle):
    api = NativeAPI(handle=handle)
    with pytest.raises(ci.ConsoleInputError, match="GetStdHandle"):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api)):
            pytest.fail("invalid handle accepted")
    assert api.modes == []


@pytest.mark.parametrize("operation", ["GetConsoleMode", "GetNumberOfConsoleInputEvents", "SetConsoleMode"])
def test_native_open_errors_are_clear_and_restore_if_needed(ci, operation):
    api = NativeAPI(fail=operation)
    with pytest.raises(ci.ConsoleInputError, match=operation):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api)):
            pytest.fail("failed native API accepted")
    assert api.modes == ([] if operation != "SetConsoleMode" else [0xB9, api.mode])


@pytest.mark.parametrize("operation", ["GetNumberOfConsoleInputEvents", "ReadConsoleInputW"])
def test_native_poll_errors_restore_console_mode(ci, operation):
    api = NativeAPI([key(ci)])
    with pytest.raises(ci.ConsoleInputError, match=operation):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api)) as keyboard:
            api.fail = operation
            keyboard.poll()
    assert api.modes[-1] == api.mode


@pytest.mark.parametrize("count", [0, 3])
def test_native_invalid_returned_record_count_is_rejected(ci, count):
    api = NativeAPI([key(ci)])
    api.return_count = count
    with pytest.raises(ci.ConsoleInputError, match="ReadConsoleInputW"):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api), max_events=1) as keyboard:
            keyboard.poll()
    assert api.modes[-1] == api.mode


def test_native_restore_failure_is_not_silent(ci):
    api = NativeAPI()
    with pytest.raises(ci.ConsoleInputError, match="SetConsoleMode.*restor"):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api)):
            api.SetConsoleMode = Function(lambda *args: 0)


def test_native_unsupported_api_has_no_getwch_fallback(ci):
    api = NativeAPI()
    del api.ReadConsoleInputW
    with pytest.raises(ci.ConsoleInputError, match="ReadConsoleInputW"):
        with ci.WindowsConsoleInput(reader=ci.NativeConsoleReader(api=api)):
            pytest.fail("missing Unicode input API accepted")
    assert api.modes == []


@pytest.mark.parametrize("end", ["count", "quit", "interrupt", "input_error", "open_error", "restore_error"])
def test_cli_cleans_up_all_interactive_exit_paths(ci, monkeypatch, capsys, end):
    clock = Clock()
    api = NativeAPI([key(ci, "q"), key(ci, "d")] if end == "quit" else [])
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(cli.time, "sleep", clock.sleep)
    reader = ci.NativeConsoleReader(api=api)
    monkeypatch.setattr(cli, "WindowsConsoleInput", lambda: ci.WindowsConsoleInput(reader=reader))
    services = []

    def service_factory(spotify, **kwargs):
        service = Companion(spotify, clock=clock.monotonic, **kwargs)
        services.append(service)
        return service

    monkeypatch.setattr(cli, "Companion", service_factory)
    if end == "open_error":
        api.fail = "SetConsoleMode"
    elif end == "input_error":
        original_open = reader.open

        def open_then_fail():
            original_open()
            api.fail = "GetNumberOfConsoleInputEvents"

        monkeypatch.setattr(reader, "open", open_then_fail)
    elif end == "interrupt":
        def interrupt(limit):
            raise KeyboardInterrupt

        monkeypatch.setattr(reader, "read", interrupt)
    elif end == "restore_error":
        original_open = reader.open

        def open_then_break_restore():
            original_open()
            api.SetConsoleMode = Function(lambda *args: 0)

        monkeypatch.setattr(reader, "open", open_then_break_restore)
    result = cli.main(["--mock", "--json", "watch", "--interactive",
                       "--count", "1", "--interval", "0.05"])
    assert result == (1 if end.endswith("error") else 0)
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert not any("action" in row for row in rows)
    if end.endswith("error"):
        assert "SetConsoleMode" in rows[-1]["fatal"] or "GetNumberOfConsoleInputEvents" in rows[-1]["fatal"]
    if end != "restore_error":
        assert api.modes[-1] == api.mode
    assert services[0].spotify.snapshot().track is None


@pytest.mark.parametrize("char,expected", [
    ("u", ["seek_zero", "previous"]), ("o", ["pause", "play"]), ("d", ["next", "next"]),
])
def test_cli_separate_presses_in_one_batch_are_not_time_debounced(ci, monkeypatch, capsys, char, expected):
    clock = Clock()
    records = [key(ci, char, repeat=8), key(ci, char, repeat=5),
               key(ci, char, down=False), key(ci, char, repeat=4), key(ci, "q")]
    reader = Reader(records)
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(cli.time, "sleep", clock.sleep)
    monkeypatch.setattr(cli, "WindowsConsoleInput", lambda: ci.WindowsConsoleInput(reader=reader))
    monkeypatch.setattr(cli, "Companion", lambda spotify, **kwargs: Companion(
        spotify, clock=clock.monotonic, **kwargs))
    assert cli.main(["--mock", "--json", "watch", "--interactive", "--count", "1"]) == 0
    rows = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [row["action"] for row in rows
            if "action" in row and row.get("event") != "seek_observation"] == expected
    assert reader.closed == 1


@pytest.mark.parametrize("error", [OSError, ValueError])
def test_cli_broken_stdin_is_graceful(monkeypatch, capsys, error):
    def broken_isatty():
        raise error("invalid stdin")

    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys.stdin, "isatty", broken_isatty)
    assert cli.main(["--mock", "--json", "watch", "--interactive"]) == 2
    assert "Windows terminal" in json.loads(capsys.readouterr().out)["fatal"]


@pytest.mark.parametrize("stdin", [None, SimpleNamespace(), SimpleNamespace(isatty=lambda: False)])
def test_cli_invalid_or_redirected_stdin_is_graceful(monkeypatch, capsys, stdin):
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli.sys, "stdin", stdin)
    assert cli.main(["--mock", "--json", "watch", "--interactive"]) == 2
    assert "Windows terminal" in json.loads(capsys.readouterr().out)["fatal"]
