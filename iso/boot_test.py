#!/usr/bin/env python3
"""만든 ISO 를 가상 컴퓨터(QEMU)로 부팅해 처음부터 복사까지 시험한다. (root, python3-pexpect, qemu)

사용법: boot_test.py <ISO> <커널> <initrd> <testdisks 폴더> <시놀로지식 btrfs> <exFAT> <USB용 NTFS>
확인: 커널·mdadm·btrfs 모듈 버전, 화면, RAID+LVM·시놀로지식·exFAT 디스크 연결, USB 외장 디스크로 복사,
      원본 디스크 파일이 한 비트도 바뀌지 않음, 표준 btrfs 모듈은 시놀로지식 디스크를 거부함
"""
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import time
import zlib

import pexpect

iso, kernel, initrd, disks, syno, exfat, usb = sys.argv[1:8]
originals = [os.path.join(disks, "disk%d.img" % i) for i in (1, 2, 3)] + [syno, exfat]
args = ["-m", "3072", "-display", "none", "-vga", "std", "-serial", "stdio",
        "-monitor", "unix:qemu-mon.sock,server,nowait", "-no-reboot", "-cdrom", iso, "-kernel", kernel, "-initrd", initrd,
        "-append", "boot=live components noswap systemd.gpt_auto=0 raid=noautodetect nasx.debug console=ttyS0 loglevel=1 systemd.mask=serial-getty@ttyS0.service"]
if os.path.exists("/dev/kvm"):
    args += ["-enable-kvm", "-cpu", "host"]
for img in originals:           # 순서대로 /dev/vda ~ /dev/vde
    args += ["-drive", "file=%s,format=raw,if=virtio" % img]
args += ["-device", "qemu-xhci", "-drive", "if=none,id=usbdisk,file=%s,format=raw" % usb,
         "-device", "usb-storage,drive=usbdisk"]

# 가상 컴퓨터 안에서 실행하는 부분. 화면이 쓰는 것과 같은 요청으로 디스크 목록을 읽고 USB 로 복사한다.
PROBE = r'''
import json, time, urllib.request
BASE = "http://127.0.0.1:8080"


def call(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data)
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.add_header("Origin", BASE)
    try:
        return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())
    except urllib.error.HTTPError as e:
        return {"error": e.read().decode("utf-8", "replace")}


result = {}
for _ in range(120):
    try:
        st = call("/api/state")
        if st["scan"]["state"] == "done":
            break
    except Exception:
        pass
    time.sleep(2)
result["state"] = st
try:
    src = [s for s in st["sources"] if s.get("device") == "/dev/vdd"][0]
    dev = call("/api/devices")["devices"][0]["dev"]
    dest = call("/api/dest/mount", {"dev": dev, "readonly": False})
    job = call("/api/copy/plan", {"items": [{"src": src["id"], "path": "/share"}], "dest": dest["id"], "dest_path": "/"})
    while job.get("state") == "planning":
        time.sleep(1)
        job = call("/api/jobs/" + job["id"])
    job = call("/api/jobs/%s/start" % job["id"], {"conflict": "rename", "verify": "hash"})
    while job.get("state") == "running":
        time.sleep(1)
        job = call("/api/jobs/" + job["id"])
    result["copy"] = job
except Exception as e:
    result["copy"] = {"error": repr(e)}
print("<<<" + json.dumps(result) + ">>>")
'''


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


fails = []


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg, flush=True)
    if not ok:
        fails.append(msg)


before = [digest(p) for p in originals]
vm = pexpect.spawn("qemu-system-x86_64", args, encoding="utf-8", codec_errors="replace", timeout=600)
vm.logfile_read = open("boot_test.log", "w", encoding="utf-8")
PROMPT = "NASXTEST# "


def sh(cmd):
    vm.sendline(cmd)
    vm.expect_exact(PROMPT)      # 입력한 명령이 되돌아온 줄에는 이 글자가 없다
    return vm.before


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


if vm.expect_exact(["synology-explorer:~# ", "Kernel panic"]) != 0:
    time.sleep(2)
    sys.exit("부팅 실패: 커널이 멈췄습니다 (boot_test.log 확인)")
