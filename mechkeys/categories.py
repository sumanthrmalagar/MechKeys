"""Sound categories, user-facing groups and hotkey action names."""

from __future__ import annotations

# Actions that can be bound to a global hotkey. The first one is the legacy
# ``hotkey`` setting; the rest live in ``action_hotkeys``.
HOTKEY_ACTIONS = (
    "toggle",
    "volume_up",
    "volume_down",
    "next_pack",
    "previous_pack",
    "next_profile",
    "reload",
    "pause",
    "resume",
)

HOTKEY_ACTION_LABELS = {
    "toggle": "Mute / unmute",
    "volume_up": "Volume up",
    "volume_down": "Volume down",
    "next_pack": "Next sound pack",
    "previous_pack": "Previous sound pack",
    "next_profile": "Next profile",
    "reload": "Reload config & sounds",
    "pause": "Pause for 30 minutes",
    "resume": "Resume sounds",
}

# Hook categories -> settings groups. A group can be enabled/disabled and has
# its own gain multiplier. Keep this in sync with hook.py/linux_hook.py.
CATEGORY_GROUPS = {
    "regular": "regular",
    "space": "editing",
    "enter": "editing",
    "backspace": "editing",
    "tab": "editing",
    "delete": "editing",
    "shift": "modifiers",
    "ctrl": "modifiers",
    "alt": "modifiers",
    "win": "modifiers",
    "arrow": "navigation",
    "nav": "navigation",
    "esc": "navigation",
    "menu": "navigation",
    "function": "function",
    "print_screen": "function",
    "pause": "function",
    "media": "media",
    "numpad": "numpad",
    "mouse_left": "mouse",
    "mouse_right": "mouse",
    "mouse_middle": "mouse",
    "mouse_side": "mouse",
    "mouse_wheel_up": "mouse",
    "mouse_wheel_down": "mouse",
    "lock": "locks",
}

GROUP_ORDER = (
    "regular",
    "editing",
    "modifiers",
    "navigation",
    "function",
    "media",
    "numpad",
    "mouse",
    "locks",
)

GROUP_LABELS = {
    "regular": "Letters, digits and punctuation",
    "editing": "Space, Enter, Backspace, Tab, Delete",
    "modifiers": "Ctrl / Alt / Shift / Win",
    "navigation": "Arrows, Home/End, Page keys, Esc, Menu",
    "function": "F1-F24, Print Screen, Pause",
    "media": "Media and browser keys",
    "numpad": "Numeric keypad",
    "mouse": "Mouse buttons and wheel (opt-in)",
    "locks": "Caps Lock, Num Lock, Scroll Lock",
}


def group_for_kind(kind: str | None) -> str:
    """Return the settings group for a hook sound category."""
    if not kind:
        return "regular"
    return CATEGORY_GROUPS.get(kind, "regular")


def category_enabled(config, kind: str | None) -> bool:
    """Whether a category should make a sound for this config."""
    enabled = getattr(config, "category_enabled", None)
    if not isinstance(enabled, dict):
        return True
    return bool(enabled.get(group_for_kind(kind), True))


def category_gain(config, kind: str | None) -> float:
    """Gain multiplier for a category (1.0 when unset)."""
    gains = getattr(config, "category_gain", None)
    if not isinstance(gains, dict):
        return 1.0
    try:
        value = float(gains.get(group_for_kind(kind), 1.0))
    except (TypeError, ValueError):
        return 1.0
    return min(2.0, max(0.0, value))
