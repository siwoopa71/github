#!/bin/bash
# 시놀로지 디스크 탐색기 부팅용 ISO 만들기
#
# 실행 환경: Debian / Ubuntu (root 권한, 인터넷 연결)
# 필요한 것: debootstrap squashfs-tools xorriso grub-pc-bin grub-efi-amd64-bin mtools dosfstools debian-archive-keyring
#
# 사용법:  sudo ./build.sh [출력경로.iso]
# 결과   :  synology-explorer.iso  (USB에 굽기: Rufus 'DD 이미지 모드' / balenaEtcher / dd)
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/../app"
OUT="${1:-$HERE/synology-explorer.iso}"
WORK="${WORK:-/var/tmp/nasx-build}"
ROOT="$WORK/rootfs"
ISO="$WORK/iso"
SUITE=bookworm
MIRROR="${MIRROR:-http://deb.debian.org/debian}"
VOLID=SYNOEXPLORER

log() { echo -e "\n\033[1;34m==> $*\033[0m"; }
[ "$(id -u)" = 0 ] || { echo "root 권한이 필요합니다 (sudo)"; exit 1; }

cleanup() {
  for m in dev/pts dev proc sys run; do umount -lf "$ROOT/$m" 2>/dev/null || true; done
}
trap cleanup EXIT

# ------------------------------------------------------------------ 1. 기본 시스템
if [ ! -f "$WORK/.bootstrap-done" ]; then
  log "기본 시스템 내려받는 중 (처음에는 몇 분 걸립니다)"
  rm -rf "$ROOT"; mkdir -p "$ROOT"
  debootstrap --variant=minbase --arch=amd64 --components=main,non-free-firmware \
    --include=ca-certificates "$SUITE" "$ROOT" "$MIRROR"
  touch "$WORK/.bootstrap-done"
fi

mount --bind /dev "$ROOT/dev"; mount -t devpts devpts "$ROOT/dev/pts"
mount -t proc proc "$ROOT/proc"; mount -t sysfs sysfs "$ROOT/sys"; mount -t tmpfs tmpfs "$ROOT/run"
cp /etc/resolv.conf "$ROOT/etc/resolv.conf" 2>/dev/null || true
cp /etc/resolv.conf "$ROOT/tmp/resolv.host" 2>/dev/null || true   # systemd-resolved 를 깔면 원래 파일이 바뀌므로 따로 보관

cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main non-free-firmware
deb $MIRROR $SUITE-updates main non-free-firmware
deb http://deb.debian.org/debian-security $SUITE-security main non-free-firmware
deb $MIRROR $SUITE-backports main non-free-firmware
EOF
echo "synology-explorer" > "$ROOT/etc/hostname"
printf '127.0.0.1 localhost\n127.0.1.1 synology-explorer\n' > "$ROOT/etc/hosts"
# 부팅 때 디스크를 건드리지 않도록 fstab 은 비워 둔다
echo "# 자동으로 연결하는 디스크 없음" > "$ROOT/etc/fstab"

