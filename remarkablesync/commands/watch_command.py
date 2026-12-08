"""watch command – run sync/export on a periodic schedule with system tray.

Cross-platform file locking, exponential back-off on failures, and a
system-tray icon with status + menu (Sync Now, Pause/Resume, interval
picker, run-at-startup toggle, folder shortcuts, Quit).
"""

import logging
import os
import plistlib
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from importlib.resources import as_file, files
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Optional

from ..config import get_lock_dir, get_log_dir
from ..utils.logging import LOG_FILE_NAME, setup_logging
from . import TABLET_UNREACHABLE

STATUS_ICON_NAME = "menu bar icon" if sys.platform == "darwin" else "system tray icon"

# Back-off parameters
_INITIAL_BACKOFF = 60  # seconds
_MAX_BACKOFF = 3600  # 1 hour
_BACKOFF_FACTOR = 2

# Interval choices: (label, seconds)  — 0 means "Manual" (Sync Now only)
INTERVAL_CHOICES = [
    ("Every 5 minutes", 5 * 60),
    ("Every 30 minutes", 30 * 60),
    ("Every 1 hour", 60 * 60),
    ("Every 4 hours", 4 * 60 * 60),
    ("Every 8 hours", 8 * 60 * 60),
    ("Manual only", 0),
]

_MACOS_ICON_CONTENT_FRACTION = 0.805


def _build_macos_dock_icon(logo_path: Path, size: int = 512):
    """Return a padded Dock icon matching Apple's macOS icon safe area."""
    from PIL import Image, ImageDraw

    master = Image.open(logo_path).convert("RGBA")
    mask = Image.new("L", master.size, 0)
    radius = round(master.width * 0.22)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, master.width - 1, master.height - 1),
        radius=radius,
        fill=255,
    )
    rounded = Image.new("RGBA", master.size, (0, 0, 0, 0))
    rounded.paste(master, (0, 0), mask)

    content_size = round(size * _MACOS_ICON_CONTENT_FRACTION)
    artwork = rounded.resize((content_size, content_size), Image.LANCZOS)
    result = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    offset = (size - content_size) // 2
    result.paste(artwork, (offset, offset), artwork)
    return result


# Registry key for Windows startup
_STARTUP_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_REG_NAME = "reMarkableSync"
_CLI_MODULE = "reMarkableSync"


# ---------------------------------------------------------------------------
# Cross-platform file lock
# ---------------------------------------------------------------------------


class FileLock:
    """Simple advisory file lock (Windows + Unix)."""

    def __init__(self, lock_path: Path):
        self._lock_path = lock_path
        self._fh = None

    def acquire(self) -> bool:
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self._lock_path, "w", encoding="utf-8")
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh.write(f"{datetime.now(timezone.utc).isoformat()}\n")
            self._fh.flush()
            return True
        except OSError:
            if self._fh:
                self._fh.close()
                self._fh = None
            return False

    def release(self) -> None:
        if self._fh:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    self._fh.seek(0)
                    msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fh, fcntl.LOCK_UN)
            except OSError:
                pass
            self._fh.close()
            self._fh = None
            try:
                self._lock_path.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Run-at-startup helpers (Windows registry, macOS launchd, Linux autostart)
# ---------------------------------------------------------------------------


def _pythonw_executable() -> Path:
    """Return pythonw.exe on Windows when available, otherwise sys.executable."""
    exe = Path(sys.executable)
    if sys.platform != "win32":
        return exe

    pythonw = exe.parent / "pythonw.exe"
    return pythonw if pythonw.exists() else exe


