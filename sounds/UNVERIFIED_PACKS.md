# Removed third-party sound packs (Personal use only)

These five local imports were **removed from the project** because their source
page or `LICENSE.txt` says **Personal use only**. They are not in the working
tree, any Git tree, or any release artifact. Their credits and source evidence
are retained here for audit purposes only.

Status for each: **SOURCE FOUND — LICENSE UNVERIFIED FOR REDISTRIBUTION
(Personal use only).**

| Pack | Creator / original author | Source found | License status | Evidence |
|---|---|---|---|---|
| `hyperx-alloy-cherry-mx-blue` | AACON; original author `shnaizel9` | https://mechvibes.com/sound-packs/hyperx-alloy-cherry-mx-blue | **Personal use only** | Page license field + `LICENSE.txt`; original archive SHA-256 `A041C3D580CCF6254C1395B9F0A1105E4BA6B393FEAB39B8C18663C9FA3BB017`; 84/84 local config definitions match |
| `iqunix-q66-holy-panda` | luv.sora | https://mechvibes.com/sound-packs/asmr-programming-soundpack | **Personal use only** | Page license field + `LICENSE.txt`; archive SHA-256 `6624A1A4F6E699D78E72E7C58AC2CA114909563DC8E8472A5506E6ACC40493C1`; 105/105 local config definitions match |
| `keychron-q3-blue-x` | bluecxmbo | https://mechvibes.com/sound-packs/amazin-keychron-q3-bluex | **Personal use only** | Page license field + `LICENSE.txt`; archive SHA-256 `73B907BA3C23E575B821FA660B55210B6C5CD7103E76E57818E1DD7B933D7E84`; 94/94 local config definitions match |
| `wob-rainy-75-pro` | Laika/Raika; original author `laika_raika300years_otomad` | https://mechvibes.com/sound-packs/that-is-the-creamiest-i-ever-do-wtf-wob-rainy-75-pro-fr4-kailh-cocoa-by | **Personal use only** | Page license field + `LICENSE.txt`; archive SHA-256 `CB6DCD75F2227D338F13E02E807F9030F0A4A65E6D851BBC3F79E5B7A42236DC`; 82/82 local config definitions match |
| `wuque-ikki68-aurora` | Deleted User | https://mechvibes.com/sound-packs/orange-deluxe | **Personal use only** | Page license field + `LICENSE.txt`; archive SHA-256 `9DEC7C7A28EB7332B070B07434282A2733620E5EF6712B220D3716D4ED74C475`; 99/99 definitions and 112/112 WAVs byte-identical to a fresh conversion |

These pages say the original author can claim the pack and change its license.
The audio was deleted from the working copy on 2026-11-25 and must not be
restored, redistributed, sold, or included in a public build without a new
written license.

## Resolved during the 2026-11-25 source search

Two packs were moved back to `sounds/packs/` and added to
`sounds/RELEASE_PACKS.txt` after the exact upstream source and a permissive
license were verified:

| Pack | Creator | License | Source | Evidence |
|---|---|---|---|---|
| `aula-f75-max` | SL4RZX (samuel quiceno) | **CC0 1.0** | https://mechvibes.com/sound-packs/aula-f75-max-leobog-reaper-switch-2 | Page license CC0; archive SHA-256 `28D1FD1AE54639D9A59B97A33A2E93EA028725A1694BD7EBDCF251CF9F997FF4`; 61/61 definitions and 61/61 WAVs byte-identical to a fresh conversion |
| `gravastar-v75` | Chris Brodie; recording by Ploszy | **MIT** | https://mechvibes.com/sound-packs/gravastar-v75-ploszy-asmr-rip | Page license MIT; MIT text with `Copyright (c) 2026 Chris Brodie`; archive SHA-256 `F72460C4F311DD9D275C2B9A7DEC3EA7040BA54A6E9A80A8FC8E485C154CEFF6`; 104/104 definitions and 208/208 WAVs byte-identical to a fresh conversion |

## What would make a removed pack eligible to return

1. The original creator grants a written license that permits redistribution,
   modification and commercial use (or the release is non-commercial and the
   license permits it).
2. The license text, copyright holder and source URL are added to the pack's
   `pack.json`, `LICENSE.txt` and `ATTRIBUTION.md`.
3. The pack is added to `sounds/RELEASE_PACKS.txt` and
   `AUDIO_LICENSE_AUDIT.md` is updated with the evidence.

MechKeys' MIT license does not grant rights to these recordings. Switch and
keyboard brand names are trademarks of their respective owners; MechKeys is not
affiliated with or endorsed by them.
