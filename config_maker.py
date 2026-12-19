"""VALORANT Launcher - main window and config maker.

    pythonw config_maker.py         the app: settings + Launch buttons (no terminal)
    python config_maker.py --tui    terminal wizard (settings only)

Pick your monitor and everything else is detected: display device, monitor IDs
(from Windows), available resolutions / refresh rates (from the driver), the
Riot Client path and your accounts. Values can also be imported from an
existing VALORANT GameUserSettings.ini. Writes config.ini next to this file
(the old one is kept as config.ini.bak).

Run it while your monitors are ENABLED (use "Enable all monitors" in run.ps1 first if needed).

It also sets restore_resolution: what the display is set back to when the launcher
enables the monitors again (native by default).
"""
import argparse
import configparser
import ctypes
import json
import math
import os
import re
import shutil
import subprocess
import sys
import traceback

import valorant_launcher as vl      # reuses the display-enumeration code

CONFIG_FILE = vl.CONFIG_FILE
DEFAULT_CONFIG_DIR = r"%LocalAppData%\VALORANT\Saved\Config"
MIN_RATIO = 1.45
DTD_MAX_MHZ = 655.35     # largest pixel clock a standard EDID detailed timing can hold

BASE_FIELDS = ("resolution_width", "resolution_height", "refresh_rate", "monitor_index",
               "monitor_device_id", "monitor_config_id", "riot_client_exe", "valorant_config_dir")
OPTIONAL_DISPLAY = ("display_device", "on_mode_failure", "windowed_width", "windowed_height",
                    "windowed_offset_y", "windowed_pos_x", "windowed_pos_y", "restore_resolution")
# (width, height) pairs with width/height >= MIN_RATIO; widths are the smallest valid
# (even) width for each height. Anything wider also works.
EXAMPLE_RESOLUTIONS = [
    (1044, 720), (1114, 768), (1160, 800), (1254, 864), (1306, 900), (1392, 960),
    (1440, 993), (1486, 1024), (1524, 1050), (1566, 1080), (1568, 1080),
    (1740, 1200), (2088, 1440),
]
GUS_KEYS = ("DefaultMonitorDeviceID", "DefaultMonitorIndex", "ResolutionSizeX", "ResolutionSizeY")


# ---------------------------------------------------------------- detection

def norm_id(value):
    return value.strip().strip('"').replace("\\\\", "\\").lower()


def detect_monitors():
    """Attached displays, primary first (same order the launcher uses for monitor_index)."""
    if not hasattr(ctypes, "windll"):
        return []
    user32 = ctypes.windll.user32
    found, i = [], 0
    while True:
        adapter = vl.DISPLAY_DEVICE()
        adapter.cb = ctypes.sizeof(vl.DISPLAY_DEVICE)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(adapter), 0):
            break
        i += 1
        if not adapter.StateFlags & vl.DISPLAY_DEVICE_ATTACHED:
            continue
        mon = vl.DISPLAY_DEVICE()
        mon.cb = ctypes.sizeof(vl.DISPLAY_DEVICE)
        has_mon = bool(user32.EnumDisplayDevicesW(adapter.DeviceName, 0, ctypes.byref(mon), 0))
        config_id = mon.DeviceID if has_mon else ""
        parts = config_id.split("\\")
        modes = {(w, h, f) for (w, h, f) in vl.list_modes(adapter.DeviceName) if f > 1}
        found.append({
            "primary": bool(adapter.StateFlags & vl.DISPLAY_DEVICE_PRIMARY),
            "gpu": adapter.DeviceString,                       # e.g. NVIDIA GeForce RTX 4070
            "device": adapter.DeviceName,                      # e.g. \\.\DISPLAY2
            "config_id": config_id,                            # MONITOR\CODE\{guid}\0007
            "code": parts[1] if len(parts) > 1 else "",
            "name": (mon.DeviceString if has_mon else adapter.DeviceString),
            "rect": vl.get_display_rect(adapter.DeviceName),   # (x, y, w, h) current mode
            "modes": modes,
        })
    found.sort(key=lambda m: not m["primary"])                 # stable: primary first
    for n, m in enumerate(found):
        m["index"] = n
    return found


def offline_monitor():
    """Stand-in when no display is attached (e.g. the monitors are disabled)."""
    return {"primary": False, "gpu": "", "device": "", "config_id": "", "code": "",
            "name": "", "rect": None, "modes": set(), "index": 0}


def monitor_label(m):
    if not m["device"]:
        return "No displays detected (monitors disabled?)"
    rect = m["rect"]
    size = f"{rect[2]}x{rect[3]}" if rect else "?"
    return (f"{m['index']}: {m['device']}  {size}  [{m['code'] or 'unknown'}]"
            f"{'  (primary)' if m['primary'] else ''}")


def resolutions_for(mon):
    return sorted({(w, h) for (w, h, f) in mon["modes"]}, reverse=True)


def example_rows(mon):
    """(width, height, ratio, offered_by_driver) for every example resolution."""
    offered = {(w, h) for (w, h, f) in mon["modes"]}
    return [(w, h, w / h, (w, h) in offered) for (w, h) in EXAMPLE_RESOLUTIONS]


def gpu_vendor(name):
    n = (name or "").lower()
    if any(k in n for k in ("nvidia", "geforce", "rtx", "gtx", "quadro")):
        return "nvidia"
    if any(k in n for k in ("amd", "radeon", "ati ")):
        return "amd"
    if "intel" in n:
        return "intel"
    return "unknown"


