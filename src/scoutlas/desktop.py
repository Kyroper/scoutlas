from __future__ import annotations

"""Single-process Windows runtime for the packaged Scoutlas pilot."""

import argparse
import hashlib
import locale
import logging
import os
import platform
import re
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import webbrowser
from http.server import ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

from scoutlas import __version__
from scoutlas.server import Handler, Store
from scoutlas.workspace import default_workspace


_LOG_MAX_BYTES = 1 * 1024 * 1024
_LOG_BACKUP_COUNT = 5
_LOGGER_NAME = "scoutlas.desktop"
# Any absolute Windows path, with either slash, plain or inside a file: URL.
_WINDOWS_PATH_RE = re.compile(r"(?i)(?:file:/*)?(?<![A-Z])[A-Z](?::|%3A)[\\/][^\r\n\"'<>|]*|\\\\[^\s\\]+\\[^\r\n\"'<>|]*")


def _instance_prefix() -> str:
    """One running app per user; an explicitly chosen workspace gets its own lock."""

    env = os.environ.get("SCOUTLAS_WORKSPACE", "")
    if env:
        env = os.path.normcase(os.path.abspath(os.path.expanduser(env)))
    if env and env != os.path.normcase(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Scoutlas")):
        return "Scoutlas_" + hashlib.sha256(env.casefold().encode("utf-8")).hexdigest()[:12]
    return "Scoutlas"

_SINGLE_INSTANCE_NAME = f"Local\\{_instance_prefix()}_SingleInstance_Mutex"
_SHOW_WINDOW_EVENT_NAME = f"Local\\{_instance_prefix()}_ShowWindow_Event"
_SHOW_WINDOW_ACK_NAME = f"Local\\{_instance_prefix()}_ShowWindow_Ack"
_ERROR_ALREADY_EXISTS = 183
_EVENT_MODIFY_STATE = 0x0002
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/consumer/"
# Runtime, then the Beta, Dev and Canary channels, which the WebView2 loader also accepts.
_WEBVIEW2_CLIENT_GUIDS = (
    "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
    "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",
    "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",
    "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",
)
_DOTNET_DOWNLOAD_URL = "https://dotnet.microsoft.com/download/dotnet-framework"
_DOTNET_462_RELEASE = 394802
_WINDOW_SIZE = (1440, 900)
_WINDOW_MIN_SIZE = (1100, 700)
# Longest file below the package folder that .NET has to load, with some room.
_LONGEST_PACKAGE_FILE = 80
_edge_app_window_active = False


def _webview2_runtime_version() -> str | None:
    """Return the installed WebView2 runtime version, or ``None``.

    Uses the registry location Microsoft documents for detection (the ``pv``
    value under the EdgeUpdate client key, per-machine then per-user).  A
    missing or ``0.0.0.0`` value means the runtime is not installed.
    """

    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    locations = [
        (hive, rf"{root}\Microsoft\EdgeUpdate\Clients\{guid}")
        for guid in _WEBVIEW2_CLIENT_GUIDS
        for hive, root in (
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node"),
            (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE"),
            (winreg.HKEY_CURRENT_USER, "Software"),
        )
    ]
    for hive, key_path in locations:
        try:
            with winreg.OpenKey(hive, key_path) as key:
                value, _kind = winreg.QueryValueEx(key, "pv")
        except OSError:
            continue
        text = str(value).strip()
        if text and text != "0.0.0.0":
            return text
    return None


def _dotnet_release() -> int | None:
    """Return the installed .NET Framework 4.x release number, or ``None``."""

    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as key:
            return int(winreg.QueryValueEx(key, "Release")[0])
    except (ImportError, OSError, ValueError):
        return None


def _logical_work_area() -> tuple[int, int] | None:
    """Usable size of the main screen in 96-dpi pixels, without the taskbar."""

    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        area = wintypes.RECT()
        if not user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):  # SPI_GETWORKAREA
            return None
        # A process that is not dpi-aware gets scaled numbers and 96 here, so both cases agree.
        dpi = user32.GetDpiForSystem() or 96
        return (area.right - area.left) * 96 // dpi, (area.bottom - area.top) * 96 // dpi
    except Exception:
        return None


def _window_geometry(work_area: tuple[int, int] | None) -> dict[str, object]:
    """Window size that fits the screen; small screens start maximized."""

    if not work_area or min(work_area) <= 0:
        return {"width": _WINDOW_SIZE[0], "height": _WINDOW_SIZE[1], "min_size": _WINDOW_MIN_SIZE}
    size = tuple(min(wanted, free) for wanted, free in zip(_WINDOW_SIZE, work_area))
    return {
        "width": size[0],
        "height": size[1],
        "min_size": tuple(min(wanted, free) for wanted, free in zip(_WINDOW_MIN_SIZE, work_area)),
        "maximized": size != _WINDOW_SIZE,
    }


def _message_box_yes_no(message: str, *, icon: int = 0x10) -> bool:
    """Show a Windows Yes/No box; ``False`` when it cannot be shown."""

    if sys.platform != "win32":
        print(message, file=sys.stderr)
        return False
    try:
        import ctypes

        # MB_YESNO (0x4) | icon; IDYES == 6.
        return ctypes.windll.user32.MessageBoxW(None, message, "Scoutlas", 0x4 | icon) == 6
    except Exception:
        print(message, file=sys.stderr)
        return False


def _open_log_folder(log_path: Path | None) -> None:
    """Open the folder that holds ``scoutlas.log`` so it can be shared."""

    try:
        folder = log_path.parent if log_path else default_workspace() / "logs"
        if folder.is_dir() and hasattr(os, "startfile"):
            os.startfile(str(folder))  # noqa: S606 - local folder, Windows only
    except Exception:
        pass


def _show_webview2_missing(log_path: Path | None) -> None:
    """Explain the missing WebView2 runtime and offer the Microsoft download."""

    message = (
        "Scoutlas needs the Microsoft Edge WebView2 Runtime, which was not found on this PC.\n\n"
        "It is a free Microsoft component. Open the Microsoft download page now?\n\n"
        "Install the Evergreen Bootstrapper, then start Scoutlas again. "
        "No save data was changed."
    )
    if _message_box_yes_no(message, icon=0x30):
        try:
            webbrowser.open(_WEBVIEW2_DOWNLOAD_URL, new=2)
        except Exception:
            pass


def _show_dotnet_missing() -> None:
    """Explain a missing or too old .NET Framework and offer the Microsoft download."""

    message = (
        "Scoutlas needs Microsoft .NET Framework 4.6.2 or newer, which was not found on this PC.\n\n"
        "It is a free Microsoft component. Open the Microsoft download page now?\n\n"
        "Install version 4.8, then start Scoutlas again. No save data was changed."
    )
    if _message_box_yes_no(message, icon=0x30):
        try:
            webbrowser.open(_DOTNET_DOWNLOAD_URL, new=2)
        except Exception:
            pass


def _show_notice(message: str, *, icon: int = 0x30) -> None:
    """Show a Windows box with a single OK button."""

    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "Scoutlas", icon)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


