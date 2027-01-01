# TrinityXSX library

The TrinityXSX game library that runs on the PS5: the catalog and folder browser, the DualSense menu, covers and QR code, the per-game `ucl.toml` editor and presets, the Web Companion, the GOG installer importer, and the UI translations.

| File | What |
|---|---|
| `mod.rs` | Game folder discovery, `game_paths.txt`, per-title settings and presets, saves, profiles, UI settings |
| `menu.rs` | The library window and DualSense / keyboard menu (part of `ucl.exe`) |
| `art.rs` | PNG cover decoding and the QR code encoder |
| `web.rs` | The LAN Web Companion: logs, `ucl.toml` and folder editing, save backup and restore |
| `gog.rs` | GOG offline installer import and the PC game handoff |
| `i18n.rs` | UI strings in EN / PL / PT / ES |

## How it is built

These files are part of the `ucl` crate. They are not a crate of their own. They use UCL's `Config`, launcher and helpers. `ucl.exe` must also stay a single executable, because it holds the TLS callback, host mode and link flags the games run in.

UCL (`crates/ucl/src/lib.rs` and `main.rs`) loads them by path:

```rust
#[path = "../../../library/mod.rs"]
pub mod library;
```

UCL has its own copy of this folder in `ucl/library/`. `tools/setup-sources.sh` replaces that copy with a link to this folder, so the package is built from the files here. The file names must be the ones UCL loads: the script stops when one is missing, and `standalone/stage.py` refuses a library that was not built from here. The modules keep the names they had as patches (`ucl::library`, `crate::library_i18n`, …).

## Working on it

Edit the files here. Don't add UCL patches for them. After `tools/setup-sources.sh`:

```sh
cd ucl
cargo test -p ucl --release --lib library        # the library's unit tests
cargo build --release                            # ucl.exe, copied as ucl-library.exe
```

A change to UCL itself (`host.rs`, `present.rs`, `config.rs`, …) is still a patch in `patches/ucl/`.

## An `ucl/` checkout from before this layout

An `ucl/` made before the library moved here still has its own `crates/ucl/src/library*.rs`, and its `lib.rs` has no `#[path]` lines. Cargo would build those old copies and silently ignore this folder. `tools/setup-sources.sh` refuses such a checkout and changes nothing. To update it:

1. Keep your UCL-side work (`git format-patch` or `git stash` in `ucl/`). Copy any library edits from `ucl/crates/ucl/src/library*.rs` into this folder.
2. Move `ucl/` aside and run `tools/setup-sources.sh --only ucl`.
3. Check: `grep -n '#\[path' ucl/crates/ucl/src/lib.rs` lists the `library/` paths.

## Licence

The `library/` source files are licensed under the **[MIT License](../LICENSE)** (GPL-3.0-compatible). When compiled into `ucl.exe` / `ucl-library.exe`, the resulting combined binary is distributed under UCL's **GPL-3.0-or-later** terms.