def estimate_timing(width, height, hz):
    """Rough CVT reduced-blanking v2 estimate: (h_total, v_total, pixel_clock_MHz).
    Only meant to show whether a mode is in the right ballpark, not to program it."""
    line_time = (1.0 / hz - 460e-6) / height
    if line_time <= 0:
        return None
    h_total = width + 80
    v_total = height + max(15, math.ceil(460e-6 / line_time))
    return h_total, v_total, h_total * v_total * hz / 1e6


def custom_res_help(mon, width, height, hz):
    """Step-by-step text for adding a resolution to the selected monitor."""
    vendor = gpu_vendor(mon.get("gpu"))
    out = [f"Add {width}x{height} @ {hz} Hz to {mon['device']}  "
           f"(monitor {mon['code'] or 'unknown'}, GPU: {mon.get('gpu') or 'unknown'})", "",
           rate_status(mon, width, height, hz), ""]
    est = estimate_timing(width, height, hz)
    if est:
        out.append(f"Rough timing estimate (CVT reduced blanking): {est[0]} x {est[1]} total, "
                   f"about {est[2]:.0f} MHz pixel clock.")
        if est[2] > DTD_MAX_MHZ:
            out += [f"That is above {DTD_MAX_MHZ:.0f} MHz, the most a standard EDID detailed "
                    "resolution can hold. The driver's own panel may refuse it, and a tool like",
                    "CRU needs the mode in an extension block (DisplayID) instead. If the "
                    "monitor really supports this rate, its vendor timings may use less blanking.", ""]
        else:
            out.append("")
    if vendor == "nvidia":
        out += ["NVIDIA Control Panel:",
                "  1. Display > Change resolution, pick this monitor.",
                "  2. Customize... > Create Custom Resolution...",
                f"  3. Horizontal pixels {width}, Vertical lines {height}, Refresh rate {hz}.",
                "  4. Timing standard: CVT reduced blank (or Automatic).",
                "  5. Test, then OK. The test reverts by itself if the screen goes blank."]
    elif vendor == "amd":
        out += ["AMD Software (Adrenalin):",
                "  1. Settings > Display > Custom Resolutions > Create New (this monitor).",
                f"  2. Horizontal {width}, Vertical {height}, Refresh rate {hz}.",
                "  3. Timing Standard: CVT - Reduced Blanking, then Save."]
    else:
        out += ["Your GPU's control panel may not support custom resolutions, so use CRU:"]
    out += ["",
            "Custom Resolution Utility (CRU, by ToastyX) works on any vendor:",
            f"  1. Run CRU.exe and pick the display that is '(active)' with ID {mon['code'] or '?'}.",
            f"  2. Detailed resolutions > Add... > {width}x{height} @ {hz} with a reduced-blanking timing > OK.",
            "  3. Run restart64.exe so the driver reloads. The screen flickers.",
            "  CRU has no test step: keep a second display, or run reset-all.exe (and reboot) to undo.",
            "",
            "Then click 'Detect again' in this tool; the new rate should appear in the list."]
    return "\n".join(out)


def rates_for(mon, width, height):
    return sorted({f for (w, h, f) in mon["modes"] if w == width and h == height})


def rate_status(mon, width, height, hz):
    """Human-readable note on what the launcher will do for this resolution/rate."""
    rates = rates_for(mon, width, height)
    if not rates:
        return (f"The driver does not offer {width}x{height} on this display. Create it as a "
                f"custom resolution first (NVIDIA / AMD control panel).")
    pick = vl.pick_refresh_rate(rates, hz)
    listed = ", ".join(str(r) for r in rates)
    if abs(pick - hz) <= vl.REFRESH_TOLERANCE:
        return f"Offered: {listed} Hz.  {hz} Hz will be applied as {pick} Hz."
    return f"Offered: {listed} Hz.  {hz} Hz is not offered; the launcher will use {pick} Hz."


def restore_status(mon, value, instance_path=""):
    """Human-readable note on what restore_resolution = value will do for this monitor."""
    try:
        kind, w, h, hz = vl.parse_restore(value)
    except ValueError as e:
        return str(e)
    if kind == "off":
        return "The display mode is left as is when the monitors are enabled."
    if kind == "native":
        nat = vl.detect_native_mode(mon["modes"], mon["code"], instance_path)
        if not nat:
            return "The native mode could not be detected for this display."
        return f"Native here: {nat[0]}x{nat[1]} @ {nat[2]} Hz (from {nat[3]})."
    rates = rates_for(mon, w, h)
    if not rates:
        return f"The driver does not offer {w}x{h} on this display."
    pick = vl.pick_refresh_rate(rates, hz) if hz else max(rates)
    return f"The display will be set back to {w}x{h} @ {pick} Hz."


def set_restore(extras, value):
    """native (the default) is not written to config.ini; anything else is."""
    value = (value or "").strip()
    if value.lower() in ("", "native", "default"):
        extras.pop("restore_resolution", None)
    else:
        extras["restore_resolution"] = value


LAUNCHER_PY = os.path.join(vl.SCRIPT_DIR, "valorant_launcher.py")


def start_launcher(args):
    """Start valorant_launcher.py without a console window (it asks for admin itself)."""
    subprocess.Popen([vl.gui_python(), LAUNCHER_PY] + list(args),
                     cwd=vl.SCRIPT_DIR, creationflags=vl.CREATE_NO_WINDOW)