class DesktopWindowError(RuntimeError):
    """Raised when the native WebView2 window cannot be created safely."""


class EdgeAppWindowError(RuntimeError):
    """Raised when the dependency-free Edge app-mode fallback cannot start."""


def _acquire_single_instance() -> tuple[object | None, bool]:
    """Acquire the process-wide Windows mutex used by the packaged app.

    The returned handle must stay alive for the lifetime of ``main``. Windows
    releases it automatically if the process crashes, so a stale lock cannot
    block a later launch.
    """

    if sys.platform != "win32":
        return None, False

    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, True, _SINGLE_INSTANCE_NAME)
    if not handle:
        error_code = ctypes.get_last_error()
        raise OSError(error_code, "Unable to create Scoutlas single-instance mutex")
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None, True
    return handle, False


def _release_single_instance(handle: object | None) -> None:
    """Release a mutex handle acquired by ``_acquire_single_instance``."""

    if handle is None or sys.platform != "win32":
        return
    import ctypes

    ctypes.WinDLL("kernel32").CloseHandle(handle)


def _sanitize_log_text(value: object, workspace: Path | None = None) -> str:
    """Return bounded diagnostic text without save/player payloads or paths.

    Startup diagnostics intentionally contain no ``repr`` of locals, request
    bodies or parsed save data.  Paths are replaced before the message is
    written so a parser/SQLite error cannot accidentally disclose a source
    save location or a developer checkout path.
    """

    text = str(value).replace("\r", " ").replace("\n", " ")
    if workspace is not None:
        for candidate in (workspace, workspace.resolve()):
            text = text.replace(str(candidate), "<workspace>")
    text = text.replace(str(Path.cwd()), "<app>")
    text = _WINDOWS_PATH_RE.sub("<local-path>", text)
    # Keep a malformed exception from turning the rotating log into a data
    # dump.  This is a diagnostic log, not an audit trail.
    return text[:2000]


