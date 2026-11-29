<img src="assets/brand/mechkeys-symbol-128.png" width="28" height="28" alt="MechKeys M Key logo" align="middle"> **MechKeys** <sub>README / v1.7.1</sub>

# The switch you chose,<br> everywhere you type.

**System-wide mechanical keyboard sounds for Windows and Linux.** Every keypress sounds like the switch you chose — in the browser, Word, Discord, a game, or your IDE. Eleven licensed packs, a 48-voice mixer, no account, no telemetry, no typed text.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Platforms](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-lightgrey)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Packs](https://img.shields.io/badge/sound%20packs-11-EC4D26)

**Download:** [GitHub Releases](https://github.com/sumanthrmalagar/MechKeys/releases) — Windows portable zip and installer, Linux tar.gz and .deb. **Source:** [sumanthrmalagar/MechKeys](https://github.com/sumanthrmalagar/MechKeys)

[![MechKeys Pack Manager listing eleven packs with Cherry MX Blue selected and its license and provenance shown](assets/screenshots/pack-manager.png)](assets/screenshots/pack-manager.png)

*Pack Manager · Cherry MX Blue. Screenshots use the Paper preview palette; the app follows the OS light/dark theme by default.*

| Default pack | Mixer | Capture | Telemetry |
| --- | --- | --- | --- |
| Cherry MX Blue | 48 voices | Raw Input · evdev | None |

## What it does

MechKeys is a tray app, not a driver. It listens system-wide, routes each key to a category, and plays a sample from the active pack. It never blocks or modifies a keystroke.

- **Sound everywhere.** Works in the browser, Word, Discord, a game, or an IDE. Windows uses a keyboard-only Raw Input worker; Linux reads evdev on X11 and Wayland.
- **Eleven packs, licensed.** Cherry MX Blue ships as the default. Ten MIT packs and one CC0 pack, each with its creator, source, and license document attached.
- **A mixer, not a player.** Up to 48 voices, pitch and stereo variation, pack-level normalization, and a selectable WASAPI, PipeWire, PulseAudio, or ALSA output.
- **No typed text. No telemetry.** The hook classifies a key into a sound category and discards the character. Per-app auto-mute matches executable names only.

## How a key becomes a sound

A key event is captured before the focused app sees it. The router applies your category, hold-repeat, and device filters; the active pack supplies a sample; the mixer renders it to the system output.

![Signal path diagram: keyboard, key router, sound pack, PortAudio mixer, audio output](assets/diagrams/signal-path.svg)

*The signal path. Capture → route → pack → mix → output.*

| Capture | Shape | Play |
| --- | --- | --- |
| A keyboard-only Raw Input worker on Windows; evdev on Linux. The Windows worker ignores software-injected keys, and the character never leaves the hook. | Nine key groups, hold-repeat, pitch drift, stereo variation, per-device allow and exclude lists, and the active pack. | Up to 48 voices through WASAPI, PipeWire, PulseAudio, or ALSA. Fast typing overlaps instead of cutting the previous click. |

## A settings window, not a control panel.

One scrollable page, one Save button. The window follows the OS light or dark theme, scales for high DPI, and keeps the license next to the sound.

| Settings · Sound<br><sub>Volume · pitch · key-up</sub> | Sound pack<br><sub>License · attribution</sub> |
|:---:|:---:|
| [![MechKeys Settings, Sound tab, with volume, pitch variation, key-up volume, and hold-repeat controls](assets/screenshots/sound.png)](assets/screenshots/sound.png) | [![MechKeys Settings, Sound pack tab, showing the Cherry MX Blue creator, MIT license, source, and verified status](assets/screenshots/sound-pack.png)](assets/screenshots/sound-pack.png) |

<details>
<summary><strong>More screens:</strong> Categories, Automation, About</summary>

| Categories<br><sub>Nine groups · gain</sub> | Automation<br><sub>Process names only</sub> | About<br><sub>Device · latency · cache</sub> |
|:---:|:---:|:---:|
| [![MechKeys Settings, Categories tab, listing nine key groups with gain sliders](assets/screenshots/categories.png)](assets/screenshots/categories.png) | [![MechKeys Settings, Automation tab, with per-app auto-mute, microphone mute, and opt-in mouse click sounds](assets/screenshots/automation.png)](assets/screenshots/automation.png) | [![MechKeys About window showing version 1.7.1, output device, sample rate, latency, and diagnostics links](assets/screenshots/about.png)](assets/screenshots/about.png) |

</details>

## Eleven packs. One default.

Cherry MX Blue ships as the default. The library covers Alps, AULA, Cherry, Gateron, GravaStar, IBM, Kailh, NovelKeys, and Topre. Ten packs are MIT; AULA F75 Max is CC0.

![Samples per pack: GravaStar V75 208, Cherry MX Blue 99, Cherry MX Brown 99, Topre Purple Hybrid 99, AULA F75 Max 61, Alps SKCM Blue 13](assets/diagrams/pack-samples.svg)

*Six of eleven shown. The five remaining packs ship with 12–13 samples. Sample count is not a ranking; it is a texture.*

| Pack | Samples | License |
| --- | ---: | --- |
| GravaStar V75 | 208 | MIT |
| **Cherry MX Blue** (default) | 99 | MIT |
| Cherry MX Brown | 99 | MIT |
| Topre Purple Hybrid | 99 | MIT |
| AULA F75 Max | 61 | CC0-1.0 |
| Alps SKCM Blue | 13 | MIT |
| Gateron Ink Red | 12 | MIT |
| Gateron Turquoise Tealios | 12 | MIT |
| IBM Buckling Spring | 12 | MIT |
| Kailh Box Navy | 12 | MIT |
| NovelKeys Cream | 12 | MIT |

**Bring your own.** Import a native, community V2, or V1 pack, or scaffold one with `--create-pack`. The full manifest is in [PACK_SCHEMA.md](PACK_SCHEMA.md).

**License next to the sound.** Every pack carries its creator, source, and license document. The release build refuses an unapproved folder; evidence is in [AUDIO_LICENSE_AUDIT.md](AUDIO_LICENSE_AUDIT.md) and [sounds/packs/THIRD_PARTY_NOTICES.md](sounds/packs/THIRD_PARTY_NOTICES.md).

## Install

Use a release build, or run the source with Python 3.10+. Windows 10/11 or a modern Linux desktop and a working audio output are required.

| Windows 10 / 11<br><sub>Self-signed; verify the checksum.</sub> | Linux · X11 / Wayland<br><sub>Input group access required.</sub> |
| --- | --- |
| Portable zip or Setup.exe<br>[Download latest](https://github.com/sumanthrmalagar/MechKeys/releases) · [Build from source](#start-in-one-minute) | tar.gz or .deb<br>[Download latest](https://github.com/sumanthrmalagar/MechKeys/releases) · [Build from source](#start-in-one-minute) |

Every release includes SHA-256 checksums and `SIGNING_STATUS.txt`. Verify before running; SmartScreen may still warn. Read [SECURITY.md](SECURITY.md) for the full policy.

### First run

**Windows.** The binaries are self-signed. SmartScreen may warn: choose **More info → Run anyway**, or verify the SHA-256 and certificate thumbprint first.

**Linux.** Global capture reads `/dev/input/event*`. Add your user to the `input` group, then log out and back in:

```bash
sudo usermod -aG input "$USER"
# log out and back in (or run: newgrp input)
```

### Start in one minute

**Windows · PowerShell**

```powershell
git clone https://github.com/sumanthrmalagar/MechKeys.git
cd MechKeys
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Launch
```

**Linux · shell**

```bash
git clone https://github.com/sumanthrmalagar/MechKeys.git
cd MechKeys
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py
```

The full install, autostart, and packaging notes are under [Install / autostart](#install--autostart) and [Linux](#linux).

## Trust is part of the download.

The app is local, the source is open, and the release is explicit about what is signed and what is not.

> **Self-signed, disclosed.** Windows binaries are **self-signed** with the project certificate. The release includes `MechKeys-code-signing.cer` and `SIGNING_STATUS.txt`; verify the SHA-256 checksum and the certificate thumbprint before running. SmartScreen may still warn. The certificate is not trusted by default.
>
> **No telemetry.** No account, no usage reporting, no typed characters.
>
> **Process names only.** Per-app auto-mute reads the foreground process name only; window titles are never read.
>
> **MIT, including the source.** The app is MIT licensed; bundled packs are ten MIT and one CC0, with attribution and license evidence next to each pack.

![Release path diagram: version tag, validation, packaging, checksums and signing, draft release](assets/diagrams/release-flow.svg)

*The release path. Tag → validate → package → verify → draft.*

A `v*` tag starts a draft-only release. The workflow refuses a tag that does not match `mechkeys/__init__.py`, builds both platforms, verifies every SHA-256 manifest, signs the Windows artifacts, and leaves the publish decision to a maintainer.

Compare `SHA256SUMS-<version>.txt` and `SIGNING_STATUS.txt` from the release before running. See [SECURITY.md](SECURITY.md) for the full policy and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for bundled software and pack notices.

## Architecture

Windows Raw Input and Linux evdev feed a key router. The router selects from the active pack; the PortAudio mixer renders up to 48 voices; output goes to the system default or a selected device.

<details>
<summary><strong>Detailed architecture</strong> — Raw Input · evdev · 48 voices</summary>

![Architecture diagram: Windows Raw Input and Linux evdev feed a key router, sound pack, 48-voice PortAudio mixer, and audio output](assets/diagrams/vertical-architecture.svg)

*Engine and capture. Keyboard only; no mouse in the worker.*

The Windows worker is keyboard-only and runs in a separate process, so the UI toolkit cannot take over Raw Input registration. It filters injected keys and restarts with backoff. If it cannot start, MechKeys falls back to the pynput hook. The router discards the character and keeps only the category.

</details>

## Support & resources

Start with the docs, then open an issue. The full reference continues below.

### Documentation

- [Install / autostart](#install--autostart) — shortcuts, repair, uninstall.
- [Linux](#linux) — evdev access, tray, packages.
- [Tray controls](#tray-controls) — every menu item, volume, profiles, pause.
- [Configuration](#configuration) — every config key and portable mode.
- [Sound packs](#sound-packs) — format, import, licensing.
- [CLI](#cli) — flags and the local control channel.
- [Troubleshooting](#troubleshooting) — no sound, no tray, hotkeys.
- [Limitations and privacy](#limitations-and-privacy) — what is not captured, and why.
- [Development](#development) — setup, tests, packaging.

### Project

- [Releases](https://github.com/sumanthrmalagar/MechKeys/releases) — Windows, Linux, checksums, signing status.
- [Security policy](SECURITY.md) — private vulnerability reporting and scope.
- [Third-party notices](THIRD_PARTY_NOTICES.md) — bundled software notices.
- [Pack notices](sounds/packs/THIRD_PARTY_NOTICES.md) — licenses and attribution for bundled packs.
- [Pack schema](PACK_SCHEMA.md) — manifest, samples, normalization.
- [License](LICENSE) — MIT, including the source.
- [Issues](https://github.com/sumanthrmalagar/MechKeys/issues) — bugs, ideas, diagnostics.
- [Contributing](#contributing) — tests, lint, type check, validation.
- [Credits](#credits) — project, pack, and software credits.

---

## Full reference

The sections below carry every configuration key, CLI flag, and troubleshooting step. The landing page is above; this is the manual.

## Install / autostart

`install.ps1` sets up a local virtual environment and shortcuts. Re-run it at
any time to repair an install or update dependencies:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

Useful switches:

```powershell
.\install.ps1 -Startup   # also start MechKeys when you log in
.\install.ps1 -Launch    # start it after installing
.\install.ps1 -SkipDoctor
```

The tray menu also has **Start with Windows** (Windows) or **Start at login**
(Linux). That creates/removes a Startup shortcut or XDG autostart entry; no
administrator rights are needed.

To remove the shortcuts (keeps your settings and logs):

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
```

Add `-RemoveData` to also delete `%APPDATA%\MechKeys` (config, icon and user
sound packs) and `%LOCALAPPDATA%\MechKeys` (logs). The application folder is
never deleted automatically.

The Windows installer (`MechKeys-*-Setup.exe`) removes its own program files
and shortcuts on uninstall but intentionally keeps `%APPDATA%\MechKeys` and
`%LOCALAPPDATA%\MechKeys`, so settings and user packs survive upgrades. Delete
those two folders manually for a full removal. When upgrading a portable ZIP,
extract into a clean folder (or delete the old `sounds\packs` first); the old
portable folder is not modified by the new build.

Requires **Python 3.10+** (3.12 recommended). The `.venv` folder is local and is
not committed to the repository. Dependencies: `pynput`, `sounddevice`, `numpy`,
`pystray`, `pillow`, `soundfile`, and `evdev` on Linux. Bundled third-party
software notices and license texts are in
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

### Linux

The Linux port uses **evdev** (`/dev/input/event*`) for global key capture, so it
works on both **X11 and Wayland**. The user running MechKeys must be allowed to
read input devices:

```bash
sudo usermod -aG input "$USER"
# log out and back in (or run: newgrp input)
```

Install dependencies (Debian/Ubuntu example):

```bash
sudo apt install python3 python3-venv python3-tk python3-dev build-essential \
  linux-libc-dev libportaudio2 libsndfile1 libevdev2 libx11-6 libxkbcommon0 \
  python3-gi libgirepository1.0-dev gir1.2-ayatanaappindicator3-0.1
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

PyInstaller must run on Linux; you cannot cross-compile the Linux build from
Windows. Run from source, or build packages on Linux:

```bash
.venv/bin/python main.py
.venv/bin/python main.py --doctor
.venv/bin/python main.py --settings

bash build-release.sh --deb          # tar.gz + .deb
bash build-release.sh --appimage     # also AppImage (needs appimagetool)
sudo apt install ./dist/MechKeys-*-amd64.deb
mechkeys
```

`build-release.sh` creates its own `.venv-linux` environment and runs the unit
tests before packaging. On a headless machine, install `xvfb`; the script
re-runs itself under `xvfb-run` when no display is available. GitHub Actions
builds the Linux packages on every push, and runs the unit tests, coverage gate,
`--validate`, Ruff and Mypy on Windows in `.github/workflows/windows.yml`.

Linux paths: config `~/.config/MechKeys/config.json`, packs
`~/.local/share/MechKeys/packs`, logs
`~/.local/state/MechKeys/logs`. Autostart uses
`~/.config/autostart/mechkeys.desktop`; the app menu entry uses
`~/.local/share/applications/mechkeys.desktop`.

The tray icon needs a desktop with AppIndicator/GTK support. On GNOME, install
an AppIndicator extension if tray icons are hidden. Flatpak/Snap sandboxes may
block `/dev/input`; the `.deb`, AppImage, or a source install is recommended
for system-wide capture.

---

## Tray controls

| What | How |
|---|---|
| Start silently | Double-click **`start-mechkeys.vbs`** |
| Start from a terminal | **`mechkeys.cmd`** (or `.venv\Scripts\pythonw.exe main.py`) |
| Mute / unmute | **Ctrl + Alt + F9**, or click the tray icon |
| Change volume | Tray icon → **Volume** → a configured step, **Custom: N%**, or **Increase/Decrease** |
| Toggle key-up sounds | Tray icon → **Key-up sounds** |
| Mouse click sounds | Tray icon → **Mouse click sounds** (opt-in) |
| Per-app auto-mute | Tray icon → **Auto-mute in selected apps** (configure names in Settings) |
| Profiles | Tray icon → **Profiles** → a saved profile, **Save current as...**, or **Next profile** |
| Pause temporarily | Tray icon → **Pause** → 15/30/60/120 minutes, **Until restart**, or **Resume now** |
| Settings window | Tray icon → **Settings...** (volume, categories, pack, device, hotkeys, schedule, startup) |
| Manage sound packs | Tray icon → **Manage sound packs...** (search, preview, import, edit, remove) |
| Change sound pack | Tray icon → **Sound pack** → Favorites / Recent / brand → pack |
| Random or favorite pack | Tray icon → **Sound pack** → **Random pack** / **Favorite current pack** |
| Preview a pack | Tray icon → **Sound pack** → **Preview current pack** |
| Pack creator / license / source | Tray icon → **Sound pack** → **Pack details...** |
| Import a pack | Tray icon → **Sound pack** → **Import pack (.zip)...** or **Import pack (folder)...** |
| Open the packs folder | Tray icon → **Sound pack** → **Open packs folder** |
| Exit | Tray icon → **Exit** |
| Open raw config | Tray icon → **Open config file** |
| Check for updates | Tray icon → **Check for updates...** (opens GitHub Releases) |
| Check audio | `mechkeys.cmd --doctor` |
| Play a test sound | `mechkeys.cmd --test-sound --volume 0.3` |

The app lives in the notification area (the tray). There is no taskbar window
and no console window when launched with `pythonw.exe` / the VBS launcher.

Starting it twice forwards the request to the running instance and opens its
settings window instead of launching a second tray icon. Commands such as
`mechkeys.cmd --toggle` or `--set-volume` are forwarded over the same local
channel.

---

## Configuration

Config file: **`%APPDATA%\MechKeys\config.json`** on Windows, or
**`~/.config/MechKeys/config.json`** on Linux.

```json
{
  "schema": 4,
  "enabled": true,
  "key_up": true,
  "volume": 0.8,
  "volume_steps": [20, 40, 60, 80, 100],
  "volume_step": 0.05,
  "random_pitch": 0.03,
  "min_interval_ms": 10,
  "hotkey": "ctrl+alt+f9",
  "action_hotkeys": {
    "volume_up": "ctrl+alt+up",
    "volume_down": "ctrl+alt+down"
  },
  "sound_pack": "cherry-mx-blue",
  "sounds_dir": "",
  "output_device": "",
  "favorite_packs": [],
  "recent_packs": [],
  "quiet_hours_enabled": false,
  "quiet_hours_start": "22:00",
  "quiet_hours_end": "07:00",
  "pause_until": "",
  "category_enabled": {},
  "category_gain": {},
  "key_up_volume": 1.0,
  "loudness_match": false,
  "stereo_variation": 0.0,
  "hold_repeat": false,
  "hold_repeat_ms": 60,
  "mouse_sounds": false,
  "per_app_mute_enabled": false,
  "per_app_mute": [],
  "windows_raw_input": true,
  "mic_mute_enabled": false,
  "trace_enabled": false,
  "profiles": {},
  "active_profile": "",
  "audio_exclusive": false,
  "audio_buffer": 512,
  "audio_sample_rate": 0,
  "input_allow": [],
  "input_exclude": []
}
```

| Key | Meaning |
|---|---|
| `enabled` | Sounds on/off. Also toggled by the tray item and hotkey. |
| `key_up` | Play key-release samples when the pack provides them (default `true`). |
| `volume` | Master volume, `0.0`–`1.0`. |
| `volume_steps` | Percent steps shown in the tray Volume menu (default `20, 40, 60, 80, 100`). |
| `volume_step` | Step used by the volume hotkeys and tray Increase/Decrease items (`0.01`–`0.25`). |
| `random_pitch` | Per-key pitch drift, `0.0`–`0.15` (0.03 = ±3 %). Use `0` for identical samples. |
| `min_interval_ms` | Minimum gap between sounds from the same key (default 10 ms). Different keys in a chord such as Ctrl+C are not throttled. Raise it if you see double hits. |
| `hotkey` | Global mute hotkey, e.g. `ctrl+alt+f9`, `ctrl+shift+f8`. Empty string disables it. |
| `action_hotkeys` | Extra global actions: `volume_up`, `volume_down`, `next_pack`, `previous_pack`, `next_profile`, `reload`, `pause`, `resume`. Each value uses the same syntax as `hotkey`. |
| `sound_pack` | Active bundled/user pack id, e.g. `cherry-mx-blue`. See `mechkeys.cmd --list-packs`. |
| `sounds_dir` | Custom pack folder. When set, it overrides `sound_pack`. Relative paths are relative to the app folder. |
| `output_device` | Optional audio output. Empty = automatic (WASAPI default, then system default) and follows default-device changes. Settings stores a stable `device name :: host API` selector (for example `"Speakers :: Windows WASAPI"`); a bare device name or legacy numeric index still works, so existing configs keep loading. Use `--doctor` to see names. |
| `schema` | Config format version. MechKeys writes `4` and migrates older files automatically. Writes are atomic and serialized with a lock file. |
| `favorite_packs` | Pack ids pinned at the top of the tray **Sound pack** menu. |
| `recent_packs` | Most recently used pack ids (newest first, capped at 8). |
| `quiet_hours_enabled` | Silence sounds during a daily window. |
| `quiet_hours_start` / `quiet_hours_end` | 24-hour `HH:MM` times. Overnight windows such as `22:00` → `07:00` are supported. |
| `pause_until` | Temporary pause deadline (ISO-8601, UTC). Managed by the tray **Pause** menu and `--pause`; empty means no pause. |
| `category_enabled` | Per-group on/off map: `regular`, `editing`, `modifiers`, `navigation`, `function`, `media`, `numpad`, `locks`. Missing groups default to on. |
| `category_gain` | Per-group gain multipliers from `0.0` to `2.0`; missing groups default to `1.0`. |
| `key_up_volume` | Key-release volume relative to key-down, `0.0`–`1.0`. |
| `loudness_match` | When true, apply one gated-RMS gain per pack so packs feel similarly loud while keeping internal dynamics. |
| `stereo_variation` | Subtle L/R gain difference per click, `0.0`–`1.0` (`0` = centered). |
| `hold_repeat` | Play a click for OS auto-repeat while a key is held (off by default). |
| `hold_repeat_ms` | Minimum interval between held-key repeat clicks, `20`–`1000` ms. |
| `mouse_sounds` | Opt-in mouse button/wheel sounds. Requires a pack with `mouse_*` samples or falls back to regular. |
| `per_app_mute_enabled` | Silence sounds while a listed process owns the foreground window. |
| `per_app_mute` | Process executable names (no paths or window titles needed), e.g. `["spotify", "discord"]`. |
| `windows_raw_input` | Windows only: use the keyboard Raw Input worker (recommended). Set false to return to the pynput hook. |
| `mic_mute_enabled` | Mute while another app is recording from a microphone; restores the user's own mute state after the call. |
| `trace_enabled` | Write an opt-in local latency trace for input, router and audio queue hops. |
| `profiles` | Named bundles of pack/volume/pitch/category settings. Managed from the tray, Settings, or CLI. |
| `active_profile` | Name of the profile most recently applied or saved (empty when none). |
| `audio_exclusive` | Windows only: request WASAPI exclusive mode; falls back to shared if the device refuses it. |
| `audio_buffer` | Stream block size in frames (`0` = automatic; default `512`). Lower is snappier but more CPU-sensitive. |
| `audio_sample_rate` | Requested stream rate (`0` = device default). Exclusive mode usually needs the device's native rate. |
| `input_allow` / `input_exclude` | Keyboard filters: case-insensitive path/name substrings. Exclusion wins. Linux uses evdev names/paths; Windows matches Raw Input device paths. |

The config file is watched while the app runs: changes are applied within a
second. The tray item **Reload config && sounds** also re-reads files in the
current sound folder. If the file contains invalid JSON or a value the parser
cannot handle, MechKeys uses defaults for that session, keeps the watcher alive,
and refuses to overwrite the file; fix the file and the watcher picks it up
automatically. An edit that races an in-app save is merged field by field; the
raw external file is copied to `config.json.external-<timestamp>.json` first, so
nothing is silently lost. To start over, delete the file while MechKeys is not
running so defaults are recreated at the next start.

### Portable mode

MechKeys can keep its config, user packs, cache, logs and control files next to
the app instead of under `%APPDATA%`/`%LOCALAPPDATA%`:

- create an empty `portable.txt` next to `main.py` or the packaged executable; or
- set `MECHKEYS_PORTABLE=1` to use `<app folder>\data`; or
- set `MECHKEYS_PORTABLE` to a folder path to use that folder.

No registry entries or installer changes are involved. Bundled packs still ship
with the app; user imports go to the portable data folder.

### Settings window

**Tray icon → Settings...** (or `mechkeys.cmd --settings` on Windows /
`mechkeys --settings` on Linux) provides a GUI for sound on/off, key-up sounds,
volume, pitch variation, minimum key gap, key-up volume, stereo variation,
hold-to-repeat clicks, loudness matching, category toggles/gains, quiet hours,
sound pack, output device, all global hotkeys, per-app auto-mute, mouse sounds,
profiles, and "start at login". Hotkey fields have a **Record...** button that
captures the chord instead of requiring you to type it. The **Sound pack**
tab shows each pack's creator, license, copyright, attribution requirements,
original source and license document, plus a **License verified** or
**UNOFFICIAL / UNVERIFIED** status badge. **Details...** opens the same
information in a standalone dialog,
and **Manage packs...** opens the Pack Manager.

The window is resizable and scrollable, is DPI-aware, and picks up the OS
light/dark theme when it opens. The **Advanced** tab shows hotkey conflict
hints, manages profiles and can reset all settings to defaults; the **Audio**
tab exposes WASAPI exclusive mode, buffer size, sample rate and the measured
stream latency; the **Sound** tab edits the tray volume steps, volume-hotkey
step, stereo variation and hold-to-repeat; the **Automation** tab configures
per-app auto-mute, microphone auto-mute and mouse sounds; the **Advanced** tab
also controls Windows Raw Input, keyboard device filters and latency tracing;
the **Health** tab shows device/stream statistics, underruns, pack warnings and
a live log tail.

### Profiles, auto-mute and mouse sounds

**Profiles** are named bundles of the sound pack, volume, pitch, key-up,
loudness, category and repeat settings. Save the current setup from
**tray icon → Profiles → Save current as...**, the Settings **Advanced** tab, or
`--save-profile NAME`; apply one from the tray, `--profile NAME`, or
`--next-profile`. Profiles live in `config.json` and never include device,
startup or hotkey bindings, so they travel cleanly between machines.

**Per-app auto-mute** silences sounds while a listed executable is in the
foreground. Matching uses process names only — `spotify`, `discord.exe` and
`C:\...\Zoom.exe` all work. MechKeys never reads window titles, document names
or typed text. Windows reads the foreground process directly; Linux uses
`xdotool` when it is installed and otherwise leaves the feature inactive.
Configure the list in **Settings → Automation** and toggle the feature from the
tray.

**Mouse sounds** are opt-in. When enabled, left/right/middle/side buttons and the
wheel play `mouse_left`, `mouse_right`, `mouse_middle`, `mouse_side`,
`mouse_wheel_up` and `mouse_wheel_down` samples, falling back to the regular
typing sound when a pack does not provide them. The category can be disabled or
attenuated under **Categories → Mouse buttons and wheel**.

**Hold-to-repeat clicks** are off by default because OS key repeat is a matter
of taste. Enable them in **Settings → Sound** and set the interval; a very
short interval sounds like a buzz.

### Windows input, microphone mute and tracing

On Windows, MechKeys starts a small **keyboard-only Raw Input worker** by
default. It runs in a separate process so the UI toolkit cannot take over the
Raw Input registration, filters software-injected keys (IME corrections,
`SendInput`, on-screen keyboards), and restarts automatically with backoff if
it exits. If the worker cannot start, MechKeys falls back to the pynput hook.
When that fallback also fails, the tray shows a warning and **Health** reports
the input backend as not running. Mouse input is not registered by this worker.

Keyboard allow/exclude lists are device-path substrings. Use
`mechkeys.cmd --list-inputs` to see the Raw Input paths, then set
`input_allow` / `input_exclude` in config or under **Settings → Advanced →
Windows keyboard input**. An empty allowlist captures every keyboard;
exclusion wins. The mute hotkey is detected before the device filter, so it
works from an excluded keyboard too. These filters require the Windows Raw
Input backend; the pynput fallback cannot identify devices and ignores them.

**Mute while another app is using the microphone** is available in
**Settings → Automation**. The mute is runtime-only: when the call ends, the
user's own mute state comes back exactly as it was. Windows uses Core Audio session state; Linux uses PulseAudio/PipeWire through
`pactl` with an ALSA fallback. Apps that capture through legacy MME may not
appear as an active Core Audio session, so the detector deliberately fails
safe (keeps playing) when it cannot tell.

**Latency tracing** is available in **Settings → Advanced**. It writes a local
trace log with `worker → router → audio queue` timings. The trace records
opaque event numbers and durations only; physical key names and typed text are
never written. The Health tab can open the trace log.

The hotkey needs at least one of Ctrl/Alt/Win (Shift alone is not enough).
The configured modifier set must match exactly: holding an extra modifier
(for example Shift) does not trigger the hotkey. Letters, digits, F1–F24 and
names like `space`/`enter`/`f9` are supported.
Function-key chords are the safest default because Ctrl+Alt+letter can act as
AltGr on Windows and insert a character into the focused app. Hotkeys are
matched by Windows virtual-key code, not just the typed character, so
Ctrl+Alt+M still works on layouts where its character changes — but prefer
Ctrl+Alt+F9. Avoid Win-based hotkeys: MechKeys does not suppress keys, so the
Start menu would also open.

### Output device

By default MechKeys uses the system default output: **WASAPI** on Windows, and
**PipeWire/PulseAudio/ALSA** on Linux. If the sound comes out of the wrong
speakers, list the devices:

```text
mechkeys.cmd --doctor      # Windows
mechkeys --doctor          # Linux
```

Then set `output_device` to the stable `name :: host API` selector shown by
**Settings → Audio**, or a unique part of the name, and wait a second for the
live reload. A legacy numeric index still works. The **About MechKeys** dialog
shows the currently active device.

### Sound packs

Release builds ship **eleven** bundled packs and can import native, community V2, or
best-effort V1 packs. Pick a pack from **tray icon → Sound pack → Favorites /
Recent / brand → pack**, or open **Manage sound packs...** to search, preview,
import (ZIP or folder), create a new pack, edit metadata/gain and remove user
packs. The active pack is marked with a check; **Random pack** and **Favorite
current pack** are in the same menu. **Pack details...** shows the creator,
license, attribution requirements, copyright and links to the original source
and license document.

Community V2 and V1 folders dropped directly into the user packs folder are
converted once into a cache under the MechKeys data directory and then appear
like normal packs; the source folder is never modified. Pack Manager shows the
original folder for converted packs. Native packs may use WAV, FLAC, OGG/Opus or
MP3 audio; compressed files are converted to 16-bit WAV on import, and the
runtime also decodes them through `libsndfile` if they appear later.

| Brand | Packs |
|---|---|
| Alps | SKCM Blue |
| AULA | F75 Max (CC0) |
| Cherry | MX Blue, MX Brown |
| Gateron | Ink Red, Turquoise Tealios |
| GravaStar | V75 |
| IBM | Buckling Spring |
| Kailh | Box Navy |
| NovelKeys | Cream |
| Topre | Purple Hybrid |

#### Sound packs and licensing

Release builds include the eleven packs listed in
`sounds/RELEASE_PACKS.txt`: ten under the MIT license and one (`aula-f75-max`)
under CC0 1.0. The pack details window shows the creator, source, license
document, attribution and copyright. MechKeys did not record these packs. The
upstream publisher asserts the recording rights. The three Shreyas packs and
two community V2 packs (`aula-f75-max`, `gravastar-v75`) are byte-identical to
a fresh conversion of the exact upstream files; the six tplai packs are
community V2 timing extracts whose derivation was checked against the upstream
audio. See
`AUDIO_LICENSE_AUDIT.md` for the evidence and
`sounds/packs/THIRD_PARTY_NOTICES.md` for the notices.

Five local community V2 imports (`keychron-q3-blue-x`, `wob-rainy-75-pro`,
`wuque-ikki68-aurora`, `hyperx-alloy-cherry-mx-blue`,
`iqunix-q66-holy-panda`) had a **Personal use only** license. Their audio was
**deleted from the project** and is not in the working tree, Git tree, or any
release artifact. Their credits, source pages and archive hashes are retained
for audit purposes in `sounds/UNVERIFIED_PACKS.md`. Do not restore or
redistribute that audio without a new license. MechKeys' MIT license does not
grant rights to it.

Supports the Mechvibes V2/V1 community pack format. Mechvibes is a third-party
project; MechKeys is not affiliated with or endorsed by it.

MechKeys is not affiliated with or endorsed by any keyboard/switch
manufacturer; brand names only describe the recorded switches.

Packs can use:

- Per-key sample files (`KeyA.wav`, `Space.wav`, `ShiftLeft.wav`, …). MechKeys
  routes each physical key to its own sample when the pack provides one, then
  falls back to the category, `default`, and `regular` pools.
- Category samples (`regular`, `space`, `enter`, `backspace`, `tab`, `shift`,
  `ctrl`, `alt`, `win`, `esc`, `arrow`, `nav`, `lock`, `function`,
  `print_screen`, `pause`, `menu`, `media`, `delete`, `numpad`)
- Optional mouse samples (`mouse_left`, `mouse_right`, `mouse_middle`,
  `mouse_side`, `mouse_wheel_up`, `mouse_wheel_down`) for the opt-in mouse mode
- Multiple variations per key/category (one is chosen at random)
- Optional key-up/release samples. Toggle them with **Key-up sounds** in the
  tray or settings; packs without release audio simply stay silent on key-up.
- Pack-level, loudness-matched or per-sample normalization (`normalize`: `pack`, `loudness`, `peak`, `none`)

List packs from a terminal:

```text
mechkeys.cmd --list-packs
mechkeys.cmd --set-pack cherry-mx-blue
mechkeys.cmd --preview-pack cherry-mx-blue
mechkeys.cmd --import-pack C:\Downloads\my-pack.zip --yes
mechkeys.cmd --import-pack D:\Downloads\my-pack-folder --yes
mechkeys.cmd --validate
mechkeys.cmd --validate-pack C:\Downloads\my-pack.zip --json
```

`--set-pack` saves the choice; a running tray app applies it within a second.
`--pack` uses a pack for one run only (also works with `--test-sound`).
`--import-pack` accepts a ZIP or a folder and installs it; add `--set-active` to
select it immediately, `--replace` to overwrite an existing pack id, and
`--license` / `--source` / `--name` to fill in missing metadata. Re-importing
identical content is detected by SHA-256 and reported before replacing.
`--create-pack DIR --name "My Pack"` scaffolds a `pack.json` and README for a
new user pack. `--validate` checks config, hotkeys and packs; `--validate-pack`
inspects a source without installing it.

User packs live in `%APPDATA%\MechKeys\packs` on Windows or
`~/.local/share/MechKeys/packs` on Linux. Use **Sound pack → Import pack
(.zip)...** or **Import pack (folder)...**, **Manage sound packs... → Import
ZIP... / Import folder...**, or drop a pack folder in and choose **Reload sound
packs**. Removing a user pack moves its folder to
`<data>/trash/packs`; **Trash...** in the Pack Manager opens that folder so a
pack can be restored by moving it back into the user packs folder. Bundled
packs are read-only.

Supported imports:

- Native MechKeys/thock packs: WAV, FLAC, OGG/Opus or MP3 files plus
  `pack.json` or `config.json`. Compressed audio is converted to WAV on import
  and manifest paths are rewritten.
- Community V2 ZIPs and folders: `config.json` plus OGG, WAV, MP3, FLAC or Opus
  audio. MechKeys converts the timing slices to WAV once at import, so playback
  stays fast and the original config is kept as `mechvibes-config.json`
  (compatibility filename).
- Community V1 ZIPs and folders: converted on a best-effort basis from the
  legacy `defines`/`sound` config. Check the result; re-saving in a
  V2-compatible editor is recommended.

Every import path - including a folder dropped into the user packs folder -
enforces the same limits: at most 400 files, 32 MB per file, 128 MB total, a
1 MB manifest, and no symlinks, Windows reparse points, or `:` path components.
A folder that exceeds a limit is skipped with a warning instead of stalling the
scan.

Imported packs appear under the **Imported** group in the Sound pack menu.
Imports are local only. MechKeys does not download anything; use **Browse
online packs** to open a community sound-pack library in your browser and download a ZIP
yourself. Check the pack's license before sharing it; packs marked **Personal
use** or **Custom** should not be redistributed.

`config.sounds_dir` still works and overrides `sound_pack` when set. Selecting a
pack from the tray clears `sounds_dir`.

---

## What makes which sound

| Key | Sound |
|---|---|
| Letters, digits, punctuation, and shortcuts such as Ctrl+C / Ctrl+V | A random sample from the pack's regular pool, with small pitch/gain variation |
| Space | `Space` / `space` sample |
| Enter | `Enter` / `enter` sample |
| Backspace / Delete | `Backspace` / `delete` sample; Delete falls back to Backspace |
| Tab | `Tab` / `tab` sample |
| Shift | `ShiftLeft` / `ShiftRight` / `shift` sample |
| Ctrl / Alt / Win | `Control*` / `Alt*` / `Meta*` sample, otherwise a regular sample |
| Arrows | `Arrow*` / `arrow` sample, otherwise a regular sample |
| Home / End / Page Up / Page Down / Insert | `nav` sample, otherwise a regular sample |
| Esc | `Escape` / `esc` sample, otherwise a regular sample |
| F1–F24 | `F1`–`F24` / `function` sample, otherwise a regular sample |
| Caps Lock / Num Lock / Scroll Lock | `lock` sample, otherwise a regular sample |
| Print Screen / Pause / Menu | corresponding sample, otherwise a regular sample |
| Media and browser keys | `media` sample, otherwise a regular sample |
| Mouse buttons / wheel (opt-in) | `mouse_*` sample, otherwise a regular sample |

Shortcuts click for every physical key: Ctrl+C plays the Ctrl sample and a
regular sample, and Shift+letter plays the Shift sample plus the letter.
Holding a key down plays one click by default; Windows auto-repeat events are
ignored. Enable **Repeat the click while a key is held down** if you want a
click per OS repeat. The mute hotkey's own key is intentionally silent (its
modifier keys still click).

Most bundled packs use **pack-level normalization**: one gain is applied to the
whole pack so relative key loudness (Space/Backspace versus Tab/Enter) is
preserved. Every sound is played through a 48-voice mixer; fast typing
overlaps naturally instead of cutting the previous click off. On Windows the
output is float32 WASAPI shared mode by default, typically around 20–30 ms
depending on the device and driver. The Audio tab can request exclusive mode,
a custom buffer size, and a stream sample rate. On Linux the same engine uses
the PipeWire/PulseAudio/ALSA default through PortAudio.

### Custom sound packs

A pack is a folder in `%APPDATA%\MechKeys\packs` on Windows or
`~/.local/share/MechKeys/packs` on Linux (or the bundled `sounds/packs`)
containing audio files (WAV, FLAC, OGG/Opus or MP3). The simplest pack is a
flat folder with W3C-style names:

```text
my-pack/
├── KeyA.wav
├── KeyB.wav
├── Space.wav
├── Enter.wav
├── Backspace.wav
├── ShiftLeft.wav
└── ...
```

If a key/category file is missing, MechKeys falls back to `regular`, then
`default`. Legacy names still work:

- `a.wav` … `f.wav` — regular-key variations.
- `space.wav`, `enter.wav`, `backspace.wav`, `tab.wav`, `shift.wav` — specials.
- Optional: `ctrl.wav`, `alt.wav`, `win.wav`, `arrow.wav`, `nav.wav`,
  `esc.wav`, `function.wav`, `lock.wav`, `print_screen.wav`, `pause.wav`,
  `menu.wav`, `media.wav`, `delete.wav`, `numpad.wav`.

The complete manifest reference is in [`PACK_SCHEMA.md`](PACK_SCHEMA.md). For
metadata, previews, and license/attribution, add a `pack.json`:

```json
{
  "schema": 1,
  "id": "my-pack",
  "name": "My Pack",
  "brand": "Custom",
  "switch": "My switch",
  "type": "tactile",
  "description": "Short description.",
  "author": "Your Name",
  "license": "CC0-1.0",
  "source": "https://example.com/my-pack",
  "version": "1.0.0",
  "normalize": "pack",
  "gain": 1.0,
  "pitch_variation": 0.03,
  "sounds": {
    "regular": ["KeyA.wav", "KeyB.wav"],
    "space": ["Space.wav"],
    "enter": ["Enter.wav"],
    "backspace": ["Backspace.wav"],
    "shift": ["ShiftLeft.wav"]
  }
}
```

- `sounds` is optional; filenames are inferred if it is absent.
- `normalize`: `pack` (one gain for the whole pack), `loudness` (one gated-RMS
  gain for the pack), `peak` (per sample), or `none`.
- `gain`: per-pack volume multiplier, applied after loudness matching so the
  Pack Manager trim remains audible.
- `pitch_variation`: overrides the global random pitch for this pack.
- Multiple files in a list are random variations.
- PCM or float WAV, FLAC, OGG/Opus or MP3, any sample rate, mono or
  multi-channel. Files longer than 2 seconds are truncated; files are
  resampled to the output device rate. WAV uses a fast built-in decoder;
  compressed formats go through `libsndfile`.

Thock-style `config.json` packs (`metadata`, `license`, `sounds` with
`down`/`up`) are also supported. Community V2 ZIPs are converted by **Import
pack (.zip)...**; V2 folders dropped into the user packs folder are converted
automatically into a cache. V1 packs are converted on a best-effort basis; check
the imported samples.

The tray item **Open sounds folder** opens the active pack. **Sound pack →
Open packs folder** opens the user pack folder.

---

## CLI

Run through `mechkeys.cmd` on Windows, or `mechkeys` on Linux (same flags):

```text
mechkeys.cmd                     # start the tray app
mechkeys.cmd --doctor            # devices, config, active pack, sound-bank report
mechkeys.cmd --settings          # open the settings window
mechkeys.cmd --list-packs        # list bundled and user packs (marks unverified)
mechkeys.cmd --pack-info         # active pack: creator, license, attribution, source
mechkeys.cmd --pack-info gateron-ink-red
mechkeys.cmd --set-pack cherry-mx-blue
mechkeys.cmd --random-pack
mechkeys.cmd --next-pack
mechkeys.cmd --prev-pack
mechkeys.cmd --favorite [pack-id]
mechkeys.cmd --list-profiles
mechkeys.cmd --save-profile Work
mechkeys.cmd --profile Work
mechkeys.cmd --next-profile
mechkeys.cmd --delete-profile Work
mechkeys.cmd --create-pack D:\Packs\my-pack --name "My Pack" --author "You" --license CC0-1.0
mechkeys.cmd --benchmark 3
mechkeys.cmd --check-updates
mechkeys.cmd --pack cherry-mx-blue
mechkeys.cmd --preview-pack cherry-mx-blue
mechkeys.cmd --import-pack C:\Downloads\my-pack.zip --yes
mechkeys.cmd --import-pack D:\Downloads\my-pack-folder --yes --set-active
mechkeys.cmd --validate
mechkeys.cmd --validate-pack C:\Downloads\my-pack.zip --json
mechkeys.cmd --list-inputs     # Linux evdev or Windows Raw Input keyboard paths
mechkeys.cmd --test-sound        # play 3 test hits and exit
mechkeys.cmd --test-sound --pack cherry-mx-blue --sample space --key Space --volume 0.3
mechkeys.cmd --manage-packs     # open the Pack Manager
mechkeys.cmd --status           # running state, volume, pack and device
mechkeys.cmd --status --json    # machine-readable status
mechkeys.cmd --toggle           # toggle sounds in the running app
mechkeys.cmd --mute / --unmute
mechkeys.cmd --set-volume 0.55
mechkeys.cmd --pause 30         # pause for 30 minutes (0 resumes)
mechkeys.cmd --resume
mechkeys.cmd --reset-config --yes   # writes config.json.bak first
mechkeys.cmd --export-diagnostics [bundle.zip]
mechkeys.cmd --install-startup   # start at login
mechkeys.cmd --uninstall-startup
mechkeys.cmd --install-shortcut  # application menu shortcut
mechkeys.cmd --uninstall-shortcut
mechkeys.cmd --write-icon
mechkeys.cmd --debug             # verbose log (also --debug with the app)
mechkeys.cmd --version
```

`--status`, `--toggle`, `--mute`, `--set-volume`, `--pause`, `--resume`,
`--random-pack`, `--next-pack`, `--prev-pack`, `--favorite`, `--profile`,
`--save-profile`, `--delete-profile` and `--next-profile` use a per-user
command-file channel in `%LOCALAPPDATA%\MechKeys\control`
(or the Linux state directory). It is local-only and does not open a network
port. When the tray app is not running, the config-changing commands fall back
to editing `config.json`.

Logs: **`%LOCALAPPDATA%\MechKeys\logs\mechkeys.log`** on Windows or
**`~/.local/state/MechKeys/logs/mechkeys.log`** on Linux (rotated at 1 MB).
Logs never contain typed characters or physical key names. Debug mode logs the
sound category only (for example `regular` or `space`). On startup MechKeys
removes key identities from logs written by older builds and deletes legacy
trace files that recorded key names.

On Linux, use the built `mechkeys` wrapper or `MechKeys` binary instead of
`mechkeys.cmd`, for example `mechkeys --doctor`.

---

## Troubleshooting

**No sound**
1. `mechkeys.cmd --doctor` — check the device, sample rate, active pack and sound bank.
2. Check the tray icon is not muted (red slash) and Windows isn't muted.
3. Is `volume` above zero? Did you type into an elevated app? (See limitations.)
4. Try another pack from **Sound pack**, or `mechkeys.cmd --preview-pack cherry-mx-blue`.
5. Try `mechkeys.cmd --test-sound --volume 0.4`.
6. If the default device is wrong, set `output_device` (above).

**No tray icon** — it may be in the notification-area overflow (the `^`
chevron). Windows may also hide new icons by default.

**Hotkey does nothing** — another app may own the chord. Change `hotkey` (for
example `ctrl+alt+shift+f8`) and wait for the reload. Invalid hotkeys are logged
and disable the hotkey while keeping the tray controls working.

**The app won't start** — run `mechkeys.cmd --doctor` (Windows) or
`mechkeys --doctor` (Linux) in a terminal to see the error, or read the log. If
a stale copy is running, exit it from the tray.

**A pack is missing or won't load** — run `--list-packs`. User packs live in
`%APPDATA%\MechKeys\packs` on Windows or `~/.local/share/MechKeys/packs` on
Linux; use **Sound pack → Reload sound packs** after adding one. Check the log
for the exact error. Native packs must contain supported audio files plus an
optional `pack.json`/`config.json`. **Trash...** in the Pack Manager opens
removed packs so one can be moved back.

**Sharing diagnostics** — `--export-diagnostics` writes a ZIP for bug reports.
It contains no audio, trace files, typed text or physical key names. Home paths
and the OS username are redacted automatically, and legacy log lines with key
names are sanitised before export. Device names, per-app mute names, pack names
and profile names may remain. Review the bundle before posting it publicly.

**Linux: no keyboard sounds** — check `mechkeys --doctor` for the input-device
line. Add your user to the `input` group, then log out and back in:
`sudo usermod -aG input $USER`.

**Import fails** — import a `.zip` or a pack folder containing a native audio
pack or a community V2 pack; V1 packs must be re-saved in a V2-compatible editor.
Unsafe paths, symlinks, executables, oversized files and unknown file types are
rejected. If the license is missing, use `--license MIT` (or the correct
license) or edit `pack.json` after import.

**Moved the folder?** — Startup and application shortcuts point to the old
path. Re-run `install.ps1` on Windows, or toggle **Start at login** again on
Linux.

---

## Limitations and privacy

- **Windows and Linux** are supported. macOS is not.
- **Per-app auto-mute on Linux** depends on `xdotool` and X11/XWayland; many
  Wayland compositors do not expose the foreground client's PID, so the feature
  simply stays inactive there. Windows is the primary target.
- **Linux input access:** the Linux backend reads `/dev/input/event*` through
  `evdev`, which is what makes Wayland work. The user must be in the `input`
  group, which grants read access to keyboard devices. MechKeys classifies each
  event and discards the character; it never logs typed text. Flatpak/Snap
  sandboxes may block `/dev/input`, so the `.deb`, AppImage, or source install
  is recommended.
- **Linux tray:** the tray icon needs AppIndicator/GTK support. GNOME may hide
  it until an AppIndicator extension is installed.
- **Elevated windows (Windows):** Windows prevents a normal-integrity keyboard
  hook from receiving input aimed at administrator/elevated windows (Task
  Manager, an elevated terminal, etc.). Run MechKeys elevated if you really
  need that; normally it is unnecessary.
- **Injected keys (Windows):** the Raw Input worker deliberately ignores events
  with no physical device handle, including IME corrections and `SendInput`.
  Set `windows_raw_input` to false to return to the pynput hook if you need
  those events.
- **Raw Input device selection (Windows):** allow/exclude matching is by Raw
  Input device path, not by a friendly marketing name. Use `--list-inputs` to
  copy a unique substring.
- **Secure desktop (Windows):** UAC prompts and the lock screen are not captured.
- **Key suppression:** MechKeys never blocks or modifies keystrokes; it only
  listens and plays audio.
- **Privacy:** the app itself has no network code. **Browse online packs**
  simply opens a community sound-pack library in your browser; MechKeys does not
  send anything. Pack imports are local ZIP conversions; nothing is uploaded.
  CLI control uses local command files in the per-user data directory, not a
  network port.
  The hook classifies a key into a sound category (regular, modifier,
  navigation, function, media, etc.) and discards the character. Logs and
  diagnostics record only those categories, never key names or typed text.
  **Per-app auto-mute** compares the foreground executable name against the
  list you provide; it never reads window titles, document names or keystrokes.
  **Mouse sounds** only observe button/wheel presses and are off by default.
  **Latency tracing** is off by default, opt-in and local. It writes opaque
  event numbers and timings only; it never records key names or typed text.
  Trace files are not included in diagnostic bundles.
  The update action opens GitHub in your browser; MechKeys has no background
  network code.
- Antivirus/anti-cheat software may flag any global keyboard hook. The full
  source is on [GitHub](https://github.com/sumanthrmalagar/MechKeys), plain
  Python, and easy to audit.
- **Security reports:** see [`SECURITY.md`](SECURITY.md) for private
  vulnerability reporting and scope.
- The Windows keyboard path is a keyboard-only Raw Input worker process. If the
  worker cannot start, MechKeys falls back to the user-mode
  `WH_KEYBOARD_LL` hook. Neither path bypasses elevated-window or secure-desktop
  restrictions. Linux reads kernel `evdev` events.
- The tray app must be running. Use **Start with Windows** / **Start at login**
  so it is always there.

---

## Development

Set up a checkout:

```powershell
git clone https://github.com/sumanthrmalagar/MechKeys.git
cd MechKeys
powershell -ExecutionPolicy Bypass -File .\install.ps1 -SkipDoctor
```

On Linux:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

For release builds, install the packaging tools (PyInstaller) once:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

Run the tests and helpers:

```powershell
# unit tests (no audio device needed)
.venv\Scripts\python.exe -m unittest discover -s tests -v

# lint, type check, config/pack validation
.venv\Scripts\python.exe -m ruff check mechkeys tests
.venv\Scripts\python.exe -m mypy
.venv\Scripts\python.exe main.py --validate

# coverage gate (UI windows are excluded; needs requirements-dev.txt)
.venv\Scripts\python.exe -m coverage run --source=mechkeys -m unittest discover -s tests
.venv\Scripts\python.exe -m coverage report

# manual audio benchmark: pack load + pitch-shift timing
.venv\Scripts\python.exe tests\bench_audio.py

# built-in benchmark: decoded-bank cost plus a short live stream check
.venv\Scripts\python.exe main.py --benchmark 3

# live test: creates its own focused test window, types into it, restores focus
.venv\Scripts\python.exe tests\live_test.py

# tray-app test helper (types into a forced-focus test window)
.venv\Scripts\python.exe tests\inject_keys.py
```

On Linux, replace `.venv\Scripts\python.exe` with `.venv/bin/python`.

Build release packages:

```powershell
# Windows: tests, exe, portable ZIP and installer (Inno Setup 6 optional)
powershell -ExecutionPolicy Bypass -File .\build-release.ps1
# dist\MechKeys-<version>-onedir-win64.zip
# dist\MechKeys-<version>-Setup.exe

# standalone single-file exe (sounds embedded)
powershell -ExecutionPolicy Bypass -File .\build-release.ps1 -Mode onefile

# optional Authenticode signing (signtool.exe on PATH)
# Preferred: a certificate already installed in Cert:\CurrentUser\My
$env:MECHKEYS_SIGN_THUMBPRINT = "ABCDEF..."
# Or let the script import a PFX into the user store for this build only.
# The PFX password is never placed on the signtool command line.
$env:MECHKEYS_SIGN_CERT = "C:\path\to\cert.pfx"
$env:MECHKEYS_SIGN_PASSWORD = "..."
powershell -ExecutionPolicy Bypass -File .\build-release.ps1 -Sign
```

```bash
# Linux: tests, tar.gz and .deb (must run on Linux)
bash build-release.sh --deb
# dist/MechKeys-<version>-linux-x86_64.tar.gz (or the host architecture)
# dist/MechKeys-<version>-amd64.deb (or the host architecture)
```

Layout:

```
main.py                 launcher
install.ps1             Windows source install
uninstall.ps1           shortcut removal (optional app-data removal)
build-release.ps1       Windows release build
build-release.sh        Linux release build
config.example.json     default configuration
mechkeys/app.py         tray app, config watcher, CLI, diagnostics
mechkeys/audio.py       audio loader + normalization/cache + WASAPI mixer
mechkeys/packs.py       pack discovery, manifests, metadata, scan cache
mechkeys/importer.py    secure ZIP/folder import + V2/V1/compressed conversion
mechkeys/pack_manager.py Pack Manager window (search/edit/remove/import)
mechkeys/about_ui.py    About window, stats and diagnostics export
mechkeys/pack_ui.py     shared Tk themes (light/dark) and provenance widgets
mechkeys/profiles.py    named setting profiles
mechkeys/apps.py        foreground process matching for per-app auto-mute
mechkeys/mouse.py       opt-in Windows/Linux mouse button and wheel sounds
mechkeys/windows_input.py Windows Raw Input worker, filters and fallback
mechkeys/mic_activity.py microphone-in-use mute watcher
mechkeys/tracing.py     opt-in per-hop latency tracing
mechkeys/pack_creator.py new-pack scaffold and validator helpers
mechkeys/benchmark.py   offline pack/audio and live stream benchmarks
mechkeys/windows_input.py Windows Raw Input worker, filters and pynput fallback
mechkeys/hook.py        pynput keyboard fallback, per-key names, hotkeys
mechkeys/linux_hook.py  Linux evdev backend (X11 + Wayland)
mechkeys/categories.py  key categories, groups and hotkey action names
mechkeys/schedule.py    pause timers and quiet-hours helpers
mechkeys/control.py     local command-file channel for the CLI
mechkeys/diagnostics.py diagnostic bundle export
mechkeys/config.py      validated JSON settings
mechkeys/settings_ui.py settings window and pack provenance dialogs
mechkeys/icon.py        generated on/off tray icons
mechkeys/startup.py     Startup / Start Menu shortcuts
mechkeys/utils.py       paths, logging, message boxes, single instance
sounds/packs/           eleven released sound packs + third-party notices
sounds/packs-unverified/ deleted Personal use imports (ignored; guard path)
PACK_SCHEMA.md          pack.json/config.json field reference
tests/                  unit + live tests + manual audio benchmark
.github/workflows/      CI builds (Linux and Windows)
```

---

## Credits

- Original VS Code extension: [jayesh-cmd/mechanical-keyboard-vsc](https://github.com/jayesh-cmd/mechanical-keyboard-vsc),
  MIT (Copyright (c) 2024).
- Cherry and Topre packs: [Shreyas0047/linux-mech-keys](https://github.com/Shreyas0047/linux-mech-keys),
  MIT (Copyright (c) 2026 Shreyas).
- Gateron, Kailh, NovelKeys, IBM and Alps packs:
  [tplai/kbsim](https://github.com/tplai/kbsim), MIT (Copyright Thomas Lai).
- AULA F75 Max: SL4RZX (samuel quiceno), CC0 1.0.
  https://mechvibes.com/sound-packs/aula-f75-max-leobog-reaper-switch-2
- GravaStar V75: pack by Chris Brodie, recording by Ploszy, MIT.
  https://mechvibes.com/sound-packs/gravastar-v75-ploszy-asmr-rip
- Removed local community V2 imports (credits only; audio deleted, **Personal
  use only**): Keychron Q3 Blue X (bluecxmbo), WOB Rainy 75 PRO (Laika/Raika),
  Wuque Ikki68 Aurora (Deleted User), HyperX Alloy Cherry MX Blue (AACON;
  original author shnaizel9) and IQUNIX Q66 Holy Panda (luv.sora). See
  `sounds/UNVERIFIED_PACKS.md`.
- See `sounds/packs/THIRD_PARTY_NOTICES.md` for the full list and licenses.
- Built with `pynput`, `sounddevice`/PortAudio, NumPy, pystray, Pillow and
  `soundfile`/libsndfile. Their software notices and license texts are in
  `THIRD_PARTY_NOTICES.md`.

---

## Contributing

Issues and pull requests are welcome at
[sumanthrmalagar/MechKeys](https://github.com/sumanthrmalagar/MechKeys/issues).
Run the unit tests, Ruff, Mypy, and `--validate` before opening a pull request;
the commands are in [Development](#development).

Keep changes focused, and update `sounds/packs/THIRD_PARTY_NOTICES.md` if you add
or change a bundled sound pack, or `THIRD_PARTY_NOTICES.md` if you add or change
a software dependency. Security reports go through [SECURITY.md](SECURITY.md),
not the public issue tracker.

---

## License

MechKeys itself is MIT licensed, including the source; see [`LICENSE`](LICENSE).
Bundled sound packs are third-party works with their own licenses and attribution
requirements: ten MIT and one CC0. See
[`sounds/packs/THIRD_PARTY_NOTICES.md`](sounds/packs/THIRD_PARTY_NOTICES.md)
before redistributing any audio. MechKeys' MIT license does not grant rights to
third-party audio.

MechKeys is not affiliated with or endorsed by any keyboard or switch
manufacturer. Brand names describe the recorded switches.

*MechKeys 1.7.1 · MIT · Windows & Linux.*
