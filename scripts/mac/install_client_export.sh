#!/bin/bash
# Install (or reinstall) the nightly client-files export on this Mac.
#   bash scripts/mac/install_client_export.sh            # install / update
#   bash scripts/mac/install_client_export.sh --remove   # stop and remove it
# Run `python3 scripts/client_export_mac.py init` first. See docs/CLIENT_EXPORT_MAC.md.
set -euo pipefail

LABEL="com.mtlegal.client-export"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
TEMPLATE="$REPO/scripts/mac/$LABEL.plist"
TARGET="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

if [[ "${1:-}" == "--remove" ]]; then
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$TARGET"
    echo "Removed the nightly export. ~/MT Legal Clients is left as it is."
    exit 0
fi

# The project's virtualenv if it has one, else python3 on the PATH.
if [[ -x "$REPO/.venv/bin/python" ]]; then
    PYTHON="$REPO/.venv/bin/python"
else
    PYTHON="$(command -v python3)"
fi
"$PYTHON" -c "import cryptography, requests" 2>/dev/null || {
    echo "Python at $PYTHON is missing cryptography or requests. Install them with:"
    echo "  \"$PYTHON\" -m pip install cryptography requests"
    exit 1
}
[[ -f "$HOME/Library/Application Support/MT Legal Export/key.json" ]] || {
    echo "No export key yet. Run: \"$PYTHON\" \"$REPO/scripts/client_export_mac.py\" init"
    exit 1
}

mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
sed -e "s#__PYTHON__#$PYTHON#g" \
    -e "s#__SCRIPT__#$REPO/scripts/client_export_mac.py#g" \
    -e "s#__HOME__#$HOME#g" "$TEMPLATE" > "$TARGET"
plutil -lint "$TARGET" >/dev/null
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$TARGET"
echo "Installed: runs daily at 2:15. Log: ~/Library/Logs/mt-legal-export.log"
echo "Run it now with: launchctl kickstart $DOMAIN/$LABEL"
