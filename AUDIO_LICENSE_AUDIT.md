# MechKeys audio license audit

**Audit date:** 2026-11-25 (source-search update; initial audit 2026-11-24)

**Baseline commit:** `8848c3b9acc954c93aea8a0a484388d06bf4706e`  
**Public-history note:** The baseline commit belongs to the pre-public
development history, which is retained in a private archive. The public
repository starts at MechKeys 1.7.1; its tree contains only the eleven
approved packs.  
**Machine-readable inventory:** `AUDIO_INVENTORY.csv` (639 shipped audio files;
one row per file with size and SHA-256). The 583 files from five Personal use
packs were deleted and are recorded only in the removal audit below.

## Executive summary

| Status | Packs | Audio files | Release artifact |
|---|---|---|---|
| License verified — MIT | 10 | 578 | **Included** |
| License verified — CC0 1.0 | 1 | 61 | **Included** |
| Source found — Personal use only | 5 | 583 | **Removed from the project** |
| **Historical total before removal** | **16** | **1,222** | 639 remain in the project |

The default pack is `cherry-mx-blue`, whose 99 WAV files are byte-identical to
the MIT-licensed upstream repository. Two previously excluded packs
(`aula-f75-max`, `gravastar-v75`) were restored after the exact source page,
permissive license and byte-identical conversion were verified. Five packs were
**removed from the project** because their source pages/license files say
**Personal use only**. Their credits and evidence remain in
`sounds/UNVERIFIED_PACKS.md`; the audio is not in the working copy, Git tree or
any release artifact.

**Conclusion:** the eleven included packs may be redistributed, modified and
used commercially under MIT/CC0 with the stated notices (CC0 requires no
attribution, but MechKeys credits the author). The five removed packs have
**no redistribution permission** and must not be restored or published.

## Method and evidence

1. Enumerated every directory under `sounds/packs/` and the previously
   quarantined copy before removing it, plus every audio file.
2. Read each pack's `pack.json`, `LICENSE.txt`, `ATTRIBUTION.md`, `SOURCE.txt`,
   and the upstream `LICENSE`/license field.
3. For the three Shreyas packs, cloned
   `https://github.com/Shreyas0047/linux-mech-keys` and compared SHA-256 values
   file by file: **99/99 exact matches for each** (297 files).
4. For the six tplai packs, cloned `https://github.com/tplai/kbsim`. The upstream
   repository publishes the audio under MIT. Local files are Mechvibes timing
   extracts, so byte comparison is not applicable; metadata, naming and
   audio-envelope correlation (0.89–0.99) corroborate derivation.
5. For the five Mechvibes packs with a source page, downloaded the exact
   upstream ZIP from the Mechvibes library, extracted it, and compared
   `config.json` definitions and audio:
   - `aula-f75-max`: page says **CC0 1.0**; 61/61 definitions and **61/61 WAVs
     byte-identical** to a fresh MechKeys conversion.
   - `gravastar-v75`: page says **MIT**; 104/104 definitions and **208/208 WAVs
     byte-identical** to a fresh conversion.
   - `wuque-ikki68-aurora` (`orange-deluxe`): 99/99 definitions and **112/112
     WAVs byte-identical**, but the page/license file says **Personal use only**.
   - `hyperx-alloy-cherry-mx-blue`, `iqunix-q66-holy-panda`,
     `keychron-q3-blue-x`, `wob-rainy-75-pro`: local config definitions match
     the upstream pack (84/84, 105/105, 94/94, 82/82), but each page/license
     file says **Personal use only**.
6. Recorded SHA-256 for every file in `AUDIO_INVENTORY.csv`, plus each upstream
   ZIP hash in the per-pack evidence.
7. Checked the release scripts and installer: only IDs in
   `sounds/RELEASE_PACKS.txt` are staged; the build fails if the default pack is
   not approved or if an unapproved pack appears in the artifact.

No audio was listened to for subjective quality, and no legal advice was
obtained. The conclusions are license-document and file-provenance conclusions,
not a legal opinion.

## Pack-by-pack findings

### Included packs

| Pack | Author | License | Source | Redistribution / modification / commercial | Evidence |
|---|---|---|---|---|---|
| `alps-skcm-blue` | tplai | MIT | https://github.com/tplai/kbsim (`bluealps`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; local WAVs are timing extracts; envelope correlation 0.89–0.99 |
| `aula-f75-max` | SL4RZX (samuel quiceno) | CC0 1.0 | https://mechvibes.com/sound-packs/aula-f75-max-leobog-reaper-switch-2 | Permitted / permitted / permitted | Page license CC0; ZIP SHA-256 `28D1FD…7FF4`; 61/61 definitions and 61/61 WAVs byte-identical |
| `cherry-mx-blue` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`cherry-blue`) | Permitted / permitted / permitted | 99/99 local WAV SHA-256 values equal upstream |
| `cherry-mx-brown` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`cherry-brown`) | Permitted / permitted / permitted | 99/99 exact SHA-256 matches |
| `gateron-ink-red` | tplai | MIT | https://github.com/tplai/kbsim (`redink`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; derivation corroborated |
| `gateron-turquoise-tealios` | tplai | MIT | https://github.com/tplai/kbsim (`turquoise`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; derivation corroborated |
| `gravastar-v75` | Chris Brodie; recording by Ploszy | MIT | https://mechvibes.com/sound-packs/gravastar-v75-ploszy-asmr-rip | Permitted / permitted / permitted | Page license MIT; MIT text `Copyright (c) 2026 Chris Brodie`; ZIP SHA-256 `F72460…EFF6`; 104/104 definitions and 208/208 WAVs byte-identical |
| `ibm-buckling-spring` | tplai | MIT | https://github.com/tplai/kbsim (`buckling`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; derivation corroborated |
| `kailh-box-navy` | tplai | MIT | https://github.com/tplai/kbsim (`boxnavy`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; derivation corroborated |
| `novelkeys-cream` | tplai | MIT | https://github.com/tplai/kbsim (`cream`) | Permitted / permitted / permitted | Upstream repo publishes audio under MIT; derivation corroborated |
| `topre-purple-hybrid` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`topre`) | Permitted / permitted / permitted | 99/99 exact SHA-256 matches |

