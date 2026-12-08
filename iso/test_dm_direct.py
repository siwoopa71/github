#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""'장치 매핑 직접 열기'가 LVM 자신이 여는 것과 같은 내용을 읽는지 실제 커널에서 시험한다. (리눅스, root, lvm2)

  1) 가상 디스크 2개에 LVM 볼륨 3개를 만든다: 두 디스크에 걸친 볼륨, 줄무늬(stripe) 볼륨, 한쪽에만 있는 볼륨
  2) 각 볼륨에 무작위 내용을 채우고 지문(SHA-256)을 적어 둔다 (LVM 이 직접 연 상태에서)
  3) 디스크를 '읽기 전용'으로 다시 붙이고, 서버의 직접 열기 코드로 연다 -> 지문이 같아야 한다
  4) 열린 볼륨에 쓰려 하면 거부되고, 디스크 파일은 한 비트도 바뀌지 않아야 한다
  5) 디스크 하나를 뺀 채로 다시 연다 -> 남은 디스크에 있는 구간은 그대로 읽히고, 빠진 구간만 오류여야 한다

사용법: sudo python3 iso/test_dm_direct.py
"""
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("server", os.path.join(HERE, "..", "app", "server.py"))
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)
S.scan_log = lambda m: print("   [기록] " + m.replace("\n", " | ")[:300], flush=True)

FAILS = []
VG = "vgt"
LVS = ("str", "multi", "lin")


def sh(cmd, check=False):
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        print("시간 초과(3분): %s" % cmd, flush=True)
        raise SystemExit("명령이 끝나지 않아 멈춤: %s" % cmd)
    if check and p.returncode:
        diag()
        raise SystemExit("명령 실패: %s\n%s" % (cmd, p.stdout))
    return p.returncode, p.stdout.strip()


def diag():
    """시험 준비가 실패했을 때 원인을 가리기 위한 상태 출력."""
    for c in ("losetup -a", "for d in /dev/loop[0-9]*; do echo $d ro=$(blockdev --getro $d); done", "cat /proc/mdstat",
              "dmsetup ls", "cat /etc/lvm/lvmlocal.conf", "lvmconfig global/metadata_read_only devices/use_devicesfile",
              "dmesg | tail -15"):
        p = subprocess.run(c, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print("$ %s\n%s" % (c, p.stdout.strip()), flush=True)


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg, flush=True)
    if not ok:
        FAILS.append(msg)


def sha_file(path, limit=None):
    h, left = hashlib.sha256(), limit
    with open(path, "rb") as f:
        while left is None or left > 0:
            b = f.read((1 << 22) if left is None else min(1 << 22, left))
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def dev(lv):
    return "/dev/mapper/%s-%s" % (VG, lv)


# 앞선 시험(서버)이 이 컴퓨터의 LVM 설정을 읽기 전용으로 바꿔 두었을 수 있다. 준비 단계는 쓰기를 허용하고,
# 직접 열기 단계는 부팅 USB 의 서버와 같은 설정(읽기 전용)으로 시험한다.
S.write_lvm_config(metadata_read_only=False, reject=[])

tmp = tempfile.mkdtemp(prefix="dmdirect-")
imgs = [os.path.join(tmp, n) for n in ("a.img", "b.img")]
loops = []


def attach(which, readonly):
    out = []
    for i in which:
        flag = "-r " if readonly else ""
        out.append(sh("losetup %s-f --show '%s'" % (flag, imgs[i]), check=True)[1])
        if not readonly:
            # 앞선 시험(서버)이 같은 번호의 loop 장치에 건 '쓰기 금지' 표시가 다시 붙여도 남아 있을 수 있다
            sh("blockdev --setrw %s" % out[-1], check=True)
    return out


def detach():
    global loops
    for l in loops:
        sh("losetup -d %s" % l)
    loops = []


def remove_ours():
    for lv in LVS:
        sh("dmsetup remove --noudevsync -f %s-%s" % (VG, lv))   # udev 규칙을 비운 환경이라 udev 신호를 기다리면 멈춘다


try:
    for p in imgs:
        with open(p, "wb") as f:
            f.truncate(200 * 1024 * 1024)
    loops = attach([0, 1], readonly=False)
    sh("pvcreate -ff -y %s" % " ".join(loops), check=True)
    sh("vgcreate %s %s" % (VG, " ".join(loops)), check=True)
    sh("lvcreate -y -n str -i 2 -I 64 -L 40M %s" % VG, check=True)      # 줄무늬: 두 디스크에 번갈아
    sh("lvcreate -y -n multi -L 300M %s" % VG, check=True)               # 한 디스크로 모자라서 두 디스크에 걸침
    sh("lvcreate -y -n lin -L 20M %s" % VG, check=True)
    _, segs = sh("lvs --segments -o lv_name,segtype,seg_pe_ranges --noheadings %s" % VG)
    print("만든 볼륨 구성:\n" + segs, flush=True)
    sizes, want = {}, {}
    for lv in LVS:
        d = dev(lv)
        sizes[lv] = int(sh("blockdev --getsize64 %s" % d, check=True)[1])
        with open(d, "wb", buffering=0) as f:
            left = sizes[lv]
            while left:
                n = min(1 << 20, left)
                f.write(os.urandom(n))
                left -= n
        sh("sync")
        want[lv] = sha_file(d)
    multi_segments = int(sh("lvs --segments --noheadings -o lv_name %s | grep -c multi" % VG)[1].strip() or 0)
    check(multi_segments >= 2, "시험 볼륨 'multi' 가 두 구간 이상으로 나뉘어 있음 (%d구간)" % multi_segments)
    sh("vgchange -an %s" % VG, check=True)
    detach()
    S.write_lvm_config(metadata_read_only=True)       # 여기부터는 서버와 같은 조건

    # ---- 읽기 전용 디스크 두 개: 정상
    print("\n=== 디스크 2개 모두 있음, 읽기 전용으로 붙임 ===", flush=True)
    loops = attach([0, 1], readonly=True)
    before = [sha_file(p) for p in imgs]
    plan = S.plan_dm_tables(S.lvm_inventory())
    check(len(plan["lvs"]) == 3 and not plan["skipped"], "볼륨 3개의 매핑 표를 계산함: %s" % [(x["lv"], len(x["table"])) for x in plan["lvs"]])
    check(not any(x["missing"] for x in plan["lvs"]), "빠진 디스크 없음으로 판단")
    check(not any(x["active"] for x in plan["lvs"]), "LVM 이 열지 않은 상태에서 시작")
    for x in plan["lvs"]:
        print("   표 %s: %s" % (x["name"], " / ".join(x["table"])))
    opened, failed = S.dm_direct_open(plan)
    check(len(opened) == 3 and not failed, "직접 열기 성공: %s %s" % (opened, failed))
    for lv in LVS:
        d = dev(lv)
        check(os.path.exists(d), "장치 이름표 생성: %s" % d)
        check(sha_file(d) == want[lv], "내용이 LVM 이 연 것과 같음: %s (%dMB)" % (lv, sizes[lv] >> 20))
        check(sh("blockdev --getro %s" % d)[1] == "1", "읽기 전용 장치: %s" % lv)
        code, out = sh("dd if=/dev/zero of=%s bs=512 count=1 oflag=direct" % d)
        check(code != 0, "쓰려 하면 거부됨: %s -> %s" % (lv, out.splitlines()[-1] if out else ""))
        check(sha_file(d) == want[lv], "쓰기 시도 뒤에도 내용이 그대로: %s" % lv)
    # 디스크가 빠진 경우와 비교할 '앞부분' 지문(위에서 전체 지문이 같음을 확인한 장치에서 구한다)
    multi_first = int(next(x for x in plan["lvs"] if x["lv"] == "multi")["table"][0].split()[1]) * 512
    prefix = sha_file(dev("multi"), multi_first)
    _, lvm_view = sh("lvs --noheadings -o lv_name,lv_attr %s" % VG)
    check(all(len(l.split()) == 2 and l.split()[1][4] == "a" for l in lvm_view.splitlines() if l.strip()),
          "LVM 도 이 볼륨들을 '열림'으로 인식: %s" % lvm_view.replace("\n", "; "))
    # 두 번째 실행(다시 찾기)에서 중복으로 만들지 않아야 한다
    opened2, failed2 = S.dm_direct_open(S.plan_dm_tables(S.lvm_inventory()))
    check(not failed2, "다시 실행해도 오류 없음 (이미 열린 볼륨은 그대로 둠)")
    remove_ours()
    check([sha_file(p) for p in imgs] == before, "디스크 파일 2개가 열고 읽고 쓰기를 시도한 뒤에도 한 비트도 안 바뀜")
    detach()

    # ---- 디스크 하나가 빠진 경우
    print("\n=== 디스크 하나(b)가 빠짐 ===", flush=True)
    loops = attach([0], readonly=True)
    plan = S.plan_dm_tables(S.lvm_inventory())
    by = {x["lv"]: x for x in plan["lvs"]}
    check(set(by) == set(LVS), "볼륨 3개를 계획에 올림: %s" % sorted(by))
    # 줄무늬 볼륨과 두 디스크에 걸친 볼륨은 b 디스크를 반드시 쓴다. lin 은 LVM 이 놓는 위치에 따라 달라 단정하지 않는다
    check(by["str"]["missing"] and by["multi"]["missing"], "빠진 디스크에 걸친 볼륨을 '일부 없음'으로 표시")
    check(not any("unknown" in " ".join(x["table"]) for x in plan["lvs"]), "'[unknown]' 이 표에 섞이지 않음")
    opened, failed = S.dm_direct_open(plan)
    check(len(opened) == 3 and not failed, "일부가 빠져도 직접 열기 성공: %s %s" % (opened, failed))
    first = int(by["multi"]["table"][0].split()[1]) * 512     # multi 의 첫 구간(남아 있는 디스크 위) 길이
    check(by["multi"]["table"][0].split()[2] == "linear" and by["multi"]["table"][-1].split()[2] == "error",
          "multi: 첫 구간은 linear, 빠진 구간은 error: %s" % by["multi"]["table"])
    check(sha_file(dev("multi"), first) == prefix,
          "multi: 남아 있는 디스크 위 앞부분(%dMB)은 그대로 읽힘" % (first >> 20))
    ok_read = True
    try:
        with open(dev("multi"), "rb") as f:
            f.seek(first)
            f.read(4096)
        ok_read = False          # 빠진 구간을 읽었는데 오류가 안 났다면 잘못된 것
    except OSError:
        pass
    check(ok_read, "빠진 구간을 읽으면 오류가 남(엉뚱한 내용이 읽히지 않음)")
    for lv in ("str", "lin"):
        if by[lv]["table"][-1].split()[2] == "error" or by[lv]["table"][0].split()[2] == "error":
            try:
                open(dev(lv), "rb").read(4096)
                check(False, "%s: 빠진 디스크 위 구간을 읽으면 오류가 나야 함" % lv)
            except OSError:
                check(True, "%s: 빠진 디스크 위 구간은 읽을 때 오류가 남" % lv)
    remove_ours()
finally:
    S.write_lvm_config(metadata_read_only=False)
    remove_ours()
    sh("vgchange -an %s" % VG)
    detach()
    shutil.rmtree(tmp, ignore_errors=True)

print("\n실패 %d건" % len(FAILS))
sys.exit(1 if FAILS else 0)
