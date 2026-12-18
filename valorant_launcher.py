import argparse
import configparser
import ctypes
import os
import re
import shutil
import stat
import subprocess
import sys
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(SCRIPT_DIR, "config.ini")

GAME_PROCESS = "VALORANT-Win64-Shipping.exe"
SECTION_HEADER = r'^\[/Script/ShooterGame\.ShooterGameUserSettings\]'
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- helpers

def pause_and_exit(code=1):
    input("\nPress Enter to exit...")
    sys.exit(code)


def die(message, hint=None):
    print(f"X {message}")
    if hint:
        print(f"  {hint}")
    pause_and_exit(1)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate(extra_args):
    """Re-launch this script elevated (UAC). Uses the same Python interpreter."""
    script = os.path.abspath(sys.argv[0])
    params = subprocess.list2cmdline([script] + sys.argv[1:] + extra_args)
    ret = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, params, SCRIPT_DIR, 1
    )
    if ret <= 32:
        die("Could not get administrator privileges (UAC cancelled or failed).")
    sys.exit(0)


def countdown(seconds, label):
    if seconds <= 0:
        return
    print(f"{label}...")
    for i in range(seconds, 0, -1):
        print(f"  {i}...", end="\r")
        time.sleep(1)
    print()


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


# ---------------------------------------------------------------- config

def load_config():
    """Load settings from config.ini"""
    if not os.path.exists(CONFIG_FILE):
        die(f"Config file not found: {CONFIG_FILE}",
            "Please create a config.ini file next to this script.")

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
    except (configparser.NoSectionError, configparser.NoOptionError) as e:
        die(f"Config file error: {e}",
            "Please check that config.ini has all required sections and keys.")
    except ValueError as e:
        die(f"Config file error: invalid number ({e})",
            "resolution_*, refresh_rate and monitor_index must be plain integers.")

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
    """Patch one GameUserSettings.ini. Returns (changed, content).
    mode: "fullscreen" (exclusive, 0) or "windowed" (2).
    window_pos: (x, y) top-left of the window, windowed mode only."""
    windowed = mode == "windowed"
    if windowed:
        width, height = cfg["windowed_width"], cfg["windowed_height"]
    else:
        width, height = cfg["resolution_width"], cfg["resolution_height"]
    monitor_id, monitor_index = cfg["monitor_config_id"], cfg["monitor_index"]

    set_file_readonly(config_path, False)
    try:
        with open(config_path, "r", encoding="utf-8", newline="") as f:
            original = f.read()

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
            backup = config_path + ".bak"
            if not os.path.exists(backup):          # keep the very first original
                shutil.copy2(config_path, backup)
            tmp = config_path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            os.replace(tmp, config_path)
        return changed, content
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
        print(f"  ! No accounts found in {config_dir}")
        print("    (launch VALORANT once per account so its config folder gets created)")
    for user_id in account_ids:
        path = os.path.join(config_dir, user_id, "WindowsClient", "GameUserSettings.ini")
        if not os.path.exists(path):
            print(f"  ! Config file not found: {path}")
            failed += 1
            continue
        try:
            changed, content = patch_account(path, cfg, mode, window_pos)
            print(f"  + {user_id[:8]}... {'(changes applied)' if changed else '(already correct)'}")
            for line in content.splitlines():
                if line.split("=")[0].strip() in verify_keys:
                    print(f"      {line.strip()}")
            ok += 1
        except Exception as e:
            print(f"  X Failed: {user_id[:8]}...: {e}")
            failed += 1

    print(f"\n+ Updated {ok} account(s)")
    if failed:
        print(f"X Failed  {failed} account(s)")
    if mode == "windowed":
        print("  - Windowed mode, letterbox disabled")
        print(f"  - Window {cfg['windowed_width']}x{cfg['windowed_height']} at {window_pos}")
    else:
        print("  - Exclusive fullscreen, letterbox disabled")
        print(f"  - Resolution {cfg['resolution_width']}x{cfg['resolution_height']}")
    print("  - Config files locked read-only (run with --unlock to undo)")
    return ok > 0


def unlock_all(cfg):
    """Remove the read-only flag from every configured account's file."""
    config_dir = os.path.expandvars(cfg["valorant_config_dir"])
    for user_id in get_account_ids(cfg):
        path = os.path.join(config_dir, user_id, "WindowsClient", "GameUserSettings.ini")
        if os.path.exists(path):
            set_file_readonly(path, False)
            print(f"  + Unlocked {user_id[:8]}...")
        else:
            print(f"  ! Not found: {path}")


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