def _configure_logging(workspace: Path | None) -> tuple[logging.Logger, Path | None]:
    """Configure the bounded, user-readable Scoutlas crash log.

    The requested workspace is preferred, with the canonical workspace and a
    temp fallback used only when its log directory cannot be created.  The
    latter keeps startup failures visible even for an unwritable custom
    workspace.
    """

    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass

    candidates: list[Path] = []
    if workspace is not None:
        candidates.append(workspace / "logs")
    candidates.append(default_workspace() / "logs")
    candidates.append(Path(tempfile.gettempdir()) / "Scoutlas" / "logs")

    seen: set[Path] = set()
    for log_dir in candidates:
        try:
            resolved_dir = log_dir.expanduser().resolve()
        except OSError:
            continue
        if resolved_dir in seen:
            continue
        seen.add(resolved_dir)
        try:
            resolved_dir.mkdir(parents=True, exist_ok=True)
            log_path = resolved_dir / "scoutlas.log"
            handler = RotatingFileHandler(
                log_path,
                maxBytes=_LOG_MAX_BYTES,
                backupCount=_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
            handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s %(levelname)s %(message)s",
                    datefmt="%Y-%m-%dT%H:%M:%S%z",
                )
            )
            logger.addHandler(handler)
            return logger, log_path
        except (OSError, ValueError):
            continue

    return logger, None


def _log_startup_failure(
    logger: logging.Logger,
    error: BaseException,
    workspace: Path | None,
) -> None:
    """Write a safe startup diagnostic without serializing runtime data."""

    frames = []
    for frame in traceback.extract_tb(error.__traceback__):
        frames.append(f"{Path(frame.filename).name}:{frame.name}:{frame.lineno}")
    frame_text = ">".join(frames[-12:]) or "unavailable"
    causes = []
    cause = error.__cause__ or error.__context__
    while cause is not None and len(causes) < 5:
        causes.append(f"{type(cause).__name__}: {_sanitize_log_text(cause, workspace)[:400]}")
        cause = cause.__cause__ or cause.__context__
    logger.error(
        "startup_failure error_type=%s message=%s causes=%s frames=%s",
        type(error).__name__,
        _sanitize_log_text(str(error), workspace),
        " <- ".join(causes) or "none",
        frame_text,
    )


def _log_environment(logger: logging.Logger) -> None:
    """Write what is needed to understand a failure on someone else's PC."""

    work_area = _logical_work_area()
    logger.info(
        "environment app=%s packaged=%s windows=%s arch=%s dotnet_release=%s webview2=%s locale=%s ansi=%s screen=%s app_path_length=%s",
        __version__,
        bool(getattr(sys, "frozen", False)),
        platform.version(),
        platform.machine(),
        _dotnet_release(),
        _webview2_runtime_version(),
        locale.getlocale()[0],
        locale.getpreferredencoding(False),
        "x".join(map(str, work_area)) if work_area else "unknown",
        len(str(_resource_root())),
    )


class _WebviewLogBridge(logging.Handler):
    """Copy pywebview's own warnings to our log and notice a failed WebView2 start.

    pywebview only logs that failure and leaves an empty window on the screen.
    """

    def __init__(self, logger: logging.Logger, workspace: Path) -> None:
        super().__init__(logging.WARNING)
        self._target = logger
        self._workspace = workspace
        self.start_failure: str | None = None
        self.on_start_failure = lambda: None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = _sanitize_log_text(record.getMessage(), self._workspace)
            self._target.log(record.levelno, "pywebview %s", text)
            if "WebView2 initialization failed" in text and self.start_failure is None:
                self.start_failure = text
                # Not on this thread: it is the window's own thread, inside a WebView2 callback.
                threading.Thread(target=self.on_start_failure, name="scoutlas-window-close", daemon=True).start()
        except Exception:
            pass


