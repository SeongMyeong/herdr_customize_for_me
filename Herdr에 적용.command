#!/bin/zsh
set -eu
cd -- "${0:A:h}"

# Finder starts Terminal with a different PATH from an existing login shell.
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
app_cli="$(command -v herdr-app || true)"
if [[ -z "$app_cli" ]]; then
  app_cli="/Applications/Herdr.app/Contents/MacOS/Herdr"
fi
if [[ ! -x "$app_cli" ]]; then
  print -u2 "Herdr 앱을 찾을 수 없습니다. Herdr를 설치한 뒤 다시 실행하세요."
  exit 1
fi
app_profile="${HERDR_APP_HOME:-$HOME/.config/herdr-app}"

if ! "$app_cli" status >/dev/null 2>&1; then
  open -a Herdr
  for attempt in {1..20}; do
    if "$app_cli" status >/dev/null 2>&1; then break; fi
    sleep 0.5
  done
  if ! "$app_cli" status >/dev/null 2>&1; then
    print -u2 "Herdr 창에 연결할 수 없습니다. Herdr 창을 연 뒤 다시 실행하세요."
    exit 1
  fi
fi

print "Agent Browser 설치 중…"
python3 install.py
print "Herdr에서 모드를 검사하는 중…"
"$app_cli" check "$app_profile/mods/agent-browser"
"$app_cli" do layout.switch --name agent-browser
"$app_cli" status >/dev/null
python3 - "$app_profile/shared.json" <<'PY'
import json
from pathlib import Path
import sys
import time

shared = Path(sys.argv[1])
for _ in range(30):
    try:
        if json.loads(shared.read_text()).get("layout") == "agent-browser":
            print("적용 완료. Herdr 사이드바의 ‘AI 관리’에서 사용할 AI를 설정하세요.")
            print("Codex 자동 연결은 /hooks에서 새 SessionStart 훅을 확인한 뒤 새 세션에서 시작합니다.")
            break
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    time.sleep(0.2)
else:
    sys.exit("설치는 끝났지만 현재 레이아웃을 확인하지 못했습니다. Herdr에서 Ctrl+Shift+L로 Agent Browser를 선택하세요.")
PY
