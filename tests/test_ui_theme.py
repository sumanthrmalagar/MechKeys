"""Theme resolution and palette contrast gates for the preview themes."""

from __future__ import annotations

import os
import unittest
from unittest import mock

try:
    from mechkeys import pack_ui
except Exception:  # tkinter may be absent on a minimal Linux install
    pack_ui = None


def _luminance(value: str) -> float:
    raw = value.lstrip("#")
    channels = [int(raw[index : index + 2], 16) / 255 for index in (0, 2, 4)]

    def linear(channel: float) -> float:
        if channel <= 0.04045:
            return channel / 12.92
        return ((channel + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(channel) for channel in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: str, second: str) -> float:
    high, low = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@unittest.skipIf(pack_ui is None, "tkinter is not available")
class ThemeResolutionTests(unittest.TestCase):
    def test_os_scheme_defaults(self):
        with mock.patch.dict(os.environ, {"MECHKEYS_THEME": ""}):
            self.assertEqual(pack_ui.resolve_theme(dark=True), "midnight")
            self.assertEqual(pack_ui.resolve_theme(dark=False), "light")

    def test_environment_selects_a_prototype_theme(self):
        for name in ("midnight", "paper", "nord"):
            with mock.patch.dict(os.environ, {"MECHKEYS_THEME": name}):
                self.assertEqual(pack_ui.resolve_theme(dark=False), name)

    def test_theme_aliases_and_unknown_values(self):
        with mock.patch.dict(os.environ, {"MECHKEYS_THEME": "dark"}):
            self.assertEqual(pack_ui.resolve_theme(dark=False), "midnight")
        with mock.patch.dict(os.environ, {"MECHKEYS_THEME": "light"}):
            self.assertEqual(pack_ui.resolve_theme(dark=True), "light")
        with mock.patch.dict(os.environ, {"MECHKEYS_THEME": "not-a-theme"}):
            self.assertEqual(pack_ui.resolve_theme(dark=False), "light")

    def test_explicit_argument_wins_over_the_environment(self):
        with mock.patch.dict(os.environ, {"MECHKEYS_THEME": "nord"}):
            self.assertEqual(pack_ui.resolve_theme("paper"), "paper")

    def test_palette_text_contrast(self):
        pairs = (
            ("foreground", "background"),
            ("muted", "background"),
            ("foreground", "surface"),
            ("accent_text", "accent"),
            ("verified", "background"),
            ("unverified", "background"),
        )
        for name, palette in pack_ui.THEMES.items():
            for foreground, background in pairs:
                with self.subTest(theme=name, pair=f"{foreground}/{background}"):
                    self.assertGreaterEqual(
                        _contrast(palette[foreground], palette[background]),
                        4.5,
                    )


if __name__ == "__main__":
    unittest.main()
