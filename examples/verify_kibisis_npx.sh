#!/bin/bash
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
temp="$(mktemp -d)"
trap 'rm -rf "$temp"' EXIT
mkdir -p "$temp/pack" "$temp/home" "$temp/work"
if [[ $# -eq 1 ]]; then
  archive="$1"
else
  (cd "$repo" && python3 scripts/release.py pack --out "$temp/pack")
  archive="$(find "$temp/pack" -name '*.tgz' -type f)"
fi
export HOME="$temp/home"
export CODEX_HOME="$HOME/.codex"
export npm_config_cache="$temp/npm-cache"
cd "$temp/work"
mkdir -p "$HOME/.codex" "$HOME/.config/skill-directory"
printf '%s\n' '{"roots":[],"exclude":[]}' > "$HOME/.config/skill-directory/config.json"
printf '%s\n' '## Selective skill discovery' 'Before specialized work use ~/.local/bin/skillq search.' > "$HOME/.codex/AGENTS.md"
cp "$HOME/.codex/AGENTS.md" original.md
npx --yes --ignore-scripts --package="$archive" -- kibisis --setup </dev/null
KIB="$HOME/.local/bin/kib"
"$KIB" --version
"$KIB" doctor > doctor.json
python3 -c 'import json; assert json.load(open("doctor.json"))["releaseVerified"]'
"$KIB" setup --plan-only > plan.json
test ! -e "$HOME/.agents/skills/kib"
python3 -c 'import json; assert json.load(open("plan.json"))["codexChatSkill"]["status"]=="add"'
plan="$(python3 -c 'import json; print(json.load(open("plan.json"))["plan"])')"
digest="$(python3 -c 'import json; print(json.load(open("plan.json"))["sha256"])')"
"$KIB" migrate --apply "$plan" --expected-sha256 "$digest" > applied.json
grep -F '~/.local/bin/kib search' "$HOME/.codex/AGENTS.md"
"$KIB" setup --yes
test -L "$HOME/.agents/skills/kib"
grep -x 'name: kib' "$HOME/.agents/skills/kib/SKILL.md"
"$KIB" setup --plan-only | python3 -c 'import json,sys; assert json.load(sys.stdin)["codexChatSkill"]["status"]=="installed"'
receipt="$(python3 -c 'import json; print(json.load(open("applied.json"))["receipt"])')"
"$KIB" migrate --rollback "$receipt" --expected-sha256 "$digest"
cmp original.md "$HOME/.codex/AGENTS.md"
npx --yes --ignore-scripts --package="$archive" -- kibisis
"$KIB" doctor > again.json
python3 -c 'import json; assert json.load(open("doctor.json"))["current"]==json.load(open("again.json"))["current"]'
echo 'Kibisis npx packaging, idempotent installation, migration and rollback verified.'