def _show_startup_error(log_path: Path | None) -> None:
    """Show a visible Windows error without exposing raw exception data."""

    location = str(log_path) if log_path else "%LOCALAPPDATA%\\Scoutlas\\logs\\scoutlas.log"
    message = (
        "Scoutlas could not start.\n\n"
        "A startup error was recorded in:\n"
        f"{location}\n\n"
        "Open the log folder now? You can send scoutlas.log to the developer."
    )
    if _message_box_yes_no(message):
        _open_log_folder(log_path)


def _show_already_running() -> None:
    """Explain why a repeated desktop launch exits without a second window."""

    message = (
        "Scoutlas is already running.\n\n"
        "Use the open Scoutlas window from the taskbar. If there is no window, "
        "end Scoutlas.exe in Task Manager and start it again."
    )
    _show_notice(message, icon=0x40)


def _request_existing_window_focus(timeout_ms: int = 1500) -> bool:
    """Ask the first Scoutlas instance to focus its native window.

    ``True`` means the first instance explicitly acknowledged that its window
    became the Windows foreground window. Any missing event, timeout or API
    failure returns ``False`` so the caller can always show a visible dialog.
    """

    if sys.platform != "win32":
        return False

    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.SetEvent.restype = ctypes.c_bool
    kernel32.ResetEvent.argtypes = [ctypes.c_void_p]
    kernel32.ResetEvent.restype = ctypes.c_bool
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    access = _EVENT_MODIFY_STATE | _SYNCHRONIZE
    show_event = kernel32.OpenEventW(access, False, _SHOW_WINDOW_EVENT_NAME)
    ack_event = kernel32.OpenEventW(access, False, _SHOW_WINDOW_ACK_NAME)
    if not show_event or not ack_event:
        if show_event:
            kernel32.CloseHandle(show_event)
        if ack_event:
            kernel32.CloseHandle(ack_event)
        return False

    try:
        # The second process was launched by an explicit user action and may
        # grant the existing process permission to become foreground.
        try:
            user32.AllowSetForegroundWindow(0xFFFFFFFF)
        except Exception:
            pass
        if not kernel32.ResetEvent(ack_event):
            return False
        if not kernel32.SetEvent(show_event):
            return False
        return kernel32.WaitForSingleObject(ack_event, timeout_ms) == _WAIT_OBJECT_0
    finally:
        kernel32.CloseHandle(show_event)
        kernel32.CloseHandle(ack_event)


def _visible_scoutlas_windows() -> list[tuple[int, int, str]]:
    """Return visible top-level Scoutlas windows as ``(HWND, PID, title)``."""

    if sys.platform != "win32":
        return []

    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [
            callback_type,
            wintypes.LPARAM,
        ]
        user32.EnumWindows.restype = ctypes.c_bool
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = ctypes.c_bool
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        matching: list[tuple[int, int, str]] = []

        @callback_type
        def collect(hwnd: int, _lparam: int) -> bool:
            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, len(buffer))
            if buffer.value.lower().startswith("scoutlas"):
                matching.append((int(hwnd), int(process_id.value), buffer.value))
            return True

        user32.EnumWindows(collect, 0)
        return matching
    except Exception:
        return []


def _focus_native_window() -> bool:
    """Restore the current Scoutlas window and verify that it is foreground.

    In WebView2 mode the HWND belongs to this process.  In the compatibility
    fallback it belongs to the isolated Edge app process, so a title match is
    used only after preferring the current process.
    """

    if sys.platform != "win32":
        return False

    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.ShowWindow.restype = ctypes.c_bool
        user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        user32.BringWindowToTop.restype = ctypes.c_bool
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p

        matching = _visible_scoutlas_windows()
        preferred = next(
            (hwnd for hwnd, process_id, _title in matching if process_id == os.getpid()),
            # Without the Edge app window, any other match is somebody else's window,
            # such as an Explorer folder named Scoutlas.
            matching[0][0] if matching and _edge_app_window_active else 0,
        )
        if not preferred:
            return False
        handle = preferred
        user32.ShowWindow(ctypes.c_void_p(handle), 9)  # SW_RESTORE
        user32.BringWindowToTop(ctypes.c_void_p(handle))
        user32.SetForegroundWindow(ctypes.c_void_p(handle))
        return int(user32.GetForegroundWindow()) == handle
    except Exception:
        return False