def create_desktop_shortcut():
    """Desktop shortcut that opens this app through pythonw (no terminal at all).
    Returns (ok, text)."""
    def q(x):
        return "'" + x.replace("'", "''") + "'"
    target = vl.gui_python()
    arguments = '"' + os.path.abspath(__file__) + '"'
    script = ("$d = [Environment]::GetFolderPath('Desktop'); "
              "$l = Join-Path $d 'VALORANT Launcher.lnk'; "
              "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($l); "
              f"$s.TargetPath = {q(target)}; $s.Arguments = {q(arguments)}; "
              f"$s.WorkingDirectory = {q(vl.SCRIPT_DIR)}; "
              "$s.Description = 'VALORANT launcher'; $s.Save(); Write-Output $l")
    result = vl.run_powershell(script)
    if result.returncode == 0:
        return True, result.stdout.strip()
    return False, result.stderr.strip() or "PowerShell failed"


_pnp_cache = {}


def find_pnp_instance_path(config_id):
    """Device Manager 'Device instance path' (DISPLAY\\CODE\\...) for a monitor."""
    if config_id in _pnp_cache:
        return _pnp_cache[config_id]
    result = ""
    parts = config_id.split("\\", 2)
    if len(parts) == 3:
        code, tail = parts[1].lower(), parts[2].lower()        # tail = {guid}\0007
        script = (
            "Get-PnpDevice -Class Monitor -PresentOnly | ForEach-Object { "
            "[pscustomobject]@{ Id = $_.InstanceId; Drv = (Get-PnpDeviceProperty "
            "-InstanceId $_.InstanceId -KeyName 'DEVPKEY_Device_Driver' "
            "-ErrorAction SilentlyContinue).Data } } | ConvertTo-Json -Compress"
        )
        try:
            out = vl.run_powershell(script).stdout.strip()
            items = json.loads(out) if out else []
            if isinstance(items, dict):
                items = [items]
            exact = [i["Id"] for i in items if (i.get("Drv") or "").lower() == tail]
            same_code = [i["Id"] for i in items if f"\\{code}\\" in i["Id"].lower()]
            result = (exact or (same_code if len(same_code) == 1 else [""]))[0]
        except Exception:
            result = ""
    _pnp_cache[config_id] = result
    return result


def find_riot_client():
    pd = os.environ.get("ProgramData", r"C:\ProgramData")
    try:
        with open(os.path.join(pd, "Riot Games", "RiotClientInstalls.json"), encoding="utf-8") as f:
            data = json.load(f)
        for key in ("rc_live", "rc_default", "rc_beta"):
            path = data.get(key)
            if path and os.path.isfile(path):
                return os.path.normpath(path)
    except (OSError, ValueError):
        pass
    for path in (r"C:\Riot Games\Riot Client\RiotClientServices.exe",
                 r"C:\Program Files\Riot Games\Riot Client\RiotClientServices.exe",
                 r"C:\Program Files (x86)\Riot Games\Riot Client\RiotClientServices.exe"):
        if os.path.isfile(path):
            return path
    return ""


# ---------------------------------------------------------------- GameUserSettings

