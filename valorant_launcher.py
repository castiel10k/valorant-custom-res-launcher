import argparse
import configparser
import ctypes
import os
import queue
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import traceback

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(SCRIPT_DIR, "config.ini")
LOG_FILE = os.path.join(SCRIPT_DIR, "launcher.log")

GAME_PROCESS = "VALORANT-Win64-Shipping.exe"
SECTION_HEADER = r'^\[/Script/ShooterGame\.ShooterGameUserSettings\]'
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- output / errors
#
# Nothing in here needs a terminal. Messages go to launcher.log and, while a task
# runs, into a small progress window (see run_task). Run it with pythonw.exe (that
# is what run.ps1 does) and no console ever appears.

class LauncherError(Exception):
    """A problem to show to the user. `hint` is an optional second line."""

    def __init__(self, message, hint=None):
        super().__init__(message)
        self.message = message
        self.hint = hint


_sink = None        # set by run_task: callable(kind, *args), kind = "log" | "status"
_log_fh = None


def init_log():
    global _log_fh
    try:
        _log_fh = open(LOG_FILE, "w", encoding="utf-8")
    except OSError:
        _log_fh = None


def _log_to_file(line):
    if _log_fh:
        try:
            _log_fh.write(f"{time.strftime('%H:%M:%S')}  {line}\n")
            _log_fh.flush()
        except OSError:
            pass


def log(message=""):
    line = str(message)
    _log_to_file(line)
    if _sink:
        _sink("log", line)
    else:
        try:
            print(line)
        except Exception:
            pass


def status(text):
    """Short one-line status (e.g. a countdown). Replaced on every call."""
    if _sink:
        _sink("status", text)


def die(message, hint=None):
    raise LauncherError(message, hint)


def show_error(title, message):
    """Plain Windows message box. Works without tkinter and from any thread."""
    try:
        ctypes.windll.user32.MessageBoxW(None, str(message), str(title), 0x10 | 0x40000)
    except Exception:
        try:
            print(f"{title}: {message}")
        except Exception:
            pass


def error_text(err):
    return err.message + (f"\n{err.hint}" if err.hint else "")