def _start_focus_listener(
    window: object,
    logger: logging.Logger,
) -> tuple[threading.Event, threading.Thread, tuple[object, object]] | None:
    """Listen for second-launch focus requests for the native window."""

    if sys.platform != "win32":
        return None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_bool,
        ctypes.c_bool,
        ctypes.c_wchar_p,
    ]
    kernel32.CreateEventW.restype = ctypes.c_void_p
    kernel32.SetEvent.argtypes = [ctypes.c_void_p]
    kernel32.SetEvent.restype = ctypes.c_bool
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool

    show_event = kernel32.CreateEventW(None, False, False, _SHOW_WINDOW_EVENT_NAME)
    ack_event = kernel32.CreateEventW(None, True, False, _SHOW_WINDOW_ACK_NAME)
    if not show_event or not ack_event:
        if show_event:
            kernel32.CloseHandle(show_event)
        if ack_event:
            kernel32.CloseHandle(ack_event)
        logger.warning("focus_listener_unavailable")
        return None

    stop = threading.Event()

    def listen() -> None:
        while not stop.is_set():
            if kernel32.WaitForSingleObject(show_event, 250) != _WAIT_OBJECT_0:
                continue
            focused = _focus_native_window()
            logger.info("second_launch_focus_result success=%s", focused)
            if focused:
                kernel32.SetEvent(ack_event)

    listener = threading.Thread(
        target=listen,
        name="scoutlas-focus-listener",
        daemon=True,
    )
    listener.start()
    return stop, listener, (show_event, ack_event)


def _stop_focus_listener(
    state: tuple[threading.Event, threading.Thread, tuple[object, object]] | None,
) -> None:
    if state is None or sys.platform != "win32":
        return
    import ctypes

    stop, listener, handles = state
    stop.set()
    listener.join(timeout=1)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_bool
    for handle in handles:
        kernel32.CloseHandle(handle)


def _show_webview_error(log_path: Path | None) -> None:
    """Explain that both desktop window engines failed without guessing why."""

    location = str(log_path) if log_path else "%LOCALAPPDATA%\\Scoutlas\\logs\\scoutlas.log"
    message = (
        "Scoutlas could not open its native desktop window.\n\n"
        "Microsoft Edge WebView2 could not be started in this installation. "
        "No save data was changed.\n\n"
        f"Diagnostic log:\n{location}\n\n"
        "Open the log folder now? You can send scoutlas.log to the developer."
    )
    if _message_box_yes_no(message):
        _open_log_folder(log_path)


def _resource_root() -> Path:
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        return Path(bundle_root)
    # Source checkout: desktop.py is src/scoutlas/desktop.py.
    return Path(__file__).resolve().parents[2]


def _probe_native_webview(logger: logging.Logger, workspace: Path) -> bool:
    """Load pythonnet before server startup so auto mode can fall back safely."""

    try:
        import webview  # noqa: F401
        import webview.platforms.winforms  # noqa: F401

        return True
    except Exception as error:
        logger.warning(
            "native_window_probe_failed error_type=%s message=%s",
            type(error).__name__,
            _sanitize_log_text(str(error), workspace),
        )
        return False


