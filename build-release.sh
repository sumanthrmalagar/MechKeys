#!/usr/bin/env bash
# Build MechKeys on Linux (PyInstaller cannot cross-compile from Windows).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# pynput imports its X11 backend at import time, so headless builders need a
# virtual display for the unit tests and icon generation. Re-exec under Xvfb
# when one is available; otherwise continue and let the affected step report
# the real error.
if [ -z "${DISPLAY:-}" ] && command -v xvfb-run >/dev/null 2>&1; then
    exec xvfb-run -a bash "$0" "$@"
fi

MODE="onedir"
BUILD_DEB=0
BUILD_APPIMAGE=0
RUN_TESTS=1
ALLOW_DIRTY=0

usage() {
    cat <<'EOF'
Usage: ./build-release.sh [options]

Options:
  --mode onedir|onefile   Build a folder or a single executable (default: onedir)
  --deb                   Also build a Debian/Ubuntu .deb package
  --appimage              Also build an AppImage (requires appimagetool)
  --skip-tests            Do not run the unit tests
  --allow-dirty           Allow building from an unclean Git tree
  -h, --help              Show this help
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --mode)
            MODE="${2:-}"
            shift 2
            ;;
        --deb)
            BUILD_DEB=1
            shift
            ;;
        --appimage)
            BUILD_APPIMAGE=1
            shift
            ;;
        --skip-tests)
            RUN_TESTS=0
            shift
            ;;
        --allow-dirty)
            ALLOW_DIRTY=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [ "$MODE" != "onedir" ] && [ "$MODE" != "onefile" ]; then
    echo "Invalid --mode: $MODE" >&2
    exit 2
fi

if [ "$ALLOW_DIRTY" -eq 0 ]; then
    if ! command -v git >/dev/null 2>&1; then
        echo "git is required for a release build; use --allow-dirty only for local experiments." >&2
        exit 1
    fi
    DIRTY="$(git status --porcelain)"
    if [ -n "$DIRTY" ]; then
        echo "Working tree is not clean; commit or use --allow-dirty:" >&2
        printf '%s\n' "$DIRTY" | head -n 10 >&2
        exit 1
    fi
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required. Install Python 3.10+ first." >&2
    exit 1
fi

VENV="$ROOT/.venv-linux"
if [ ! -x "$VENV/bin/python" ]; then
    echo "== Creating $VENV"
    python3 -m venv "$VENV" || {
        echo "Could not create a venv. On Debian/Ubuntu: sudo apt install python3-venv" >&2
        exit 1
    }
fi
PY="$VENV/bin/python"

echo "== Installing Python dependencies"
"$PY" -m pip install --upgrade pip
"$PY" -m pip install -r requirements-dev.txt

VERSION="$("$PY" -c 'import re, pathlib; print(re.search(r"__version__ = \"([^\"]+)\"", pathlib.Path("mechkeys/__init__.py").read_text()).group(1))')"
case "$(uname -m)" in
    x86_64|amd64) ARCH_LABEL="x86_64" ;;
    aarch64|arm64) ARCH_LABEL="aarch64" ;;
    *) ARCH_LABEL="$(uname -m)" ;;
esac
echo "== MechKeys $VERSION ($MODE, $ARCH_LABEL)"

MANIFEST="$ROOT/sounds/RELEASE_PACKS.txt"
if [ ! -f "$MANIFEST" ]; then
    echo "sounds/RELEASE_PACKS.txt is missing; refusing to build an unlicensed release." >&2
    exit 1
fi
RELEASE_PACKS=()
while IFS= read -r line; do
    line="${line%%#*}"
    line="$(printf '%s' "$line" | xargs)"
    [ -n "$line" ] && RELEASE_PACKS+=("$line")
done < "$MANIFEST"
if [ "${#RELEASE_PACKS[@]}" -eq 0 ]; then
    echo "sounds/RELEASE_PACKS.txt does not list any packs." >&2
    exit 1