License texts:

- tplai: https://github.com/tplai/kbsim/blob/master/LICENSE.md
  (`Copyright (c) Thomas Lai`)
- Shreyas: https://github.com/Shreyas0047/linux-mech-keys/blob/main/LICENSE
  (`Copyright (c) 2026 Shreyas`)
- GravaStar: https://opensource.org/license/mit
  (`Copyright (c) 2026 Chris Brodie`; recording credit Ploszy)
- AULA: https://creativecommons.org/publicdomain/zero/1.0/

Residual risk: the upstream publisher's right to license the recordings was not
independently established. For the six tplai packs, derivation is corroborated
but the original recording authorship is not independently proven. If a rights
holder disputes a pack, remove it from `sounds/RELEASE_PACKS.txt`, rebuild and
update this audit.

### Removed packs

All five have a source page and a **Personal use only** license. Status:
**SOURCE FOUND — LICENSE UNVERIFIED FOR REDISTRIBUTION.** The audio was deleted
from the working copy on 2026-11-25 and is not part of this project.

| Pack | Creator / original author | Source found | License | Evidence |
|---|---|---|---|---|
| `hyperx-alloy-cherry-mx-blue` | AACON; original author shnaizel9 | https://mechvibes.com/sound-packs/hyperx-alloy-cherry-mx-blue | Personal use only | Page + `LICENSE.txt`; ZIP SHA-256 `A041C3D5…BB017`; 84/84 definitions match |
| `iqunix-q66-holy-panda` | luv.sora | https://mechvibes.com/sound-packs/asmr-programming-soundpack | Personal use only | Page + `LICENSE.txt`; ZIP SHA-256 `6624A1A4…493C1`; 105/105 definitions match |
| `keychron-q3-blue-x` | bluecxmbo | https://mechvibes.com/sound-packs/amazin-keychron-q3-bluex | Personal use only | Page + `LICENSE.txt`; ZIP SHA-256 `73B907BA…D7E84`; 94/94 definitions match |
| `wob-rainy-75-pro` | Laika/Raika; original author laika_raika300years_otomad | https://mechvibes.com/sound-packs/that-is-the-creamiest-i-ever-do-wtf-wob-rainy-75-pro-fr4-kailh-cocoa-by | Personal use only | Page + `LICENSE.txt`; ZIP SHA-256 `CB6DCD75…236DC`; 82/82 definitions match |
| `wuque-ikki68-aurora` | Deleted User | https://mechvibes.com/sound-packs/orange-deluxe | Personal use only | Page + `LICENSE.txt`; ZIP SHA-256 `9DEC7C7A…C475`; 99/99 definitions and 112/112 WAVs byte-identical |

These packs are credited in `sounds/UNVERIFIED_PACKS.md`. Their audio was
deleted from the working copy, so they are not in the current Git tree, any
portable ZIP, the Windows installer, the Linux tarball or the `.deb`.

## Evidence limitations

- The Shreyas exact-match result proves file identity, not authorship.
- The tplai correlation result proves likely derivation, not a chain of
  custody. It is weaker evidence than the exact-match results.
- The GravaStar page lists `wound` as the Mechvibes uploader and Chris Brodie as
  the pack maker, with Ploszy as the recording. The MIT text is reproduced by a
  third party; the page itself is the license declaration.
- The five Personal use packs are not part of the project. They would only be
  reconsidered if the original author grants a redistribution license.
- Upstream pages and license fields can change. The audit date and observed
  URLs/text are recorded here; re-check before a future release.

## Publication surface

The current tracked tree is clean: only the eleven approved packs are tracked and
the five Personal use packs were deleted. Release builds stage only the IDs in
`sounds/RELEASE_PACKS.txt`; a source checkout, portable ZIP, Windows installer,
Linux tarball and `.deb` built from the current tree contain only approved audio.

Do not restore the removed packs or attach a source archive containing their
audio without a new written license.

## Release gate

The following automated checks now protect this conclusion:

- `tests/test_release_gates.py` fails if `sounds/packs/` and
  `sounds/RELEASE_PACKS.txt` diverge, if an approved pack lacks verified
  MIT/CC0 metadata, if the default pack is unapproved, or if unverified audio is
  tracked.
- `build-release.ps1` and `build-release.sh` stage only the manifest IDs and
  abort if an unapproved pack appears in the staged artifact.
- `installer/MechKeys.iss` deletes the five Personal use pack directories during
  an in-place upgrade so they do not survive from a previous release.
