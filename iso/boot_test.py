#!/usr/bin/env python3
"""만든 ISO 를 가상 컴퓨터(QEMU)로 부팅해 디스크가 실제로 열리는지 시험한다. (root, python3-pexpect, qemu)

사용법: boot_test.py <ISO> <커널> <initrd> <testdisks 폴더> <시놀로지식 btrfs 파일>
확인: 1) RAID+LVM 볼륨이 열림  2) 시놀로지식 btrfs 가 열림  3) 표준 모듈은 같은 디스크를 거부함
"""
import json
import os
import socket
import struct
import sys
import time
import zlib

import pexpect

iso, kernel, initrd, disks, syno = sys.argv[1:6]
images = [os.path.join(disks, "disk%d.img" % i) for i in (1, 2, 3)] + [syno]
args = ["-m", "3072", "-display", "none", "-vga", "std", "-serial", "stdio",
        "-monitor", "unix:qemu-mon.sock,server,nowait", "-no-reboot", "-cdrom", iso, "-kernel", kernel, "-initrd", initrd,
        "-append", "boot=live components noswap systemd.gpt_auto=0 raid=noautodetect nasx.debug console=ttyS0 loglevel=1"]
if os.path.exists("/dev/kvm"):
    args += ["-enable-kvm", "-cpu", "host"]
for img in images:
    args += ["-drive", "file=%s,format=raw,if=virtio" % img]

PROBE = r'''
import json, time, urllib.request
for _ in range(120):
    try:
        st = json.load(urllib.request.urlopen("http://127.0.0.1:8080/api/state"))
        if st["scan"]["state"] == "done":
            break
    except Exception:
        pass
    time.sleep(2)
print("<<<" + json.dumps(st) + ">>>")
'''

vm = pexpect.spawn("qemu-system-x86_64", args, encoding="utf-8", codec_errors="replace", timeout=600)
vm.logfile_read = open("boot_test.log", "w", encoding="utf-8")
PROMPT = "NASXTEST# "


def sh(cmd):
    vm.sendline(cmd)
    vm.expect_exact(PROMPT)      # 입력한 명령이 되돌아온 줄에는 이 글자가 없다
    return vm.before


vm.expect_exact("synology-explorer:~# ")
vm.sendline("export TERM=dumb; stty -echo; bind 'set enable-bracketed-paste off'; PS1='NASX''TEST# '")
vm.expect_exact(PROMPT)
sh("cat > /tmp/probe.py <<'EOF'\n%s\nEOF" % PROBE)
out = sh("python3 /tmp/probe.py")
state = json.loads(out[out.index("<<<") + 3:out.rindex(">>>")].replace("\r", "").replace("\n", ""))
print("\n".join(state["scan"].get("log", [])))
mounted = [s for s in state["sources"] if s["kind"] == "nas" and s.get("online")]
fails = []


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


log = "\n".join(state["scan"].get("log", []))
check("5.3.0-18-generic" in log, "Ubuntu 19.10 커널(5.3.0-18)로 부팅")
check("v3.4" in log, "mdadm 3.4 를 사용")
check("/updates/btrfs.ko" in log, "시놀로지용 btrfs 모듈을 사용")


def screenshot(path):
    """가상 화면을 찍어 PNG 로 저장한다(화면이 실제로 뜨는지 사람이 확인)."""
    ppm = os.path.abspath("screen.ppm")
    s = socket.socket(socket.AF_UNIX)
    s.connect("qemu-mon.sock")
    s.sendall(("screendump %s\n" % ppm).encode())
    time.sleep(3)
    s.close()
    data = open(ppm, "rb").read()
    _, size, _, pixels = data.split(b"\n", 3)
    w, h = map(int, size.split())
    raw = b"".join(b"\0" + pixels[y * w * 3:(y + 1) * w * 3] for y in range(h))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


time.sleep(40)      # 화면 프로그램(브라우저)이 뜰 시간
screenshot("screen.png")
out = sh("systemctl is-active nasx-kiosk.service; pgrep -c chromium")
print("화면 서비스 상태:", out.strip())
check("active" in out.split(), "전체 화면 탐색기 서비스가 켜져 있음")

check(any(s.get("origin") == "raid" and s["fs"] == "btrfs" for s in mounted), "RAID+LVM 위의 btrfs 볼륨이 열림")
check(any(s["device"] == "/dev/vdd" for s in mounted), "시놀로지식 btrfs 디스크가 열림")
# rmmod 는 btrfs 만 내리고 필요한 보조 모듈은 남긴다. 결과 글자는 입력한 명령과 겹치지 않게 나눠 쓴다
out = sh("umount /mnt/nas/*; rmmod btrfs && insmod /lib/modules/$(uname -r)/kernel/fs/btrfs/btrfs.ko && echo INS''MOD=OK; "
         "mkdir -p /tmp/stock; mount -t btrfs -o ro,nologreplay /dev/vdd /tmp/stock && echo STO''CK=OPEN || echo STO''CK=REFUSED")
check("INSMOD=OK" in out, "기본 btrfs 모듈로 바꿔 끼움")
check("STOCK=REFUSED" in out, "표준 btrfs 모듈은 같은 디스크를 거부함(시험 조건이 맞음)")
vm.terminate(force=True)
sys.exit(1 if fails else 0)
