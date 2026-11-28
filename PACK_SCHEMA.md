# Sound pack schema

MechKeys reads native packs (`pack.json`), thock-style packs (`config.json`
with `sounds`) and community V2/V1 packs (`config.json`). A pack is a folder;
bundled packs live in `sounds/packs/`, user packs in the MechKeys data directory.
Release artifacts include only the pack IDs listed in `sounds/RELEASE_PACKS.txt`;
local imports without a verified license live outside Git in
`sounds/packs-unverified/` and are never packaged.

## Native `pack.json`

```json
{
  "schema": 1,
  "id": "my-pack",
  "name": "My Pack",
  "brand": "Imported",
  "switch": "MX Blue",
  "type": "clicky",
  "description": "Short description",
  "author": "Your name",
  "license": "MIT",
  "license_url": "https://opensource.org/license/mit",
  "source": "https://example.com/my-pack",
  "version": "1.0.0",
  "normalize": "pack",
  "gain": 1.0,
  "pitch_variation": 0.03,
  "sounds": {
    "KeyA": {"down": ["audio/a1.wav", "audio/a2.wav"], "up": []},
    "space": {"down": ["audio/space.wav"], "up": ["audio/space-up.wav"]},
    "regular": {"down": ["audio/1.wav", "audio/2.wav"], "up": []}
  }
}
```

### Fields

| Field | Required | Meaning |
|---|---|---|
| `schema` | no | Manifest version. `1` is current; a newer value is rejected with a clear warning. |
| `id` | no | Stable id; defaults to the folder name. Only `a-z`, `0-9`, `_` and `-`, max 64 chars. |
| `name` | no | Display name; defaults to the folder name. |
| `brand` | no | Tray submenu / Pack Manager grouping. |
| `switch`, `type`, `description` | no | Informational metadata. |
| `author`, `copyright` | no | Creator and copyright line. |
| `license`, `license_url` | no | License name and link. Unknown licenses produce an import warning. |
| `source` | no | Original download/source URL. |
| `attribution` | no | Overrides the generated attribution note. |
| `version` | no | Pack version string, default `1.0.0`. |
| `normalize` | no | `pack` (one gain, default), `loudness` (gated RMS), `peak` (per sample), or `none`. |
| `gain` | no | Extra multiplier, `0.0`-`4.0`, applied after loudness matching. |
| `pitch_variation` | no | Per-pack pitch drift override, `0.0`–`0.15`. Omit to use the global setting. |
| `verified` | no | Only bundled packs reviewed by MechKeys can be marked verified; imported user packs can never self-verify. The value is a license-review flag, not proof that MechKeys recorded the audio. |
| `provenance`, `verification_note` | no | Human-readable explanation of what was verified and what remains unverified. |
| `license_evidence`, `audit_date` | no | Audit trail for bundled packs: source/license evidence and the date it was checked. |
| `sounds` | no | Map of W3C key names or categories to `{ "down": [...], "up": [...] }`. If omitted, filenames are inferred. |

### Sound keys

- W3C names: `KeyA`–`KeyZ`, `Digit0`–`Digit9`, `Space`, `Enter`, `Backspace`,
  `Tab`, `Delete`, `Escape`, `ShiftLeft`, `ControlLeft`, `AltLeft`, `MetaLeft`,
  `ArrowUp`/`Down`/`Left`/`Right`, `Home`, `End`, `PageUp`, `PageDown`,
  `Insert`, `F1`–`F24`, `PrintScreen`, `Pause`, `ContextMenu`, numpad names,
  media/browser keys.
- Categories: `regular`, `space`, `enter`, `backspace`, `tab`, `delete`,
  `shift`, `ctrl`, `alt`, `win`, `esc`, `arrow`, `nav`, `lock`, `function`,
  `print_screen`, `pause`, `menu`, `media`, `numpad`, `default`.
- Mouse (opt-in): `mouse_left`, `mouse_right`, `mouse_middle`, `mouse_side`,
  `mouse_wheel_up`, `mouse_wheel_down`. Missing mouse samples fall back to the
  regular pool.

Relative audio paths only. Absolute paths, `..` traversal, drive prefixes and
unsupported extensions are rejected.

## Creating a pack

Scaffold a folder and manifest, then add audio files:

```text
mechkeys --create-pack D:\Packs\my-pack --name "My Pack" --author "You" --license CC0-1.0
mechkeys --validate-pack D:\Packs\my-pack
```

`--create-pack` writes `pack.json`, a README with the accepted file names and a
placeholder note; it never marks the pack verified. Pack Manager also has a
**New pack...** button that creates the folder under the user packs directory.

## File-based inference

A folder without `pack.json`/`config.json` is still usable when it contains
audio files named after keys or categories (`KeyA.wav`, `Space.ogg`,
`regular1.wav`, `1.wav`, ...). The importer and the library infer a `regular`
pool plus category fallbacks.

## Conversion and cache

- Community V2: `definitions`/`defs` plus timing slices are converted to WAV at
  import or on first scan of a dropped folder. Converted copies are cached under
  `<data>/converted/`; the source folder is never modified.
- Community V1: best-effort conversion of legacy `defines`/`sound` entries.
- Native compressed audio: FLAC/OGG/Opus/MP3 is converted to 16-bit WAV on
  import and manifest paths are rewritten. The runtime still accepts compressed
  files if they appear later.
- Pack scans are cached in `pack-scan-cache.json`. Directory/file name changes
  and manifest edits invalidate the entry; use **Reload sound packs** to force a
  full rescan after editing audio in place.

## Verification

`verified` is a MechKeys-side decision, not a pack declaration. User-imported
packs are always labeled **UNOFFICIAL / UNVERIFIED**, and the Pack Manager never
auto-marks an import as verified.