# ---------------------------------------------------------------- process helpers

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def gui_python():
    """pythonw.exe next to the running interpreter (no console), else the interpreter."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(candidate):
            return candidate
    return exe


def hide_own_console():
    """If this process owns its own console window (double-clicked .py / python.exe),
    hide it. A console you started the script from is left alone."""
    try:
        k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
        k32.GetConsoleWindow.restype = ctypes.c_void_p
        u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        pids = (ctypes.c_uint * 4)()
        if k32.GetConsoleProcessList(pids, 4) == 1:
            u32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def elevate(extra_args):
    """Re-launch this script elevated (UAC), without a console window."""
    script = os.path.abspath(sys.argv[0])
    params = subprocess.list2cmdline([script] + sys.argv[1:] + extra_args)
    ret = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", gui_python(), params, SCRIPT_DIR, 1
    )
    if ret <= 32:
        die("Could not get administrator privileges (UAC cancelled or failed).")
    sys.exit(0)


def ensure_admin(args, extra_args):
    if is_admin():
        return
    if args.elevated:
        die("Still not running as administrator after elevation.")
    elevate(extra_args + ["--elevated"])


def countdown(seconds, label):
    if seconds <= 0:
        return
    log(f"{label}...")
    for i in range(seconds, 0, -1):
        status(f"{label}... {i}")
        time.sleep(1)
    status("")


def run_powershell(command):
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
    )


def is_game_running():
    result = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {GAME_PROCESS}", "/NH"],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW,
    )
    return GAME_PROCESS.lower() in result.stdout.lower()


# ---------------------------------------------------------------- progress window

def _run_headless(task):
    try:
        task()
        return 0
    except LauncherError as e:
        _log_to_file(error_text(e))
        show_error("VALORANT Launcher", error_text(e))
    except Exception:
        _log_to_file(traceback.format_exc())
        show_error("VALORANT Launcher", f"Unexpected error. See {LOG_FILE}")
    return 1


def run_task(title, task, close_ms=1200):
    """Run `task()` in a worker thread while a small window shows its log.
    On success the window closes itself; on an error it stays open until closed.
    Returns the exit code."""
    global _sink
    init_log()
    try:
        import tkinter as tk
    except ImportError:
        return _run_headless(task)

    q = queue.Queue()
    _sink = lambda kind, *a: q.put((kind,) + a)
    outcome = {"error": False}

    root = tk.Tk()
    root.title(title)
    root.resizable(False, False)
    root.attributes("-topmost", True)

    tk.Label(root, text=title, font=("Segoe UI", 12, "bold"), anchor="w").pack(
        fill="x", padx=14, pady=(12, 0))
    sub = tk.Label(root, text="Working...", anchor="w", fg="#555555", font=("Segoe UI", 9),
                   justify="left", wraplength=560)
    sub.pack(fill="x", padx=14)

    frame = tk.Frame(root)
    frame.pack(padx=14, pady=8)
    text = tk.Text(frame, width=78, height=16, font=("Consolas", 9), wrap="word",
                   state="disabled", bg="#fafafa")
    scroll = tk.Scrollbar(frame, command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    text.pack(side="left")
    scroll.pack(side="right", fill="y")

    close_btn = tk.Button(root, text="Close", width=10, state="disabled", command=root.destroy)
    close_btn.pack(anchor="e", padx=14, pady=(0, 12))

    state = {"running": True}

    def on_close():
        if not state["running"]:        # never abort halfway (monitors could stay disabled)
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)

    def add_text(line):
        text.config(state="normal")
        text.insert("end", line + "\n")
        text.see("end")
        text.config(state="disabled")

    def finished():
        state["running"] = False
        close_btn.config(state="normal")
        root.bind("<Escape>", lambda e: root.destroy())
        if outcome["error"]:
            sub.config(fg="#b00020")
        else:
            sub.config(text="Done", fg="#1b7f3b")
            root.after(close_ms, root.destroy)

    def poll():
        try:
            while True:
                item = q.get_nowait()
                kind = item[0]
                if kind == "log":
                    add_text(item[1])
                elif kind == "status":
                    if item[1]:
                        sub.config(text=item[1], fg="#555555")
                elif kind == "error":
                    outcome["error"] = True
                    add_text("")
                    add_text("X " + item[1])
                    sub.config(text=item[1])
                elif kind == "done":
                    finished()
        except queue.Empty:
            pass
        root.after(50, poll)

    def worker():
        try:
            task()
        except LauncherError as e:
            _log_to_file(error_text(e))
            q.put(("error", error_text(e)))
        except Exception as e:
            _log_to_file(traceback.format_exc())
            q.put(("error", f"Unexpected error: {e}\nDetails: {LOG_FILE}"))
        q.put(("done",))

    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 3}")
    threading.Thread(target=worker, daemon=True).start()
    root.after(50, poll)
    root.mainloop()
    _sink = None
    return 1 if outcome["error"] else 0


# ---------------------------------------------------------------- config

def parse_restore(value):
    """Parse [display] restore_resolution.
    Returns (kind, width, height, hz): kind is "native", "off" or "custom"
    (hz may be None = highest rate offered). Raises ValueError if unusable."""
    v = (value or "").strip().lower()
    if v in ("", "native", "default"):
        return ("native", None, None, None)
    if v in ("off", "none", "no", "false", "0", "keep"):
        return ("off", None, None, None)
    m = re.fullmatch(r"(\d+)\s*x\s*(\d+)(?:\s*@\s*(\d+))?\s*(?:hz)?", v)
    if not m:
        raise ValueError(f"restore_resolution must be 'native', 'off' or WIDTHxHEIGHT[@HZ] "
                         f"(got '{value}')")
    return ("custom", int(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) else None)


def load_config():
    """Load settings from config.ini"""
    if not os.path.exists(CONFIG_FILE):
        die(f"Config file not found: {CONFIG_FILE}",
            "Please create a config.ini file next to this script (run config_maker.py).")

    config = configparser.RawConfigParser()
    config.read(CONFIG_FILE, encoding="utf-8")

    try:
        settings = {
            "resolution_width":  config.getint("display", "resolution_width"),
            "resolution_height": config.getint("display", "resolution_height"),
            "refresh_rate":      config.getint("display", "refresh_rate"),
            "monitor_index":     config.getint("display", "monitor_index"),
            # Written to the Valorant config. Normalise doubled backslashes.
            "monitor_config_id": config.get("display", "monitor_config_id")
                                       .strip().replace("\\\\", "\\"),
            # Used to read the monitor's native resolution from its EDID (optional).
            "monitor_device_id": config.get("display", "monitor_device_id", fallback="")
                                       .strip().replace("\\\\", "\\"),
            # Optional override, e.g. \\.\DISPLAY2. Normally found automatically.
            "display_device": config.get("display", "display_device", fallback="").strip(),

            # Optional manual window position, relative to the monitor (overrides centering)
            "windowed_pos_x": config.get("display", "windowed_pos_x", fallback="").strip(),
            "windowed_pos_y": config.get("display", "windowed_pos_y", fallback="").strip(),

            # What to do if the resolution/refresh change fails: "abort" (default,
            # monitors are left alone) or "continue" (disable monitors and launch anyway)
            "on_mode_failure": config.get("display", "on_mode_failure",
                                          fallback="abort").strip().lower(),

            # Optional vertical nudge for windowed mode (negative = up, pixels)
            "windowed_offset_y": config.getint("display", "windowed_offset_y", fallback=-8),

            # Optional window size for windowed mode (defaults to the fullscreen resolution)
            "windowed_width":  config.getint("display", "windowed_width",
                                             fallback=config.getint("display", "resolution_width")),
            "windowed_height": config.getint("display", "windowed_height",
                                             fallback=config.getint("display", "resolution_height")),

            "valorant_user_ids": [
                uid.strip()
                for uid in config.get("valorant", "user_ids", fallback="").replace("\n", "").split(",")
                if uid.strip() and uid.strip().lower() not in ("auto", "*")
            ],

            "riot_client_exe":     config.get("paths", "riot_client_exe").strip(),
            "valorant_config_dir": config.get("paths", "valorant_config_dir").strip(),

            # Optional [timing] section
            "delay_after_disable": config.getint("timing", "delay_after_disable", fallback=3),
            "delay_before_launch": config.getint("timing", "delay_before_launch", fallback=7),
        }
        settings["riot_client_dir"] = os.path.dirname(settings["riot_client_exe"])
        restore_text = config.get("display", "restore_resolution", fallback="native").strip()
    except (configparser.NoSectionError, configparser.NoOptionError) as e:
        die(f"Config file error: {e}",
            "Please check that config.ini has all required sections and keys.")
    except ValueError as e:
        die(f"Config file error: invalid number ({e})",
            "resolution_*, refresh_rate and monitor_index must be plain integers.")

    # What the display is set back to when monitors are enabled (default: native)
    try:
        settings["restore"] = parse_restore(restore_text)
    except ValueError as e:
        die(f"Config file error: {e}")
    settings["restore_text"] = restore_text or "native"
    return settings


def get_account_ids(cfg):
    """Account folder names to patch.

    If [valorant] user_ids is set, use exactly that list. If it is empty (or
    "auto"), scan valorant_config_dir and use every folder that contains
    WindowsClient\\GameUserSettings.ini.
    """
    if cfg["valorant_user_ids"]:
        return cfg["valorant_user_ids"]
    config_dir = os.path.expandvars(cfg["valorant_config_dir"])
    if not os.path.isdir(config_dir):
        return []
    return sorted(
        name for name in os.listdir(config_dir)
        if os.path.isfile(os.path.join(config_dir, name, "WindowsClient", "GameUserSettings.ini"))
    )


# ---------------------------------------------------------------- file patching

def set_file_readonly(path, readonly):
    """Set or clear the read-only attribute on a file."""
    current = os.stat(path).st_mode
    if readonly:
        os.chmod(path, current & ~stat.S_IWRITE)
    else:
        os.chmod(path, current | stat.S_IWRITE)


def set_key(text, key, value, eol):
    """Replace `key=...` (whole key, start of line). If missing, insert it
    right under the ShooterGameUserSettings section, or append as a fallback."""
    line = f"{key}={value}"
    pattern = re.compile(rf'^{re.escape(key)}=[^\r\n]*', re.M)
    if pattern.search(text):
        return pattern.sub(lambda m: line, text, count=1)

    header = re.search(SECTION_HEADER + r'[^\r\n]*', text, re.M)
    if header:
        pos = header.end()
        return text[:pos] + eol + line + text[pos:]

    if text and not text.endswith("\n"):
        text += eol
    return text + line + eol


def set_monitor_id(text, key, monitor_id, eol):
    """Write a quoted monitor ID, matching the backslash style already in the file."""
    existing = re.search(rf'^{re.escape(key)}="([^"\r\n]*)"', text, re.M)
    doubled = bool(existing and "\\\\" in existing.group(1))
    value = monitor_id.replace("\\", "\\\\") if doubled else monitor_id
    return set_key(text, key, f'"{value}"', eol)


def patch_account(config_path, cfg, mode="fullscreen", window_pos=None):
    """Patch one GameUserSettings.ini. Returns (changed, content, saved_default).
    Before patching, an UNLOCKED file is saved as the default config
    (GameUserSettings.ini.bak, what the Default launch restores): a file this launcher
    patched is locked read-only, so an unlocked one is the game's own config.
    mode: "fullscreen" (exclusive, 0) or "windowed" (2).
    window_pos: (x, y) top-left of the window, windowed mode only."""
    windowed = mode == "windowed"
    if windowed:
        width, height = cfg["windowed_width"], cfg["windowed_height"]
    else:
        width, height = cfg["resolution_width"], cfg["resolution_height"]
    monitor_id, monitor_index = cfg["monitor_config_id"], cfg["monitor_index"]

    was_locked = not os.stat(config_path).st_mode & stat.S_IWRITE
    set_file_readonly(config_path, False)
    try:
        with open(config_path, "r", encoding="utf-8", newline="") as f:
            original = f.read()

        saved_default = not was_locked
        if saved_default:
            shutil.copy2(config_path, config_path + ".bak")

        eol = "\r\n" if "\r\n" in original else "\n"
        content = original

        # Fullscreen mode: 0=fullscreen, 1=borderless, 2=windowed
        fs_value = 2 if windowed else 0
        for key in ("FullscreenMode", "LastConfirmedFullscreenMode", "PreferredFullscreenMode"):
            content = set_key(content, key, fs_value, eol)

        if windowed and window_pos:
            for key in ("WindowPosX", "LastUserConfirmedWindowPosX"):
                content = set_key(content, key, window_pos[0], eol)
            for key in ("WindowPosY", "LastUserConfirmedWindowPosY"):
                content = set_key(content, key, window_pos[1], eol)

        for key in ("bLastConfirmedShouldLetterbox", "bShouldLetterbox"):
            content = set_key(content, key, "False", eol)

        for key in ("ResolutionSizeX", "LastUserConfirmedResolutionSizeX",
                    "DesiredScreenWidth", "LastUserConfirmedDesiredScreenWidth"):
            content = set_key(content, key, width, eol)
        for key in ("ResolutionSizeY", "LastUserConfirmedResolutionSizeY",
                    "DesiredScreenHeight", "LastUserConfirmedDesiredScreenHeight"):
            content = set_key(content, key, height, eol)

        for key in ("DefaultMonitorDeviceID", "LastConfirmedDefaultMonitorDeviceID"):
            content = set_monitor_id(content, key, monitor_id, eol)
        for key in ("DefaultMonitorIndex", "LastConfirmedDefaultMonitorIndex"):
            content = set_key(content, key, monitor_index, eol)

        changed = content != original
        if changed:
            tmp = config_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            os.replace(tmp, config_path)
        return changed, content, saved_default
    finally:
        if os.path.exists(config_path):
            set_file_readonly(config_path, True)   # lock so Valorant can't overwrite


def update_valorant_config(cfg, mode="fullscreen", window_pos=None):
    """Update GameUserSettings.ini for all accounts."""
    config_dir = os.path.expandvars(cfg["valorant_config_dir"])
    verify_keys = ("FullscreenMode", "ResolutionSizeX", "ResolutionSizeY", "bShouldLetterbox",
                   "WindowPosX", "WindowPosY")
    ok = failed = 0

    account_ids = get_account_ids(cfg)
    if not account_ids:
        log(f"  ! No accounts found in {config_dir}")
        log("    (launch VALORANT once per account so its config folder gets created)")
    for user_id in account_ids:
        path = os.path.join(config_dir, user_id, "WindowsClient", "GameUserSettings.ini")
        if not os.path.exists(path):
            log(f"  ! Config file not found: {path}")
            failed += 1
            continue
        try:
            changed, content, saved_default = patch_account(path, cfg, mode, window_pos)
            log(f"  + {user_id[:8]}... {'(changes applied)' if changed else '(already correct)'}"
                f"{', default config saved' if saved_default else ''}")
            for line in content.splitlines():
                if line.split("=")[0].strip() in verify_keys:
                    log(f"      {line.strip()}")
            ok += 1
        except Exception as e:
            log(f"  X Failed: {user_id[:8]}...: {e}")
            failed += 1

    log(f"\n+ Updated {ok} account(s)")
    if failed:
        log(f"X Failed  {failed} account(s)")
    if mode == "windowed":
        log("  - Windowed mode, letterbox disabled")
        log(f"  - Window {cfg['windowed_width']}x{cfg['windowed_height']} at {window_pos}")
    else:
        log("  - Exclusive fullscreen, letterbox disabled")
        log(f"  - Resolution {cfg['resolution_width']}x{cfg['resolution_height']}")
    log("  - Config files locked read-only (run with --unlock to undo)")
    return ok > 0


def restore_original_configs(cfg):
    """Unlock every account's GameUserSettings.ini and put the original back.
    The default is GameUserSettings.ini.bak, saved from the unlocked config every time
    a fullscreen / windowed launch patches the files. Without a .bak the file is only
    unlocked. The files are left unlocked."""
    config_dir = os.path.expandvars(cfg["valorant_config_dir"])
    account_ids = get_account_ids(cfg)
    if not account_ids:
        log(f"  ! No accounts found in {config_dir}")
    for user_id in account_ids:
        path = os.path.join(config_dir, user_id, "WindowsClient", "GameUserSettings.ini")
        if not os.path.exists(path):
            log(f"  ! Config file not found: {path}")
            continue
        backup = path + ".bak"
        try:
            set_file_readonly(path, False)
            if os.path.exists(backup):
                shutil.copy2(backup, path)
                set_file_readonly(path, False)
                log(f"  + {user_id[:8]}... original restored")
            else:
                log(f"  + {user_id[:8]}... unlocked (no .bak, kept as is)")
        except Exception as e:
            log(f"  X Failed: {user_id[:8]}...: {e}")


def unlock_all(cfg):
    """Remove the read-only flag from every configured account's file."""
    config_dir = os.path.expandvars(cfg["valorant_config_dir"])
    for user_id in get_account_ids(cfg):
        path = os.path.join(config_dir, user_id, "WindowsClient", "GameUserSettings.ini")
        if os.path.exists(path):
            set_file_readonly(path, False)
            log(f"  + Unlocked {user_id[:8]}...")
        else:
            log(f"  ! Not found: {path}")


