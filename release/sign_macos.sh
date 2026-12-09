#!/bin/bash
# Sign, notarize, staple, and verify the app produced by
# `build_macos.sh --app-only`, then build, sign, notarize, and staple the DMG.
# Release CI only; see release/MACOS_SIGNING.md for the secrets it reads.
# The app is signed with the hardened runtime and no entitlements.
set +x
set -euo pipefail

missing=false
for name in MACOS_CERTIFICATE_P12_BASE64 MACOS_CERTIFICATE_PASSWORD \
    MACOS_NOTARY_KEY_P8_BASE64 MACOS_NOTARY_KEY_ID MACOS_NOTARY_ISSUER_ID; do
    if [[ -z "${!name:-}" ]]; then
        echo "::error::Missing macos-release environment secret: $name" >&2
        missing=true
    fi
done
if "$missing"; then
    exit 1
fi
if [[ "${1:-}" == --check-credentials ]]; then
    exit 0
fi

cd "$(dirname "$0")/.."
app=dist/RemarkableSync.app
dmg=dist/reMarkableSync-macOS.dmg
test -d "$app"

umask 077
signing_dir="$(mktemp -d)"
keychain="$signing_dir/signing.keychain-db"
mounted=false
cleanup() {
    if [[ -e "$keychain" ]]; then
        security delete-keychain "$keychain" || true
    fi
    if "$mounted"; then
        hdiutil detach "$mount_dir" >/dev/null 2>&1 || true
    fi
    rm -rf "$signing_dir"
}
trap cleanup EXIT
printf '%s' "$MACOS_CERTIFICATE_P12_BASE64" | base64 -D > "$signing_dir/certificate.p12"
printf '%s' "$MACOS_NOTARY_KEY_P8_BASE64" | base64 -D > "$signing_dir/notary.p8"
unset MACOS_CERTIFICATE_P12_BASE64 MACOS_NOTARY_KEY_P8_BASE64
key_id="$MACOS_NOTARY_KEY_ID"
issuer_id="$MACOS_NOTARY_ISSUER_ID"
unset MACOS_NOTARY_KEY_ID MACOS_NOTARY_ISSUER_ID

keychain_password="$(openssl rand -hex 32)"
security create-keychain -p "$keychain_password" "$keychain"
security set-keychain-settings "$keychain"
security unlock-keychain -p "$keychain_password" "$keychain"
security import "$signing_dir/certificate.p12" -k "$keychain" \
    -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign
unset MACOS_CERTIFICATE_PASSWORD
rm "$signing_dir/certificate.p12"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s \
    -k "$keychain_password" "$keychain" >/dev/null
unset keychain_password

identity="$(security find-identity -v -p codesigning "$keychain" |
    awk '/"Developer ID Application: / { print $2 }')"
if [[ ! "$identity" =~ ^[[:xdigit:]]{40}$ ]]; then
    echo "::error::Expected exactly one valid Developer ID Application identity in the PKCS#12 export." >&2
    exit 1
fi
sign=(codesign --force --timestamp --keychain "$keychain" --sign "$identity")

# PyInstaller cross-links Frameworks and Resources. Visit real files once,
# then sign each containing bundle after its contents in depth-first order.
find -d "$app/Contents" \( -type f -o -type d -name '*.framework' \
    -o -type d -name '*.app' -o -type d -name '*.bundle' -o -type d -name '*.xpc' \) \
    -print0 > "$signing_dir/bundle-paths"
main_executable="$app/Contents/MacOS/RemarkableSync"
while IFS= read -r -d '' path; do
    if [[ "$path" == "$main_executable" ]]; then
        continue
    fi
    if [[ -f "$path" ]]; then
        kind="$(file -b "$path")"
        if [[ "$kind" != Mach-O* ]]; then
            continue
        fi
    fi
    "${sign[@]}" --options runtime "$path"
done < "$signing_dir/bundle-paths"
"${sign[@]}" --options runtime "$app"
codesign --verify --deep --strict --verbose=2 "$app"

notarize() {
    local artifact="$1"
    local result="$signing_dir/notary-result.json"
    local status=0
    xcrun notarytool submit "$artifact" --key "$signing_dir/notary.p8" \
        --key-id "$key_id" --issuer "$issuer_id" --wait --timeout 30m \
        --output-format json > "$result" || status=$?
    local submission
    submission="$(python - "$artifact" "$result" <<'PY'
import json
import sys

try:
    with open(sys.argv[2], encoding="utf-8") as response:
        result = json.load(response)
except (OSError, ValueError):
    result = {}
print(
    f"Notarization for {sys.argv[1]}: {result.get('status', 'no response')}"
    f" (submission {result.get('id', 'unknown')})",
    file=sys.stderr,
)
print(result.get("id", ""))
sys.exit(0 if result.get("status") == "Accepted" else 1)
PY
)" || status=1
    if [[ "$status" != 0 ]]; then
        echo "::error::Apple notarization did not accept $artifact." >&2
        if [[ -n "$submission" ]]; then
            # The developer log lists each rejected file and the reason.
            xcrun notarytool log "$submission" --key "$signing_dir/notary.p8" \
                --key-id "$key_id" --issuer "$issuer_id" >&2 || true
        fi
        exit 1
    fi
}

assess_notarized() {
    local output
    if ! output="$(spctl --assess --verbose=4 "$@" 2>&1)"; then
        printf '%s\n' "$output" >&2
        return 1
    fi
    printf '%s\n' "$output"
    if [[ "$output" == *'override=security disabled'* ]] ||
        ! grep -Fxq 'source=Notarized Developer ID' <<< "$output"; then
        echo "::error::Gatekeeper did not confirm Notarized Developer ID." >&2
        return 1
    fi
}

# Staple the app before packaging so the copied app carries its own ticket.
ditto -c -k --keepParent "$app" "$signing_dir/RemarkableSync.zip"
notarize "$signing_dir/RemarkableSync.zip"
xcrun stapler staple "$app"
xcrun stapler validate "$app"
codesign --verify --deep --strict --verbose=2 "$app"
assess_notarized --type execute "$app"

# Use normal file creation permissions for the image and the installation smoke test.
umask 022
REMARKABLESYNC_SMOKE_GUI=1 release/build_macos.sh --image-only
"${sign[@]}" "$dmg"
codesign --verify --verbose=2 "$dmg"
notarize "$dmg"
xcrun stapler staple "$dmg"
xcrun stapler validate "$dmg"
codesign --verify --verbose=2 "$dmg"
assess_notarized --type open --context context:primary-signature "$dmg"

# Check the app exactly as users receive it from the stapled image.
mount_dir="$signing_dir/mounted"
mkdir "$mount_dir"
hdiutil attach -readonly -nobrowse -mountpoint "$mount_dir" "$dmg"
mounted=true
codesign --verify --deep --strict --verbose=2 "$mount_dir/RemarkableSync.app"
xcrun stapler validate "$mount_dir/RemarkableSync.app"
assess_notarized --type execute "$mount_dir/RemarkableSync.app"
hdiutil detach "$mount_dir"
mounted=false
