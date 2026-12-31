# TrinityXSX
<p align="center">
  <a href='https://ko-fi.com/A0A21SWG1P' target='_blank'><img height='36' style='border:0px;height:36px;' src='https://storage.ko-fi.com/cdn/brandasset/v2/support_me_on_kofi_blue.png' border='0' alt='Support project' /></a>
</p>

<p align="center">
  <a href="https://prosperostore.net/app/PPSA83601/"><strong>Install via ProsperoStore</strong></a> ·
  <a href="https://github.com/grzegorz2047/TrinityXSX/releases"><strong>Download latest release</strong></a> ·
  <a href="docs/USER_GUIDE.md">User Guide (EN)</a> ·
  <a href="docs/PORADNIK_PL.md">Poradnik (PL)</a> ·
  <a href="docs/COMPATIBILITY.md">Game Compatibility</a> ·
  <a href="https://github.com/grzegorz2047/TrinityXSX/issues/new/choose">Report a Game / Bug</a>
</p>

**TrinityXSX (`PPSA83601`)** is an all-in-one **Xbox Series X|S**, **preliminary Xbox One (ERA / D3D11.X)**, and **DRM-free PC/GOG** game library and compatibility runtime for jailbroken **PlayStation 5** consoles. It installs as a single self-contained PS5 home-screen app — no separate PC launcher or extra front-end required — powered by open-source [UCL](https://github.com/grzegorz2047/ucl), [vkd3d-proton](https://github.com/HansKristian-Work/vkd3d-proton), [DXVK](https://github.com/doitsujin/dxvk), [innoextract](https://github.com/dscharrer/innoextract), and the PS5 Wine runtime.

> **Experimental software:** game compatibility varies between titles (Xbox One / ERA support is preliminary and still in active development). No games, BIOS, keys, or console SDK files are included — supply your own unpacked Xbox Series X|S / Xbox One game folders or DRM-free GOG offline installers.

## What TrinityXSX gives you on PS5

- **One-click standalone PS5 app** — install `PPSA83601.zip` directly from **[ProsperoStore](https://prosperostore.net/app/PPSA83601/)** (or mount `PPSA83601.ffpkg` with ShadowMountPlus) and launch straight from the PS5 home screen.
- **Play Xbox Series X|S, preliminary Xbox One & DRM-free PC/GOG games from one library** — automatically detects `[XSX]`, `[PC64]`, and `[PC32]` titles (even unpacked PC folders without `MicrosoftGame.config`), runs Xbox Series X|S and preliminary Xbox One (ERA / D3D11.X) titles through UCL, hands off PC/GOG games cleanly to DXVK / vkd3d-proton / Zink with bundled **Wine Mono `11.3.0`** (.NET / C++/CLI / XNA) and high-address `ps5-pie-high.ld` for classic fixed-base 32-bit games, plus per-game **Executable** and **PC Controls (`Auto` / `Gamepad` / `Mouse & Keyboard`)** selectors under `R1`.
- **Xbox 360 and original Xbox titles, experimental** — `[X360]` and `[XBOX]` entries for disc images (`.iso`), unpacked titles (`default.xex` / `default.xbe`) and Xbox 360 content packages in the same folders, run by UCL's emulator cores: Xenia Canary and hakuX. No retail title has been verified on a PS5 yet.
- **On-console GOG offline installer (`OPTIONS → Install GOG Games`)** — drop DRM-free GOG offline installers (`setup_*.exe` + `.bin` files) into `/mnt/ext1/xboxseries/installers/` via FTP and unpack + convert them right on the PS5 with a live progress bar, ETA, automatic cover art (`Cover.png`), and ready-to-launch library entries (100% open-source `innoextract`, no PC needed).
- **Multi-folder game library & DualSense browser** — automatically scans internal (`/data/xboxseries`), extended M.2 (`/mnt/ext0..1/xboxseries`), USB (`/mnt/usb0..1/xboxseries`), and custom folders (`game_paths.txt`), with local cover art, instant refresh, favorites (`L2`), sorting (`R2`), and flicker-free UI.
- **In-game DualSense Touchpad Quick Menu, live Gamepad ⇄ Mouse+KB toggle & Xbox Back** — click the **right half of the Touchpad** (or `L3+R3`) anytime for live **FPS / frame-time / VRAM** stats, **live `GAMEPAD` ⇄ `MOUSE+KB` switching**, **1-tap diagnostic dump**, Restart Game, PS5 On-Screen Keyboard, or Return to Library; click the **left half of the Touchpad** for **Xbox `Back / Select / View`** (`OPTIONS` = `Start`).
- **Per-game tuning presets (`R1`) & offline profiles** — switch presets (Recommended, Low-RAM 4 GB, DXC Shaders, Series X, Debug Trace), edit `ucl.toml` right from the DualSense, toggle **Frame Generation (2x / 3x / 4x)** and **FPS Counter**, and use multiple offline profiles in EN / PL / PT / ES.
- **PC keyboard & mouse over the LAN (`Settings → PC keyboard & mouse`)** — besides a USB keyboard and mouse on the PS5: **Web browser** (nothing to install: open the address and PIN the Touchpad menu shows, go full screen, **Ctrl+Alt+F12** captures) or the **`txin-sender-<tag>.exe`** program (full capture, Esc and Alt+Tab included; holding **Esc** for 1.5 s always stops it). See [tools/netinput-sender/README.md](tools/netinput-sender/README.md).
- **Phone / PC Web Companion (`L1` QR code)** — scan the QR code on the same Wi-Fi to back up and restore saves (`.zip`), download bug-report logs, or tweak configs from any browser.
- **Verified gameplay & included open-source test games:** UCL Test Title passes **51/51** on PS5; **Minecraft Preview 1.18.3064.0 (Scarlett)**, **Hollow Knight: Silksong (GOG)**, and **The Witcher 2: Assassins of Kings Enhanced Edition (GOG)** run smoothly at ~60 FPS with DualSense controls and audio ([docs/COMPATIBILITY.md](docs/COMPATIBILITY.md)); plus two MIT-licensed 60 FPS Scarlett sample games right in this repo: **[AETHER DRIFT](samples/aether-drift/README.md)** (3D anti-gravity racer) and **[NEON VOID XSX](samples/neon-void/README.md)** (twin-stick arcade shooter & VRAM stress test).

## Supported PS5 Firmware & Console Requirements

| Requirement | Details |
| --- | --- |
| **PS5 Firmware** | Any **jailbroken PS5 firmware** capable of running homebrew + `elfldr` + **ShadowMountPlus** + **kstuff** (commonly FW **4.xx – 10.xx** depending on active jailbreak/etaHEN support; developed and verified on a jailbroken PS5 with `etaHEN`, `kstuff`, `elfldr` on port `9021`, and `ShadowMountPlus`). Other firmware/loader combinations may work but are unverified — please report results in [Game Compatibility](docs/COMPATIBILITY.md). |
| **Standalone install** | **Self-contained** — does **not** require `prospero-win` to be installed separately. Install `PPSA83601.zip` via **ProsperoStore** (or extract `PPSA83601/` to `/data/homebrew/PPSA83601`), or mount `/mnt/ext1/PPSA83601.ffpkg` with ShadowMountPlus. |
| **Game storage** | Internal `/data/xboxseries`, extended `/mnt/ext1/xboxseries`, or USB `/mnt/usb0..1/xboxseries` (unpacked Scarlett game folder with `MicrosoftGame.config`). |
| **PC tools (optional)** | Any FTP client (FileZilla / WinSCP) or Python 3.12+ for `tools/ftp_put_tree.py` and `tools/collect_ps5_logs.py`. |

## Upstream & Build Dependencies

All external dependencies are pinned in [`pins.env`](pins.env) and tracked automatically by [`tools/sync_upstream.py`](tools/sync_upstream.py):

- **[UCL](https://github.com/grzegorz2047/ucl)** (GPL-3.0-or-later) — Xbox Series X|S GDK → Windows compatibility layer (includes all TrinityXSX PS5/Wine patches directly; optional `patches/ucl/` for local overrides) and TrinityXSX library UI.
- **UCL's emulator cores**, built from the same UCL by [`cores.yml`](.github/workflows/cores.yml): `ucl_x360.dll` from **[Xenia Canary](https://github.com/xenia-canary/xenia-canary)** (BSD-3-Clause) and `ucl_xbox.dll` from **hakuX** (GPL-3.0-or-later, with parts of xemu).
- **[vkd3d-proton](https://github.com/HansKristian-Work/vkd3d-proton)** (LGPL-2.1-or-later) + **dxil-spirv** (MIT) + `patches/vkd3d-proton/` — D3D12 → Vulkan translation for PS5 RADV.
- **[DXVK](https://github.com/doitsujin/dxvk)** (zlib) — `dxgi.dll` / `d3d11.dll`.
- **[DirectXShaderCompiler (DXC)](https://github.com/microsoft/DirectXShaderCompiler)** (LLVM / MS) — `dxcompiler.dll` / `dxil.dll`.
- **[prospero-win](https://github.com/mpereiraesaa/prospero-win)** (`v0.3.0`) + `patches/prospero-win/` — PS5 Wine runtime & `wineserver.prx`.
- **[PS5-Lapy-JB-Daemon](https://github.com/mpereiraesaa/PS5-Lapy-JB-Daemon)** (MIT) — bundled `lapy.elf` one-shot helper compiled for `PPSA83601`.
- **[innoextract](https://github.com/dscharrer/innoextract)** (zlib) — statically linked `trinity_innoextract.dll` for in-process unpacking of DRM-free GOG offline installers.
- **[Wine Mono](https://github.com/wine-mono/wine-mono)** (`11.3.0`, LGPL / MIT) — open-source `.NET` / `C++/CLI` / `XNA` runtime bundled read-only inside `PPSA83601.ffpkg`.
- **Build PC toolchain (Windows):** Rust (stable MSVC), Visual Studio Build Tools + Windows SDK, MSYS2 UCRT64 (`gcc`, `meson`, `ninja`, `glslang`, `pkgconf`, `tools`), Python 3.12+, and for `.ffpkg` packaging: Clang 18 / LLD + PS5 Payload SDK + .NET 8 (`UFS2Tool`).

---

Status & engineering notes: [docs/STATUS.md](docs/STATUS.md) · [docs/PERFORMANCE.md](docs/PERFORMANCE.md) · [docs/MINECRAFT_PS5.md](docs/MINECRAFT_PS5.md) · [standalone/README.md](standalone/README.md) · Upstream drafts (not sent): [docs/upstream/](docs/upstream/).

## Layout

| Path | What |
|---|---|
| `pins.env` | Pinned upstream revisions, release tags, and verified SHA-256 checksums |
| `library/` | TrinityXSX library source (MIT, compiled into `ucl.exe`): game catalog & folder browser, DualSense menu, covers & QR, `ucl.toml` editor & presets, Web Companion (PIN-limited, session cookie) with save backup/restore, GOG importer, profiles & i18n. See [library/README.md](library/README.md) |
| `patches/vkd3d-proton/` | vkd3d-proton patches: extended D3D12 vtables (`VKD3D_VTBL_IS`), predicated buffer copies, mesh shaders without barycentrics (`ucl.exe`, `ucl-library.exe`) |
| `patches/prospero-win/` | Upstream patches (`0001`..`0018`) for `prospero-win`: descriptor-based CWD, Wine PRX toast wiring, `D:/E:/F:` drives, profiles, Touchpad menu, build wiring, runner main-loop hooks, superpages/page-table telemetry, startup diagnostics, elevated seed repair, and direct memory for the emulator cores. TrinityXSX-owned new files (netinput/webinput, toasts, Wine `0986..0999` patches) live directly in `standalone/prospero-win-overlay/` and are applied via `tools/apply-prospero-win.sh` |
| `standalone/` | MIT-licensed native PS5 launcher (`eboot.bin`), `prospero-win-overlay/` files, catalog/staging/UFS2 `.ffpkg` image builder, unit tests |
| `configs/` | Clean example `game.example.ucl.toml`, tested Minecraft preset, and `trinityxsx-library.profile` |
| `tools/setup-sources.sh` | Fetch pinned [UCL](https://github.com/grzegorz2047/ucl) and `vkd3d-proton`, apply any patches (`git am`), and link `library/` into `ucl/library` |
| `tools/apply-prospero-win.sh` | Overlay `standalone/prospero-win-overlay/` and apply `patches/prospero-win/*.patch` onto a clean `prospero-win` checkout |
| `tools/fetch-deps.sh` | Download DXVK and DXC releases (SHA-256 verified) |
| `tools/sync_upstream.py` | Check all pinned upstream repos/releases, test patch series via true 3-way `git rebase`, auto-drop upstreamed patches, refresh patch contexts, and update `pins.env` |
| `tools/rebase_patches.py` | Guided `start` / `status` / `finish` / `verify` workflow with persistent `git rerere` cache for conflict-assisted upstream patch rebasing |
| `tools/compat.py` | Game compatibility database (`library/compat.toml`): validate it, regenerate `docs/COMPATIBILITY.md`, turn a verified report into an entry |
| `tools/ps5_bench.py` | Automatic PS5 performance runs (FPS, frame times, stalls, memory) compared with `perf/baseline.json`; see [docs/PERFORMANCE.md](docs/PERFORMANCE.md) |
| `tools/netinput-sender/` | `txin-sender.exe` (Rust, no dependencies): sends a Windows PC's keyboard and mouse to the PS5 over UDP (TXIN v1, received by `standalone/prospero-win-overlay/src/pw_netinput.c`), from a full-screen browser page or global hooks |
| `tools/collect_ps5_logs.py` | One-command FTP log collector creating a shareable `trinityxsx-logs-*.zip` for bug reports |
| `tools/build-host-wine.sh`, `tools/test-cores.sh` | Build the PS5's Wine for a Linux PC, and run the emulator cores' test titles in it with the console's 16 KiB pages |
| `tools/make-ps5-package.sh` | Assemble `dist/prospero-win/` runtime bundle with third-party licenses |
| `tools/ftp_put_tree.py` | Upload a local folder tree to the PS5 in one FTP session |

## Building from Source (Windows)

```sh
tools/setup-sources.sh                  # ucl/ and vkd3d-proton/ with all patches
(cd ucl && cargo build --workspace --release)
# in an MSYS2 UCRT64 shell:
(cd vkd3d-proton && meson setup build-ndebug --buildtype release -Db_ndebug=true --strip && ninja -C build-ndebug)
tools/fetch-deps.sh
python ucl/cores/x360/build.py --out cores         # optional: the emulator cores, see
python ucl/cores/xbox/build.py --ps5 --out cores   # ucl/cores/*/README.md for their tools
tools/make-ps5-package.sh               # → dist/prospero-win/
```

`vkd3d-proton` is built with `-Db_ndebug=true` so release builds omit asserts.
For full standalone `PPSA83601.ffpkg` packaging steps, see [standalone/README.md](standalone/README.md).

## CI, Releases & Upstream Sync

- **`.github/workflows/ci.yml`** runs on `push`, `pull_request`, and `workflow_dispatch`: applies `patches/ucl/` and builds + tests UCL (`windows-2025`), applies `patches/vkd3d-proton/` and builds vkd3d-proton (MSYS2 UCRT64), runs `standalone` unit tests and verifies `patches/prospero-win/` on `ubuntu-24.04`, and assembles the PS5 package plus standalone `ucl-library.exe` artifacts. `library/` must pass `rustfmt --check` (with `library/rustfmt.toml`) and have no `clippy` findings; UCL's own tree is not formatted or linted. `cores.yml` builds the two emulator cores and the PS5's Wine for Linux, and the cores' test titles run in that Wine with 16 KiB pages and Vulkan on the CPU. Each build is cached by its inputs (for UCL: `pins.env`, `patches/ucl/`, `library/`).
- **`.github/workflows/release.yml`** runs on `v*` tags (or manually via `workflow_dispatch`): builds UCL, vkd3d-proton, and the complete `fsck_ufs`-verified standalone **`PPSA83601-<tag>.ffpkg.zip`** (via [`tools/build-standalone-ffpkg.sh`](tools/build-standalone-ffpkg.sh)) and publishes a GitHub Release with `PPSA83601-<tag>.ffpkg.zip`, `ucl-library-<tag>.exe`, `txin-sender-<tag>.exe`, `TrinityXSX-prospero-win-<tag>.zip`, and `SHA256SUMS-<tag>.txt`.
- **`.github/workflows/upstream-sync.yml`** + **`tools/sync_upstream.py`** keep dependencies current without breaking reproducible builds: every Monday (or locally via `python tools/sync_upstream.py --check` / `--apply`), it checks all pinned upstream repos and releases in `pins.env`, tests our patch series via true 3-way `git rebase`, detects and drops upstreamed patches, refreshes patch contexts, and opens/updates a `chore/upstream-sync` PR so CI verifies the updated pins before merging. When a conflict needs manual resolution, `python tools/rebase_patches.py start <target>` / `finish <target>` guides the rebase with persistent `git rerere` memory and strict from-scratch verification.

## Licences

- TrinityXSX's own code — `library/` sources, `standalone/` launcher (`crt0.c`, `launcher.c`, `prefix_seed.c`, `launcher.ld`), `tools/` (including `netinput-sender` and `vkcaps`), `configs/`, `samples/`, and docs — uses the **[MIT License](LICENSE)** (permissive, GPL-3.0-compatible).
- `tools/innoextract/` uses the **Zlib** license (matching upstream `innoextract`).
- `patches/vkd3d-proton/`, `patches/prospero-win/`, and `standalone/prospero-win-overlay/` follow their respective upstreams (**LGPL-2.1-or-later**).
- Compiled **`ucl.exe` / `ucl-library.exe`** binaries link [UCL](https://github.com/grzegorz2047/ucl) and are distributed under **GPL-3.0-or-later**.
- The runtime bundles DXVK (zlib) and DXC (LLVM / Microsoft licences); all licence files are included in `licenses/`.
- No console SDK files, no game data, no keys, and nothing for getting around DRM in this repository. The built `ucl_x360.dll` has the key of the Xbox 360's executables that is in Xenia's own source.
- TrinityXSX's own code has nothing from TrinityX360. UCL's Xbox 360 core has fixes ported from it (`cores/x360/PARITY.md` in UCL).
