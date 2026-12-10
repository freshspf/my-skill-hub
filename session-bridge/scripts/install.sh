#!/usr/bin/env bash
set -euo pipefail

# session-bridge global installer / checker / uninstaller
# Idempotent and safe: preserves all existing hooks (e.g. Otty) and creates backups before editing JSON configs.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
BRIDGE_PY="$SCRIPT_DIR/bridge.py"
SHARED_BRIDGE_PY="$HOME/.config/shared-skills/session-bridge/scripts/bridge.py"
if [[ -f "$SHARED_BRIDGE_PY" ]]; then
  CANONICAL_BRIDGE_PY="$SHARED_BRIDGE_PY"
else
  CANONICAL_BRIDGE_PY="$BRIDGE_PY"
fi

MODE="install"
GATE_WRITES="false"

for arg in "$@"; do
  case "$arg" in
    --install) MODE="install" ;;
    --check) MODE="check" ;;
    --uninstall) MODE="uninstall" ;;
    --gate-writes) GATE_WRITES="true" ;;
    -h|--help)
      echo "Usage: $0 [--install | --check | --uninstall] [--gate-writes]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [[ "$MODE" == "check" ]]; then
  exec python3 "$BRIDGE_PY" doctor
fi

merge_json_hooks() {
  local action="$1"   # install | uninstall
  local gate="$2"     # true | false
  python3 - "$action" "$gate" "$CANONICAL_BRIDGE_PY" <<'PY'
import json
import os
import shutil
import sys
import time
from pathlib import Path

action, gate_str, bridge_py = sys.argv[1], sys.argv[2], sys.argv[3]
gate = gate_str == "true"
ts = time.strftime("%Y%m%d-%H%M%S")

def backup(path: Path) -> None:
    if path.is_file():
        bak = path.with_name(f"{path.name}.bak-session-bridge-{ts}")
        shutil.copy2(path, bak)

def is_sb_group(group: object) -> bool:
    if not isinstance(group, dict):
        return False
    if group.get("_session_bridge") is True:
        return True
    hooks = group.get("hooks")
    if isinstance(hooks, list):
        for h in hooks:
            if isinstance(h, dict) and "session-bridge/scripts/bridge.py" in str(h.get("command", "")):
                return True
    return False

def make_entry(harness: str, event: str, with_marker: bool) -> dict:
    entry = {
        "hooks": [
            {
                "type": "command",
                "command": f"python3 '{bridge_py}' hook {harness} {event}",
            }
        ]
    }
    if with_marker:
        entry["_session_bridge"] = True
    return entry

def update_file(path: Path, harness: str, with_marker: bool) -> None:
    if not path.parent.is_dir():
        print(f"  [SKIP] {harness}: dir missing ({path.parent})")
        return
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        if action == "uninstall":
            print(f"  [SKIP] {harness}: {path} does not exist")
            return
        data = {}

    hooks_map = data.setdefault("hooks", {})
    events = ["SessionStart", "UserPromptSubmit"]
    if gate:
        events.append("PreToolUse")

    # Remove any prior session-bridge groups across all event keys
    for ev_key in list(hooks_map.keys()):
        lst = hooks_map.get(ev_key)
        if isinstance(lst, list):
            hooks_map[ev_key] = [g for g in lst if not is_sb_group(g)]
            if not hooks_map[ev_key] and ev_key not in ("SessionStart", "UserPromptSubmit", "PreToolUse"):
                del hooks_map[ev_key]

    if action == "install":
        for ev in events:
            lst = hooks_map.setdefault(ev, [])
            lst.append(make_entry(harness, ev, with_marker))
    else:
        for ev in ("SessionStart", "UserPromptSubmit", "PreToolUse"):
            if ev in hooks_map and not hooks_map[ev]:
                del hooks_map[ev]

    backup(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    print(f"  [OK]   {harness}: updated {path}")

update_file(Path(os.path.expanduser("~/.claude/settings.json")), "claude", with_marker=False)
update_file(Path(os.path.expanduser("~/.codex/hooks.json")), "codex", with_marker=True)

# Optional config update if --gate-writes was explicitly requested
cfg_path = Path(os.path.expanduser("~/.config/session-bridge/config.json"))
if action == "install" and gate:
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    cfg["gate_mode"] = "gate_writes"
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"  [OK]   config: enabled gate_writes in {cfg_path}")
PY
}

if [[ "$MODE" == "uninstall" ]]; then
  echo "=== Uninstalling session-bridge hooks & symlinks ==="
  rm -f "$HOME/.local/bin/session-bridge"
  rm -rf "$HOME/.gemini/config/plugins/session-bridge"
  rm -f "$HOME/.config/opencode/plugins/session-bridge.js"
  merge_json_hooks "uninstall" "false"
  echo "Done. Skill source at $SKILL_DIR is untouched."
  exit 0
fi

echo "=== Installing session-bridge (gate_writes=$GATE_WRITES) ==="
chmod +x "$BRIDGE_PY" "$SCRIPT_DIR/install.sh"

# 1. CLI symlink in ~/.local/bin
mkdir -p "$HOME/.local/bin"
ln -sfn "$CANONICAL_BRIDGE_PY" "$HOME/.local/bin/session-bridge"
echo "  [OK]   CLI symlink: ~/.local/bin/session-bridge -> $CANONICAL_BRIDGE_PY"

# 2. Antigravity Desktop plugin
AGY_PLUGIN_DIR="$HOME/.gemini/config/plugins/session-bridge"
mkdir -p "$AGY_PLUGIN_DIR"
cp "$SKILL_DIR/references/antigravity-plugin/plugin.json" "$AGY_PLUGIN_DIR/plugin.json"
if [[ "$GATE_WRITES" == "true" ]]; then
  cp "$SKILL_DIR/references/antigravity-plugin/hooks-gated.json" "$AGY_PLUGIN_DIR/hooks.json"
else
  cp "$SKILL_DIR/references/antigravity-plugin/hooks.json" "$AGY_PLUGIN_DIR/hooks.json"
fi
echo "  [OK]   Antigravity plugin: $AGY_PLUGIN_DIR"

# 3. T3 Code Antigravity provider plugins symlink
shopt -s nullglob
for t3_cfg in "$HOME"/.t3/userdata/providers/antigravity/*/config; do
  target_plugins="$t3_cfg/plugins"
  if [[ -L "$target_plugins" || ! -e "$target_plugins" ]]; then
    ln -sfn "$HOME/.gemini/config/plugins" "$target_plugins"
    echo "  [OK]   T3 Antigravity plugins symlink: $target_plugins -> ~/.gemini/config/plugins"
  else
    echo "  [WARN] $target_plugins already exists as a real directory; skipping symlink"
  fi
done
shopt -u nullglob

# 4. OpenCode v2 plugin
if [[ -d "$HOME/.config/opencode/plugins" ]]; then
  cp "$SKILL_DIR/references/opencode-plugin.js" "$HOME/.config/opencode/plugins/session-bridge.js"
  echo "  [OK]   OpenCode plugin: ~/.config/opencode/plugins/session-bridge.js"
else
  echo "  [SKIP] OpenCode plugins dir not found"
fi

# 5. Claude Code & Codex hooks (safe JSON merge)
merge_json_hooks "install" "$GATE_WRITES"

echo
python3 "$BRIDGE_PY" doctor
