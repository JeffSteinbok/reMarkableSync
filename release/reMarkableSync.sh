#!/bin/bash

# Resolve the bundle relative to this launcher, even when run from elsewhere.
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
BUNDLE_DIR="$SCRIPT_DIR/reMarkableSync"
EXECUTABLE="$BUNDLE_DIR/RemarkableSync"

echo "Preparing reMarkableSync..."
xattr -cr "$BUNDLE_DIR" 2>/dev/null
chmod +x "$EXECUTABLE" 2>/dev/null

exec "$EXECUTABLE" "$@"