fi
DEFAULT_PACK="$("$PY" -c 'import json; print(json.load(open("config.example.json", encoding="utf-8"))["sound_pack"])')"
printf '%s\n' "${RELEASE_PACKS[@]}" | grep -qx "$DEFAULT_PACK" || {
    echo "The default pack '$DEFAULT_PACK' is not approved in sounds/RELEASE_PACKS.txt." >&2
    exit 1
}

if [ "$RUN_TESTS" -eq 1 ]; then
    echo "== Unit tests"
    "$PY" -m unittest discover -s tests
fi

ICON="$ROOT/installer/mechkeys.png"
if [ ! -f "$ICON" ]; then
    GENERATED="$("$PY" main.py --write-icon)"
    cp "$GENERATED" "$ICON"
fi

# Stage only approved packs. The unverified local imports live outside Git.
SOUND_STAGE="$ROOT/build/release-sounds"
rm -rf "$SOUND_STAGE"
mkdir -p "$SOUND_STAGE/packs"
for name in ATTRIBUTION.md UNVERIFIED_PACKS.md RELEASE_PACKS.txt; do
    [ -f "$ROOT/sounds/$name" ] && cp "$ROOT/sounds/$name" "$SOUND_STAGE/"
done
cp "$ROOT/sounds/packs/THIRD_PARTY_NOTICES.md" "$SOUND_STAGE/packs/"
for pack in "${RELEASE_PACKS[@]}"; do
    if [ ! -d "$ROOT/sounds/packs/$pack" ]; then
        echo "Approved sound pack is missing: $pack" >&2
        exit 1
    fi
    cp -a "$ROOT/sounds/packs/$pack" "$SOUND_STAGE/packs/"
done

PYI_ARGS=(
    -m PyInstaller
    --noconfirm --clean --windowed
    --name MechKeys
    --icon "$ICON"
    --collect-all sounddevice
    --collect-all soundfile
    --collect-submodules evdev
    --hidden-import evdev
    --hidden-import mechkeys.linux_hook
)
if [ "$MODE" = "onefile" ]; then
    PYI_ARGS+=(--onefile --add-data "$SOUND_STAGE:sounds")
else
    PYI_ARGS+=(--onedir)
fi
PYI_ARGS+=(main.py)

rm -rf "$ROOT/dist/MechKeys" "$ROOT/dist/MechKeys.bin"
echo "== PyInstaller"
"$PY" "${PYI_ARGS[@]}"

if [ "$MODE" = "onefile" ]; then
    mv "$ROOT/dist/MechKeys" "$ROOT/dist/MechKeys.bin"
    mkdir -p "$ROOT/dist/MechKeys"
    mv "$ROOT/dist/MechKeys.bin" "$ROOT/dist/MechKeys/MechKeys"
fi