# ---------------------------------------------------------------- display

class DEVMODE(ctypes.Structure):
    _fields_ = [
        ("dmDeviceName",         ctypes.c_wchar * 32),
        ("dmSpecVersion",        ctypes.c_ushort),
        ("dmDriverVersion",      ctypes.c_ushort),
        ("dmSize",               ctypes.c_ushort),
        ("dmDriverExtra",        ctypes.c_ushort),
        ("dmFields",             ctypes.c_ulong),
        ("dmPositionX",          ctypes.c_long),
        ("dmPositionY",          ctypes.c_long),
        ("dmDisplayOrientation", ctypes.c_ulong),
        ("dmDisplayFixedOutput", ctypes.c_ulong),
        ("dmColor",              ctypes.c_short),
        ("dmDuplex",             ctypes.c_short),
        ("dmYResolution",        ctypes.c_short),
        ("dmTTOption",           ctypes.c_short),
        ("dmCollate",            ctypes.c_short),
        ("dmFormName",           ctypes.c_wchar * 32),
        ("dmLogPixels",          ctypes.c_ushort),
        ("dmBitsPerPel",         ctypes.c_ulong),
        ("dmPelsWidth",          ctypes.c_ulong),
        ("dmPelsHeight",         ctypes.c_ulong),
        ("dmDisplayFlags",       ctypes.c_ulong),
        ("dmDisplayFrequency",   ctypes.c_ulong),
        ("dmICMMethod",          ctypes.c_ulong),
        ("dmICMIntent",          ctypes.c_ulong),
        ("dmMediaType",          ctypes.c_ulong),
        ("dmDitherType",         ctypes.c_ulong),
        ("dmReserved1",          ctypes.c_ulong),
        ("dmReserved2",          ctypes.c_ulong),
        ("dmPanningWidth",       ctypes.c_ulong),
        ("dmPanningHeight",      ctypes.c_ulong),
    ]