def _build_watch_launch_args() -> list[str]:
    """Build argv for launching watch directly in foreground mode.

    Console-script launchers are executables, not Python scripts. Running
    ``pythonw.exe reMarkableSync.exe`` exits immediately, so use module mode
    for installed console entry points and script mode only for real .py files.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "watch", "--foreground"]

    script = Path(sys.argv[0]).resolve()
    executable = str(_pythonw_executable() if sys.platform == "win32" else Path(sys.executable))

    if script.suffix.lower() == ".py":
        return [executable, str(script), "watch", "--foreground"]

    if sys.platform == "darwin":
        # Homebrew links the formula's libexec launcher into the prefix's bin directory.
        if len(script.parents) >= 6:
            cellar, formula, _, libexec, bin_dir, name = script.parts[-6:]
            if (cellar, formula, libexec, bin_dir, name) == (
                "Cellar",
                "remarkablesync",
                "libexec",
                "bin",
                _CLI_MODULE,
            ):
                launcher = script.parents[5] / "bin" / _CLI_MODULE
                if launcher.is_file() and os.access(launcher, os.X_OK):
                    return [str(launcher), "watch", "--foreground"]

    return [executable, "-m", _CLI_MODULE, "watch", "--foreground"]


def _is_startup_enabled() -> bool:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_READ)
            try:
                winreg.QueryValueEx(key, _STARTUP_REG_NAME)
                return True
            except FileNotFoundError:
                return False
            finally:
                winreg.CloseKey(key)
        except Exception:
            return False
    elif sys.platform == "darwin":
        plist = Path.home() / "Library/LaunchAgents/com.remarkablesync.watch.plist"
        return plist.exists()
    else:
        autostart = Path.home() / ".config/autostart/remarkablesync-watch.desktop"
        return autostart.exists()


def _set_startup_enabled(enabled: bool) -> bool:
    """Enable or disable run-at-startup. Returns True on success."""
    # Startup backends serialize the same foreground argv in their native formats.
    try:
        launch_args = _build_watch_launch_args() if enabled else []
    except (OSError, RuntimeError, ValueError) as exc:
        logging.warning("Failed to build watch startup arguments: %s", exc)
        return False
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE
            )
            try:
                if enabled:
                    winreg.SetValueEx(
                        key,
                        _STARTUP_REG_NAME,
                        0,
                        winreg.REG_SZ,
                        subprocess.list2cmdline(launch_args),
                    )
                else:
                    try:
                        winreg.DeleteValue(key, _STARTUP_REG_NAME)
                    except FileNotFoundError:
                        pass
                return True
            finally:
                winreg.CloseKey(key)
        except Exception as exc:
            logging.warning("Failed to update startup registry: %s", exc)
            return False

    elif sys.platform == "darwin":
        plist = Path.home() / "Library/LaunchAgents/com.remarkablesync.watch.plist"
        if enabled:
            config = {
                "Label": "com.remarkablesync.watch",
                "ProgramArguments": launch_args,
                "RunAtLoad": True,
            }
            # Finish XML serialization before creating or replacing the LaunchAgent.
            try:
                payload = plistlib.dumps(config)
            except ValueError as exc:
                logging.warning("Failed to serialize watch startup arguments: %s", exc)
                return False
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_bytes(payload)
            return True
        else:
            plist.unlink(missing_ok=True)
            return True

    else:
        desktop = Path.home() / ".config/autostart/remarkablesync-watch.desktop"
        if enabled:
            desktop.parent.mkdir(parents=True, exist_ok=True)
            desktop.write_text(
                f"""[Desktop Entry]
