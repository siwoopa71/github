#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""가상 시놀로지 디스크(RAID5 + LVM + btrfs)를 실제 커널에서 열어 보는 시험. (리눅스, root)

make-test-disks.sh 로 만든 디스크 파일을 loop 장치로 붙이고, 실제 서버를 실행해
 1) 3개 모두 있을 때  2) 1개가 빠졌을 때(RAID 성능 저하)  각각
 - 디스크 묶음이 읽기 전용으로 조립되고 볼륨이 열리는지
 - 폴더 목록과 파일 내용이 맞는지
 - 쓰기가 막혀 있는지
 를 확인하고, 마지막에 디스크 파일 3개가 시험 전과 한 비트도 달라지지 않았는지 비교한다.

컴퓨터 자신의 디스크를 건드리지 않도록 서버를 NASX_ONLY_LOOP=1 로 실행한다.
사용법: sudo python3 iso/test_raid.py --disks ./testdisks
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--disks", required=True)
ap.add_argument("--port", type=int, default=8765)
args = ap.parse_args()
HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "app", "server.py")
BASE = "http://127.0.0.1:%d" % args.port
FAILS = []


def sh(cmd, check=False):
    p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and p.returncode:
        raise SystemExit("명령 실패: %s\n%s" % (cmd, p.stdout))
    return p.returncode, p.stdout.strip()


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg, flush=True)
    if not ok:
        FAILS.append(msg)


