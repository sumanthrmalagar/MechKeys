# Sound attribution

MechKeys release artifacts ship the eleven sound packs listed in
`sounds/RELEASE_PACKS.txt`: ten under the MIT license and one under CC0 1.0.
Each pack keeps its own license and attribution. See:

- `sounds/packs/THIRD_PARTY_NOTICES.md` for the complete included-pack list,
  license texts and evidence.
- Each pack's `LICENSE.txt` and `ATTRIBUTION.md` for the original notice and
  pack-specific provenance.
- `sounds/UNVERIFIED_PACKS.md` for five local imports whose source was found but
  whose license was **Personal use only**; their audio was removed from the
  project.

MechKeys did not record these samples. The upstream publishers assert the
recording rights. MechKeys verified the license documents and, for the packs
with a downloadable upstream ZIP, compared a fresh conversion with the local
WAV files. MechKeys normalizes and resamples pack samples at load time. It does
not re-record or re-license the original audio.

The five removed imports (`keychron-q3-blue-x`, `wob-rainy-75-pro`,
`wuque-ikki68-aurora`, `hyperx-alloy-cherry-mx-blue`,
`iqunix-q66-holy-panda`) had a Personal use only license. Their audio was
deleted from the project and is not in the working tree or release artifacts.

Switch and keyboard brand names are trademarks of their respective owners.
MechKeys is not affiliated with, endorsed by, or sponsored by any of these
companies.