class DISPLAY_DEVICE(ctypes.Structure):
    _fields_ = [
        ("cb",           ctypes.c_ulong),
        ("DeviceName",   ctypes.c_wchar * 32),
        ("DeviceString", ctypes.c_wchar * 128),
        ("StateFlags",   ctypes.c_ulong),
        ("DeviceID",     ctypes.c_wchar * 128),
        ("DeviceKey",    ctypes.c_wchar * 128),
    ]


DM_PELSWIDTH, DM_PELSHEIGHT, DM_DISPLAYFREQUENCY = 0x80000, 0x100000, 0x400000
CDS_TEST = 0x2
ENUM_CURRENT_SETTINGS = -1
DISPLAY_DEVICE_ATTACHED = 0x1
DISPLAY_DEVICE_PRIMARY = 0x4

CDS_ERRORS = {
    1:  "restart required",
    -1: "failed",
    -2: "mode not supported (bad resolution/refresh rate combo)",
    -3: "could not write to registry",
    -4: "bad flags",
    -5: "bad parameter",
    -6: "bad dual-view",
}


def get_display_device_name(index):
    """Name (e.g. \\\\.\\DISPLAY1) of the Nth attached display, primary first."""
    user32 = ctypes.windll.user32
    devices, i = [], 0
    while True:
        dd = DISPLAY_DEVICE()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICE)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        if dd.StateFlags & DISPLAY_DEVICE_ATTACHED:
            devices.append((not (dd.StateFlags & DISPLAY_DEVICE_PRIMARY), dd.DeviceName))
        i += 1
    devices.sort(key=lambda d: d[0])   # stable sort: primary display first
    if 0 <= index < len(devices):
        return devices[index][1]
    return None