def api(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def raw(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return r.read()


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


imgs = [os.path.join(args.disks, "disk%d.img" % i) for i in (1, 2, 3)]
expected = {}
for line in open(os.path.join(args.disks, "expected.sha256"), encoding="utf-8"):
    h, name = line.rstrip("\n").split("  ", 1)
    expected[name] = h
before = [sha(i) for i in imgs]
print("시험 전 디스크 파일 지문:", [b[:12] for b in before], flush=True)


def teardown(server, loops):
    if server:
        server.terminate()
        try:
            server.wait(timeout=10)
        except Exception:
            server.kill()
    for m in sh("findmnt -rn -o TARGET | grep '^/mnt/nas' | sort -r")[1].splitlines():
        sh("umount -l '%s'" % m)
    sh("vgchange -an vg1000")
    sh("dmsetup remove --noudevsync -f vg1000-lv")      # 직접 열기로 만든 장치가 남아 있으면 묶음을 멈출 수 없다
    sh("mdadm --stop --scan")
    for l in loops:
        sh("losetup -d %s" % l)


def run_case(title, use, degraded, direct=False):
    """direct=True: LVM 의 활성화를 건너뛰고 장치 매핑을 직접 만드는 경로만 시험한다
    (이 컴퓨터의 최신 LVM 은 구형 PV 머리글을 만나도 실패하지 않으므로, 부팅 USB 의 구형 LVM 이 겪는 경로를 따로 시험)."""
    print("\n=== %s ===" % title, flush=True)
    loops = [sh("losetup -f --show '%s'" % imgs[i], check=True)[1] for i in use]
    print("붙인 loop:", loops, flush=True)
    time.sleep(2)
    _, pre = sh("cat /proc/mdstat")
    check("active" not in pre, "시작 전에는 디스크 묶음이 자동으로 열려 있지 않음 (자동 조립 꺼짐)")
    env = dict(os.environ, NASX_ONLY_LOOP="1")
    if direct:
        env["NASX_LVM_DIRECT"] = "1"
    server = subprocess.Popen([sys.executable, SERVER, "--port", str(args.port)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        st = None
        for _ in range(180):
            try:
                st = api("/api/state")
                if st["scan"]["state"] == "done":
                    break
            except Exception:
                pass
            time.sleep(1)
        check(bool(st) and st["scan"]["state"] == "done", "디스크 찾기 끝남")
        if direct:
            check(any("직접 열기:" in l for l in st["scan"].get("log", [])), "장치 매핑을 직접 만들어 열었음")
        for step in st["scan"]["steps"]:
            print("  단계: %s [%s] %s" % (step["label"], step["state"], step.get("detail", "")))
        print("  기록:", " | ".join(st["scan"].get("log", []))[-600:], flush=True)
        vols = [s for s in st["sources"] if s["kind"] == "nas" and s["role"] == "data"]
        check(len(vols) == 1, "읽을 수 있는 볼륨 1개를 찾음: %s" % [(v["name"], v["fs"]) for v in vols])
        if len(vols) != 1:
            return
        v = vols[0]
        check(v["fs"] == "btrfs", "파일 방식 btrfs")
        check(v.get("origin") == "raid", "RAID 위의 볼륨으로 인식")
        raid = v.get("raid") or []
        check(bool(raid) and raid[0].get("level") == "raid5", "RAID5 정보 표시: %s" % raid)
        if degraded:
            check(any(r.get("degraded") for r in raid), "디스크 일부 없음(성능 저하) 상태로 인식")
            check(bool(v.get("warnings")), "화면 경고 문구가 있음: %s" % v.get("warnings"))
        else:
            check(not any(r.get("degraded") for r in raid), "모든 디스크가 있어 정상 상태")

        ls = api("/api/ls?src=%s&path=/" % v["id"])
        names = [e["name"] for e in ls["entries"]]
        check("공유폴더" in names, "최상위 폴더 목록: %s" % names)
        check("@eaDir" not in names, "시놀로지 보조 폴더(@eaDir)는 기본으로 숨김")
        for rel, h in expected.items():
            data = raw("/api/raw?src=%s&path=%s" % (v["id"], urllib.parse.quote("/" + rel)))
            check(hashlib.sha256(data).hexdigest() == h, "파일 내용이 원본과 같음: %s (%d바이트)" % (rel, len(data)))

        # 읽기 전용 확인
        _, opts = sh("findmnt -rn -o OPTIONS /dev/mapper/vg1000-lv")
        _, target = sh("findmnt -rn -o TARGET /dev/mapper/vg1000-lv")
        check(opts.split(",")[0] == "ro", "볼륨이 읽기 전용으로 연결됨: %s" % opts)
        code, out = sh("touch '%s/쓰기시험.txt'" % target)
        check(code != 0 and "ead-only" in out, "볼륨에 쓰려 하면 거부됨: %s" % out)
        _, md_state = sh("cat /sys/block/md*/md/array_state")
        check(md_state.split()[0] in ("readonly", "read-auto"), "RAID 묶음이 읽기 전용 상태: %s" % md_state)
        ro = [sh("blockdev --getro %s" % d)[1] for d in loops]
        check(all(x == "1" for x in ro), "디스크(loop) 장치 수준 쓰기 금지: %s" % ro)
        _, mdev = sh("ls -d /dev/md[0-9]* 2>/dev/null | head -1")
        check(sh("blockdev --getro %s" % mdev)[1] == "1", "묶음 장치(%s) 쓰기 금지" % mdev)
        _, dm = sh("blockdev --getro /dev/mapper/vg1000-lv")
        check(dm == "1", "LVM 볼륨 장치 쓰기 금지")
    finally:
        teardown(server, loops)
        time.sleep(1)


# 시험에 쓰는 컴퓨터가 RAID 를 자동으로 열지 못하게 한 상태(부팅 ISO 와 같은 조건)에서 시작한다.
run_case("디스크 3개 모두 있음", [0, 1, 2], degraded=False)
run_case("디스크 1개가 빠짐 (RAID5 성능 저하)", [0, 1], degraded=True)
run_case("구형 LVM 경로: 장치 매핑 직접 열기 (디스크 3개)", [0, 1, 2], degraded=False, direct=True)
run_case("구형 LVM 경로: 장치 매핑 직접 열기 (디스크 1개 빠짐)", [0, 1], degraded=True, direct=True)

after = [sha(i) for i in imgs]
print("\n시험 후 디스크 파일 지문:", [a[:12] for a in after])
check(before == after, "디스크 파일 3개가 시험 전과 한 비트도 달라지지 않음 (원본 보호)")
print("\n실패 %d건" % len(FAILS))
sys.exit(1 if FAILS else 0)