STAGE="$ROOT/dist/MechKeys"
echo "== Staging $STAGE"
if [ "$MODE" = "onedir" ]; then
    cp -a "$SOUND_STAGE" "$STAGE/sounds"
    for pack in "${RELEASE_PACKS[@]}"; do
        [ -d "$STAGE/sounds/packs/$pack" ] || {
            echo "Staged artifact is missing approved pack: $pack" >&2
            exit 1
        }
    done
    for dir in "$STAGE"/sounds/packs/*/; do
        name="$(basename "$dir")"
        printf '%s\n' "${RELEASE_PACKS[@]}" | grep -qx "$name" || {
            echo "Staged artifact contains unapproved pack: $name" >&2
            exit 1
        }
    done
    if [ -e "$STAGE/sounds/packs-unverified" ]; then
        echo "Staged artifact contains the unverified pack quarantine." >&2
        exit 1
    fi
fi
cp "$ROOT/config.example.json" "$ROOT/README.md" "$ROOT/LICENSE" "$ROOT/PACK_SCHEMA.md" "$ROOT/THIRD_PARTY_NOTICES.md" "$ROOT/installer/SOUND_NOTICE.txt" "$STAGE/"
for doc in AUDIO_LICENSE_AUDIT.md PRIVACY_AUDIT.md SECURITY.md; do
    [ -f "$ROOT/$doc" ] && cp "$ROOT/$doc" "$STAGE/"
done
if [ ! -f "$STAGE/PACK_SCHEMA.md" ]; then
    echo "PACK_SCHEMA.md was not staged" >&2
    exit 1
fi
cat > "$STAGE/mechkeys" <<'EOF'
#!/bin/sh
exec "$(dirname "$0")/MechKeys" "$@"
EOF
chmod +x "$STAGE/mechkeys" "$STAGE/MechKeys"

echo "== Artifact smoke test"
SMOKE_DATA="${TMPDIR:-/tmp}/mechkeys-smoke-$$"
rm -rf "$SMOKE_DATA"
VERSION_OUT="$(MECHKEYS_PORTABLE="$SMOKE_DATA" "$STAGE/MechKeys" --version 2>&1)"
case "$VERSION_OUT" in
    *"$VERSION"*) ;;
    *)
        echo "Packaged --version did not report $VERSION: $VERSION_OUT" >&2
        rm -rf "$SMOKE_DATA"
        exit 1
        ;;
esac
if ! MECHKEYS_PORTABLE="$SMOKE_DATA" "$STAGE/MechKeys" --validate >/dev/null 2>&1; then
    echo "Packaged --validate failed" >&2
    rm -rf "$SMOKE_DATA"
    exit 1
fi
rm -rf "$SMOKE_DATA"

TARBALL="$ROOT/dist/MechKeys-$VERSION-linux-$ARCH_LABEL.tar.gz"
rm -f "$TARBALL"
tar -C "$ROOT/dist" -czf "$TARBALL" "MechKeys"
echo "Portable: $TARBALL"

if [ "$BUILD_DEB" -eq 1 ]; then
    if ! command -v dpkg-deb >/dev/null 2>&1; then
        echo "dpkg-deb not found; skipping .deb" >&2
    else
        ARCH="$(dpkg --print-architecture)"
        DEB_ROOT="$ROOT/dist/deb/mechkeys"
        rm -rf "$ROOT/dist/deb"
        mkdir -p "$DEB_ROOT/DEBIAN" \
                 "$DEB_ROOT/usr/lib/mechkeys" \
                 "$DEB_ROOT/usr/bin" \
                 "$DEB_ROOT/usr/share/applications" \
                 "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps" \
                 "$DEB_ROOT/usr/share/doc/mechkeys"
        cp -a "$STAGE/." "$DEB_ROOT/usr/lib/mechkeys/"
        cp "$ROOT/installer/mechkeys.png" \
           "$DEB_ROOT/usr/share/icons/hicolor/256x256/apps/mechkeys.png"
        cat > "$DEB_ROOT/usr/share/doc/mechkeys/copyright" <<'EOF'
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: MechKeys
Source: https://github.com/sumanthrmalagar/MechKeys
Files: *
Copyright: 2026 MechKeys contributors
License: MIT
EOF
        sed 's/^/ /' "$ROOT/LICENSE" \
            >> "$DEB_ROOT/usr/share/doc/mechkeys/copyright"
        cat >> "$DEB_ROOT/usr/share/doc/mechkeys/copyright" <<'EOF'
Comment: Bundled software components and license texts are listed in
 /usr/lib/mechkeys/THIRD_PARTY_NOTICES.md. Bundled sound packs are third-party
 works under their own MIT/CC0 licenses; see
 /usr/lib/mechkeys/sounds/packs/THIRD_PARTY_NOTICES.md and
 /usr/lib/mechkeys/AUDIO_LICENSE_AUDIT.md for the pack-by-pack record.
EOF
        cat > "$DEB_ROOT/DEBIAN/changelog" <<EOF
mechkeys ($VERSION) unstable; urgency=medium

  * Release $VERSION.

 -- MechKeys maintainers <sumanthrmalagar@users.noreply.github.com>  $(date -R)
EOF
        gzip -9 -n -c "$DEB_ROOT/DEBIAN/changelog" \
            > "$DEB_ROOT/usr/share/doc/mechkeys/changelog.Debian.gz"
        rm -f "$DEB_ROOT/DEBIAN/changelog"
        cat > "$DEB_ROOT/usr/bin/mechkeys" <<'EOF'
#!/bin/sh
exec /usr/lib/mechkeys/MechKeys "$@"
EOF
        chmod +x "$DEB_ROOT/usr/bin/mechkeys"
        cat > "$DEB_ROOT/usr/share/applications/mechkeys.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Version=1.0
Name=MechKeys
Comment=System-wide mechanical keyboard sounds
Exec=/usr/bin/mechkeys
Icon=mechkeys
Terminal=false
Categories=Utility;
StartupNotify=false
EOF
        INSTALLED_SIZE="$(du -sk "$DEB_ROOT/usr" | cut -f1)"
        cat > "$DEB_ROOT/DEBIAN/control" <<EOF
Package: mechkeys
Version: $VERSION
Section: sound
Priority: optional
Architecture: $ARCH
Installed-Size: $INSTALLED_SIZE
Depends: libportaudio2, libsndfile1, libevdev2, libx11-6, libxkbcommon0, python3-gi, libgirepository-1.0-1, gir1.2-ayatanaappindicator3-0.1 | gir1.2-appindicator3-0.1
Recommends: xdotool
Maintainer: MechKeys maintainers <sumanthrmalagar@users.noreply.github.com>
Homepage: https://github.com/sumanthrmalagar/MechKeys
Description: System-wide mechanical keyboard sounds
 Mechanical keyboard sounds for every keystroke, system-wide.
 Sound packs are community recordings; see THIRD_PARTY_NOTICES.md
 and AUDIO_LICENSE_AUDIT.md for licenses and attribution.
EOF
        chmod 0644 "$DEB_ROOT/usr/share/doc/mechkeys/copyright" \
            "$DEB_ROOT/usr/share/doc/mechkeys/changelog.Debian.gz"
        DEB="$ROOT/dist/MechKeys-$VERSION-$ARCH.deb"
        dpkg-deb --build --root-owner-group "$DEB_ROOT" "$DEB"
        echo "Debian package: $DEB"
    fi
fi

if [ "$BUILD_APPIMAGE" -eq 1 ]; then
    if ! command -v appimagetool >/dev/null 2>&1; then
        echo "appimagetool not found; skipping AppImage" >&2
    else
        APPDIR="$ROOT/dist/AppDir"
        rm -rf "$APPDIR"
        mkdir -p "$APPDIR/usr/lib/mechkeys" \
                 "$APPDIR/usr/share/icons/hicolor/256x256/apps"
        cp -a "$STAGE/." "$APPDIR/usr/lib/mechkeys/"
        cp "$ROOT/installer/mechkeys.png" \
           "$APPDIR/usr/share/icons/hicolor/256x256/apps/mechkeys.png"
        cp "$ROOT/installer/mechkeys.png" "$APPDIR/mechkeys.png"
        cat > "$APPDIR/AppRun" <<'EOF'
#!/bin/sh
exec "$APPDIR/usr/lib/mechkeys/MechKeys" "$@"
EOF
        chmod +x "$APPDIR/AppRun"
        cat > "$APPDIR/mechkeys.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=MechKeys
Comment=System-wide mechanical keyboard sounds
Exec=AppRun
Icon=mechkeys
Terminal=false
Categories=Utility;
EOF
        APPIMAGE="$ROOT/dist/MechKeys-$VERSION-$ARCH_LABEL.AppImage"
        ARCH=x86_64 appimagetool "$APPDIR" "$APPIMAGE"
        echo "AppImage: $APPIMAGE"
    fi
fi

echo "== SHA256"
HASH_FILE="$ROOT/dist/SHA256SUMS-$VERSION.txt"
: > "$HASH_FILE"
for artifact in "$ROOT"/dist/MechKeys-"$VERSION"-*; do
    [ -f "$artifact" ] || continue
    case "$artifact" in
        *.tar.gz|*.deb|*.AppImage|*.zip)
            (cd "$ROOT/dist" && sha256sum "$(basename "$artifact")") >> "$HASH_FILE"
            ;;
    esac
done
if [ -s "$HASH_FILE" ]; then
    cat "$HASH_FILE"
else
    rm -f "$HASH_FILE"
fi