def find_display_by_code(code):
    """Display name (e.g. \\\\.\\DISPLAY2) of the attached monitor with this EDID code
    (e.g. BNQ7FEC), or None."""
    if not code:
        return None
    user32 = ctypes.windll.user32
    i = 0
    while True:
        adapter = DISPLAY_DEVICE()
        adapter.cb = ctypes.sizeof(DISPLAY_DEVICE)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(adapter), 0):
            return None
        i += 1
        if not adapter.StateFlags & DISPLAY_DEVICE_ATTACHED:
            continue
        j = 0
        while True:
            mon = DISPLAY_DEVICE()
            mon.cb = ctypes.sizeof(DISPLAY_DEVICE)
            if not user32.EnumDisplayDevicesW(adapter.DeviceName, j, ctypes.byref(mon), 0):
                break
            j += 1
            mp = mon.DeviceID.split("\\")
            if len(mp) > 1 and mp[1].upper() == code:
                return adapter.DeviceName


def monitor_code(cfg):
    parts = cfg["monitor_config_id"].split("\\")
    return parts[1].upper() if len(parts) > 1 else ""


def resolve_display(cfg, wait=0):
    """Find the display (e.g. \\\\.\\DISPLAY2) to change.
    Matches the monitor code from monitor_config_id (e.g. BNQ7FEC), falling back
    to monitor_index. `wait` = seconds to keep looking for the monitor (right after
    it was re-enabled it can take a moment to show up)."""
    if cfg["display_device"]:
        return cfg["display_device"]

    code = monitor_code(cfg)
    deadline = time.time() + wait
    while code:
        name = find_display_by_code(code)
        if name:
            log(f"  Found monitor {code} on {name}")
            return name
        if time.time() >= deadline:
            break
        time.sleep(1)

    log(f"  ! Monitor {code or '?'} not found by ID, falling back to monitor_index")
    return get_display_device_name(cfg["monitor_index"])


def list_modes(device):
    """All (width, height, hz) modes the driver offers for a display."""
    user32 = ctypes.windll.user32
    modes, n = set(), 0
    while True:
        dm = DEVMODE()
        dm.dmSize = ctypes.sizeof(DEVMODE)
        if not user32.EnumDisplaySettingsW(device, n, ctypes.byref(dm)):
            break
        modes.add((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency))
        n += 1
    return modes


def get_current_mode(device):
    """(width, height, hz) the display is running right now, or None."""
    dm = DEVMODE()
    dm.dmSize = ctypes.sizeof(DEVMODE)
    if ctypes.windll.user32.EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
        return dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency
    return None


REFRESH_TOLERANCE = 2   # Hz; Windows lists 599.94 Hz as 599 or 600


def pick_refresh_rate(rates, target, tolerance=REFRESH_TOLERANCE):
    """Choose the rate to apply from the rates the driver lists for a resolution.
    1. The listed rate nearest to `target`, if within `tolerance` Hz.
    2. Otherwise the highest listed rate.
    Returns None if `rates` is empty."""
    if not rates:
        return None
    nearest = min(rates, key=lambda f: (abs(f - target), -f))
    if abs(nearest - target) <= tolerance:
        return nearest
    return max(rates)


def apply_mode(device, width, height, hz):
    """Validate, then apply a display mode. Returns (ok, error_text)."""
    user32 = ctypes.windll.user32
    devmode = DEVMODE()
    devmode.dmSize = ctypes.sizeof(DEVMODE)
    # Start from the current mode so position / colour depth are preserved
    user32.EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS, ctypes.byref(devmode))
    devmode.dmPelsWidth = width
    devmode.dmPelsHeight = height
    devmode.dmDisplayFrequency = hz
    devmode.dmFields |= DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY

    result = user32.ChangeDisplaySettingsExW(device, ctypes.byref(devmode), None, CDS_TEST, None)
    if result == 0:
        result = user32.ChangeDisplaySettingsExW(device, ctypes.byref(devmode), None, 0, None)
    if result == 0:
        return True, ""
    return False, CDS_ERRORS.get(result, f"error {result}")


def change_resolution(cfg, device):
    """Change resolution and refresh rate of the given display (fullscreen mode)."""
    width, height, hz = cfg["resolution_width"], cfg["resolution_height"], cfg["refresh_rate"]

    if device is None:
        log("  ! No display found, using primary display")
    else:
        log(f"  Target display: {device}")

    # Windows reports e.g. 599.94 Hz as 599 or 600, so match the nearest listed rate.
    modes = list_modes(device)
    rates = sorted(f for (w, h, f) in modes if w == width and h == height)
    if not rates:
        log(f"X The driver does not offer {width}x{height} on this display.")
        log("  Create it as a custom resolution (NVIDIA Control Panel > Change resolution")
        log("  > Customize > Create custom resolution), then run the launcher again.")
        return False
    best = pick_refresh_rate(rates, hz)
    if abs(best - hz) > REFRESH_TOLERANCE:
        log(f"! {width}x{height} is not offered at {hz}Hz. Available rates: {rates}")
        log(f"  Falling back to the highest available rate: {best}Hz")
    elif best != hz:
        log(f"  Using listed rate {best}Hz for requested {hz}Hz")

    ok, err = apply_mode(device, width, height, best)
    if ok:
        log(f"+ Resolution changed to {width}x{height} @ {best}Hz")
        return True
    log(f"X Failed to change resolution: {err}")
    return False


