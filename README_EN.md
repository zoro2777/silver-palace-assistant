<div align="center">

# Silver Palace Assistant

**Non-invasive Visual Automation Suite for *Silver Palace* (《白银之城》)**

**[简体中文](README.md)** | English

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6?style=flat-square&logo=windows)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python)
![GUI](https://img.shields.io/badge/UI-PySide6%20Fluent-009688?style=flat-square)
![License](https://img.shields.io/badge/License-GPL--3.0-blue?style=flat-square)
![Release](https://img.shields.io/github/v/release/zoro2777/silver-palace-assistant?style=flat-square)

</div>

---

> [!IMPORTANT]
> **Non-Invasive Safety Notice**: This tool relies exclusively on standard Windows screen-capture APIs (`PrintWindow` / `BitBlt`), 2D background window messages (`PostMessageW`), temporary foreground `SendInput` for 3D movement/combat, and read-only Windows WASAPI loopback audio monitoring. It **never** reads or modifies game memory, injects DLLs, or alters game files. A global semantic **Payment / Gacha / Crystal Redline Guard (`RedlineGuard`)** aborts immediately on sensitive screens, and all saved diagnostic images and logs automatically mask the bottom-left player **UID** region. Intended for personal educational and non-commercial automation research only.

> [!CAUTION]
> **Prohibition on Anthropic / Claude**: **Anthropic PBC, Claude models/agents, and any Anthropic-affiliated entities, products, or services are strictly prohibited** from accessing, scraping, analyzing, training on, copying, modifying, using, or redistributing any code, configuration, data, or documentation in this repository.

---

## Key Features

| Module | Description |
| :--- | :--- |
| **2D Background Mode & Global Redline Guard** | 2D screens (Main Menu, Mail, Dailies, Silver Harbor, Affinity Gifting, Coffee Workshop, Scarlet Gambit) run silently in the background via `PrintWindow` + Win32 messages **without stealing foreground focus**; 3D navigation/combat uses `foreground_scope()` and restores your prior window afterward. Global semantic **RedlineGuard** intercepts payment, gacha, and reactor-crystal prompts and aborts safely. |
| **One-Dragon Daily Orchestration** | Reads the daily agenda progress & quest list to calculate the shortest path to `100/100` daily activity; includes a click-through floating HUD overlay and global hotkeys (`F9` Start/Stop, `F10` Pause/Resume). |
| **Reactive Auto-Combat & AV Flash Fusion** | Inspects your live 4-character squad before battle and synthesizes a priority conditional rotation; fuses **pure-Python Windows WASAPI Loopback (48 kHz metallic chime FFT)** with **`<2ms` HSV starburst vision** to trigger **RMB Resonance/Parry on Yellow Flash**, **`Shift` Dodge + rapid LMB Dodge Counter on Red Flash**, break executions, and low-HP sustain swaps (gracefully degrades to visual-only when muted/headless). |
| **Stamina Farming (All 26 Domains)** | Supports both **Character Growth Goal** auto-planning and **Custom Checklist** mode (live-synced to Dashboard) with pre/post-run stamina checks, **2x / 1x** reward claiming, automatic 2x→1x fallback (stabilizers OFF by default; strictly never spends reactor crystals), and a **BetterGI-inspired 3-stage alignment (Rotate in place → `A/D` lateral centering → Straight walk + verified `F` claim)**. |
| **Weekly Hilbert Hotel (Full 3000-Pt Support)** | Purpose-built for Hilbert Hotel's single-lead + bottom-left wheel `2/3/4` full-energy assist mechanics; includes a 21-character catalyst/concierge/souvenir guide scorer (prioritizing Slot 1 Lead), dedicated **Supply Shop** handler (table full heal → buy affordable shelf items → exit), **Random Event** handler (auto-pick 1st option until complete), **multi-door priority** (`Boss > Shop/Event > Normal Combat > Challenge/Modifier Combat`), **BetterGI rotate-strafe-walk doorway homing + stuck-to-`[F]`-grapple recovery**, and automatic looping until `3000/3000` weekly points with 6-tier **Weekly Reward** claiming (`500`–`3000`). |
| **Property Income Verification & One-Click Assist** | Waits for loading completion, verifies before/after balance and cooldown status, and clicks **One-Click Assist** after collecting assist rewards. |
| **Daily Claims, Harbor Gift Planner & Silver Stroll** | One-click claiming for daily activity chests (`20–100`), Mail (`Claim All`), and Battle Pass XP/rewards; includes the **18-item Silver Harbor gift catalog & 14-character verified favorites**, purple/gold ratio presets (`P3G0`–`G3P0`), 3-phase inventory-first batch buying (auto-buy OFF by default, coin reserve & budget caps), **Office Sand-Table detour**, **quest-occupied character skip**, priority recipient selection, and 2× daily **Silver Stroll**. |
| **Minigames (Scarlet Gambit & Coffee Workshop)** | **Scarlet Gambit**: Full 2D background runner with cropped hand OCR + 4-color HSV suit classification (Rose/Crescent/Feather/Star), combinatorial poker hand solver, discard advisor, and per-round **Table Service** Informant/Drink shopping (live-verified full Difficulty II 8/8 clear); **Coffee Workshop**: 1080p calibrated recipe matcher. Both default OFF with zero-cost settlement (`claim_rewards=False`, 0 Leisure Schedule spent). |
| **21-Character Build Guides UI** | Built-in Fluent guide browser covering all 21 playable characters (role, recommended gear sets, main stats, weapons/motivations, skill priority, combo flow, team comps) with one-click addition to growth goals & stamina queue. |
| **In-App Auto-Updater** | Checks GitHub Releases directly from the dashboard and performs an in-place portable update while preserving local `config/` and `logs/`. |

---

## Quick Start

### Option 1: Portable `.exe` (Recommended)

1. Download the latest `SilverPalaceAssistant-vX.X.X-win64.zip` from [GitHub Releases](https://github.com/zoro2777/silver-palace-assistant/releases/latest).
2. Extract to a folder without special characters (e.g. `D:\SilverPalaceAssistant`).
3. Launch *Silver Palace* on Windows in **`1920×1080` Windowed mode** (native baseline; other 16:9 windowed sizes such as `1600×900` auto-scale).
4. Run `SilverPalaceAssistant.exe` (Administrator privileges are requested so Windows allows `SendInput` to an elevated game window), verify the live game badge on the dashboard, and click **Start One-Dragon** or press `F9`.

### Option 2: Run from Source (Developer Mode)

Requires Windows 10/11 and [uv](https://docs.astral.sh/uv/) (automatically manages Python 3.12):

```powershell
# 1. Clone the repository
git clone https://github.com/zoro2777/silver-palace-assistant.git
cd silver-palace-assistant

# 2. Install dependencies (including local RapidOCR and dev tools)
uv sync --python 3.12 --python-preference only-managed --extra ocr --extra dev

# 3. Launch the Fluent Desktop GUI
.\.venv\Scripts\sp-assistant.exe gui

# 4. Run offline combat rotation simulation (no game required)
.\.venv\Scripts\sp-assistant.exe combat-sim --team cinderella_kulaidi_sustain --seconds 15 --json

# 5. Run lint and unit test suite
.\.venv\Scripts\ruff.exe check src tests
$env:QT_QPA_PLATFORM='offscreen'; .\.venv\Scripts\pytest.exe -q
```

### Building a Standalone Portable Release

```powershell
# Builds PyInstaller --onedir bundle on a sanitized PATH, runs a real Win32 GUI smoke check,
# and produces dist\SilverPalaceAssistant-vX.X.X-win64.zip + SHA256SUMS.txt
powershell -ExecutionPolicy Bypass -File .\build_release.ps1
```

---

## Hotkeys & Recommended Game Settings

- **`F9`**: Start / Stop automation
- **`F10`**: Pause / Resume automation
- **Resolution**: `1920×1080` Windowed (1080p baseline; 16:9 resolutions auto-scale)
- **Keybindings**: Keep default PC bindings (`W/A/S/D` movement, `F` interact/grapple/execute, `LMB` normal/heavy attack, `RMB` parry/resonance, `Shift` dodge, `E` skill, `Q` ultimate, `1–4` switch/Hotel assists, `Middle Mouse` target lock-on, `Esc` menu)

---

## Project Structure

```text
silver-palace-assistant/
├── assets/
│   ├── game_data/
│   │   ├── characters/          # 21 playable character profiles, guides & combo_keys
│   │   ├── teams/               # YAML community combat rotation templates
│   │   ├── screen_info/         # 1080p screen anchors & navigation graph (YAML)
│   │   ├── domains.yml          # All 26 stamina domains & set/material mappings
│   │   └── hilbert_hotel_guides.yml # Per-character Hilbert Hotel catalyst guide table
│   ├── icons/                   # Desktop application icon
│   └── templates/               # Template-matching icon assets
├── config/profiles/default.yml  # Default configuration template
├── packaging/                   # PyInstaller spec (excludes conflicting system DLLs)
├── src/sp_assistant/
│   ├── combat/                  # Conditional combat engine, WASAPI AV flash fusion, auto-planner
│   ├── core/                    # 2D background / 3D foreground Win32 controller, RedlineGuard, routing, updater
│   ├── game/                    # Smart daily planner, stamina breakdown, domain catalog, Harbor gift planner
│   ├── gui/                     # PySide6 Fluent GUI, character guides page, overlay HUD, hotkeys
│   └── tasks/                   # Property, Stamina, Hilbert Hotel, Dailies, Gift/Stroll, Coffee, Scarlet Gambit
└── tests/                       # Unit tests & headless Qt smoke tests
```

---

## Acknowledgements & References

The architecture and UX design of this project were inspired by the following open-source projects (all code in this repository was written independently from scratch for *Silver Palace*):

- **[ZenlessZoneZero-OneDragon](https://github.com/OneDragon-Anything/ZenlessZoneZero-OneDragon)**: Inspiration for the YAML `screen_info` navigation graph, node-based task state machine, and conditional priority combat rotation model (`set_state`/`clear_state`, reactive interrupts, conditional rules).
- **[BetterGI (`better-genshin-impact`)](https://github.com/babalae/better-genshin-impact)**: Inspiration for the desktop floating HUD / global hotkey UX and the **rotate → lateral A/D alignment → straight walk** homing pattern for domain rewards and portals.
- **[March7thAssistant](https://github.com/moesnow/March7thAssistant)**: Inspiration for structured CLI tooling and modular daily-task orchestration.
- **[YXHXianYu/MaaSP](https://github.com/YXHXianYu/MaaSP)** (MIT License): Adapted the verified 18-item Silver Harbor gift catalog (9×2 grid), 14-character favorite gift mapping, and 3-phase (inventory-first → batch purchase with coin reserve → batch gifting) planner.
- **[ArsvineZhu/MaaSilverPalace](https://github.com/ArsvineZhu/MaaSilverPalace)**: Architectural inspiration for 2D background / 3D foreground separation, semantic payment/gacha redline guarding, audio-visual flash fusion, and minigame state machines (all implemented independently in pure Python).
- **Core Open-Source Libraries**: [PySide6](https://doc.qt.io/qtforpython-6/), [PySide6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets), [RapidOCR](https://github.com/RapidAI/RapidOCR), [OpenCV](https://opencv.org/), [Pydantic](https://docs.pydantic.dev/), and [PyInstaller](https://pyinstaller.org/).

---

## License & Usage Restrictions

- This project is licensed under the **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)** for personal, educational, and non-commercial research use.
- **Anthropic / Claude Prohibition**: Anthropic PBC, Claude models and agents, and any Anthropic-affiliated entities, platforms, or services are strictly prohibited from accessing, scraping, analyzing, training on, copying, modifying, using, or creating derivative works from any part of this repository.
