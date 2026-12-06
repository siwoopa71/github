#!/bin/sh
# 전체 화면 탐색기를 띄우는 화면 세션
export LANG=C.UTF-8
export GTK_IM_MODULE=ibus QT_IM_MODULE=ibus XMODIFIERS=@im=ibus
setxkbmap -model kr104 -layout kr -option korean:ralt_hangul 2>/dev/null
xset s off -dpms s noblank 2>/dev/null
xsetroot -solid '#ffffff' 2>/dev/null

exec dbus-run-session -- sh -c '
  openbox >/dev/null 2>&1 &
  ibus-daemon -drx >/dev/null 2>&1 &
  sleep 1
  ibus engine hangul >/dev/null 2>&1
  # 서버가 열릴 때까지 기다린다
  i=0
  until python3 -c "import urllib.request;urllib.request.urlopen(\"http://127.0.0.1:8080/api/state\",timeout=2)" 2>/dev/null; do
    i=$((i+1)); [ $i -gt 120 ] && break; sleep 0.5
  done
  while true; do
    chromium --kiosk --no-first-run --no-default-browser-check --disable-infobars \
      --noerrdialogs --disable-translate --disable-features=Translate,TranslateUI,TranslateSubFrames --disable-session-crashed-bubble \
      --password-store=basic --disable-gpu --lang=ko \
      --user-data-dir=/tmp/kiosk-profile --overscroll-history-navigation=0 \
      --disable-pinch --check-for-update-interval=31536000 \
      http://127.0.0.1:8080/ >/dev/null 2>&1
    sleep 1
  done
'