# ---- native mode detection (monitor EDID) ----

def read_edid(code, instance_path=""):
    """Raw EDID bytes of a monitor from the registry, or None.
    `instance_path` is monitor_device_id (DISPLAY\\CODE\\instance); without it every
    monitor with this EDID code is tried."""
    try:
        import winreg
    except ImportError:
        return None
    base = r"SYSTEM\CurrentControlSet\Enum\DISPLAY"
    keys = []
    parts = instance_path.split("\\") if instance_path else []
    if len(parts) >= 3 and parts[0].upper() == "DISPLAY":
        keys.append(f"{base}\\{parts[1]}\\{parts[2]}")
    if code:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{base}\\{code}") as k:
                n = 0
                while True:
                    keys.append(f"{base}\\{code}\\{winreg.EnumKey(k, n)}")
                    n += 1
        except OSError:
            pass
    for key in keys:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key + r"\Device Parameters") as k:
                data, _ = winreg.QueryValueEx(k, "EDID")
        except OSError:
            continue
        if isinstance(data, bytes) and len(data) >= 128 and data[:8] == b"\x00\xff\xff\xff\xff\xff\xff\x00":
            return data
    return None


def edid_native_size(edid):
    """(width, height) of the preferred (first) detailed timing in an EDID, or None."""
    d = edid[54:72]
    if len(d) < 18 or (d[0] == 0 and d[1] == 0):    # not a detailed timing descriptor
        return None
    width = d[2] | ((d[4] & 0xF0) << 4)
    height = d[5] | ((d[7] & 0xF0) << 4)
    return (width, height) if width and height else None


def detect_native_mode(modes, code, instance_path=""):
    """Native mode of a monitor from the modes the driver offers.
    Returns (width, height, hz, source) or None. The resolution comes from the
    monitor's EDID (preferred timing) when the driver offers it, otherwise the
    largest resolution offered. hz is the highest rate offered at that resolution."""
    modes = {m for m in modes if m[2] > 1}
    if not modes:
        return None
    size, source = None, "largest mode offered"
    edid = read_edid(code, instance_path)
    native = edid_native_size(edid) if edid else None
    if native and any((w, h) == native for (w, h, f) in modes):
        size, source = native, "monitor EDID"
    if size is None:
        w, h, _ = max(modes, key=lambda m: (m[0] * m[1], m[2]))
        size = (w, h)
    hz = max(f for (w, h, f) in modes if (w, h) == size)
    return size[0], size[1], hz, source


def restore_display_mode(cfg, device, wait=0):
    """Put the display back to its normal mode after the launcher changed it
    (restore_resolution: native by default, a fixed WxH[@Hz], or off).
    Does nothing if the display already runs that mode. `wait` = seconds to wait
    for the driver to list modes (right after a monitor was re-enabled).
    Returns True if the display is (now) in the wanted mode or the feature is off."""
    kind, width, height, hz = cfg["restore"]
    if kind == "off":
        log("  Restore resolution is off, leaving the display mode as is")
        return True

    deadline = time.time() + wait
    while True:
        modes = {m for m in list_modes(device) if m[2] > 1}
        if modes or time.time() >= deadline:
            break
        time.sleep(1)
    if not modes:
        log("  ! The driver lists no modes for this display, cannot restore the resolution")
        return False

    if kind == "native":
        native = detect_native_mode(modes, monitor_code(cfg), cfg["monitor_device_id"])
        width, height, best, source = native
        label = f"native {width}x{height} @ {best}Hz ({source})"
    else:
        rates = sorted(f for (w, h, f) in modes if (w, h) == (width, height))
        if not rates:
            log(f"  ! The driver does not offer {width}x{height}; cannot restore to it")
            return False
        best = pick_refresh_rate(rates, hz) if hz else max(rates)
        label = f"{width}x{height} @ {best}Hz"

    current = get_current_mode(device)
    if (current and (current[0], current[1]) == (width, height)
            and abs(current[2] - best) <= REFRESH_TOLERANCE):
        log(f"  Display already at {label}")
        return True

    now = f"{current[0]}x{current[1]} @ {current[2]}Hz" if current else "unknown"
    log(f"  Display is at {now}, restoring to {label}")
    ok, err = apply_mode(device, width, height, best)
    if ok:
        log(f"+ Display set to {width}x{height} @ {best}Hz")
        return True
    log(f"X Failed to restore the resolution: {err}")
    return False


def get_display_rect(device):
    """(x, y, width, height) of a display's current mode on the virtual desktop."""
    dm = DEVMODE()
    dm.dmSize = ctypes.sizeof(DEVMODE)
    if device and ctypes.windll.user32.EnumDisplaySettingsW(
            device, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)):
        return dm.dmPositionX, dm.dmPositionY, dm.dmPelsWidth, dm.dmPelsHeight
    return None


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]