def read_gus(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    out = {}
    for key in GUS_KEYS:
        m = re.search(rf'^{key}=(.*?)\s*$', text, re.M)
        if m:
            out[key] = m.group(1).strip().strip('"').replace("\\\\", "\\")
    return out


def scan_accounts(config_dir):
    config_dir = os.path.expandvars(config_dir)
    if not os.path.isdir(config_dir):
        return []
    accounts = []
    for name in sorted(os.listdir(config_dir)):
        path = os.path.join(config_dir, name, "WindowsClient", "GameUserSettings.ini")
        if os.path.isfile(path):
            accounts.append({"id": name, "path": path, "settings": read_gus(path)})
    return accounts


def match_monitor(monitors, gus):
    """Which connected monitor does a GameUserSettings (or config) entry refer to?"""
    want = norm_id(gus.get("DefaultMonitorDeviceID", ""))
    if want:
        for m in monitors:
            if norm_id(m["config_id"]) == want:
                return m
        parts = want.split("\\")
        same = [m for m in monitors if len(parts) > 1 and m["code"].lower() == parts[1]]
        if len(same) == 1:
            return same[0]
    try:
        idx = int(gus.get("DefaultMonitorIndex", ""))
    except ValueError:
        return None
    return monitors[idx] if 0 <= idx < len(monitors) else None


# ---------------------------------------------------------------- config file

def load_existing():
    ex = {k: "" for k in BASE_FIELDS}
    ex.update(user_ids=[], extras={}, timing={})
    if not os.path.exists(CONFIG_FILE):
        return ex
    cp = configparser.RawConfigParser()
    try:
        cp.read(CONFIG_FILE, encoding="utf-8")
    except configparser.Error:
        return ex
    for key in BASE_FIELDS:
        section = "paths" if key in ("riot_client_exe", "valorant_config_dir") else "display"
        ex[key] = cp.get(section, key, fallback="").strip()
    ex["monitor_config_id"] = ex["monitor_config_id"].replace("\\\\", "\\")
    for key in OPTIONAL_DISPLAY:
        val = cp.get("display", key, fallback="").strip()
        if val:
            ex["extras"][key] = val
    if cp.has_section("timing"):
        ex["timing"] = {k: v.strip() for k, v in cp.items("timing")}
    raw = cp.get("valorant", "user_ids", fallback="").replace("\n", "")
    ex["user_ids"] = [u.strip() for u in raw.split(",")
                      if u.strip() and u.strip().lower() not in ("auto", "*")]
    return ex


def build_config_text(v):
    lines = ["# VALORANT Launcher - config.ini (written by config_maker.py)", "",
             "[display]"]
    for key in BASE_FIELDS[:6]:
        lines.append(f"{key} = {v[key]}")
    for key in OPTIONAL_DISPLAY:
        if v["extras"].get(key, "") != "":
            lines.append(f"{key} = {v['extras'][key]}")
    lines += ["", "[valorant]"]
    if v["user_ids"]:
        lines.append("user_ids =")
        lines.append(",\n".join(f"    {u}" for u in v["user_ids"]))
    else:
        lines.append("user_ids = auto")
    lines += ["", "[paths]",
              f"riot_client_exe = {v['riot_client_exe']}",
              f"valorant_config_dir = {v['valorant_config_dir'] or DEFAULT_CONFIG_DIR}"]
    if v["timing"]:
        lines += ["", "[timing]"] + [f"{k} = {x}" for k, x in v["timing"].items()]
    return "\n".join(lines) + "\n"


def validate(v):
    """Returns (errors, warnings)."""
    errors, warnings = [], []
    nums = {}
    for key in ("resolution_width", "resolution_height", "refresh_rate", "monitor_index"):
        try:
            nums[key] = int(str(v[key]).strip())
        except ValueError:
            errors.append(f"{key} must be a whole number")
    try:
        vl.parse_restore(v["extras"].get("restore_resolution", "native"))
    except ValueError as e:
        errors.append(str(e))
    if not v["monitor_config_id"].strip():
        errors.append("monitor_config_id is empty (pick a monitor or import from GameUserSettings)")
    if not v["riot_client_exe"].strip():
        errors.append("riot_client_exe is empty")
    elif not os.path.isfile(v["riot_client_exe"]):
        warnings.append(f"Riot Client not found at {v['riot_client_exe']}")
    if "resolution_width" in nums and "resolution_height" in nums and nums["resolution_height"]:
        ratio = nums["resolution_width"] / nums["resolution_height"]
        if ratio < MIN_RATIO:
            warnings.append(f"Width/height ratio is {ratio:.3f}; the README asks for >= {MIN_RATIO}")
    return errors, warnings


def save_config(text):
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, encoding="utf-8") as f:
            if f.read() == text:
                return False
        shutil.copy2(CONFIG_FILE, CONFIG_FILE + ".bak")
    with open(CONFIG_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return True


def monitor_fields(mon):
    """Values derived purely from a chosen monitor."""
    return {
        "monitor_index": str(mon["index"]),
        "monitor_config_id": mon["config_id"],
        "monitor_device_id": find_pnp_instance_path(mon["config_id"]),
    }


# ---------------------------------------------------------------- terminal wizard

def ask(prompt, default=""):
    shown = f" [{default}]" if default else ""
    return input(f"{prompt}{shown}: ").strip() or default


def ask_yes(prompt, default=True):
    ans = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not ans else ans.startswith("y")


def run_tui():
    monitors = detect_monitors()
    if not monitors:
        print("X No displays found. If your monitors are disabled, use the \"Enable all monitors\" button in the GUI first.")
        return 1
    ex = load_existing()
    config_dir = ex["valorant_config_dir"] or DEFAULT_CONFIG_DIR
    accounts = scan_accounts(config_dir)
    gus = accounts[0]["settings"] if accounts else {}

    print("=== VALORANT Launcher config maker ===\n")
    print("Connected displays:")
    for m in monitors:
        print(f"  {monitor_label(m)}")
    guess = (match_monitor(monitors, {"DefaultMonitorDeviceID": ex["monitor_config_id"],
                                     "DefaultMonitorIndex": ex["monitor_index"]})
             or match_monitor(monitors, gus) or monitors[0])
    while True:
        pick = ask("\nWhich display do you play on? (number)", str(guess["index"]))
        if pick.isdigit() and int(pick) < len(monitors):
            mon = monitors[int(pick)]
            break
        print("  Not a valid number.")

    v = {k: ex[k] for k in BASE_FIELDS}
    v.update(monitor_fields(mon))
    v["extras"] = dict(ex["extras"])
    if "display_device" in v["extras"]:
        v["extras"]["display_device"] = mon["device"]
    v["timing"] = ex["timing"]
    res_default = (ex["resolution_width"], ex["resolution_height"])

    if gus:
        print(f"\nGameUserSettings.ini of account {accounts[0]['id'][:8]}... says:")
        for k in GUS_KEYS:
            print(f"  {k} = {gus.get(k, '-')}")
        if ask_yes("Use its monitor ID, monitor index and resolution?"):
            if gus.get("DefaultMonitorDeviceID"):
                v["monitor_config_id"] = gus["DefaultMonitorDeviceID"]
            if gus.get("DefaultMonitorIndex"):
                v["monitor_index"] = gus["DefaultMonitorIndex"]
            if gus.get("ResolutionSizeX") and gus.get("ResolutionSizeY"):
                res_default = (gus["ResolutionSizeX"], gus["ResolutionSizeY"])

    if not any(res_default):
        cur = mon["rect"] or (0, 0, 1920, 1080)
        res_default = (str(cur[2]), str(cur[3]))
    while True:
        res = ask("\nResolution WxH (? = show examples)", f"{res_default[0]}x{res_default[1]}")
        if res == "?":
            print(f"\n  Width/height must be at least {MIN_RATIO}; wider is fine.")
            print("  Resolution   Ratio   Offered by driver")
            for w, h, ratio, offered in example_rows(mon):
                print(f"  {w}x{h:<8} {ratio:.3f}   {'yes' if offered else 'no'}")
            continue
        m = re.fullmatch(r"(\d+)\s*[xX]\s*(\d+)", res)
        if m:
            break
        print("  Use the form 1440x993")
    width, height = int(m.group(1)), int(m.group(2))
    v["resolution_width"], v["resolution_height"] = str(width), str(height)

    rates = rates_for(mon, width, height)
    if rates:
        print(f"  Offered refresh rates: {', '.join(str(r) for r in rates)} Hz")
    else:
        print(f"  {rate_status(mon, width, height, 0)}")
    while True:
        hz = ask("Refresh rate (Hz)", ex["refresh_rate"] or (str(max(rates)) if rates else "60"))
        if hz.isdigit():
            break
        print("  Whole number please.")
    v["refresh_rate"] = hz
    print(f"  {rate_status(mon, width, height, int(hz))}")
    pick = vl.pick_refresh_rate(rates, int(hz))
    if pick is None or abs(pick - int(hz)) > vl.REFRESH_TOLERANCE:
        if ask_yes("  Show how to add this mode to the driver?", False):
            print("\n" + custom_res_help(mon, width, height, int(hz)) + "\n")

    print(f"\n  {restore_status(mon, 'native', v['monitor_device_id'])}")
    while True:
        rv = ask("After enabling the monitors, set the display to (native / off / WxH[@Hz])",
                 ex["extras"].get("restore_resolution", "native"))
        try:
            vl.parse_restore(rv)
            break
        except ValueError as e:
            print(f"  {e}")
    set_restore(v["extras"], rv)
    print(f"  {restore_status(mon, rv, v['monitor_device_id'])}")

    v["riot_client_exe"] = ask("\nRiot Client path", ex["riot_client_exe"] or find_riot_client())
    v["valorant_config_dir"] = ask("VALORANT config folder", config_dir)

    v["user_ids"] = []
    accounts = scan_accounts(v["valorant_config_dir"])
    print(f"\nFound {len(accounts)} account(s).")
    if accounts and not ask_yes("Patch all accounts automatically?", not ex["user_ids"]):
        for n, a in enumerate(accounts, 1):
            print(f"  {n}: {a['id']}")
        picks = ask("Numbers to patch (comma separated)", "")
        v["user_ids"] = [accounts[int(p) - 1]["id"] for p in re.findall(r"\d+", picks)
                         if 0 < int(p) <= len(accounts)]

    errors, warnings = validate(v)
    for w in warnings:
        print(f"! {w}")
    for e in errors:
        print(f"X {e}")
    if errors:
        return 1
    print("\n" + build_config_text(v))
    if ask_yes(f"Write this to {CONFIG_FILE}?"):
        print("+ Saved" if save_config(build_config_text(v)) else "+ Already up to date")
    return 0


# ---------------------------------------------------------------- GUI

def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    monitors = detect_monitors()      # may be empty while the monitors are disabled
    ex = load_existing()

    root = tk.Tk()
    root.title("VALORANT Launcher")
    root.resizable(False, False)
    pad = {"padx": 8, "pady": 3}

    var = {k: tk.StringVar(value=ex[k]) for k in BASE_FIELDS}
    if not var["valorant_config_dir"].get():
        var["valorant_config_dir"].set(DEFAULT_CONFIG_DIR)
    if not var["riot_client_exe"].get():
        var["riot_client_exe"].set(find_riot_client())
    pin_device = tk.BooleanVar(value="display_device" in ex["extras"])
    all_accounts = tk.BooleanVar(value=not ex["user_ids"])
    mon_var, res_var = tk.StringVar(), tk.StringVar()
    status = tk.StringVar()
    rate_note = tk.StringVar()
    restore_var = tk.StringVar(value=ex["extras"].get("restore_resolution", "native"))
    restore_note = tk.StringVar()
    state = {"mon": monitors[0] if monitors else offline_monitor(), "accounts": scan_accounts(var["valorant_config_dir"].get())}

    def current_ints():
        try:
            return (int(var["resolution_width"].get()), int(var["resolution_height"].get()),
                    int(var["refresh_rate"].get()))
        except ValueError:
            return None

    def refresh_rate_note(*_):
        nums = current_ints()
        rate_note.set(rate_status(state["mon"], *nums) if nums else "")
        if nums:
            rate_box["values"] = [str(r) for r in rates_for(state["mon"], nums[0], nums[1])]

    def refresh_restore_note(*_):
        restore_note.set(restore_status(state["mon"], restore_var.get(),
                                        var["monitor_device_id"].get()))

    def select_monitor(mon, keep_ids=False):
        state["mon"] = mon
        mon_var.set(monitor_label(mon))
        if not keep_ids and mon["device"]:
            root.config(cursor="watch")
            root.update_idletasks()
            for k, val in monitor_fields(mon).items():
                if val or k != "monitor_device_id":
                    var[k].set(val)
            root.config(cursor="")
        res_box["values"] = [f"{w}x{h}" for (w, h) in resolutions_for(mon)]
        if not var["resolution_width"].get() and mon["rect"]:
            var["resolution_width"].set(str(mon["rect"][2]))
            var["resolution_height"].set(str(mon["rect"][3]))
        if not var["refresh_rate"].get():
            rates = rates_for(mon, int(var["resolution_width"].get() or 0),
                              int(var["resolution_height"].get() or 0))
            var["refresh_rate"].set(str(max(rates)) if rates else "60")
        pin_text.set(f"Pin display_device = {mon['device']}")
        restore_box["values"] = ["native", "off"] + [f"{w}x{h}" for (w, h) in resolutions_for(mon)]
        refresh_rate_note()
        refresh_restore_note()

    def on_monitor_pick(_=None):
        idx = mon_box.current()
        if 0 <= idx < len(monitors):
            select_monitor(monitors[idx])

    def on_res_pick(_=None):
        w, h = res_var.get().split("x")
        var["resolution_width"].set(w)
        var["resolution_height"].set(h)
        rates = rates_for(state["mon"], int(w), int(h))
        if rates and current_ints() and current_ints()[2] not in rates:
            var["refresh_rate"].set(str(max(rates)))
        refresh_rate_note()

    def show_examples():
        win = tk.Toplevel(root)
        win.title("Example resolutions")
        win.transient(root)
        ttk.Label(win, justify="left",
                  text=f"Width / height must be at least {MIN_RATIO}. Wider is fine.\n"
                       "Double-click a row to use it.").pack(anchor="w", padx=10, pady=(10, 4))
        tree = ttk.Treeview(win, columns=("res", "ratio", "offered"), show="headings",
                            height=len(EXAMPLE_RESOLUTIONS), selectmode="browse")
        for col, text, width in (("res", "Resolution", 120), ("ratio", "Ratio", 70),
                                 ("offered", "Offered by driver", 130)):
            tree.heading(col, text=text)
            tree.column(col, width=width, anchor="center")
        for w, h, ratio, offered in example_rows(state["mon"]):
            tree.insert("", tk.END, values=(f"{w}x{h}", f"{ratio:.3f}", "yes" if offered else "no"))
        tree.pack(padx=10, pady=4)

        def use(_=None):
            sel = tree.selection()
            if sel:
                res_var.set(tree.item(sel[0], "values")[0])
                on_res_pick()
                win.destroy()

        tree.bind("<Double-1>", use)
        ttk.Button(win, text="Use selected", command=use).pack(side="right", padx=10, pady=(4, 10))
        ttk.Button(win, text="Close", command=win.destroy).pack(side="right", pady=(4, 10))

    def show_help():
        nums = current_ints()
        if not nums:
            status.set("Enter a resolution and refresh rate first.")
            return
        win = tk.Toplevel(root)
        win.title("Add this resolution to the driver")
        win.transient(root)
        text = tk.Text(win, width=92, height=24, wrap="word", font=("Segoe UI", 10))
        text.insert("1.0", custom_res_help(state["mon"], *nums))
        text.config(state=tk.DISABLED)
        text.pack(padx=10, pady=(10, 4))

        def copy():
            root.clipboard_clear()
            root.clipboard_append(text.get("1.0", tk.END).strip())

        ttk.Button(win, text="Copy", command=copy).pack(side="right", padx=10, pady=(4, 10))
        ttk.Button(win, text="Close", command=win.destroy).pack(side="right", pady=(4, 10))

    def chosen_account():
        sel = acct_list.curselection()
        accounts = state["accounts"]
        if sel:
            return accounts[sel[0]]
        return accounts[0] if accounts else None

    def import_gus():
        acct = chosen_account()
        if not acct or not acct["settings"]:
            status.set("No GameUserSettings.ini found to import from.")
            return
        gus = acct["settings"]
        mon = match_monitor(monitors, gus)
        if mon:
            select_monitor(mon, keep_ids=True)
        if gus.get("DefaultMonitorDeviceID"):
            var["monitor_config_id"].set(gus["DefaultMonitorDeviceID"])
            if mon:
                var["monitor_device_id"].set(find_pnp_instance_path(mon["config_id"]))
        if gus.get("DefaultMonitorIndex"):
            var["monitor_index"].set(gus["DefaultMonitorIndex"])
        if gus.get("ResolutionSizeX") and gus.get("ResolutionSizeY"):
            var["resolution_width"].set(gus["ResolutionSizeX"])
            var["resolution_height"].set(gus["ResolutionSizeY"])
        refresh_rate_note()
        status.set(f"Imported from account {acct['id'][:8]}... "
                   + (f"(matches {mon['device']})." if mon else "(no connected monitor matched its ID)."))

    def pick_start_monitor():
        """The monitor from the current settings, else from GameUserSettings, else the first."""
        cfg_id = var["monitor_config_id"].get().strip()
        gus = state["accounts"][0]["settings"] if state["accounts"] else {}
        found = (match_monitor(monitors, {"DefaultMonitorDeviceID": cfg_id,
                                          "DefaultMonitorIndex": var["monitor_index"].get()})
                 if cfg_id else None) or match_monitor(monitors, gus) or monitors[0]
        return found, bool(cfg_id)

    def detect_again():
        nonlocal monitors
        monitors = detect_monitors()
        mon_box["values"] = [monitor_label(m) for m in monitors]
        if monitors:
            mon, keep = pick_start_monitor()
            select_monitor(mon, keep_ids=keep)
            status.set(f"Found {len(monitors)} display(s).")
        else:
            select_monitor(offline_monitor(), keep_ids=True)
            status.set("No displays found. Enable the monitors first, then Detect again.")

    def browse_riot():
        path = filedialog.askopenfilename(title="RiotClientServices.exe",
                                          filetypes=[("Executable", "*.exe")])
        if path:
            var["riot_client_exe"].set(os.path.normpath(path))

    def autodetect_riot():
        path = find_riot_client()
        var["riot_client_exe"].set(path)
        status.set("Riot Client found." if path else "Could not find the Riot Client.")

    def toggle_accounts():
        acct_list.config(state=tk.DISABLED if all_accounts.get() else tk.NORMAL)

    def rescan_accounts(*_):
        state["accounts"] = scan_accounts(var["valorant_config_dir"].get())
        acct_list.config(state=tk.NORMAL)
        acct_list.delete(0, tk.END)
        for a in state["accounts"]:
            acct_list.insert(tk.END, a["id"])
        for n, a in enumerate(state["accounts"]):
            if a["id"] in ex["user_ids"]:
                acct_list.selection_set(n)
        toggle_accounts()

    def do_save(quiet=False):
        """Validate and write config.ini. quiet = used before launching (no dialogs on success,
        warnings don't block). Returns True if the config is saved / up to date."""
        v = {k: var[k].get().strip() for k in BASE_FIELDS}
        v["extras"] = dict(ex["extras"])
        set_restore(v["extras"], restore_var.get())
        if not pin_device.get():
            v["extras"].pop("display_device", None)
        elif state["mon"]["device"]:
            v["extras"]["display_device"] = state["mon"]["device"]
        v["timing"] = ex["timing"]
        v["user_ids"] = [] if all_accounts.get() else [
            state["accounts"][i]["id"] for i in acct_list.curselection()]
        errors, warnings = validate(v)
        if errors:
            messagebox.showerror("Cannot launch" if quiet else "Cannot save", "\n".join(errors))
            return False
        if warnings and not quiet and not messagebox.askyesno(
                "Warnings", "\n".join(warnings) + "\n\nSave anyway?"):
            return False
        changed = save_config(build_config_text(v))
        status.set(f"Saved {CONFIG_FILE}" if changed else "config.ini was already up to date.")
        if not quiet:
            messagebox.showinfo("Saved", status.get())
        return True

    def save():
        do_save()

    # ---- launch / tools (these run valorant_launcher.py as a separate hidden process)
    def launch(mode):
        # "default" changes nothing, so config.ini is not even rewritten
        if mode != "default" and not do_save(quiet=True):
            return
        try:
            start_launcher(["--mode", mode])
        except OSError as e:
            messagebox.showerror("Cannot launch", str(e))
            return
        root.destroy()          # the launcher takes over; nothing stays running

    def run_tool(args, message):
        try:
            start_launcher(args)
            status.set(message)
        except OSError as e:
            messagebox.showerror("Cannot start", str(e))

    def enable_all():
        run_tool(["--enable-all"], "Enabling monitors... click 'Detect again' when it is done.")

    def unlock_files():
        run_tool(["--unlock"], "Unlocking GameUserSettings.ini files...")

    def open_log():
        if os.path.isfile(vl.LOG_FILE):
            os.startfile(vl.LOG_FILE)
        else:
            status.set("No launcher.log yet (it is created on the first launch).")

    def make_shortcut():
        ok, text = create_desktop_shortcut()
        if ok:
            messagebox.showinfo("Shortcut created", text)
        else:
            messagebox.showerror("Could not create the shortcut", text)

    # ---- layout
    launch_frame = ttk.LabelFrame(root, text="Launch VALORANT (fullscreen / windowed save the settings below first)")
    launch_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
    launch_frame.columnconfigure((0, 1, 2), weight=1)
    ttk.Button(launch_frame, text="Fullscreen\n(disable monitors,\nset resolution)", width=24,
               command=lambda: launch("fullscreen")).grid(row=0, column=0, padx=6, pady=8, ipady=6)
    ttk.Button(launch_frame, text="Windowed\n(enable monitors,\nrestore resolution)", width=24,
               command=lambda: launch("windowed")).grid(row=0, column=1, padx=6, pady=8, ipady=6)
    ttk.Button(launch_frame, text="Default\n(default config,\nmonitors enabled)", width=24,
               command=lambda: launch("default")).grid(row=0, column=2, padx=6, pady=8, ipady=6)

    f = ttk.LabelFrame(root, text="Monitor")
    f.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
    mon_box = ttk.Combobox(f, textvariable=mon_var, state="readonly", width=62,
                           values=[monitor_label(m) for m in monitors])
    mon_box.grid(row=0, column=0, columnspan=2, **pad)
    mon_box.bind("<<ComboboxSelected>>", on_monitor_pick)
    ttk.Button(f, text="Detect again", command=detect_again).grid(row=0, column=2, **pad)
    for r, (label, key) in enumerate((("monitor_index", "monitor_index"),
                                      ("monitor_config_id", "monitor_config_id"),
                                      ("monitor_device_id", "monitor_device_id")), start=1):
        ttk.Label(f, text=label).grid(row=r, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=var[key], width=52).grid(row=r, column=1, columnspan=2,
                                                           sticky="w", **pad)
    pin_text = tk.StringVar()
    ttk.Checkbutton(f, textvariable=pin_text, variable=pin_device).grid(
        row=4, column=0, columnspan=3, sticky="w", **pad)
    ttk.Button(f, text="Import from GameUserSettings.ini", command=import_gus).grid(
        row=5, column=0, columnspan=3, sticky="w", **pad)

    g = ttk.LabelFrame(root, text="Resolution")
    g.grid(row=2, column=0, sticky="ew", padx=10, pady=4)
    ttk.Label(g, text="Offered by driver").grid(row=0, column=0, sticky="w", **pad)
    res_box = ttk.Combobox(g, textvariable=res_var, state="readonly", width=14)
    res_box.grid(row=0, column=1, sticky="w", **pad)
    res_box.bind("<<ComboboxSelected>>", on_res_pick)
    ttk.Button(g, text="Show example resolutions", command=show_examples).grid(
        row=0, column=2, **pad)
    ttk.Label(g, text="Width x Height").grid(row=1, column=0, sticky="w", **pad)
    size = ttk.Frame(g)
    size.grid(row=1, column=1, sticky="w")
    ttk.Entry(size, textvariable=var["resolution_width"], width=7).pack(side="left", padx=8)
    ttk.Label(size, text="x").pack(side="left")
    ttk.Entry(size, textvariable=var["resolution_height"], width=7).pack(side="left", padx=8)
    ttk.Label(g, text="Refresh rate (Hz)").grid(row=2, column=0, sticky="w", **pad)
    rate_box = ttk.Combobox(g, textvariable=var["refresh_rate"], width=8)
    rate_box.grid(row=2, column=1, sticky="w", **pad)
    ttk.Button(g, text="How to add this resolution", command=show_help).grid(
        row=2, column=2, **pad)
    ttk.Label(g, textvariable=rate_note, wraplength=520, foreground="#555").grid(
        row=3, column=0, columnspan=2, sticky="w", **pad)
    for key in ("resolution_width", "resolution_height", "refresh_rate"):
        var[key].trace_add("write", refresh_rate_note)
    ttk.Label(g, text="Restore when enabling").grid(row=4, column=0, sticky="w", **pad)
    restore_box = ttk.Combobox(g, textvariable=restore_var, width=14)
    restore_box.grid(row=4, column=1, sticky="w", **pad)
    ttk.Label(g, text="native (default) / off / WxH[@Hz]", foreground="#555").grid(
        row=4, column=2, sticky="w", **pad)
    ttk.Label(g, textvariable=restore_note, wraplength=520, foreground="#555").grid(
        row=5, column=0, columnspan=3, sticky="w", **pad)
    restore_var.trace_add("write", refresh_restore_note)

    p = ttk.LabelFrame(root, text="Paths")
    p.grid(row=3, column=0, sticky="ew", padx=10, pady=4)
    ttk.Label(p, text="Riot Client").grid(row=0, column=0, sticky="w", **pad)
    ttk.Entry(p, textvariable=var["riot_client_exe"], width=50).grid(row=0, column=1, **pad)
    ttk.Button(p, text="Browse", command=browse_riot).grid(row=0, column=2, **pad)
    ttk.Button(p, text="Detect", command=autodetect_riot).grid(row=0, column=3, **pad)
    ttk.Label(p, text="VALORANT config").grid(row=1, column=0, sticky="w", **pad)
    cfg_entry = ttk.Entry(p, textvariable=var["valorant_config_dir"], width=50)
    cfg_entry.grid(row=1, column=1, **pad)
    cfg_entry.bind("<FocusOut>", rescan_accounts)

    a = ttk.LabelFrame(root, text="Accounts")
    a.grid(row=4, column=0, sticky="ew", padx=10, pady=4)
    ttk.Checkbutton(a, text="Patch all accounts automatically (user_ids = auto)",
                    variable=all_accounts, command=toggle_accounts).grid(
        row=0, column=0, sticky="w", **pad)
    acct_list = tk.Listbox(a, selectmode=tk.EXTENDED, height=5, width=60, exportselection=False)
    acct_list.grid(row=1, column=0, **pad)

    tools = ttk.LabelFrame(root, text="Tools")
    tools.grid(row=5, column=0, sticky="ew", padx=10, pady=4)
    for n, (text, cmd) in enumerate((("Enable all monitors", enable_all),
                                     ("Unlock config files", unlock_files),
                                     ("Open launcher.log", open_log),
                                     ("Create desktop shortcut", make_shortcut))):
        ttk.Button(tools, text=text, command=cmd).grid(row=n // 3, column=n % 3,
                                                       sticky="ew", padx=6, pady=4)
    tools.columnconfigure((0, 1, 2), weight=1)

    bottom = ttk.Frame(root)
    bottom.grid(row=6, column=0, sticky="ew", padx=10, pady=(4, 10))
    ttk.Label(bottom, textvariable=status, foreground="#555").pack(side="left")
    ttk.Button(bottom, text="Save config.ini", command=save).pack(side="right")
    ttk.Button(bottom, text="Close", command=root.destroy).pack(side="right", padx=6)

    # ---- initial state: monitor from the existing config, else GameUserSettings, else primary
    rescan_accounts()
    gus = state["accounts"][0]["settings"] if state["accounts"] else {}
    if monitors:
        start = (match_monitor(monitors, {"DefaultMonitorDeviceID": ex["monitor_config_id"],
                                          "DefaultMonitorIndex": ex["monitor_index"]})
                 if ex["monitor_config_id"] else None) or match_monitor(monitors, gus) or monitors[0]
        select_monitor(start, keep_ids=bool(ex["monitor_config_id"]))
    else:
        select_monitor(state["mon"], keep_ids=True)
        status.set("No displays found (monitors disabled?). Use 'Enable all monitors', then 'Detect again'.")
    if monitors and not ex["monitor_config_id"] and gus.get("ResolutionSizeX"):
        status.set("Tip: 'Import from GameUserSettings.ini' fills in the rest from your game config.")
    root.mainloop()
    return 0


# ---------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="VALORANT launcher config maker")
    parser.add_argument("--tui", action="store_true", help="use the terminal wizard instead of the GUI")
    args = parser.parse_args()
    if os.name != "nt":
        print("This tool only works on Windows.")
        return 1
    if not args.tui:
        vl.hide_own_console()      # GUI: no terminal window
    try:
        code = run_tui() if args.tui else run_gui()
    except Exception:
        tb = traceback.format_exc()
        if args.tui:
            print(tb)
            code = 1
        else:                      # under pythonw there is no console to print to
            vl.show_error("VALORANT Launcher - config maker", tb)
            return 1
    if args.tui:
        input("\nPress Enter to exit...")
    return code


if __name__ == "__main__":
    sys.exit(main())