Type=Application
Name=reMarkableSync Watch
Exec={subprocess.list2cmdline(launch_args)}
Hidden=false
NoDisplay=false
X-GNOME-Autostart-enabled=true
""",
                encoding="utf-8",
            )
            return True
        else:
            desktop.unlink(missing_ok=True)
            return True


# ---------------------------------------------------------------------------
# System tray with menu
# ---------------------------------------------------------------------------


class _WatchTray:
    """System tray icon with status indicator and context menu."""

    def __init__(
        self,
        mode: str,
        enabled: bool,
        interval: int,
        backup_dir: Optional[Path] = None,
        output_dir: Optional[Path] = None,
        on_interval_change: Optional[Callable[[int], None]] = None,
        pdf_dir: Optional[Path] = None,
    ):
        self._mode = mode
        self._enabled = enabled
        self._backup_dir = backup_dir
        self._output_dir = output_dir
        self._pdf_dir = pdf_dir
        self._on_interval_change = on_interval_change
        self._icon = None
        self._status = "Idle"
        self._detail = ""  # last activity line shown in the tooltip
        self._last_sync: Optional[str] = None
        self._last_sync_ok: Optional[bool] = None
        self._next_sync: Optional[str] = None
        self._interval = interval  # 0 = manual
        # Threading events for menu actions
        self.sync_now_event = threading.Event()
        self.quit_event = threading.Event()
        self._paused = False
        # Recent log lines for the status window
        self._log_lines: list = []
        self._log_lock = threading.Lock()
        self._MAX_LOG_LINES = 50
        self._status_window: Optional[Any] = None
        self._show_lock = threading.Lock()
        # Progress tracking
        self._progress_current = 0
        self._progress_total = 0
        self._progress_label = ""

    @property
    def interval(self) -> int:
        return self._interval

    def set_interval(self, secs: int) -> None:
        """Update the interval and refresh the tray menu (idempotent)."""
        if secs == self._interval:
            return
        self._interval = secs
        self._rebuild_icon_menu()

    def _build_icon_image(self, color: str = None):
        """Load the app logo for tray icon, with colored status dot in corner."""
        from PIL import Image, ImageChops, ImageDraw

        # Try to load the logo
        logo = files("remarkablesync").joinpath("logo.png")
        if logo.is_file():
            try:
                with logo.open("rb") as logo_stream:
                    image = Image.open(logo_stream).convert("RGBA")
                if sys.platform == "darwin":
                    red, green, blue, source_alpha = image.split()
                    brightness = ImageChops.lighter(red, ImageChops.lighter(green, blue))
                    mark_alpha = brightness.point(lambda value: max(0, min(255, (value - 64) * 4)))
                    mark_alpha = ImageChops.multiply(mark_alpha, source_alpha)
                    image = Image.new("RGBA", image.size, (0, 0, 0, 255))
                    image.putalpha(mark_alpha)
                image = image.resize((64, 64), Image.LANCZOS)

                # Add a small colored status dot in corner
                if color and sys.platform != "darwin":
                    draw = ImageDraw.Draw(image)
                    draw.ellipse((42, 42, 62, 62), fill=color, outline="white", width=2)

                return image
            except Exception:
                pass

        # Fallback to simple circle if logo not found
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        fill_color = color or "#4A90E2"
        draw.ellipse((8, 8, 56, 56), fill=fill_color)
        draw.ellipse((20, 20, 44, 44), fill=(255, 255, 255, 190))
        return image

    @property
    def paused(self) -> bool:
        return self._paused

    def set_detail(self, text: str) -> None:
        """Update the tooltip and retain activity for the status window."""
        self._detail = (text[:60] + "…") if len(text) > 60 else text
        if self._icon:
            try:
                self._icon.title = f"reMarkableSync - {self._detail}"
            except Exception:
                pass

        # Store for status window
        with self._log_lock:
            self._log_lines.append(text)
            if len(self._log_lines) > self._MAX_LOG_LINES:
                self._log_lines = self._log_lines[-self._MAX_LOG_LINES :]
        if window := self._status_window:
            window.update()

    def get_log_lines(self) -> list:
        with self._log_lock:
            return list(self._log_lines)

    def set_progress(self, current: int, total: int, label: str = "") -> None:
        """Update progress bar state."""
        self._progress_current = current
        self._progress_total = total
        self._progress_label = label
        if window := self._status_window:
            window.update()

    def clear_progress(self) -> None:
        self._progress_current = 0
        self._progress_total = 0
        self._progress_label = ""
        if window := self._status_window:
            window.update()

    def show_status_window(self) -> None:
        """Show the status window (creates it on first call, shows it after)."""
        if not self._show_lock.acquire(blocking=False):
            return
        try:
            if self._status_window is None:
                win = _MacStatusWindow(self) if sys.platform == "darwin" else _StatusWindow(self)
                self._status_window = win
                if sys.platform != "darwin":
                    win.start()
            self._status_window.show()
        except Exception:
            self._status_window = None
            self._report_status_window_error()
        finally:
            self._show_lock.release()

    def _report_status_window_error(self) -> None:
        message = (
            "Could not open Show Status. Sync is still running. "
            f"Log: {get_log_dir() / LOG_FILE_NAME}. "
            "Restore Tcl/Tk (re-extract the release or repair Python), then retry."
        )
        logging.exception(message)
        if self._icon:
            try:
                self._icon.notify(message, "reMarkableSync - Status window error")
                return
            except Exception:
                logging.exception("Could not display the status-window error notification")
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None, message, "reMarkableSync - Status window error", 0x10
            )

    def _on_show_status(self, icon, item):
        self.show_status_window()

    # -- Menu callbacks --

    def _on_sync_now(self, icon, item):
        self.sync_now_event.set()

    def _on_pause_resume(self, icon, item):
        self._paused = not self._paused
        if self._paused:
            self.set_status("Paused")
        else:
            self.set_status("Idle")

    def _on_open_backup(self, icon, item):
        self._open_folder(self._backup_dir)

    def _on_open_output(self, icon, item):
        self._open_folder(self._output_dir)

    def _on_open_pdf(self, icon, item):
        self._open_folder(self._pdf_dir)

    def _on_open_log(self, icon, item):
        log_file = get_log_dir() / LOG_FILE_NAME
        if log_file.exists():
            self._open_file(log_file)

    def _on_quit(self, icon, item):
        self.quit_event.set()
        icon.stop()

    def _make_interval_handler(self, secs: int):
        def handler(icon, item):
            self._interval = secs
            label = _format_interval(secs) if secs else "manual"
            print(f"  Interval changed to {label}")
            self._rebuild_icon_menu()
            if self._on_interval_change is not None:
                try:
                    self._on_interval_change(secs)
                except Exception:
                    pass

        return handler

    def _on_toggle_startup(self, icon, item):
        current = _is_startup_enabled()
        ok = _set_startup_enabled(not current)
        if ok:
            state = "enabled" if not current else "disabled"
            print(f"  Run at startup {state}")
        self._rebuild_icon_menu()

    @staticmethod
    def _open_folder(folder: Optional[Path]):
        if not folder or not folder.exists():
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(folder))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(folder)])
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except Exception as exc:
            logging.debug("Could not open folder: %s", exc)

    @staticmethod
    def _open_file(filepath: Path):
        """Open a file with the system default application."""
        try:
            if sys.platform == "win32":
                os.startfile(str(filepath))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(filepath)])
            else:
                subprocess.Popen(["xdg-open", str(filepath)])
        except Exception as exc:
            logging.debug("Could not open file: %s", exc)

    # -- Menu building --

    def _build_menu(self):
        import pystray

        # Status line
        # Status indicators
        status_icons = {
            "Idle": "🔵",
            "Running": "🟡",
            "Success": "🟢",
            "Failure": "🔴",
            "Backoff": "🟠",
            "Waiting for tablet": "🔵",
            "Paused": "⏸️",
            "Stopped": "⏹️",
        }
        icon = status_icons.get(self._status, "🔵")
        parts = [f"{icon} {self._status}"]
        if self._last_sync:
            result = "✓" if self._last_sync_ok else "✗"
            parts.append(f"Last: {self._last_sync} {result}")
        if self._next_sync and not self._paused and self._interval > 0:
            parts.append(f"Next: {self._next_sync}")
        status_text = "  |  ".join(parts)

        pause_label = "Resume" if self._paused else "Pause"

        # Interval submenu
        interval_items = []
        for label, secs in INTERVAL_CHOICES:
            interval_items.append(
                pystray.MenuItem(
                    label,
                    self._make_interval_handler(secs),
                    checked=lambda item, s=secs: self._interval == s,
                    radio=True,
                )
            )
        interval_submenu = pystray.Menu(*interval_items)

        # Startup checkbox
        _is_startup_enabled()  # refresh state

        items = [
            pystray.MenuItem(status_text, self._on_show_status),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Show Status", self._on_show_status, default=True),
            pystray.MenuItem(
                "Sync Now",
                self._on_sync_now,
                enabled=not self._paused and self._status not in ("Running", "Stopped"),
            ),
            pystray.MenuItem(pause_label, self._on_pause_resume),
            pystray.MenuItem("Sync Interval", interval_submenu),
            pystray.Menu.SEPARATOR,
        ]

        if self._backup_dir:
            items.append(pystray.MenuItem("Open Backup Folder", self._on_open_backup))
        if self._pdf_dir:
            items.append(pystray.MenuItem("Open PDF Folder", self._on_open_pdf))
        if self._output_dir:
            items.append(pystray.MenuItem("Open Markdown Folder", self._on_open_output))
        if self._backup_dir:
            items.append(pystray.MenuItem("Open Log File", self._on_open_log))
        if self._backup_dir or self._pdf_dir or self._output_dir:
            items.append(pystray.Menu.SEPARATOR)

        items.append(
            pystray.MenuItem(
                "Run at Startup",
                self._on_toggle_startup,
                checked=lambda item: _is_startup_enabled(),
            )
        )
        items.append(pystray.Menu.SEPARATOR)
        items.append(pystray.MenuItem("Quit", self._on_quit))

        return pystray.Menu(*items)

    def _rebuild_icon_menu(self):
        if not self._icon:
            return
        self._on_icon_thread(self._update_icon_menu)

    @staticmethod
    def _on_icon_thread(callback: Callable[[], None]) -> None:
        if sys.platform == "darwin" and threading.current_thread() is not threading.main_thread():
            from PyObjCTools import AppHelper

            AppHelper.callAfter(callback)
        else:
            callback()

    def _update_icon_menu(self) -> None:
        if not self._icon:
            return
        try:
            # pystray refreshes the native menu when this property is assigned.
            self._icon.menu = self._build_menu()
        except Exception:
            pass

    # -- Lifecycle --

    def _create_icon(self) -> bool:
        if not self._enabled:
            return False

        try:
            import pystray
        except Exception as exc:
            logging.info("Status icon disabled (pystray unavailable): %s", exc)
            return False

        try:
            self._icon = pystray.Icon(
                "remarkablesync-watch",
                self._build_icon_image("#4A90E2"),
                title="reMarkableSync",
                menu=self._build_menu(),
            )
            return True
        except Exception as exc:
            logging.info("Status icon disabled (unable to initialize): %s", exc)
            self._icon = None
            return False

    def start(self) -> None:
        """Start the status icon on platforms supporting a detached loop."""
        if not self._create_icon():
            return

        try:
            if hasattr(self._icon, "run_detached"):
                self._icon.run_detached()
            else:
                thread = threading.Thread(target=self._icon.run, daemon=True)
                thread.start()
        except Exception as exc:
            logging.info("Status icon disabled (unable to start): %s", exc)
            self._icon = None

    def run(self, setup: Callable[[Any], None]) -> bool:
        """Run the status icon loop on the current thread."""
        if not self._create_icon():
            return False
        if sys.platform == "darwin":
            from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

            NSApplication.sharedApplication().setActivationPolicy_(
                NSApplicationActivationPolicyAccessory
            )
        self._icon.run(setup=setup)
        return True

    def apply_platform_icon_style(self) -> None:
        """Apply native platform styling after the icon image is installed."""
        if sys.platform != "darwin" or not self._icon:
            return
        icon_image = getattr(self._icon, "_icon_image", None)
        if icon_image is not None:
            icon_image.setTemplate_(True)

    def _show_icon(self) -> None:
        if self._icon:
            self._icon.visible = True
            self.apply_platform_icon_style()

    def set_status(
        self,
        status: str,
        next_sync: Optional[str] = None,
        sync_ok: Optional[bool] = None,
    ) -> None:
        self._status = status

        if sync_ok is not None:
            self._last_sync = datetime.now().strftime("%m/%d/%Y %H:%M")
            self._last_sync_ok = sync_ok
        if next_sync is not None:
            self._next_sync = next_sync

        if self._icon:
            self._on_icon_thread(self._update_icon_status)
        if window := self._status_window:
            window.update()
        self._rebuild_icon_menu()

    def _update_icon_status(self) -> None:
        colors = {
            "Idle": "#4A90E2",
            "Running": "#FFD166",
            "Success": "#06D6A0",
            "Failure": "#EF476F",
            "Backoff": "#F97316",
            "Paused": "#9CA3AF",
            "Stopped": "#9CA3AF",
        }
        color = colors.get(self._status, "#4A90E2")

        if self._icon:
            try:
                self._icon.icon = self._build_icon_image(color)
                self.apply_platform_icon_style()
                self._icon.title = f"reMarkableSync - {self._status}"
            except Exception:
                pass

    def stop(self) -> None:
        if window := self._status_window:
            window.close()
        if self._icon:
            self._on_icon_thread(self._stop_icon)

    def _stop_icon(self) -> None:
        if self._icon:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None


# ---------------------------------------------------------------------------
# Status window (tkinter)
# ---------------------------------------------------------------------------


class _MacStatusWindow:
    """Native macOS status window sharing the existing AppKit event loop."""

    def __init__(self, tray: _WatchTray):
        self._tray = tray
        self._window = None
        self._status_label = None
        self._progress = None
        self._progress_label = None
        self._log_text = None
        self._delegate = None

    def _create(self) -> None:
        if self._window is not None:
            return

        from AppKit import (
            NSBackingStoreBuffered,
            NSFont,
            NSMakeRect,
            NSProgressIndicator,
            NSScrollView,
            NSTextField,
            NSTextView,
            NSWindow,
            NSWindowStyleMaskClosable,
            NSWindowStyleMaskResizable,
            NSWindowStyleMaskTitled,
        )

        style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
        window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 576, 320),
            style,
            NSBackingStoreBuffered,
            False,
        )
        window.setTitle_("reMarkableSync")
        window.setReleasedWhenClosed_(False)
        window.center()

        content = window.contentView()

        status = NSTextField.alloc().initWithFrame_(NSMakeRect(16, 278, 544, 24))
        status.setBezeled_(False)
        status.setDrawsBackground_(False)
        status.setEditable_(False)
        status.setSelectable_(False)
        status.setFont_(NSFont.boldSystemFontOfSize_(13))
        content.addSubview_(status)

        progress = NSProgressIndicator.alloc().initWithFrame_(NSMakeRect(16, 248, 544, 18))
        progress.setIndeterminate_(False)
        progress.setMinValue_(0)
        progress.setMaxValue_(100)
        progress.setHidden_(True)
        content.addSubview_(progress)

        progress_label = NSTextField.alloc().initWithFrame_(NSMakeRect(16, 220, 544, 20))
        progress_label.setBezeled_(False)
        progress_label.setDrawsBackground_(False)
        progress_label.setEditable_(False)
        progress_label.setSelectable_(False)
        progress_label.setHidden_(True)
        content.addSubview_(progress_label)

        scroll = NSScrollView.alloc().initWithFrame_(NSMakeRect(16, 16, 544, 196))
        scroll.setHasVerticalScroller_(True)
        scroll.setAutohidesScrollers_(True)
        log_text = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, 544, 196))
        log_text.setEditable_(False)
        log_text.setSelectable_(True)
        log_text.setFont_(NSFont.monospacedSystemFontOfSize_weight_(11, 0))
        scroll.setDocumentView_(log_text)
        content.addSubview_(scroll)

        delegate = _MacStatusWindowDelegate.alloc().initWithController_(self)
        window.setDelegate_(delegate)

        self._window = window
        self._status_label = status
        self._progress = progress
        self._progress_label = progress_label
        self._log_text = log_text
        self._delegate = delegate

    def show(self) -> None:
        from PyObjCTools import AppHelper

        AppHelper.callAfter(self._show)

    def _show(self) -> None:
        from AppKit import (
            NSApplication,
            NSApplicationActivationPolicyRegular,
            NSImage,
        )
        from Foundation import NSBundle, NSData

        self._create()
        self._update()
        app = NSApplication.sharedApplication()
        app.setActivationPolicy_(NSApplicationActivationPolicyRegular)

        bundle = NSBundle.mainBundle()
        if bundle is not None:
            info = bundle.localizedInfoDictionary() or bundle.infoDictionary()
            if info is not None:
                info["CFBundleName"] = "reMarkableSync"
                info["CFBundleDisplayName"] = "reMarkableSync"

        logo = files("remarkablesync").joinpath("logo.png")
        if logo.is_file():
            buffer = BytesIO()
            with as_file(logo) as logo_path:
                _build_macos_dock_icon(logo_path).save(buffer, format="PNG")
            image = NSImage.alloc().initWithData_(NSData(buffer.getvalue()))
            if image is not None:
                image.setTemplate_(False)
                app.setApplicationIconImage_(image)

        app.activateIgnoringOtherApps_(True)
        self._window.makeKeyAndOrderFront_(None)

    def hide(self) -> None:
        if self._window is None:
            return
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory

        self._window.orderOut_(None)
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory
        )

    def update(self) -> None:
        if self._window is None:
            return
        from PyObjCTools import AppHelper

        AppHelper.callAfter(self._update)

    def _update(self) -> None:
        if self._window is None:
            return
        tray = self._tray
        parts = [tray._status]
        if tray._last_sync:
            result = "✓" if tray._last_sync_ok else "✗"
            parts.append(f"Last sync: {tray._last_sync} {result}")
        if tray._next_sync and tray._interval > 0:
            parts.append(f"Next: {tray._next_sync}")
        self._status_label.setStringValue_("  |  ".join(parts))

        show_progress = tray._status == "Running" and tray._progress_total > 0
        self._progress.setHidden_(not show_progress)
        self._progress_label.setHidden_(not show_progress)
        if show_progress:
            percent = (tray._progress_current / tray._progress_total) * 100
            self._progress.setDoubleValue_(percent)
            self._progress_label.setStringValue_(
                f"{tray._progress_label}  " f"({tray._progress_current}/{tray._progress_total})"
            )
        else:
            self._progress.setDoubleValue_(0)
            self._progress_label.setStringValue_("")

        self._log_text.setString_("\n".join(tray.get_log_lines()))
        self._log_text.scrollRangeToVisible_((len(self._log_text.string()), 0))

    def close(self) -> None:
        if self._window is None:
            return
        from PyObjCTools import AppHelper

        AppHelper.callAfter(self.hide)


if sys.platform == "darwin":
    import objc
    from Foundation import NSObject

    class _MacStatusWindowDelegate(NSObject):
        """Hide the status window instead of destroying it."""

        def initWithController_(self, controller):
            self = objc.super(_MacStatusWindowDelegate, self).init()
            if self is not None:
                self._controller = controller
            return self

        def windowShouldClose_(self, sender):
            self._controller.hide()
            return False


class _StatusWindow(threading.Thread):
    """Small tkinter window showing progress bar and recent log lines."""

    def __init__(self, tray: _WatchTray):
        super().__init__(daemon=True)
        self._tray = tray
        self._root = None
        self._show_requested = threading.Event()
        self._close_requested = threading.Event()

    def run(self) -> None:
        try:
            self._run_window()
        except Exception:
            self._tray._report_status_window_error()
        finally:
            if self._root is not None:
                try:
                    self._root.destroy()
                except Exception:
                    logging.exception("Could not destroy the status window")
                self._root = None
            # Release Tk objects on their owning thread, including after failed startup.
            self.__dict__.pop("_icon_photo", None)
            for name in (
                "_status_label",
                "_progress_var",
                "_progress_bar",
                "_progress_label",
                "_log_text",
            ):
                self.__dict__.pop(name, None)
            with self._tray._show_lock:
                if self._tray._status_window is self:
                    self._tray._status_window = None

    def _run_window(self) -> None:
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        self._root = root
        root.title("reMarkableSync")
        root.geometry("576x320")
        root.resizable(True, True)
        root.configure(bg="#1e1e1e")

        # Hide from taskbar — make it a tool window
        if sys.platform == "win32":
            root.attributes("-toolwindow", True)

        # Position near bottom-right of screen
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x = sw - 596
        y = sh - 400
        root.geometry(f"+{x}+{y}")

        # Set window icon to match tray icon.
        from PIL import ImageTk

        icon_img = self._tray._build_icon_image("#4A90E2")
        self._icon_photo = ImageTk.PhotoImage(icon_img, master=root)
        root.iconphoto(True, self._icon_photo)

        # Dark theme style
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(
            "dark.Horizontal.TProgressbar", troughcolor="#333", background="#4A90E2", thickness=20
        )
        style.configure("TLabel", background="#1e1e1e", foreground="#ccc", font=("Segoe UI", 10))

        # Status label (blue text)
        self._status_label = ttk.Label(
            root, text="Idle", style="TLabel", foreground="#4A90E2", font=("Segoe UI", 11, "bold")
        )
        self._status_label.pack(fill=tk.X, padx=10, pady=(10, 2))

        # Progress bar
        self._progress_var = tk.DoubleVar(value=0)
        self._progress_bar = ttk.Progressbar(
            root,
            variable=self._progress_var,
            maximum=100,
            style="dark.Horizontal.TProgressbar",
        )

        # Progress label (e.g. "Page 3 of 21")
        self._progress_label = ttk.Label(root, text="", style="TLabel")
        self._progress_visible = False

        # Log text area
        self._log_text = tk.Text(
            root,
            bg="#252525",
            fg="#ddd",
            font=("Consolas", 9),
            wrap=tk.WORD,
            state=tk.DISABLED,
            relief=tk.FLAT,
            highlightthickness=0,
            padx=6,
            pady=4,
        )
        self._log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

        # Scrollbar
        scrollbar = ttk.Scrollbar(self._log_text, command=self._log_text.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._log_text.configure(yscrollcommand=scrollbar.set)

        # Hide on close instead of destroying
        root.protocol("WM_DELETE_WINDOW", self._hide)
        root.bind("<Escape>", lambda e: self._hide())

        # Start polling (runs forever)
        self._poll()

        root.mainloop()

    def show(self) -> None:
        """Show the window (called from any thread)."""
        self._show_requested.set()

    def update(self) -> None:
        """Tray state is read by the Tk thread on its next poll."""

    def _do_show(self) -> None:
        """Show the window (must run on tkinter thread)."""
        if self._root:
            self._root.deiconify()
            self._root.lift()
            self._root.focus_force()

    def _hide(self) -> None:
        """Hide the window without destroying it."""
        if self._root:
            self._root.withdraw()

    def _poll(self) -> None:
        """Poll tray state and update the window every 500ms."""
        if not self._root:
            return

        if self._close_requested.is_set():
            self._root.quit()
            return
        if self._show_requested.is_set():
            self._show_requested.clear()
            self._do_show()

        try:
            import tkinter as tk

            # Update status
            tray = self._tray
            status = tray._status
            parts = [status]
            if tray._last_sync:
                result = "✓" if tray._last_sync_ok else "✗"
                parts.append(f"Last sync: {tray._last_sync} {result}")
            if tray._next_sync and tray._interval > 0:
                parts.append(f"Next: {tray._next_sync}")
            self._status_label.configure(text="  |  ".join(parts))

            # Update progress bar
            show_progress = tray._status == "Running" and tray._progress_total > 0
            if show_progress and not self._progress_visible:
                self._progress_bar.pack(
                    fill=tk.X,
                    padx=10,
                    pady=4,
                    before=self._log_text,
                )
                self._progress_label.pack(
                    fill=tk.X,
                    padx=10,
                    pady=(0, 4),
                    before=self._log_text,
                )
                self._progress_visible = True
            elif not show_progress and self._progress_visible:
                self._progress_bar.pack_forget()
                self._progress_label.pack_forget()
                self._progress_visible = False

            if show_progress:
                pct = (tray._progress_current / tray._progress_total) * 100
                self._progress_var.set(pct)
                self._progress_label.configure(
                    text=f"{tray._progress_label}  ({tray._progress_current}/{tray._progress_total})"
                )
            else:
                self._progress_var.set(0)
                self._progress_label.configure(text="")

            # Update log lines only if changed (preserve scroll/selection)
            lines = tray.get_log_lines()
            new_content = "\n".join(lines)
            current_content = self._log_text.get("1.0", "end-1c")
            if new_content != current_content:
                # Check if scrolled to bottom before update
                yview = self._log_text.yview()
                at_bottom = yview[1] >= 0.99

                self._log_text.configure(state=tk.NORMAL)
                self._log_text.delete("1.0", tk.END)
                self._log_text.insert(tk.END, new_content)
                self._log_text.configure(state=tk.DISABLED)

                # Auto-scroll only if was at bottom
                if at_bottom:
                    self._log_text.see(tk.END)

        except Exception:
            logging.exception("Could not refresh the status window")

        if self._root:
            self._root.after(500, self._poll)

    def close(self) -> None:
        """Destroy the window permanently (called on app quit)."""
        self._close_requested.set()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _TrayLogHandler(logging.Handler):
    """Log handler that feeds activity to the tray tooltip and status window."""

    # Only surface these levels — skip DEBUG noise
    _MIN_LEVEL = logging.INFO

    def __init__(self, tray: _WatchTray):
        super().__init__(level=self._MIN_LEVEL)
        self._tray = tray

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            # Skip noisy library loggers
            if record.name in ("openai", "httpcore", "httpx", "urllib3"):
                return
            self._tray.set_detail(msg)

            # PDF conversion reports global progress while retaining notebook context.
            import re

            m = re.search(
                r"PDF: (.+?) \(page (\d+)/(\d+), overall (\d+)/(\d+)\)",
                msg,
            )
            if m:
                label = f"PDF: {m.group(1)} page {m.group(2)}/{m.group(3)}"
                self._tray.set_progress(int(m.group(4)), int(m.group(5)), label)
                return

            # Markdown and older PDF records report progress within one notebook.
            m = re.search(r"(PDF|MD): (.+?) \(page (\d+)/(\d+)\)", msg)
            if m:
                label = f"{m.group(1)}: {m.group(2)}"
                self._tray.set_progress(int(m.group(3)), int(m.group(4)), label)
                return

            m = re.search(r"Backup: (.+?) \(file (\d+)/(\d+)\)", msg)
            if m:
                self._tray.set_progress(int(m.group(2)), int(m.group(3)), m.group(1))
        except Exception:
            pass


def _format_interval(seconds: int) -> str:
    if seconds <= 0:
        return "manual"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    h = seconds // 3600
    m = (seconds % 3600) // 60
    return f"{h}h {m}m" if m else f"{h}h"


def _next_run_time(seconds: int) -> str:
    """Return a human-readable timestamp for the next run."""
    t = datetime.now() + timedelta(seconds=seconds)
    return t.strftime("%m/%d/%Y %H:%M")


# ---------------------------------------------------------------------------
# Interruptible sleep
# ---------------------------------------------------------------------------


def _interruptible_sleep(seconds: int, tray: _WatchTray) -> None:
    """Sleep for *seconds*, but wake early on Sync Now, Quit, or Pause."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if tray.quit_event.is_set():
            return
        if tray.sync_now_event.is_set():
            # The loop consumes the request when it can start a cycle.
            return
        if tray.paused:
            while tray.paused and not tray.quit_event.is_set():
                time.sleep(0.5)
            if tray.quit_event.is_set():
                return
            # Unpaused — run immediately
            return
        tray.sync_now_event.wait(min(1, max(0, deadline - time.monotonic())))


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------