def get_work_area(device):
    """(x, y, width, height) of the monitor's work area (screen minus taskbar)."""
    from ctypes import wintypes
    rect = get_display_rect(device)
    if rect is None:
        return None
    mx, my, mw, mh = rect
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    hmon = user32.MonitorFromPoint(wintypes.POINT(mx + mw // 2, my + mh // 2), 2)  # nearest
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
    if not hmon or not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return rect
    w = info.rcWork
    return w.left, w.top, w.right - w.left, w.bottom - w.top


def centered_window_pos(cfg, device):
    """WindowPosX/Y for the config. VALORANT stores these relative to the
    monitor's top-left corner (not the virtual desktop). Centers the window in
    the monitor's work area (so the taskbar isn't covered), nudged by
    windowed_offset_y. windowed_pos_x / windowed_pos_y override either axis."""
    rect = get_display_rect(device)
    area = get_work_area(device)
    if rect is None or area is None:
        log("  ! Could not read monitor geometry, assuming primary display")
        user32 = ctypes.windll.user32
        rect = (0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1))
        area = rect
    mx, my = rect[0], rect[1]
    ax, ay, aw, ah = area
    x = (ax - mx) + (aw - cfg["windowed_width"]) // 2
    y = (ay - my) + (ah - cfg["windowed_height"]) // 2 + cfg["windowed_offset_y"]
    if cfg["windowed_pos_x"]:
        x = int(cfg["windowed_pos_x"])
    if cfg["windowed_pos_y"]:
        y = int(cfg["windowed_pos_y"])
    log(f"  Work area {aw}x{ah} -> window position on monitor ({x},{y})")
    return x, y


def choose_mode():
    """Small GUI: pick Fullscreen or Windowed. Returns the mode, or None if closed."""
    import tkinter as tk

    choice = {"mode": None}
    root = tk.Tk()
    root.title("VALORANT Launcher")
    root.resizable(False, False)
    root.attributes("-topmost", True)

    tk.Label(root, text="How do you want to launch VALORANT?",
             font=("Segoe UI", 12, "bold")).pack(padx=24, pady=(18, 10))

    def pick(mode):
        choice["mode"] = mode
        root.destroy()

    btn = dict(font=("Segoe UI", 11), width=34, pady=6)
    tk.Button(root, text="Fullscreen\n(disable monitors, set resolution)",
              command=lambda: pick("fullscreen"), **btn).pack(padx=24, pady=4)
    tk.Button(root, text="Windowed\n(enable monitors, restore resolution)",
              command=lambda: pick("windowed"), **btn).pack(padx=24, pady=4)
    tk.Button(root, text="Default\n(default config, monitors enabled)",
              command=lambda: pick("default"), **btn).pack(padx=24, pady=(4, 18))

    root.bind("<Escape>", lambda e: root.destroy())
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 3}")
    root.mainloop()
    return choice["mode"]


# ---------------------------------------------------------------- monitors

def disable_all_monitors():
    """Disable all monitors via Device Manager."""
    result = run_powershell(
        "Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'OK'} | "
        "Disable-PnpDevice -Confirm:$false -ErrorAction Stop"
    )
    if result.stderr.strip():
        log(f"  Stderr: {result.stderr.strip()}")
    if result.returncode == 0:
        log("+ All monitors disabled")
        return True
    log(f"X Failed to disable monitors (return code: {result.returncode})")
    return False


def enable_disabled_monitors():
    """Enable any monitors currently disabled (Status 'Error').
    Returns True if some were found and enabled."""
    result = run_powershell(
        "$d = Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'Error'}; "
        "if (-not $d) { exit 0 }; "
        "try { $d | Enable-PnpDevice -Confirm:$false -ErrorAction Stop; exit 1 } "
        "catch { Write-Error $_; exit 2 }"
    )
    if result.returncode == 1:
        log("+ Disabled monitors enabled")
        return True
    if result.returncode == 0:
        log("  All monitors already enabled")
    else:
        log(f"X Failed to enable monitors: {result.stderr.strip()}")
    return False


def monitors_disabled():
    """True if any monitor is currently disabled (this check needs no admin rights)."""
    result = run_powershell(
        "(Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'Error'} | "
        "Measure-Object).Count"
    )
    try:
        return int(result.stdout.strip() or 0) > 0
    except ValueError:
        return False


def enable_monitors_and_restore(cfg):
    """Enable every disabled monitor, then make sure the launcher's display runs its
    normal mode again (native by default, see restore_resolution). Used wherever
    monitors are switched back on. Returns the display device name."""
    enabled = enable_disabled_monitors()
    if enabled:
        countdown(cfg["delay_after_disable"], f"Waiting {cfg['delay_after_disable']} seconds")
    wait = 15 if enabled else 0       # a re-enabled monitor needs a moment to come back

    log("Locating display...")
    device = resolve_display(cfg, wait=wait)
    log("Checking display mode...")
    try:
        restore_display_mode(cfg, device, wait=wait)
    except Exception as e:
        log(f"  ! Could not restore the resolution: {e}")
    return device


# ---------------------------------------------------------------- launch

def launch_valorant(cfg):
    """Launch VALORANT via RiotClientServices, then return (nothing keeps running)."""
    try:
        subprocess.Popen(
            [cfg["riot_client_exe"], "--launch-product=valorant", "--launch-patchline=live"],
            cwd=cfg["riot_client_dir"],
        )
        log("+ Launched VALORANT")
        return True
    except Exception as e:
        log(f"X Failed to launch VALORANT: {e}")
        return False


# ---------------------------------------------------------------- tasks (run inside the window)

def task_unlock():
    log("=== Unlock GameUserSettings.ini files ===")
    unlock_all(load_config())


def task_enable_all():
    log("=== Enable all monitors ===")
    if is_game_running():
        die("VALORANT is currently running.",
            "Monitors are only enabled when VALORANT is NOT running.")
    try:
        cfg = load_config()
    except LauncherError as e:
        log(f"! {e.message}")
        log("  Enabling monitors only; the resolution will not be touched.")
        enable_disabled_monitors()
        return
    enable_monitors_and_restore(cfg)


