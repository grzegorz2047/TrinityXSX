# TrinityXSX library

The TrinityXSX game library that runs on the PS5: the catalog and folder browser, the DualSense menu, covers and QR code, the per-game `ucl.toml` editor and presets, the Web Companion, the GOG installer importer, and the UI translations.

| File | What |
|---|---|
| `library.rs` | Game folder discovery, `game_paths.txt`, per-title settings and presets, saves, profiles, UI settings |
| `library_menu.rs` | The library window and DualSense / keyboard menu (part of `ucl.exe`) |
| `library_art.rs` | PNG cover decoding and the QR code encoder |
| `library_web.rs` | The LAN Web Companion: logs, `ucl.toml` and folder editing, save backup and restore |
| `library_gog.rs` | GOG offline installer import and the PC game handoff |
| `library_i18n.rs` | UI strings in EN / PL / PT / ES |

## How it is built

These files are part of the `ucl` crate. They are not a crate of their own. They use UCL's `Config`, launcher and helpers. `ucl.exe` must also stay a single executable, because it holds the TLS callback, host mode and link flags the games run in.

The last UCL patch (`patches/ucl/0019-…`) wires them in:

```rust
#[path = "../../../../library/library.rs"]
pub mod library;
```

That path is this folder, seen from `ucl/crates/ucl/src/`. `tools/setup-sources.sh` puts UCL in `ucl/` next to it. When the script is given another `DEST`, it links `DEST/library` here. The modules keep the names they had as patches (`ucl::library`, `crate::library_i18n`, …).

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