def resolve_display(cfg):
    """Find the display (e.g. \\\\.\\DISPLAY2) to change.
    Matches the monitor code from monitor_config_id (e.g. BNQ7FEC), falling back
    to monitor_index. Must run BEFORE the monitors are disabled."""
    if cfg["display_device"]:
        return cfg["display_device"]

    parts = cfg["monitor_config_id"].split("\\")
    code = parts[1].upper() if len(parts) > 1 else ""
    user32 = ctypes.windll.user32
    i = 0
    while code:
        adapter = DISPLAY_DEVICE()
        adapter.cb = ctypes.sizeof(DISPLAY_DEVICE)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(adapter), 0):
            break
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
                print(f"  Found monitor {code} on {adapter.DeviceName}")
                return adapter.DeviceName

    print(f"  ! Monitor {code or '?'} not found by ID, falling back to monitor_index")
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


def change_resolution(cfg, device):
    """Change resolution and refresh rate of the given display."""
    width, height, hz = cfg["resolution_width"], cfg["resolution_height"], cfg["refresh_rate"]
    user32 = ctypes.windll.user32

    if device is None:
        print("  ! No display found, using primary display")
    else:
        print(f"  Target display: {device}")

    # Windows reports e.g. 599.94 Hz as 599 or 600, so match the nearest listed rate.
    modes = list_modes(device)
    rates = sorted(f for (w, h, f) in modes if w == width and h == height)
    if not rates:
        print(f"X The driver does not offer {width}x{height} on this display.")
        print("  Create it as a custom resolution (NVIDIA Control Panel > Change resolution")
        print("  > Customize > Create custom resolution), then run the launcher again.")
        return False
    best = pick_refresh_rate(rates, hz)
    if abs(best - hz) > REFRESH_TOLERANCE:
        print(f"! {width}x{height} is not offered at {hz}Hz. Available rates: {rates}")
        print(f"  Falling back to the highest available rate: {best}Hz")
    elif best != hz:
        print(f"  Using listed rate {best}Hz for requested {hz}Hz")

    devmode = DEVMODE()
    devmode.dmSize = ctypes.sizeof(DEVMODE)
    # Start from the current mode so position / colour depth are preserved
    user32.EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS, ctypes.byref(devmode))
    devmode.dmPelsWidth = width
    devmode.dmPelsHeight = height
    devmode.dmDisplayFrequency = best
    devmode.dmFields |= DM_PELSWIDTH | DM_PELSHEIGHT | DM_DISPLAYFREQUENCY

    # Validate first, then apply
    result = user32.ChangeDisplaySettingsExW(device, ctypes.byref(devmode), None, CDS_TEST, None)
    if result == 0:
        result = user32.ChangeDisplaySettingsExW(device, ctypes.byref(devmode), None, 0, None)

    if result == 0:
        print(f"+ Resolution changed to {width}x{height} @ {best}Hz")
        return True

    print(f"X Failed to change resolution: {CDS_ERRORS.get(result, f'error {result}')}")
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
        print("  ! Could not read monitor geometry, assuming primary display")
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
    print(f"  Work area {aw}x{ah} -> window position on monitor ({x},{y})")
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
    tk.Button(root, text="Windowed\n(centered, monitors untouched)",
              command=lambda: pick("windowed"), **btn).pack(padx=24, pady=(4, 18))

    root.bind("<Escape>", lambda e: root.destroy())
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    root.geometry(f"+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 3}")
    root.mainloop()
    return choice["mode"]


def disable_all_monitors():
    """Disable all monitors via Device Manager."""
    result = run_powershell(
        "Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'OK'} | "
        "Disable-PnpDevice -Confirm:$false -ErrorAction Stop"
    )
    if result.stderr.strip():
        print(f"  Stderr: {result.stderr.strip()}")
    if result.returncode == 0:
        print("+ All monitors disabled")
        return True
    print(f"X Failed to disable monitors (return code: {result.returncode})")
    return False


def enable_all_monitors():
    """Re-enable disabled monitors (only used if this script itself fails midway)."""
    result = run_powershell(
        "Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'Error'} | "
        "Enable-PnpDevice -Confirm:$false"
    )
    print("+ Monitors re-enabled" if result.returncode == 0 else "X Failed to re-enable monitors")


def enable_disabled_monitors():
    """Enable any monitors currently disabled (Status 'Error'), like enable-all.bat.
    Returns True if some were found and enabled."""
    result = run_powershell(
        "$d = Get-PnpDevice -Class Monitor | Where-Object {$_.Status -eq 'Error'}; "
        "if ($d) { $d | Enable-PnpDevice -Confirm:$false; exit 1 } else { exit 0 }"
    )
    if result.returncode == 1:
        print("+ Disabled monitors enabled")
        return True
    if result.returncode == 0:
        print("  All monitors already enabled")
    else:
        print(f"X Failed to enable monitors: {result.stderr.strip()}")
    return False