def _run_watch_loop(
    interval: int,
    backup_dir: Path,
    run_once: Callable[[], int],
    mode: str,
    output_dir: Optional[Path],
    get_interval: Optional[Callable[[], int]],
    tray: _WatchTray,
    process_lock: FileLock,
) -> int:
    """Run sync cycles after the status icon has been initialized."""
    tray_handler = _TrayLogHandler(tray)
    logging.getLogger().addHandler(tray_handler)
    lock_path = get_lock_dir(backup_dir) / ".remarkable_watch.lock"

    print(f"reMarkableSync Watch ({mode})")
    print("=" * 70)
    label = _format_interval(interval) if interval else "manual (Sync Now only)"
    print(f"  Interval   : {label}")
    print(f"  Backup dir : {backup_dir.absolute()}")
    if output_dir:
        print(f"  Output dir : {output_dir.absolute()}")
    print("  Press Ctrl-C to stop.\n")

    consecutive_failures = 0
    current_backoff = 0
    startup_delay = 5
    print(f"  Starting first sync in {startup_delay}s...")
    _interruptible_sleep(startup_delay, tray)

    try:
        while not tray.quit_event.is_set():
            if tray.paused:
                time.sleep(1)
                continue

            if get_interval is not None:
                try:
                    tray.set_interval(get_interval())
                except Exception:
                    pass

            current_interval = tray.interval
            if tray.sync_now_event.is_set():
                tray.sync_now_event.clear()
                consecutive_failures = 0
                current_backoff = 0
            elif current_interval == 0:
                tray.sync_now_event.wait(1)
                continue

            lock = FileLock(lock_path)
            if not lock.acquire():
                tray.set_status("Idle")
                logging.warning("Another sync is already running. Skipping.")
                if current_interval > 0:
                    _interruptible_sleep(current_interval, tray)
                continue

            ts = datetime.now().strftime("%H:%M:%S")
            print(f"  [{ts}] Starting {mode}...")
            tray.set_status("Running")

            try:
                exit_code = run_once()
            except Exception:
                logging.exception("Unexpected error during %s", mode)
                exit_code = 1
            finally:
                lock.release()
                tray.clear_progress()

            ts2 = datetime.now().strftime("%H:%M:%S")
            delay = current_interval
            sync_ok = None
            next_sync = _next_run_time(delay) if delay else ""
            if exit_code == 0:
                consecutive_failures = 0
                current_backoff = 0
                status = "Idle" if current_interval > 0 else "Success"
                sync_ok = True
                next_run = f" Next at {next_sync}." if next_sync else ""
                print(f"  [{ts2}] ✓ {mode} succeeded.{next_run}\n")
            elif exit_code == TABLET_UNREACHABLE:
                consecutive_failures = 0
                current_backoff = 0
                status = "Waiting for tablet"
                print(f"  [{ts2}] Waiting for tablet.\n")
            else:
                consecutive_failures += 1
                current_backoff = min(
                    current_backoff * _BACKOFF_FACTOR or _INITIAL_BACKOFF, _MAX_BACKOFF
                )
                status = "Backoff" if current_interval > 0 else "Failure"
                sync_ok = False
                print(
                    f"  [{ts2}] ✗ {mode} failed (exit {exit_code}). "
                    f"Failures: {consecutive_failures}.\n"
                )
                if current_interval > 0:
                    delay += current_backoff
                    next_sync = _next_run_time(delay)
                    logging.warning(
                        "Backing off for %s after %d consecutive failure(s).",
                        _format_interval(current_backoff),
                        consecutive_failures,
                    )

            tray.set_detail("")
            tray.set_status(status, next_sync=next_sync, sync_ok=sync_ok)
            if delay:
                _interruptible_sleep(delay, tray)
    except KeyboardInterrupt:
        pass
    finally:
        print("\n  [STOPPED] Watch mode stopped.")
        logging.getLogger().removeHandler(tray_handler)
        tray.set_status("Stopped")
        tray.stop()
        process_lock.release()

    return 0


