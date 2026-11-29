#!/bin/bash
# Mac 실행 파일(.command, run_*.sh)이 함께 쓰는 함수. 직접 실행하지 않는다.

pause_exit() {
  echo
  read -r -p "엔터를 누르면 창을 닫습니다..." _
  exit "${1:-0}"
}

# Python 3.11 이상 찾기: uv로 설치한 Python만 쓴다 (없으면 설치 방법 안내).
# 이유 (2026-11-29 실물): python.org·Homebrew Python은 실행될 때 "Python.app" 앱 묶음으로 바뀌어,
# macOS가 별도 앱으로 보고 "로컬 네트워크" 권한을 요구한다. 권한 창도 없이 거부돼 드론의 대답·상태·영상(UDP)을
# 받지 못했다. uv Python은 앱 묶음 없는 보통 명령이라 터미널에서 실행하면 이 제한을 받지 않는다.
find_python() {
  local c
  for c in "$HOME"/.local/share/uv/python/cpython-3.1[1-4]*-macos-*/bin/python3.1[1-4]; do
    [ -x "$c" ] || continue
    if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2> /dev/null; then
      echo "$c"
      return 0
    fi
  done
  return 1
}

# 가상환경의 Python이 uv Python인지
venv_is_uv() {
  "$1/.venv/bin/python" -c 'import sys; sys.exit(0 if "/.local/share/uv/python/" in sys.base_prefix else 1)' 2> /dev/null
}

# ensure_venv <폴더> <확인할 모듈>: 폴더/.venv가 없으면(또는 uv Python이 아니면) 만들고, 모듈이 없으면 requirements.txt를 설치한다
ensure_venv() {
  local dir="$1" mod="$2" py
  case "$dir" in
    *:*)
      echo "[오류] 폴더 경로에 ':'가 들어 있습니다: $dir"
      echo "       Mac에서는 Python 가상환경을 만들 수 없으니 ':' 없는 폴더(예: ~/dev/drone-control-app)로 옮기세요."
      return 1 ;;
  esac
  py="$(find_python)" || {
    echo "[오류] uv Python이 없습니다. 터미널에서 아래 두 줄을 실행한 뒤 다시 시도하세요:"
    echo "         brew install uv"
    echo "         uv python install 3.12"
    echo "       (python.org·Homebrew Python은 macOS가 드론 접속을 막습니다 — README 「실행하기 (Mac)」)"
    return 1
  }
  if [ -x "$dir/.venv/bin/python" ] && ! venv_is_uv "$dir"; then
    echo "[준비] 가상환경을 uv Python으로 다시 만듭니다 (다른 Python은 macOS가 드론 접속을 막음)..."
    rm -rf "$dir/.venv"
  fi
  if [ ! -x "$dir/.venv/bin/python" ]; then
    echo "[준비] 가상환경을 처음 만듭니다 ($("$py" --version)). 1~2분 걸립니다..."
    "$py" -m venv "$dir/.venv" || return 1
    "$dir/.venv/bin/python" -m pip install -q --upgrade pip
    "$dir/.venv/bin/python" -m pip install -r "$dir/requirements.txt" || return 1
  fi
  if ! "$dir/.venv/bin/python" -c "import $mod" 2> /dev/null; then
    echo "[준비] 새로 필요한 패키지를 설치합니다..."
    "$dir/.venv/bin/python" -m pip install -r "$dir/requirements.txt" || return 1
  fi
}

server_up() {
  curl -s -o /dev/null --max-time 2 http://127.0.0.1:8000/
}

# 새 터미널 창에서 명령 실행 (창 제목 포함)
# AppleScript("tell Terminal to do script")로 띄운 창의 프로그램은 macOS가 로컬 네트워크(드론) 접속을 막는다
# (2026-11-29 실물 재현: 같은 Python·같은 대상인데 do script 창만 No route to host). 그래서 더블클릭과 같은 방식으로,
# 임시 .command 파일을 만들어 open으로 연다.
open_terminal() {
  local title="$1" cmd="$2" tmp
  tmp="$(mktemp "${TMPDIR:-/tmp}/drone-XXXXXX")" || return 1
  mv "$tmp" "$tmp.command" && tmp="$tmp.command"
  {
    echo '#!/bin/bash'
    printf 'printf "\\033]0;%s\\007"\n' "$title"
    printf 'rm -f %q\n' "$tmp"
    echo "$cmd"
  } > "$tmp"
  chmod +x "$tmp"
  open "$tmp"
}

wait_server() {
  local tries=0
  until server_up; do
    sleep 2
    tries=$((tries + 1))
    if [ $tries -ge 150 ]; then
      echo "[오류] 5분이 지나도 서버가 켜지지 않았습니다. \"드론 서버\" 창의 오류를 확인하세요."
      return 1
    fi
  done
}

# USB로 연결한 안드로이드 폰에 통로 만들기 (adb reverse): 폰의 127.0.0.1:8000 → 이 Mac의 서버 8000.
# Mac 시험(2026-11-29)에서 폰을 드론 Wi-Fi에 같이 붙이는 방식이 연결되지 않았고(원인 미확정), 갤럭시 USB 테더링(RNDIS)은
# macOS가 지원하지 않아서 쓰는 방법. (Windows는 폰을 드론 Wi-Fi에 같이 붙여 써 왔다)
# 폰: 개발자 옵션 → USB 디버깅 켜기. 선을 다시 꽂으면 이 함수를 다시 실행해야 한다(tools/mac/phone_usb.command).
adb_reverse() {
  local adb
  adb="$(command -v adb || ls /opt/homebrew/bin/adb 2> /dev/null)"
  if [ -z "$adb" ]; then
    echo " (USB 폰 연결 안 함: adb 없음 — 쓰려면 터미널에서 brew install --cask android-platform-tools)"
    return 1
  fi
  local state
  state="$("$adb" get-state 2> /dev/null)"
  if [ "$state" != "device" ]; then
    if "$adb" devices 2> /dev/null | grep -q "unauthorized"; then
      echo " [USB 폰] 폰 화면의 \"USB 디버깅을 허용하시겠습니까?\"에서 허용을 누른 뒤 tools/mac/phone_usb.command를 실행하세요."
    else
      echo " [USB 폰] 연결된 폰 없음 (USB 선 연결 + 폰 개발자 옵션의 USB 디버깅 켜기)"
    fi
    return 1
  fi
  if "$adb" reverse tcp:8000 tcp:8000 > /dev/null 2>&1; then
    echo " [USB 폰] 연결 통로 준비됨 → 앱 ⚙ 주소에 127.0.0.1 입력 (선은 계속 연결)"
    return 0
  fi
  echo " [USB 폰] 통로를 만들지 못했습니다 (adb reverse 실패)"
  return 1
}

show_addresses() {
  echo "============================================================"
  echo " 앱(휴대폰)의 톱니바퀴(⚙)에 넣을 주소:"
  echo "   127.0.0.1   (폰을 USB로 연결한 경우 — 아래 [USB 폰] 줄 확인)"
  echo "   또는 아래 주소 중 휴대폰과 같은 네트워크의 것"
  ifconfig -a | awk '/^[a-z]/ {iface=$1} /inet / && $2 != "127.0.0.1" && $2 !~ /^169\.254\./ {print "   " $2 "   (" iface ")"}'
  adb_reverse
  echo " PC 브라우저로 상태 보기: http://127.0.0.1:8000/"
  echo " 끌 때: 열린 두 창에서 각각 Ctrl+C (드론은 먼저 착륙시키기)"
  echo " 로그 파일: server/logs/server-날짜.log , vision/logs/bridge-날짜.log"
  echo "============================================================"
}
