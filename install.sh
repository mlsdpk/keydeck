#!/usr/bin/env bash
# Install keydeck: the CLI, the TeXKey menu-bar app and the Claude Code skill.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

  --dev          install the CLI in editable mode (for working on keydeck)
  --no-app       skip building TeXKey.app
  --no-skill     skip installing the Claude Code skill
  --login-item   start TeXKey at login
  -h, --help     show this help
EOF
}

dev=0 app=1 skill=1 login=0
for arg in "$@"; do
  case "$arg" in
    --dev) dev=1 ;;
    --no-app) app=0 ;;
    --no-skill) skill=0 ;;
    --login-item) login=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
user_path="$PATH"
bold=$'\033[1m' dim=$'\033[2m' red=$'\033[31m' yellow=$'\033[33m' reset=$'\033[0m'
step() { printf '%s==>%s %s\n' "$bold" "$reset" "$*"; }
warn() { printf '%swarning:%s %s\n' "$yellow" "$reset" "$*" >&2; }
die()  { printf '%serror:%s %s\n' "$red" "$reset" "$*" >&2; exit 1; }

[[ "$(uname -s)" == Darwin ]] || die "keydeck needs macOS."
export PATH="$HOME/.local/bin:/Library/TeX/texbin:/opt/homebrew/bin:$PATH"

step "Checking requirements"
command -v git >/dev/null || die "git not found. Install the Command Line Tools with: xcode-select --install"
command -v uv >/dev/null || die "uv not found. Install it with: brew install uv"

if [[ -z "$(mdfind "kMDItemCFBundleIdentifier == 'com.apple.Keynote'" 2>/dev/null | head -1)" ]]; then
  warn "Keynote 16 was not found. Install Keynote from the App Store before building decks."
fi

if ! command -v pdflatex >/dev/null; then
  warn "pdflatex not found. Install a TeX distribution, for example with: brew install --cask mactex-no-gui"
else
  missing=()
  for pkg in standalone.cls varwidth.sty xcolor.sty amsmath.sty; do
    kpsewhich "$pkg" >/dev/null || missing+=("${pkg%.*}")
  done
  if ((${#missing[@]})); then
    warn "missing LaTeX packages: ${missing[*]}. Install them with: sudo tlmgr install ${missing[*]}"
  fi
fi

step "Installing the keydeck CLI"
if ((dev)); then
  uv tool install --force --editable "$root/python"
else
  uv tool install --force "$root/python"
fi
printf '%s%s%s\n' "$dim" "$(keydeck --version)" "$reset"

step "Setting up the template"
keydeck template init

if ((app)); then
  step "Building TeXKey.app"
  if command -v swiftc >/dev/null && xcrun --show-sdk-path >/dev/null 2>&1; then
    "$root/app/scripts/build.sh"
  else
    warn "swiftc not found, skipping TeXKey. Install the Command Line Tools with: xcode-select --install"
    app=0
  fi
fi

if ((skill)); then
  if [[ -d "$HOME/.claude" ]]; then
    step "Installing the Claude Code skill"
    mkdir -p "$HOME/.claude/skills"
    rm -rf "$HOME/.claude/skills/keydeck"
    cp -R "$root/skills/keydeck" "$HOME/.claude/skills/keydeck"
  else
    printf '%sNo ~/.claude folder, skipping the Claude Code skill.%s\n' "$dim" "$reset"
  fi
fi

if ((login && app)); then
  step "Adding TeXKey to login items"
  osascript >/dev/null <<OSA
tell application "System Events"
  delete (every login item whose name is "TeXKey")
  make login item at end with properties {path:"$HOME/Applications/TeXKey.app", hidden:true}
end tell
OSA
fi

step "Checking the installation"
keydeck doctor || true

printf '\n%skeydeck is installed.%s\n\nNext steps\n' "$bold" "$reset"
n=1
if [[ ":$user_path:" != *":$HOME/.local/bin:"* ]]; then
  printf '  %d. Add ~/.local/bin to your PATH by running  uv tool update-shell  and open a new terminal.\n' $((n++))
fi
if keydeck doctor --json 2>/dev/null | grep -q '"name": "template", "status": "warn"'; then
  printf '  %d. Export the Keynote theme for new decks. In Keynote 16, choose\n     File > Export To > Keynote X, then run\n     keydeck template set-base ~/Downloads/MyTheme.keyx\n' $((n++))
fi
if ((app)); then
  printf '  %d. Start TeXKey with  open ~/Applications/TeXKey.app  and allow it to control Keynote.\n' $((n++))
fi
printf '  %d. Create a deck with  keydeck new mytalk --title "My talk"\n\n' $((n++))