def run_watch_command(
    interval: int,
    backup_dir: Path,
    run_once: Callable[[], int],
    log_level: str = "WRN",
    mode: str = "sync",
    use_systray: bool = True,
    output_dir: Optional[Path] = None,
    get_interval: Optional[Callable[[], int]] = None,
    on_interval_change: Optional[Callable[[int], None]] = None,
    pdf_dir: Optional[Path] = None,
) -> int:
    """Run *run_once* repeatedly every *interval* seconds.

    Args:
        interval: Seconds between sync attempts (0 = manual only).
        backup_dir: Backup directory (identifies the machine-local locks).
        run_once: Callable that performs one sync pass and returns an exit
                  code (0 = success, TABLET_UNREACHABLE = waiting, otherwise failure).
        log_level: Logging level string.
        mode: Human-readable mode label shown in log messages.
        use_systray: Enable a best-effort system tray status icon.
        output_dir: Markdown output directory (for "Open Markdown Folder").
        get_interval: Optional callable returning the interval (seconds) to
                  use. Called at the start of each cycle so config-file edits
                  take effect without restarting.
        on_interval_change: Optional callback invoked with the new interval
                  (seconds) when it is changed via the tray menu, so the change
                  can be persisted to config.

    Returns:
        Exit code (0).  Returns when interrupted via Ctrl-C or tray Quit.
    """
    setup_logging(log_level, log_dir=get_log_dir())
    backup_dir.mkdir(parents=True, exist_ok=True)

    # Prevent multiple watch instances from running simultaneously
    process_lock_path = get_lock_dir(backup_dir) / ".remarkable_watch_process.lock"
    process_lock = FileLock(process_lock_path)
    if not process_lock.acquire():
        print("Another reMarkableSync watch instance is already running.")
        print(f"Please quit from the {STATUS_ICON_NAME} first.")
        return 1

    tray = _WatchTray(
        mode=mode,
        enabled=use_systray,
        interval=interval,
        backup_dir=backup_dir,
        output_dir=output_dir,
        on_interval_change=on_interval_change,
        pdf_dir=pdf_dir,
    )

    loop_args = (
        interval,
        backup_dir,
        run_once,
        mode,
        output_dir,
        get_interval,
        tray,
        process_lock,
    )
    if sys.platform == "darwin" and use_systray:
        result: list[int] = []

        def run_loop(_icon: Any) -> None:
            tray._on_icon_thread(tray._show_icon)
            result.append(_run_watch_loop(*loop_args))

        if tray.run(run_loop):
            return result[0] if result else 0

    tray.start()
    return _run_watch_loop(*loop_args)
