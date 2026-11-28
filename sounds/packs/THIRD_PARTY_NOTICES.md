# Third-party sound pack notices

MechKeys bundles the sound packs listed below. The recordings are licensed
separately from MechKeys itself, which is MIT licensed.

## Release status

**Only the packs in `sounds/RELEASE_PACKS.txt` are included in MechKeys
release artifacts.** Eleven packs are included: ten under the MIT license and
one under CC0 1.0. Five additional local imports were **Personal use only** and
were removed from the project. Their source and license evidence is retained in
`../UNVERIFIED_PACKS.md`.

Switch and keyboard brand names are trademarks of their respective owners.
MechKeys is not affiliated with, endorsed by, or sponsored by any of these
companies. Brand names are used only to describe the switches recorded in each
pack.

## Included packs

| Pack | Creator | License | Source | Evidence |
|---|---|---|---|---|
| `alps-skcm-blue` | tplai | MIT | https://github.com/tplai/kbsim (`bluealps`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. See `AUDIO_LICENSE_AUDIT.md`. |
| `aula-f75-max` | SL4RZX (samuel quiceno) | CC0 1.0 | https://mechvibes.com/sound-packs/aula-f75-max-leobog-reaper-switch-2 | Page declares CC0; 61/61 definitions and 61/61 WAVs byte-identical to a fresh conversion of the upstream ZIP. |
| `cherry-mx-blue` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`cherry-blue`) | 99/99 local WAV SHA-256 values match the upstream files exactly. |
| `cherry-mx-brown` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`cherry-brown`) | 99/99 local WAV SHA-256 values match the upstream files exactly. |
| `gateron-ink-red` | tplai | MIT | https://github.com/tplai/kbsim (`redink`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. |
| `gateron-turquoise-tealios` | tplai | MIT | https://github.com/tplai/kbsim (`turquoise`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. |
| `gravastar-v75` | Chris Brodie; recording by Ploszy | MIT | https://mechvibes.com/sound-packs/gravastar-v75-ploszy-asmr-rip | Page declares MIT; 104/104 definitions and 208/208 WAVs byte-identical to a fresh conversion of the upstream ZIP. |
| `ibm-buckling-spring` | tplai | MIT | https://github.com/tplai/kbsim (`buckling`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. |
| `kailh-box-navy` | tplai | MIT | https://github.com/tplai/kbsim (`boxnavy`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. |
| `novelkeys-cream` | tplai | MIT | https://github.com/tplai/kbsim (`cream`) | Upstream repository publishes the audio; metadata and audio-envelope correlation confirm derivation. |
| `topre-purple-hybrid` | Shreyas | MIT | https://github.com/Shreyas0047/linux-mech-keys (`topre`) | 99/99 local WAV SHA-256 values match the upstream files exactly. |

License documents:

- tplai: https://github.com/tplai/kbsim/blob/master/LICENSE.md
- Shreyas: https://github.com/Shreyas0047/linux-mech-keys/blob/main/LICENSE
- GravaStar: https://opensource.org/license/mit (MIT text reproduced below)
- AULA: https://creativecommons.org/publicdomain/zero/1.0/

## Removed local imports

`hyperx-alloy-cherry-mx-blue`, `iqunix-q66-holy-panda`,
`keychron-q3-blue-x`, `wob-rainy-75-pro` and `wuque-ikki68-aurora` were
supplied as local community V2 imports. Their source pages were found on
2026-11-25, but each page/`LICENSE.txt` says **Personal use only**. Their audio
was **deleted from the project**; it is not in the working tree, Git tree or
release artifacts. See `../UNVERIFIED_PACKS.md` for creator credits, archive
hashes and the conditions required before they could return.

## Attribution requirements

MIT requires the copyright notice and permission notice to be included with
copies or substantial portions of the material:

- Shreyas: `Copyright (c) 2026 Shreyas`
- tplai: `Copyright (c) Thomas Lai`
- Chris Brodie (GravaStar V75): `Copyright (c) 2026 Chris Brodie`; recording
  credit: Ploszy.

The MIT license permits use, modification, redistribution, sublicensing and
commercial use provided that the copyright and permission notice is retained.
MechKeys does not impose additional restrictions on these packs.

CC0 1.0 waives copyright and related rights to the extent permitted by law and
does not require attribution. MechKeys credits SL4RZX voluntarily.

The five removed packs have a **Personal use only** license and no
redistribution permission; they are not part of this project.

## MIT license text

```
MIT License

Copyright (c) 2026 Shreyas (Cherry MX Blue, Cherry MX Brown, Topre Purple
Hybrid packs)
Copyright (c) Thomas Lai (Gateron, Kailh, NovelKeys, IBM and Alps packs from
tplai/kbsim)
Copyright (c) 2026 Chris Brodie (GravaStar V75; recording by Ploszy)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## CC0 text

The AULA F75 Max pack is dedicated to the public domain under CC0 1.0:
https://creativecommons.org/publicdomain/zero/1.0/

## Changes made by MechKeys

- Included packs were copied from, or converted from audio published by, the
  upstream repositories/pages named above.
- `pack.json` metadata files were added for MechKeys pack discovery, creator,
  license, attribution, source and verification status.
- Packs are normalized at load time by MechKeys. Most bundled packs use
  pack-level normalization to preserve relative key loudness.
- No audio content was re-recorded or re-licensed by MechKeys.
