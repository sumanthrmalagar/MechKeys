"""Release gates for sound-pack licensing and artifact contents.

These tests fail closed: adding a pack to the bundled directory without adding
it to the reviewed release manifest (or shipping an unverified pack) breaks the
suite instead of silently producing an unlicensed artifact.
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mechkeys.config import DEFAULT_SOUND_PACK
from mechkeys.packs import DEFAULT_PACK_ID


def release_packs() -> list[str]:
    lines = (ROOT / "sounds" / "RELEASE_PACKS.txt").read_text(encoding="utf-8")
    return [
        line.strip()
        for line in lines.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


class SoundPackReleaseGateTests(unittest.TestCase):
    def test_manifest_is_non_empty_and_unique(self):
        packs = release_packs()
        self.assertGreaterEqual(len(packs), 1)
        self.assertEqual(len(packs), len(set(packs)))

    def test_bundled_directory_matches_release_manifest(self):
        bundled = {
            path.name
            for path in (ROOT / "sounds" / "packs").iterdir()
            if path.is_dir()
        }
        self.assertEqual(bundled, set(release_packs()))

    def test_every_release_pack_has_verified_permissive_license(self):
        for pack_id in release_packs():
            folder = ROOT / "sounds" / "packs" / pack_id
            metadata = json.loads(
                (folder / "pack.json").read_text(encoding="utf-8")
            )
            self.assertEqual(metadata.get("id"), pack_id)
            self.assertIn(
                str(metadata.get("license", "")).casefold(),
                {"mit", "cc0-1.0", "cc0"},
                pack_id,
            )
            self.assertTrue(metadata.get("license_url"), pack_id)
            self.assertTrue(metadata.get("attribution"), pack_id)
            self.assertTrue(metadata.get("copyright"), pack_id)
            self.assertTrue(metadata.get("verified"), pack_id)
            self.assertTrue(metadata.get("license_evidence"), pack_id)
            self.assertTrue((folder / "LICENSE.txt").is_file(), pack_id)
            self.assertTrue((folder / "ATTRIBUTION.md").is_file(), pack_id)
            self.assertTrue(any(folder.rglob("*.wav")), pack_id)

    def test_default_pack_is_approved_and_consistent(self):
        packs = release_packs()
        self.assertEqual(DEFAULT_SOUND_PACK, DEFAULT_PACK_ID)
        self.assertIn(DEFAULT_SOUND_PACK, packs)
        example = json.loads(
            (ROOT / "config.example.json").read_text(encoding="utf-8")
        )
        self.assertEqual(example["sound_pack"], DEFAULT_SOUND_PACK)

    def test_unverified_audio_is_not_tracked(self):
        """The five Personal use imports must stay deleted and out of Git."""
        tracked = subprocess.run(
            ["git", "ls-files", "sounds/packs-unverified"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode != 0:
            self.skipTest("not a Git checkout")
        self.assertEqual(tracked.stdout.strip(), "")
        ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("sounds/packs-unverified/", ignore)
        self.assertFalse((ROOT / "sounds" / "packs-unverified").exists())

    def test_build_scripts_use_the_release_manifest(self):
        ps1 = (ROOT / "build-release.ps1").read_text(encoding="utf-8")
        sh = (ROOT / "build-release.sh").read_text(encoding="utf-8")
        self.assertIn("RELEASE_PACKS.txt", ps1)
        self.assertIn("RELEASE_PACKS.txt", sh)
        self.assertNotIn("--add-data', 'sounds;sounds'", ps1)
        self.assertNotIn('--add-data "sounds:sounds"', sh)
        self.assertNotIn("Copy-Item (Join-Path $Root 'sounds') $Stage", ps1)
        self.assertNotIn('cp -a "$ROOT/sounds" "$STAGE/"', sh)

    def test_public_documentation_split(self):
        tracked = subprocess.run(
            ["git", "ls-files"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.returncode != 0:
            self.skipTest("not a Git checkout")
        tracked_files = set(tracked.stdout.splitlines())
        for internal in (
            "PUBLIC_LAUNCH_AUDIT.md",
            "HISTORY_CLEANUP_PLAN.md",
            "RELEASE_VERIFICATION.md",
            "MANUAL_TEST_CHECKLIST.md",
            "RELEASE_READINESS_REPORT.md",
            "SECURITY_AUDIT.md",
        ):
            self.assertNotIn(internal, tracked_files)
        for public in (
            "README.md",
            "SECURITY.md",
            "PACK_SCHEMA.md",
            "AUDIO_LICENSE_AUDIT.md",
            "PRIVACY_AUDIT.md",
            "sounds/UNVERIFIED_PACKS.md",
            "sounds/packs/THIRD_PARTY_NOTICES.md",
        ):
            self.assertIn(public, tracked_files)

    def test_installer_preflight_and_ci_coverage(self):
        iss = (ROOT / "installer" / "MechKeys.iss").read_text(encoding="utf-8")
        self.assertIn("RELEASE_PACKS.txt", iss)
        for pack in (
            "hyperx-alloy-cherry-mx-blue",
            "iqunix-q66-holy-panda",
            "keychron-q3-blue-x",
            "wob-rainy-75-pro",
            "wuque-ikki68-aurora",
        ):
            self.assertIn(pack, iss)
        self.assertIn("CloseApplications=force", iss)

        workflow = (ROOT / ".github" / "workflows" / "windows.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("innosetup", workflow.casefold())
        self.assertIn("MechKeys-*-Setup.exe", workflow)
        self.assertIn("Smoke test the installer", workflow)

    def test_release_workflow_is_draft_only_and_reuses_builds(self):
        release = (ROOT / ".github" / "workflows" / "release.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("tags:", release)
        self.assertIn('"v*"', release)
        self.assertIn("workflow_dispatch:", release)
        self.assertIn("uses: ./.github/workflows/windows.yml", release)
        self.assertIn("uses: ./.github/workflows/linux.yml", release)
        self.assertIn("gh release create", release)
        self.assertIn("--draft", release)
        self.assertIn("--verify-tag", release)
        self.assertIn("contents: write", release)
        self.assertIn("generate-notes", release)
        self.assertIn("sha256sum -c", release)
        self.assertIn("refusing to overwrite", release)
        # Tag releases fail before packaging if the signing secrets are gone,
        # rather than silently building unsigned and failing at publish.
        self.assertIn("Verify Windows signing secrets", release)
        self.assertIn("MECHKEYS_SIGN_CERT", release)
        self.assertIn("MECHKEYS_SIGN_PASSWORD", release)

        windows = (ROOT / ".github" / "workflows" / "windows.yml").read_text(
            encoding="utf-8"
        )
        linux = (ROOT / ".github" / "workflows" / "linux.yml").read_text(
            encoding="utf-8"
        )
        for workflow in (windows, linux):
            self.assertIn("workflow_call:", workflow)
            self.assertIn("timeout-minutes:", workflow)
            self.assertIn("retention-days: 30", workflow)
            self.assertIn("inputs.package", workflow)
        self.assertIn("SIGNING_STATUS.txt", windows)
        self.assertIn("linux-*.tar.gz", linux)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("**self-signed**", readme)
        self.assertIn("MechKeys-code-signing.cer", readme)
        self.assertIn("SmartScreen", readme)
        self.assertIn("MECHKEYS_SIGN_SELF_SIGNED", windows)
        self.assertIn("SELF-SIGNED", windows)
        self.assertIn("MechKeys-code-signing.cer", windows)
        # The signing cert is imported with the store APIs; any write to the
        # Root trust store hangs on the headless runner.
        self.assertIn("X509Store", windows)
        self.assertNotIn("addstore", windows)
        # Writes to the Root store block on headless runners; trust is
        # verified separately instead of installed into the runner.
        self.assertNotIn("CurrentUser\\Root", windows)
        self.assertNotIn("TrustedPublisher", windows)

    def test_signing_timestamp_url_is_valid(self):
        ps1 = (ROOT / "build-release.ps1").read_text(encoding="utf-8")
        self.assertIn("http://timestamp.digicert.com", ps1)
        self.assertNotIn("https://timestamp.digicert.com", ps1)

    def test_signing_password_is_not_a_signtool_command_line_argument(self):
        ps1 = (ROOT / "build-release.ps1").read_text(encoding="utf-8")
        self.assertIn("Import-PfxCertificate", ps1)
        self.assertIn("/sha1", ps1)
        self.assertNotIn("/p $password", ps1)
        self.assertNotIn(
            "/p $env:MECHKEYS_SIGN_PASSWORD", ps1
        )

    def test_self_signed_signature_is_verified_by_thumbprint(self):
        ps1 = (ROOT / "build-release.ps1").read_text(encoding="utf-8")
        self.assertIn("Get-AuthenticodeSignature", ps1)
        self.assertNotIn("verify /pa", ps1)

    def test_debian_metadata_is_present(self):
        sh = (ROOT / "build-release.sh").read_text(encoding="utf-8")
        self.assertIn("Homepage:", sh)
        self.assertIn("Maintainer:", sh)
        self.assertIn("changelog.Debian.gz", sh)
        self.assertIn("usr/share/doc/mechkeys/copyright", sh)
        self.assertIn("Section: sound", sh)

    def test_readme_does_not_claim_unverified_packs_are_bundled(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("ships sixteen switch packs", readme)
        self.assertNotIn("Keychron Q3 Blue X selected by default", readme)
        self.assertIn("sounds/RELEASE_PACKS.txt", readme)
        self.assertIn("eleven", readme)
        self.assertIn("Supports the Mechvibes V2/V1 community pack format.", readme)
        self.assertIn("not affiliated with or endorsed by it", readme)


if __name__ == "__main__":
    unittest.main()