def task_launch_default():
    """Launch with the game's own settings: no resolution or config patching.
    Keeps the monitors enabled (enables them, and restores the resolution, only if they
    were disabled), unlocks the config files and puts the default config back."""
    cfg = load_config()
    log("=== VALORANT Launcher (default settings) ===")
    log()

    if is_game_running():
        die("VALORANT is already running.",
            "Close it first - the restored settings would be overwritten when it exits.")
    if not os.path.exists(cfg["riot_client_exe"]):
        die(f"Riot Client not found at: {cfg['riot_client_exe']}",
            "Please update 'riot_client_exe' in config.ini")

    if monitors_disabled():
        log("Monitors are disabled, enabling them...")
        enable_monitors_and_restore(cfg)
    else:
        log("Monitors are enabled, leaving them and the resolution as they are")
    log()

    log("Unlocking the config files and restoring the default config...")
    restore_original_configs(cfg)
    log()

    log("Launching VALORANT...")
    if not launch_valorant(cfg):
        die("Failed to launch VALORANT.", "See the messages above.")
    log()
    log("Done!")


def task_launch(mode):
    cfg = load_config()
    windowed = mode == "windowed"

    log("=== VALORANT Launcher ===")
    log(f"Config     : {CONFIG_FILE}")
    log(f"Mode       : {mode}")
    if windowed:
        log(f"Window     : {cfg['windowed_width']}x{cfg['windowed_height']} (centered)")
        log(f"Restore to : {cfg['restore_text']}")
    else:
        log(f"Resolution : {cfg['resolution_width']}x{cfg['resolution_height']} @ {cfg['refresh_rate']}Hz")
    log(f"Accounts   : {len(get_account_ids(cfg))}{'' if cfg['valorant_user_ids'] else ' (auto-detected)'}")
    log()

    # Pre-flight checks, before anything is changed
    if is_game_running():
        die("VALORANT is already running.",
            "Close it first - it would overwrite the patched settings when it exits.")
    if not os.path.exists(cfg["riot_client_exe"]):
        die(f"Riot Client not found at: {cfg['riot_client_exe']}",
            "Please update 'riot_client_exe' in config.ini")

    if windowed:
        # Enables monitors, waits, finds the display and sets it back to native
        # (or restore_resolution) BEFORE the window position is calculated.
        log("Enabling all monitors...")
        display = enable_monitors_and_restore(cfg)
    else:
        log("Locating display...")
        display = resolve_display(cfg)
    window_pos = centered_window_pos(cfg, display) if windowed else None
    log()

    log("Updating VALORANT config files...")
    update_valorant_config(cfg, mode, window_pos)
    log()

    if windowed:
        log("Launching VALORANT...")
        if not launch_valorant(cfg):
            die("Failed to launch VALORANT.", "See the messages above.")
        log()
        log("Done!")
        return

    # Resolution is changed BEFORE the monitors are disabled: once the monitor
    # PnP devices are disabled the driver loses the EDID and only offers a
    # reduced mode list (no 600Hz), so the mode would be rejected.
    log("Changing resolution...")
    try:
        mode_ok = change_resolution(cfg, display)
    except Exception as e:
        log(f"X Unexpected error while changing resolution: {e}")
        mode_ok = False
    log()

    if not mode_ok and cfg["on_mode_failure"] != "continue":
        die("The resolution/refresh change failed, so the monitors were NOT disabled "
            "and VALORANT was not launched.",
            "Fix the mode, or set on_mode_failure = continue in [display] to launch anyway.")

    log("Disabling all monitors...")
    if not disable_all_monitors():
        log("  Continuing anyway.")
    log()

    try:
        # One wait: let the monitor disable settle, then a pause before launching
        total_wait = cfg["delay_after_disable"] + cfg["delay_before_launch"]
        countdown(total_wait, f"Waiting {total_wait} seconds")

        log("Launching VALORANT...")
        launched = launch_valorant(cfg)
        log()
    except Exception as e:
        # Unexpected crash: don't leave the user with disabled monitors
        log(f"X Unexpected error: {e}")
        enable_monitors_and_restore(cfg)
        die(f"Unexpected error: {e}", "The monitors were re-enabled.")

    if not launched:
        enable_monitors_and_restore(cfg)
        die("Failed to launch VALORANT.", "The monitors were re-enabled.")

    log("Done!")   # nothing stays running while you play


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="VALORANT launcher")
    parser.add_argument("--unlock", action="store_true",
                        help="remove the read-only flag from all configured GameUserSettings.ini files and exit")
    parser.add_argument("--enable-all", action="store_true",
                        help="enable all monitors and restore the display's normal resolution, then exit")
    parser.add_argument("--mode", choices=("fullscreen", "windowed", "default"),
                        help="skip the picker and launch in this mode "
                             "(default = default config, monitors kept enabled, no patching)")
    parser.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    hide_own_console()
    try:   # real pixel coordinates (must be set before any window is created)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    try:
        if args.unlock:
            code = run_task("Unlock config files", task_unlock, close_ms=2500)
        elif args.enable_all:
            ensure_admin(args, [])
            code = run_task("Enable all monitors", task_enable_all, close_ms=2500)
        else:
            mode = args.mode or choose_mode()
            if mode is None:
                return 0
            if mode == "default":
                if monitors_disabled():      # enabling monitors needs admin; otherwise it doesn't
                    ensure_admin(args, [] if args.mode else ["--mode", mode])
                code = run_task("VALORANT Launcher", task_launch_default)
            else:
                # Fullscreen / windowed need admin (monitors via Device Manager)
                ensure_admin(args, [] if args.mode else ["--mode", mode])
                code = run_task("VALORANT Launcher", lambda: task_launch(mode))
    except LauncherError as e:
        show_error("VALORANT Launcher", error_text(e))
        code = 1
    except Exception:
        init_log()
        _log_to_file(traceback.format_exc())
        show_error("VALORANT Launcher", f"Unexpected error. Details are in:\n{LOG_FILE}")
        code = 1
    return code


if __name__ == "__main__":
    sys.exit(main())