# ---------------------------------------------------------------- launch

def launch_valorant(cfg):
    """Launch VALORANT via RiotClientServices, then return (nothing keeps running)."""
    try:
        subprocess.Popen(
            [cfg["riot_client_exe"], "--launch-product=valorant", "--launch-patchline=live"],
            cwd=cfg["riot_client_dir"],
        )
        print("+ Launched VALORANT")
        return True
    except Exception as e:
        print(f"X Failed to launch VALORANT: {e}")
        return False


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="VALORANT launcher")
    parser.add_argument("--unlock", action="store_true",
                        help="remove the read-only flag from all configured GameUserSettings.ini files and exit")
    parser.add_argument("--mode", choices=("fullscreen", "windowed"),
                        help="skip the picker and launch in this mode")
    parser.add_argument("--elevated", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.unlock:
        unlock_all(load_config())
        input("\nPress Enter to exit...")
        return

    try:   # real pixel coordinates (must be set before any window is created)
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    mode = args.mode or choose_mode()
    if mode is None:
        print("Cancelled.")
        return

    # Both modes need admin (enabling/disabling monitors via Device Manager)
    if not is_admin():
        if args.elevated:
            die("Still not running as administrator after elevation.")
        print("Requesting administrator privileges...")
        elevate(["--mode", mode, "--elevated"])

    cfg = load_config()
    windowed = mode == "windowed"

    print("=== VALORANT Launcher ===")
    print(f"Config     : {CONFIG_FILE}")
    print(f"Mode       : {mode}")
    if windowed:
        print(f"Window     : {cfg['windowed_width']}x{cfg['windowed_height']} (centered)")
    else:
        print(f"Resolution : {cfg['resolution_width']}x{cfg['resolution_height']} @ {cfg['refresh_rate']}Hz")
    print(f"Accounts   : {len(get_account_ids(cfg))}{'' if cfg['valorant_user_ids'] else ' (auto-detected)'}")
    print()

    # Pre-flight checks, before anything is changed
    if is_game_running():
        die("VALORANT is already running.",
            "Close it first - it would overwrite the patched settings when it exits.")
    if not os.path.exists(cfg["riot_client_exe"]):
        die(f"Riot Client not found at: {cfg['riot_client_exe']}",
            "Please update 'riot_client_exe' in config.ini")

    if windowed:
        print("Enabling all monitors...")
        if enable_disabled_monitors():
            countdown(cfg["delay_after_disable"], f"Waiting {cfg['delay_after_disable']} seconds")
        print()

    print("Locating display...")
    display = resolve_display(cfg)
    window_pos = centered_window_pos(cfg, display) if windowed else None
    print()

    print("Updating VALORANT config files...")
    update_valorant_config(cfg, mode, window_pos)
    print()

    if windowed:
        print("Launching VALORANT...")
        if not launch_valorant(cfg):
            pause_and_exit(1)
        print()
        print("Done!")
        return

    # Resolution is changed BEFORE the monitors are disabled: once the monitor
    # PnP devices are disabled the driver loses the EDID and only offers a
    # reduced mode list (no 600Hz), so the mode would be rejected.
    print("Changing resolution...")
    try:
        mode_ok = change_resolution(cfg, display)
    except Exception as e:
        print(f"X Unexpected error while changing resolution: {e}")
        mode_ok = False
    print()

    if not mode_ok and cfg["on_mode_failure"] != "continue":
        die("The resolution/refresh change failed, so the monitors were NOT disabled "
            "and VALORANT was not launched.",
            "Fix the mode, or set on_mode_failure = continue in [display] to launch anyway.")

    print("Disabling all monitors...")
    if not disable_all_monitors():
        print("  Continuing anyway.")
    print()

    try:
        # One wait: let the monitor disable settle, then a pause before launching
        total_wait = cfg["delay_after_disable"] + cfg["delay_before_launch"]
        countdown(total_wait, f"Waiting {total_wait} seconds")

        print("Launching VALORANT...")
        launched = launch_valorant(cfg)
        print()
    except Exception as e:
        # Unexpected crash: don't leave the user with disabled monitors
        print(f"X Unexpected error: {e}")
        enable_all_monitors()
        pause_and_exit(1)

    if not launched:
        enable_all_monitors()
        pause_and_exit(1)

    print("Done!")   # script ends here; nothing stays running while you play


if __name__ == "__main__":
    main()
