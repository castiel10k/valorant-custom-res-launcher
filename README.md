# VALORANT Launcher

Automates pre-launch setup for VALORANT: patches config files for all accounts, disables monitors, sets resolution and refresh rate, then launches the game.

---

## Requirements

- Windows 10/11
- Python 3.x
- Administrator privileges (the script will prompt for elevation automatically)
- VALORANT installed via the Riot Client

---

## Usage

```
python valorant_launcher.py
```

The script will request UAC elevation if not already running as admin. Place `config.ini` in the same folder as the script.

---

## What it does

1. Patches `GameUserSettings.ini` for every account (auto-detected from the Valorant config folder, or the list in the config) — forces exclusive fullscreen, sets resolution, disables letterbox, and locks the file read-only so Valorant can't overwrite it on launch
2. Changes the Windows display resolution and refresh rate
3. Disables all monitors via Device Manager
4. Waits 10 seconds (`delay_after_disable` + `delay_before_launch` from the optional `[timing]` section, 3 + 7 by default)
5. Launches Valorant via RiotClientServices

---

## Config maker

Instead of editing `config.ini` by hand:

```
python config_maker.py          # GUI
python config_maker.py --tui    # terminal wizard
```

Run it with your monitors **enabled**. Pick the monitor you play on and it fills in `monitor_index`, `monitor_config_id` and `monitor_device_id` (from Windows), lists the resolutions and refresh rates the driver offers, finds the Riot Client and your accounts. **Show example resolutions** lists ready-made resolutions that meet the 1.45 ratio and marks which ones your driver offers (double-click one to use it; in the terminal wizard type `?` at the resolution prompt). **How to add this resolution** gives step-by-step instructions (NVIDIA / AMD control panel, or CRU) for the selected monitor, with your exact numbers and a rough pixel-clock estimate; the tool does not change driver settings itself. **Import from GameUserSettings.ini** copies the monitor ID, monitor index and resolution from an existing account config. The previous `config.ini` is kept as `config.ini.bak`, and optional keys you already had (`windowed_*`, `display_device`, `[timing]`) are preserved.

---

## config.ini

All settings live in `config.ini` next to the script. A full annotated sample is below.

### `[display]`
The ratio `width / height` must be **≥ 1.45** (e.g. 1440/993 = 1.450, 1568/1080 = 1.452, 2088/1440 = 1.450)
| Key | Description |
|-----|-------------|
| `resolution_width` | Target width in pixels, e.g. `2088`, `1568`, `1440` |
| `resolution_height` | Target height in pixels, e.g. `1440`, `1080`, `993`. |
| `refresh_rate` | Hz, e.g. `60`, `144`, `360`, `600`. Matched to the nearest listed rate within 2 Hz (Windows lists 599.94 Hz as 599/600). If the resolution isn't offered at that rate, the **highest available rate** for the resolution is used instead. |
| `on_mode_failure` | Optional. `abort` (default): if the resolution/refresh change fails, stop *before* disabling monitors. `continue`: disable monitors and launch anyway. |
| `monitor_index` | Zero-based monitor index. `0` = primary, `1` = second monitor, etc. |
| `monitor_device_id` | Windows device instance path for your monitor (see below) |
| `monitor_config_id` | Monitor ID written into the Valorant config (see below) |

#### Finding monitor_device_id and monitor_config_id

Both values can be found in two ways:

**Option A — from an existing Valorant config:**
Open `%LocalAppData%\VALORANT\Saved\Config\<any-account-id>\WindowsClient\GameUserSettings.ini` and search for `DefaultMonitorDeviceID` and `DefaultMonitorIndex`. The values already there are the ones to use.

**Option B — from Device Manager:**
1. Open Device Manager (`Win + X` → Device Manager)
2. Expand **Monitors**
3. Right-click your monitor → **Properties**
4. Go to the **Details** tab
5. In the **Property** dropdown, select **Device instance path**
6. The value shown is your `monitor_device_id` (starts with `DISPLAY\...`)
7. For `monitor_config_id`, look at the parent entry — it starts with `MONITOR\` and contains a GUID in curly braces

---

### `[valorant]`

| Key | Description |
|-----|-------------|
| `user_ids` | `auto` (or empty) patches every account folder found automatically. Or give a comma-separated list of folder names (one per line) to patch only those. |

#### Finding your account IDs (only needed if you don't use `auto`)

Open File Explorer and navigate to:
```
%LocalAppData%\VALORANT\Saved\Config\
```
Each folder name in there is an account ID. Add all the accounts you want the script to patch.

---

### `[paths]`

| Key | Description |
|-----|-------------|
| `riot_client_exe` | Full path to `RiotClientServices.exe`. The launch working directory is derived from this automatically. |
| `valorant_config_dir` | Path to the folder containing all account config folders. Leave `%LocalAppData%` as-is — Windows expands it automatically. |

---

## Sample config.ini

```ini
[display]
resolution_width = 1440
resolution_height = 993
refresh_rate = 600
monitor_index = 0
monitor_device_id = DISPLAY\BNQ7FEC\XYZ123
monitor_config_id = MONITOR\BNQ7FEC\{ABC123}\0008

[valorant]
user_ids = auto

[paths]
riot_client_exe = C:\Program Files (x86)\Riot Games\Riot Client\RiotClientServices.exe
valorant_config_dir = %LocalAppData%\VALORANT\Saved\Config
```

---

## Notes

- Config files are locked **read-only** after being patched. The script automatically unlocks them before each run, so re-running always works.
- If a key like `FullscreenMode` is missing from an account's config (e.g. the account has never launched the game), the script appends it to the file rather than skipping it.
- If the Riot Client is not found at the configured path, the script will print an error and skip the launch step.
