#!/bin/bash
# Build the native macOS app and a drag-to-Applications disk image.
set -euo pipefail

cd "$(dirname "$0")/.."
repo_dir="$PWD"
case "${1:-}" in
    ""|--app-only)
        REMARKABLESYNC_BUILD_MACOS_APP=1 python -m PyInstaller \
            --clean --noconfirm release/reMarkableSync.spec
        if [[ "${1:-}" == --app-only ]]; then
            exit 0
        fi
        ;;
    --image-only|--smoke-only) ;;
    *)
        echo "Usage: $0 [--app-only|--image-only|--smoke-only]" >&2
        exit 2
        ;;
esac

staging_dir="$(mktemp -d)"
mount_dir="$staging_dir/mounted"
mounted=false
cleanup() {
    if "$mounted"; then
        hdiutil detach "$mount_dir" || return
    fi
    rm -rf "$staging_dir"
}
trap cleanup EXIT

app="RemarkableSync.app"
mkdir "$mount_dir"
if [[ "${1:-}" != --smoke-only ]]; then
    mkdir "$staging_dir/image"
    ditto "dist/$app" "$staging_dir/image/$app"
    ln -s /Applications "$staging_dir/image/Applications"
    hdiutil create -ov -format UDZO -volname RemarkableSync \
        -srcfolder "$staging_dir/image" dist/reMarkableSync-macOS.dmg
fi

# Exercise a copy of the app outside the checkout and the mounted image.
hdiutil attach -readonly -nobrowse -mountpoint "$mount_dir" dist/reMarkableSync-macOS.dmg
mounted=true
test "$(readlink "$mount_dir/Applications")" = /Applications
install_dir="$staging_dir/Test Applications"
ditto "$mount_dir/$app" "$install_dir/$app"
if [[ "${1:-}" == --smoke-only ]]; then
    # Finder replaces the bundle during a drag-to-Applications upgrade.
    touch "$install_dir/$app/Contents/upgrade-smoke-marker"
    rm -rf "${install_dir:?}/$app"
    ditto "$mount_dir/$app" "$install_dir/$app"
    test ! -e "$install_dir/$app/Contents/upgrade-smoke-marker"
    test "$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' \
        "$install_dir/$app/Contents/Info.plist")" = "$RELEASE_VERSION"
fi
hdiutil detach "$mount_dir"
mounted=false
(
    cd "$install_dir"
    export HOME="$staging_dir/test-home"
    mkdir "$HOME"
    executable="./$app/Contents/MacOS/RemarkableSync"
    env -u PYTHONPATH -u PYTHONHOME "$executable" --version
    env -u PYTHONPATH -u PYTHONHOME "$executable" watch --help
    if [[ "${REMARKABLESYNC_SMOKE_GUI:-0}" == 1 ]]; then
        python "$repo_dir/release/smoke_macos_app.py" "$executable"
    fi
)
if [[ "${1:-}" == --smoke-only ]]; then
    rm -rf "${install_dir:?}/$app"
    test ! -e "$install_dir/$app"
fi
