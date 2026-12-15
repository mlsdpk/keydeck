#!/usr/bin/env bash
# Remove the keydeck CLI, TeXKey.app and the Claude Code skill. Decks, the template
# folder and ~/.config/keydeck are left in place.
set -euo pipefail
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

pkill -x TeXKey 2>/dev/null || true
osascript -e 'tell application "System Events" to delete (every login item whose name is "TeXKey")' >/dev/null 2>&1 || true
rm -rf "$HOME/Applications/TeXKey.app"
rm -rf "$HOME/.claude/skills/keydeck"
if command -v uv >/dev/null; then
  uv tool uninstall keydeck 2>/dev/null || true
fi

echo "keydeck is uninstalled. Your decks, template and ~/.config/keydeck were kept."