vm.sendline("export TERM=dumb; stty -echo; bind 'set enable-bracketed-paste off'; PS1='NASX''TEST# '")
vm.expect_exact(PROMPT)
# 긴 글을 한 번에 보내면 시험용 콘솔에서 글자가 빠질 수 있어, 잘게 나눠 보낸다
code = base64.b64encode(PROBE.encode()).decode()
for i in range(0, len(code), 200):
    sh("echo %s >> /tmp/probe.b64" % code[i:i + 200])
sh("base64 -d /tmp/probe.b64 > /tmp/probe.py")
out = sh("python3 /tmp/probe.py")
result = json.loads(out[out.index("<<<") + 3:out.rindex(">>>")].replace("\r", "").replace("\n", ""))
state, copy = result["state"], result["copy"]
log = "\n".join(state["scan"].get("log", []))
print(log)
mounted = [s for s in state["sources"] if s["kind"] == "nas" and s.get("online")]

# 시험 디스크는 시놀로지처럼 구형 PV 머리글이다. 구형 LVM 이 머리글을 고쳐 쓰려다 실패하는 상황이 재현됐는지 기록에 남긴다
print("INFO 구형 PV 머리글 쓰기 실패 재현:", "Failed to update old PV extension headers" in log or "Failed to write mda header" in log)
print("INFO 장치 매핑 직접 열기 사용:", "직접 열기:" in log)
check("5.3.0-18-generic" in log, "Ubuntu 19.10 커널(5.3.0-18)로 부팅")
check("v3.4" in log, "mdadm 3.4 를 사용")
check("/updates/btrfs.ko" in log, "시놀로지용 btrfs 모듈을 사용")
check(any(s.get("origin") == "raid" and s["fs"] == "btrfs" for s in mounted), "RAID+LVM 위의 btrfs 볼륨이 열림")
check(not any(n.get("kind") == "lvm_fail" for n in state["scan"].get("notes", [])), "열지 못한 저장 공간 알림이 없음")
check(any(s["device"] == "/dev/vdd" for s in mounted), "시놀로지식 btrfs 디스크가 열림")
check(any(s["device"] == "/dev/vde" for s in mounted), "exFAT 디스크가 열림")
check(copy.get("state") == "done" and not copy.get("errors"), "USB 외장 디스크(NTFS)로 복사하고 내용 확인: %s" % copy)
out = sh("cat /sys/block/md*/md/array_state")
states = out.split()
check(bool(states) and all(x in ("readonly", "read-auto") for x in states), "RAID 묶음이 읽기 전용: %s" % states)

time.sleep(30)      # 화면 프로그램(브라우저)이 뜰 시간
screenshot("screen.png")
out = sh("systemctl is-active nasx-kiosk.service; pgrep -c chromium")
print("화면 서비스 상태:", out.split())
check("active" in out.split() and out.split()[-1] != "0", "전체 화면 탐색기(브라우저)가 떠 있음")

# rmmod 는 btrfs 만 내리고 필요한 보조 모듈은 남긴다. 결과 글자는 입력한 명령과 겹치지 않게 나눠 쓴다
out = sh("umount /mnt/nas/*; rmmod btrfs && insmod /lib/modules/$(uname -r)/kernel/fs/btrfs/btrfs.ko && echo INS''MOD=OK; "
         "mkdir -p /tmp/stock; mount -t btrfs -o ro,nologreplay /dev/vdd /tmp/stock && echo STO''CK=OPEN || echo STO''CK=REFUSED")
check("INSMOD=OK" in out, "기본 btrfs 모듈로 바꿔 끼움")
check("STOCK=REFUSED" in out, "표준 btrfs 모듈은 같은 디스크를 거부함(시험 조건이 맞음)")
vm.terminate(force=True)
time.sleep(3)
check([digest(p) for p in originals] == before, "원본 디스크 파일 5개가 한 비트도 바뀌지 않음")
sys.exit(1 if fails else 0)
