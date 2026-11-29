#!/bin/bash
# [Mac] USB로 연결한 폰과 서버 사이 통로를 다시 만든다 (선을 다시 꽂았거나 '허용'을 늦게 눌렀을 때). 서버가 켜진 상태에서 더블클릭.
cd "$(dirname "$0")/../.." || exit 1
source tools/mac/common.sh
adb_reverse
pause_exit $?