def _find_edge_executable() -> Path | None:
    """Locate Microsoft Edge without using the user's default browser."""

    candidates: list[Path] = []
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            candidates.append(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    return next((path for path in candidates if path.is_file()), None)


def _post_window_close(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes

        ctypes.WinDLL("user32", use_last_error=True).PostMessageW(
            ctypes.c_void_p(hwnd), 0x0010, 0, 0  # WM_CLOSE
        )
    except Exception:
        pass


def _run_edge_app_window(
    url: str,
    httpd: ThreadingHTTPServer,
    workspace: Path,
    logger: logging.Logger,
) -> None:
    """Run an address-bar-free Edge app window without pythonnet/.NET."""

    edge = _find_edge_executable()
    if edge is None:
        raise EdgeAppWindowError("Microsoft Edge executable was not found")

    profile = workspace / "app_state" / "edge-app"
    profile.mkdir(parents=True, exist_ok=True)
    existing_handles = {hwnd for hwnd, _pid, _title in _visible_scoutlas_windows()}
    server_errors: list[BaseException] = []
    shutdown_started = threading.Event()

    def request_shutdown(reason: str) -> None:
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        logger.info("shutdown_requested reason=%s", reason)
        threading.Thread(
            target=httpd.shutdown,
            name="scoutlas-http-shutdown",
            daemon=True,
        ).start()

    def serve_http() -> None:
        try:
            httpd.serve_forever()
        except BaseException as error:
            server_errors.append(error)
            logger.error(
                "http_server_failure error_type=%s message=%s",
                type(error).__name__,
                _sanitize_log_text(str(error), workspace),
            )
        finally:
            shutdown_started.set()

    server_thread = threading.Thread(
        target=serve_http,
        name="scoutlas-http-server",
        daemon=True,
    )
    server_thread.start()
    process: subprocess.Popen[bytes] | None = None
    focus_listener = None
    app_hwnd = 0
    try:
        process = subprocess.Popen(
            [
                str(edge),
                f"--app={url}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-mode",
                "--disable-features=msEdgeFirstRunExperience",
            ],
            cwd=str(edge.parent),
            close_fds=True,
        )
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            created = [
                item for item in _visible_scoutlas_windows()
                if item[0] not in existing_handles
            ]
            if created:
                app_hwnd = created[0][0]
                break
            if process.poll() is not None:
                break
            time.sleep(0.1)
        if not app_hwnd:
            raise EdgeAppWindowError("Edge app window did not become visible")

        global _edge_app_window_active
        _edge_app_window_active = True
        logger.info("edge_app_window_ready")
        focus_listener = _start_focus_listener(object(), logger)
        while server_thread.is_alive():
            visible = {hwnd for hwnd, _pid, _title in _visible_scoutlas_windows()}
            if app_hwnd not in visible:
                request_shutdown("edge_app_window_closed")
                break
            time.sleep(0.25)
    finally:
        request_shutdown("edge_app_loop_stopped")
        server_thread.join(timeout=5)
        _stop_focus_listener(focus_listener)
        _post_window_close(app_hwnd)
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
        if server_thread.is_alive():
            logger.warning("http_server_shutdown_timeout")
        if server_errors:
            raise DesktopWindowError("Scoutlas local server stopped unexpectedly") from server_errors[0]


def _run_native_window(
    url: str,
    httpd: ThreadingHTTPServer,
    workspace: Path,
    logger: logging.Logger,
) -> None:
    """Run WebView2 on the main thread and the local API on a worker thread."""

    try:
        import webview
    except ImportError as error:
        raise DesktopWindowError("pywebview is missing from the packaged runtime") from error

    shutdown_started = threading.Event()
    window_holder: dict[str, object] = {}
    server_errors: list[BaseException] = []

    def request_shutdown(reason: str) -> None:
        if shutdown_started.is_set():
            return
        shutdown_started.set()
        logger.info("shutdown_requested reason=%s", reason)
        threading.Thread(
            target=httpd.shutdown,
            name="scoutlas-http-shutdown",
            daemon=True,
        ).start()

    def serve_http() -> None:
        try:
            httpd.serve_forever()
        except BaseException as error:
            server_errors.append(error)
            logger.error(
                "http_server_failure error_type=%s message=%s",
                type(error).__name__,
                _sanitize_log_text(str(error), workspace),
            )
        finally:
            shutdown_started.set()
            window = window_holder.get("window")
            if window is not None:
                try:
                    window.destroy()
                except Exception as error:
                    logger.warning(
                        "window_destroy_failed error_type=%s message=%s",
                        type(error).__name__,
                        _sanitize_log_text(str(error), workspace),
                    )

    server_thread = threading.Thread(
        target=serve_http,
        name="scoutlas-http-server",
        daemon=True,
    )
    server_thread.start()
    focus_listener = None
    webview_log = logging.getLogger("pywebview")
    bridge = _WebviewLogBridge(logger, workspace)
    webview_log.addHandler(bridge)

    try:
        webview.settings["ALLOW_DOWNLOADS"] = False
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        webview.settings["OPEN_DEVTOOLS_IN_DEBUG"] = False
        window = webview.create_window(
            "Scoutlas · Scouting database",
            url,
            **_window_geometry(_logical_work_area()),
            background_color="#080a0d",
            text_select=True,
        )
        window_holder["window"] = window
        bridge.on_start_failure = window.destroy
        focus_listener = _start_focus_listener(window, logger)
        window.events.closing += lambda: request_shutdown("window_closing")
        window.events.closed += lambda: request_shutdown("window_closed")

        # The React UI currently stores theme and career-scoped watchlists in
        # localStorage. Keep that application state inside the selected
        # Scoutlas workspace; never write a WebView profile into the install
        # directory or a global browser profile.
        webview_state = workspace / "app_state" / "webview"
        webview_state.mkdir(parents=True, exist_ok=True)
        webview.start(
            gui="edgechromium",
            debug=False,
            private_mode=False,
            storage_path=str(webview_state),
        )
        if bridge.start_failure:
            raise DesktopWindowError(bridge.start_failure)
    except Exception as error:
        request_shutdown("native_window_failure")
        raise DesktopWindowError(str(error)) from error
    finally:
        webview_log.removeHandler(bridge)
        request_shutdown("gui_loop_stopped")
        server_thread.join(timeout=5)
        _stop_focus_listener(focus_listener)
        if server_thread.is_alive():
            logger.warning("http_server_shutdown_timeout")

    if server_errors:
        raise server_errors[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open the packaged Scoutlas desktop pilot")
    parser.add_argument("--workspace", type=Path, default=None,
                        help="Writable Scoutlas data directory (default: %%LOCALAPPDATA%%\\Scoutlas)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0,
                        help="Local port; 0 selects an available port")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--browser", action="store_true",
                        help="Open a normal browser tab instead of the app window")
    parser.add_argument('--read-only-workspace', type=Path,
                        help='Read an existing workspace without migration, DB writes or persistent caches; --workspace must be separate.')
    parser.add_argument('--preview-save', type=Path, help='Show an unsaved My Team source in the read-only session.')
    parser.add_argument('--career-id', type=int)
    parser.add_argument('--branch-id', type=int)
    parser.add_argument(
        '--fc27-lab',
        action='store_true',
        help='Open the normal Scoutlas UI against the isolated FC27 reference workspace.',
    )
    parser.add_argument(
        "--window-mode",
        choices=("auto", "webview2", "edge-app"),
        default="auto",
        help="Desktop window engine (default: auto)",
    )
    args = parser.parse_args(argv)
    if args.preview_save and (not args.read_only_workspace or args.career_id is None or args.branch_id is None):
        parser.error('--preview-save requires --read-only-workspace, --career-id and --branch-id')
    if args.read_only_workspace and (not args.workspace or args.workspace.resolve() == args.read_only_workspace.resolve()):
        parser.error('Read-only inspection requires a separate --workspace for logs and the WebView profile')
    if args.fc27_lab and any((args.read_only_workspace, args.preview_save, args.career_id, args.branch_id)):
        parser.error('--fc27-lab cannot be combined with a save preview or career/branch arguments')

    mutex_handle, already_running = _acquire_single_instance()
    if already_running:
        if not _request_existing_window_focus():
            _show_already_running()
        return 0

    if args.fc27_lab:
        from scoutlas.fc27_adapter import default_fc27_workspace

        workspace = default_fc27_workspace().resolve()
        if args.workspace and args.workspace.expanduser().resolve() != workspace:
            parser.error(f'--fc27-lab uses the isolated workspace {workspace}')
    else:
        workspace = (args.workspace or default_workspace()).expanduser().resolve()
    logger, log_path = _configure_logging(workspace)
    _log_environment(logger)
    httpd: ThreadingHTTPServer | None = None
    try:
        try:
            workspace.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=workspace):
                pass
        except OSError as error:
            _log_startup_failure(logger, error, workspace)
            _show_notice(
                "Scoutlas cannot write to its data folder:\n"
                f"{workspace}\n\n"
                "Check that the drive has free space and that you may write to this folder, then start Scoutlas again."
            )
            return 1
        static_dir = _resource_root() / "ui-dist"
        if not static_dir.is_dir() and not getattr(sys, "frozen", False):
            # The source-tree developer flow builds Vite to ui/dist; the
            # frozen onedir package keeps the explicit ui-dist destination.
            static_dir = _resource_root() / "ui" / "dist"
        if not static_dir.is_dir():
            raise RuntimeError("Scoutlas UI bundle is missing")

        handler_cls = Handler
        data_workspace = args.read_only_workspace.expanduser().resolve() if args.read_only_workspace else workspace
        history_db = data_workspace / "db" / "history.sqlite"
        legacy_databases: list[Path] = []
        # Source-tree pilots may offer an explicit restore from the old dev DB.
        # A frozen package never registers or bundles developer data.
        if not getattr(sys, "frozen", False) and workspace == default_workspace():
            legacy_databases.append(_resource_root() / ".scoutlas" / "db" / "history.sqlite")
        Handler.store = Store(
            history_db, data_workspace, static_dir, legacy_databases=legacy_databases,
            read_only=bool(args.read_only_workspace),
            profile="FC27_REFERENCE" if args.fc27_lab else None,
        )
        Handler.store.warm_names()
        if args.preview_save:
            Handler.store.prepare_roster_preview(args.preview_save.expanduser().resolve(), args.career_id, args.branch_id)
        mode = "headless" if args.no_browser else "browser" if args.browser else args.window_mode
        if mode == "auto":
            # Production packages must use the embedded native window only.
            # The Edge app launcher remains available solely through the
            # explicit ``--window-mode edge-app`` diagnostic option; it is not
            # an implicit recovery path for end users.
            # Say what is missing before the generic window error can appear.
            if sys.platform == "win32" and (_dotnet_release() or 0) < _DOTNET_462_RELEASE:
                logger.error("dotnet_framework_missing release=%s", _dotnet_release())
                _show_dotnet_missing()
                return 1
            if sys.platform == "win32" and len(str(_resource_root())) + _LONGEST_PACKAGE_FILE >= 260:
                logger.error("app_path_too_long length=%s", len(str(_resource_root())))
                _show_notice(
                    "The Scoutlas folder is in a path that is too long for Windows.\n\n"
                    "Move the whole Scoutlas folder to a shorter place, such as C:\\Scoutlas, and start it again."
                )
                return 1
            runtime_version = _webview2_runtime_version()
            if runtime_version is None and sys.platform == "win32":
                logger.error("webview2_runtime_missing")
                _show_webview2_missing(log_path)
                return 1
            if not _probe_native_webview(logger, workspace):
                raise DesktopWindowError("Native pywebview/WebView2 bridge is unavailable")
            mode = "webview2"

        httpd = ThreadingHTTPServer((args.host, args.port), handler_cls)
        host, port = httpd.server_address
        url = f"http://{host}:{port}/"
        if args.preview_save:
            url += '?page=my-team'
        logger.info("startup_ready port=%s window_mode=%s", port, mode)
        if args.no_browser:
            httpd.serve_forever()
        elif args.browser:
            webbrowser.open(url, new=2)
            httpd.serve_forever()
        elif mode == "edge-app":
            _run_edge_app_window(url, httpd, workspace, logger)
        else:
            _run_native_window(url, httpd, workspace, logger)
    except KeyboardInterrupt:
        logger.info("shutdown_requested reason=keyboard_interrupt")
        return 0
    except (DesktopWindowError, EdgeAppWindowError) as error:
        _log_startup_failure(logger, error, workspace)
        _show_webview_error(log_path)
        return 1
    except Exception as error:
        _log_startup_failure(logger, error, workspace)
        _show_startup_error(log_path)
        return 1
    finally:
        # serve_forever runs in this process; closing the listening socket is
        # sufficient after the loop exits and avoids a same-thread shutdown
        # deadlock on Ctrl+C.
        if httpd is not None:
            httpd.server_close()
        _release_single_instance(mutex_handle)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as error:
        logger, log_path = _configure_logging(default_workspace())
        _log_startup_failure(logger, error, default_workspace())
        _show_startup_error(log_path)
        raise SystemExit(1) from error