# 설정 파일 먼저 넣기 (initramfs 가 만들어지기 전에 있어야 함)
cp -a "$HERE/overlay/etc/initramfs-tools" "$ROOT/etc/"
mkdir -p "$ROOT/etc/mdadm"; cp "$HERE/overlay/etc/mdadm/mdadm.conf" "$ROOT/etc/mdadm/"
mkdir -p "$ROOT/etc/udev/rules.d"; cp -a "$HERE/overlay/etc/udev/rules.d/." "$ROOT/etc/udev/rules.d/"
# 서비스 파일도 먼저 넣어 두어야 아래 설치 단계에서 켤 수 있다
mkdir -p "$ROOT/etc/systemd/system" "$ROOT/etc/systemd/network" "$ROOT/opt/nasx"
cp "$HERE"/overlay/etc/systemd/system/*.service "$ROOT/etc/systemd/system/"
cp "$HERE"/overlay/etc/systemd/network/* "$ROOT/etc/systemd/network/"

# ------------------------------------------------------------------ 2. 패키지
log "프로그램 설치 중"
cat > "$ROOT/tmp/setup.sh" <<'EOS'
set -e
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
apt-get update
APT="apt-get install -y --no-install-recommends"
$APT live-boot systemd-sysv udev initramfs-tools dbus dbus-bin dbus-x11 kmod procps iproute2 iputils-ping \
  systemd-resolved util-linux mount ca-certificates kbd keyboard-configuration xkb-data \
  mdadm lvm2 btrfs-progs e2fsprogs xfsprogs ntfs-3g exfatprogs dosfstools cifs-utils smbclient smartmontools \
  python3 \
  xserver-xorg-core xserver-xorg-legacy xserver-xorg-input-libinput xserver-xorg-video-all \
  xinit openbox x11-xserver-utils x11-xkb-utils \
  libpam-systemd chromium fonts-nanum ibus ibus-hangul ibus-gtk3
# systemd-resolved 설치가 인터넷 주소 설정을 바꿔 놓으므로, 내려받기를 계속하려면 원래대로 되돌린다
[ -f /tmp/resolv.host ] && { rm -f /etc/resolv.conf; cp /tmp/resolv.host /etc/resolv.conf; }
# 최신 장치를 지원하도록 커널은 backports 에서 받는다. 시스템 구성요소와 버전이 맞지 않으면(apt 가 거부하면)
# 기본 저장소의 커널로 대신한다. 다른 프로그램을 모두 깐 뒤에 해야 서로 충돌하지 않는다.
$APT -t bookworm-backports linux-image-amd64 firmware-realtek firmware-misc-nonfree firmware-amd-graphics firmware-linux-free || \
  $APT linux-image-amd64 firmware-realtek firmware-misc-nonfree firmware-amd-graphics
# 화면 전용 계정 (파일 접근은 서버가 root 로 대신 한다)
id kiosk >/dev/null 2>&1 || useradd -m -s /bin/bash -G video,input,audio,render kiosk
# 서비스
systemctl set-default graphical.target
systemctl enable nasx-server.service nasx-kiosk.service nasx-debug.service systemd-networkd.service systemd-resolved.service
systemctl disable mdadm.service mdmonitor.service mdcheck_start.timer mdcheck_continue.timer lvm2-monitor.service lvm2-lvmpolld.socket 2>/dev/null || true
systemctl mask mdmonitor.service mdadm-waitidle.service lvm2-lvmpolld.socket lvm2-monitor.service 2>/dev/null || true
ln -sf /run/systemd/resolve/stub-resolv.conf /etc/resolv.conf
# 로그인 계정 비밀번호는 만들지 않는다 (화면은 자동 실행)
passwd -d root >/dev/null 2>&1 || true
# 시계: 한국 시간
ln -sf /usr/share/zoneinfo/Asia/Seoul /etc/localtime 2>/dev/null || true
# 크기 줄이기 (브라우저 언어 파일은 영어·한국어만 남김)
find /usr/lib/chromium/locales -type f ! -name 'en-US.pak' ! -name 'ko.pak' -delete 2>/dev/null || true
apt-get clean
rm -rf /var/lib/apt/lists/* /usr/share/doc /usr/share/man /usr/share/info /usr/share/locale /var/cache/* /tmp/*
update-initramfs -u -k all
EOS
chroot "$ROOT" bash /tmp/setup.sh
rm -f "$ROOT/tmp/setup.sh" "$ROOT/tmp/resolv.host"

# ------------------------------------------------------------------ 3. 앱과 설정 넣기
log "탐색기 프로그램 넣는 중"
mkdir -p "$ROOT/opt/nasx"
rm -rf "$ROOT/opt/nasx/static"
cp "$APP/server.py" "$ROOT/opt/nasx/server.py"
cp -a "$APP/static" "$ROOT/opt/nasx/static"
cp "$HERE/overlay/opt/nasx/kiosk-session.sh" "$ROOT/opt/nasx/kiosk-session.sh"
chmod +x "$ROOT/opt/nasx/kiosk-session.sh"
cp "$HERE"/overlay/etc/systemd/system/*.service "$ROOT/etc/systemd/system/"
mkdir -p "$ROOT/etc/systemd/network"; cp "$HERE"/overlay/etc/systemd/network/* "$ROOT/etc/systemd/network/"
cp "$HERE/overlay/etc/X11/Xwrapper.config" "$ROOT/etc/X11/Xwrapper.config"
mkdir -p "$ROOT/mnt/nas" "$ROOT/mnt/dest"
chroot "$ROOT" systemctl enable nasx-server.service nasx-kiosk.service nasx-debug.service >/dev/null 2>&1 || true
chroot "$ROOT" python3 -m py_compile /opt/nasx/server.py
rm -rf "$ROOT/opt/nasx/__pycache__"
cleanup

# ------------------------------------------------------------------ 4. 압축 이미지 + 부팅 파일
log "ISO 파일 구성 중"
rm -rf "$ISO"; mkdir -p "$ISO/live" "$ISO/boot/grub"
KERNEL=$(ls "$ROOT"/boot/vmlinuz-* | sort -V | tail -1)
INITRD=$(ls "$ROOT"/boot/initrd.img-* | sort -V | tail -1)
cp "$KERNEL" "$ISO/live/vmlinuz"; cp "$INITRD" "$ISO/live/initrd.img"

log "압축 이미지 만드는 중 (몇 분 걸립니다)"
# proc sys dev run tmp 폴더는 남기고(부팅 때 연결할 자리) 내용만 뺀다. 커널/부팅 이미지는 ISO 에 따로 들어간다.
mksquashfs "$ROOT" "$ISO/live/filesystem.squashfs" -noappend -comp xz -Xbcj x86 -b 1M -wildcards \
  -e 'boot/vmlinuz-*' 'boot/initrd.img-*' 'proc/*' 'sys/*' 'dev/*' 'run/*' 'tmp/*' 'var/cache/*' 'var/log/*'

cat > "$ISO/boot/grub/grub.cfg" <<'EOF'
set default=0
set timeout=5
insmod all_video
insmod gfxterm
insmod font
if loadfont unicode ; then
  set gfxmode=auto
  terminal_output gfxterm
fi
set menu_color_normal=white/black
set menu_color_highlight=black/light-cyan

# noswap, gpt_auto=0: 디스크의 스왑/자동 연결을 막는다
menuentry "시놀로지 디스크 꺼내기 (기본)" {
  linux /live/vmlinuz boot=live components quiet loglevel=3 noswap systemd.gpt_auto=0 raid=noautodetect
  initrd /live/initrd.img
}
menuentry "화면이 안 나올 때 (안전 화면 모드)" {
  linux /live/vmlinuz boot=live components nomodeset noswap systemd.gpt_auto=0 raid=noautodetect
  initrd /live/initrd.img
}
menuentry "메모리에 올려서 실행 (부팅 USB를 뽑아도 됨 / 메모리 4GB 이상)" {
  linux /live/vmlinuz boot=live components toram quiet loglevel=3 noswap systemd.gpt_auto=0 raid=noautodetect
  initrd /live/initrd.img
}
EOF

log "부팅 가능한 ISO 만드는 중"
grub-mkrescue -o "$OUT" "$ISO" -- -volid "$VOLID" >/dev/null 2>&1
ls -lh "$OUT"
log "완료: $OUT"
