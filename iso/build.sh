#!/bin/bash
# 시놀로지 디스크 탐색기 부팅용 ISO 만들기
#
# 실행 환경: Debian / Ubuntu (root 권한, 인터넷 연결)
# 필요한 것: debootstrap squashfs-tools xorriso grub-pc-bin grub-efi-amd64-bin mtools dosfstools debian-archive-keyring curl unzip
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
# 바탕은 커널 5.3 과 같은 세대인 Debian 10 이다. 최신 Debian 의 systemd 는 이 커널에서 부팅 중에 죽는다.
SUITE=buster
MIRROR="${MIRROR:-http://archive.debian.org/debian}"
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
  debootstrap --variant=minbase --arch=amd64 --components=main,non-free \
    --include=ca-certificates "$SUITE" "$ROOT" "$MIRROR"
  touch "$WORK/.bootstrap-done"
fi

mount --bind /dev "$ROOT/dev"; mount -t devpts devpts "$ROOT/dev/pts"
mount -t proc proc "$ROOT/proc"; mount -t sysfs sysfs "$ROOT/sys"; mount -t tmpfs tmpfs "$ROOT/run"
cp /etc/resolv.conf "$ROOT/etc/resolv.conf" 2>/dev/null || true
cp /etc/resolv.conf "$ROOT/tmp/resolv.host" 2>/dev/null || true   # systemd-resolved 를 깔면 원래 파일이 바뀌므로 따로 보관

cat > "$ROOT/etc/apt/sources.list" <<EOF
deb $MIRROR $SUITE main non-free
deb $MIRROR $SUITE-updates main non-free
deb http://archive.debian.org/debian-security $SUITE/updates main non-free
EOF
# 보관 저장소는 목록의 유효 기간이 지나 있다
echo 'Acquire::Check-Valid-Until "false";' > "$ROOT/etc/apt/apt.conf.d/90archive"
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

# ------------------------------------------------------------------ 시놀로지용 부품
# 007revad/Synology_Recover_Data 에서 시놀로지 디스크가 열린 것과 같은 조합을 쓴다:
#   Ubuntu 19.10 커널(5.3.0-18) + 시놀로지용 btrfs.ko + mdadm 3.4
# 받은 파일은 지문(SHA-256)이 다르면 빌드를 멈춘다.
KVER=5.3.0-18-generic
UBUNTU=http://old-releases.ubuntu.com/ubuntu/pool/main/l
DL="$WORK/downloads"; PARTS="$ROOT/tmp/parts"
mkdir -p "$DL" "$PARTS"
fetch() {   # 주소 지문
  local f="$DL/${1##*/}"
  [ -f "$f" ] || curl -fsSL --retry 3 -o "$f" "$1"
  echo "$2  $f" | sha256sum -c - >/dev/null || { echo "지문이 다릅니다: $f"; rm -f "$f"; exit 1; }
  cp "$f" "$PARTS/"
}
log "시놀로지용 커널·드라이버 내려받는 중"
fetch "$UBUNTU/linux-signed/linux-image-${KVER}_5.3.0-18.19+1_amd64.deb" d3ce09d8ab9d31b40a9f54d6b19330a821b0ab907a0e37d84d150a1e94f94908
fetch "$UBUNTU/linux/linux-modules-${KVER}_5.3.0-18.19_amd64.deb"        418e7e6f3c319bb60b0b9796e4cbbe5275956daa5934e43a64437bb7b3183c11
fetch "$UBUNTU/linux/linux-modules-extra-${KVER}_5.3.0-18.19_amd64.deb"  76d1014fb64d56237d7886e01b2c3d761469eacb51d0b2e6b8f56a168d6006f0
fetch https://mirrors.edge.kernel.org/pub/linux/utils/raid/mdadm/mdadm-3.4.tar.gz b42840691ca76880c9d6a5cde30895db1343ac0acac0ccd1eb2ed782323ba87e
fetch https://github.com/007revad/Synology_Recover_Data/releases/download/v2.0.23/Synology_Recover_Data_script_v2.0.23.zip e9b4a3ff48220f8d03b3c38ae5f4581f247a527438f6ded7358b548209f9b84f
unzip -o -q "$PARTS/Synology_Recover_Data_script_v2.0.23.zip" btrfs.ko -d "$PARTS"
echo "bca720c0c5868a860e942e21fb8ef7d81b127c3f36821976044d1c94f5329a35  $PARTS/btrfs.ko" | sha256sum -c -

# ------------------------------------------------------------------ 2. 패키지
log "프로그램 설치 중"
cat > "$ROOT/tmp/setup.sh" <<'EOS'
set -e
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
apt-get update
APT="apt-get install -y --no-install-recommends"
$APT live-boot systemd-sysv udev initramfs-tools dbus dbus-x11 kmod procps iproute2 iputils-ping \
  util-linux mount ca-certificates kbd keyboard-configuration xkb-data \
  mdadm lvm2 dmsetup btrfs-progs e2fsprogs xfsprogs ntfs-3g exfat-fuse exfat-utils dosfstools cifs-utils smbclient smartmontools \
  python3 \
  xserver-xorg-core xserver-xorg-legacy xserver-xorg-input-libinput xserver-xorg-video-all \
  xinit openbox x11-xserver-utils x11-xkb-utils \
  libpam-systemd chromium fonts-nanum ibus ibus-hangul ibus-gtk3
# systemd-resolved 설치가 인터넷 주소 설정을 바꿔 놓으므로, 내려받기를 계속하려면 원래대로 되돌린다
[ -f /tmp/resolv.host ] && { rm -f /etc/resolv.conf; cp /tmp/resolv.host /etc/resolv.conf; }
# 커널: Ubuntu 19.10 의 5.3.0-18 (Debian 커널은 넣지 않는다)
KVER=5.3.0-18-generic
$APT firmware-realtek firmware-misc-nonfree firmware-amd-graphics firmware-linux-free
$APT /tmp/parts/linux-modules-${KVER}_*.deb /tmp/parts/linux-image-${KVER}_*.deb
# modules-extra 는 Debian 에 없는 패키지를 요구해서 파일만 꺼내 넣는다
dpkg-deb -x /tmp/parts/linux-modules-extra-${KVER}_*.deb /tmp/extra
cp -a /tmp/extra/lib/modules/. /lib/modules/
# 시놀로지용 btrfs 모듈이 기본 모듈보다 먼저 쓰이게 넣는다
install -D -m 644 /tmp/parts/btrfs.ko /lib/modules/$KVER/updates/btrfs.ko
depmod $KVER
modinfo -F vermagic /lib/modules/$KVER/updates/btrfs.ko | grep "^$KVER "
modinfo -k $KVER -n btrfs | grep /updates/
# mdadm 3.4 (시놀로지와 같은 세대). /usr/local/sbin 이 먼저 잡혀 Debian 의 mdadm 대신 쓰인다
$APT gcc make libc6-dev
tar -xzf /tmp/parts/mdadm-3.4.tar.gz -C /tmp
make -C /tmp/mdadm-3.4 mdadm CWFLAGS= LDFLAGS=-static CXFLAGS="-O2 -fcommon -D_GNU_SOURCE -include sys/sysmacros.h"
install -m 755 /tmp/mdadm-3.4/mdadm /usr/local/sbin/mdadm
/usr/local/sbin/mdadm --version 2>&1 | grep "v3.4"
apt-get purge -y gcc make libc6-dev
apt-get autoremove -y --purge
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
