#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
시놀로지 디스크 탐색기 - 서버

- 윈도우에서는 exe 로 묶어 쓴다: 윈도우가 이미 연 드라이브(NTFS, USB 등)를 같은 화면으로 둘러보고 복사한다.
- (리눅스 부팅 USB) 시놀로지(헤놀로지) 디스크의 RAID/LVM 을 '읽기 전용'으로 조립하고 연결한다.
- 연결된 볼륨을 탐색하고, USB 외장 디스크 / 네트워크 공유 폴더(SMB)로 복사한다.
- 화면은 이 PC 안에서만(127.0.0.1) 열린다.

외부 패키지 없이 파이썬 표준 라이브러리만 쓴다.

개발용 실행(실제 디스크를 건드리지 않음):
    python3 server.py --dev /경로   # /경로/nas*, /경로/dest* 폴더를 디스크처럼 보여 줌
"""
import argparse
import errno
import hashlib
import json
import mimetypes
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IS_WIN = os.name == "nt"   # 윈도우용 실행 파일(exe)로 돌 때
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(getattr(sys, "_MEIPASS", HERE), "static")
MNT_NAS = "/mnt/nas"
MNT_DEST = "/mnt/dest"
RUN_DIR = "/run/nasx"

DEV_ROOT = None  # 개발 모드일 때 폴더 경로

# 화면에서 기본으로 숨기는 시놀로지 보조 폴더(썸네일, 임시 등)
META_PREFIX = "@"
SKIP_COPY_NAMES = {"@eaDir"}  # 복사할 때 기본으로 건너뜀(썸네일 정보)

SUPPORTED_DEST_FS = {"ntfs", "exfat", "vfat", "ext4", "ext3", "ext2", "btrfs", "xfs"}
WINDOWS_FS = {"ntfs", "exfat", "vfat", "cifs", "smb3"}
FAT_FS = {"vfat"}
BAD_WIN_CHARS = re.compile(r'[<>:"\\|?*\x00-\x1f]')

LOCK = threading.RLock()
SOURCES = {}   # id -> dict
SCAN = {"state": "idle", "steps": [], "log": [], "started": 0, "finished": 0}
JOBS = {}


class ApiError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


# ----------------------------------------------------------------------------
# 공통 도구
# ----------------------------------------------------------------------------
def run(cmd, timeout=120, env=None, input_text=None):
    """명령 실행. (코드, 출력) 반환. 실패해도 예외를 내지 않는다."""
    try:
        extra = {"creationflags": 0x08000000} if IS_WIN else {}   # 창 숨기기
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout, env=env, input=input_text,
                           universal_newlines=True, errors="replace", **extra)
        return p.returncode, (p.stdout or "").strip()
    except FileNotFoundError:
        return 127, "%s 명령이 없습니다" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "시간이 너무 오래 걸려 멈췄습니다"
    except OSError as e:
        return 126, "%s 명령을 실행하지 못했습니다: %s" % (cmd[0], e)


def run_split(cmd, timeout=120, env=None, input_text=None):
    """(코드, 표준 출력, 오류 출력). 표나 JSON 을 읽는 명령은 경고 줄이 섞이면 안 되어 둘을 나눈다."""
    try:
        extra = {"creationflags": 0x08000000} if IS_WIN else {}
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, env=env, input=input_text,
                           universal_newlines=True, errors="replace", **extra)
        return p.returncode, p.stdout or "", (p.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "%s 명령이 없습니다" % cmd[0]
    except subprocess.TimeoutExpired:
        return 124, "", "시간이 너무 오래 걸려 멈췄습니다"
    except OSError as e:
        return 126, "", "%s 명령을 실행하지 못했습니다: %s" % (cmd[0], e)


def safe_id(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-") or "disk"


def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1024 or unit == "PB":
            return ("%d%s" % (n, unit)) if unit == "B" else ("%.1f%s" % (n, unit))
        n /= 1024.0


def scan_log(msg):
    with LOCK:
        SCAN["log"].append(msg)
        SCAN["log"] = SCAN["log"][-200:]
    sys.stderr.write("[scan] %s\n" % msg)


def set_step(key, state, detail=""):
    with LOCK:
        for s in SCAN["steps"]:
            if s["key"] == key:
                s["state"] = state
                if detail:
                    s["detail"] = detail
                return


# ----------------------------------------------------------------------------
# 디스크 연결 (RAID / LVM / 파일시스템)
# ----------------------------------------------------------------------------
def lsblk_tree():
    code, out = run(["lsblk", "-J", "-b", "-p", "-o",
                     "NAME,PATH,TYPE,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINT,TRAN,RM,HOTPLUG,MODEL,SERIAL,PKNAME,PARTTYPE"])
    if code != 0:
        raise RuntimeError("lsblk 실패: %s" % out)
    tree = json.loads(out).get("blockdevices", [])
    if ONLY_LOOP:
        tree = [n for n in tree if n.get("type") == "loop"]
    for n, _ in walk_tree(tree):
        # udev 규칙을 비워 둔 상태에서는 새로 열린 묶음(md)/LVM 장치의 파일 방식을 lsblk 가 모를 수 있어, 직접 읽어 본다
        if not n.get("fstype") and not n.get("children") and n.get("type") != "rom":
            fill_fs_from_probe(n)
        for k in ("label", "model", "serial"):
            if n.get(k):
                n[k] = unescape_hex(n[k])
    return tree


def fill_fs_from_probe(n):
    """blkid 저수준 검사(-p)로 파일 방식/이름을 직접 읽는다. 읽기만 한다."""
    code, out = run(["blkid", "-p", "-o", "export", n["path"]], timeout=20)
    if code != 0:
        return
    info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    if info.get("TYPE"):
        n["fstype"] = info["TYPE"]
        for src, dst in (("LABEL", "label"), ("UUID", "uuid")):
            if info.get(src) and not n.get(dst):
                n[dst] = info[src]


def unescape_hex(text):
    """udev 가 한글 이름을 \\xEA\\xB0\\x80 처럼 적어 둔 경우 원래 글자로 되돌린다."""
    if "\\x" not in text:
        return text
    try:
        raw = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text).encode("latin-1")
        return raw.decode("utf-8")
    except (UnicodeError, ValueError):
        return text


def walk_tree(nodes, ancestors=()):
    for n in nodes:
        yield n, ancestors
        for x in walk_tree(n.get("children") or [], ancestors + (n,)):
            yield x


SRC_FS = {"btrfs", "ext4", "ext3", "ext2", "xfs", "ntfs", "exfat", "vfat"}
ENCRYPTED_FS = {"crypto_LUKS": "LUKS", "BitLocker": "비트로커(BitLocker)"}
BOOT_MARKS = ("/run/live", "/lib/live", "/usr/lib/live", "/cdrom", "/run/media")
SYS_PARTTYPES = {"c12a7328-f81f-11d2-ba4b-00a0c93ec93b",   # EFI 시스템
                 "de94bba4-06d1-4d40-a16a-bfd50179d6ac",   # 윈도우 복구
                 "e3c9e316-0b5c-4db8-817d-f92df00215ae",   # MS 예약
                 "21686148-6449-6e6f-744e-656564454649"}   # BIOS 부팅
SYS_LABELS = {"system reserved", "recovery", "winre", "efi", "esp", "복구", "시스템 예약"}
# 시험용(NASX_ONLY_LOOP=1): 가상 디스크(loop)만 디스크로 취급하고 진짜 디스크는 건드리지 않는다.
# GitHub 서버 같은 작업용 컴퓨터에서 RAID 시험을 돌릴 때 컴퓨터 자신의 디스크를 보호하기 위한 장치.
ONLY_LOOP = os.environ.get("NASX_ONLY_LOOP") == "1"
ALLOW_LOOP = ONLY_LOOP


def truthy(v):
    return str(v) in ("1", "True", "true")


def is_boot_disk(top):
    """지금 부팅한 USB(또는 CD)인지."""
    for n, _ in walk_tree([top]):
        if n.get("fstype") == "iso9660" or (n.get("label") or "") == "SYNOEXPLORER":
            return True
        if (n.get("mountpoint") or "").startswith(BOOT_MARKS):
            return True
    return False


def is_external(top):
    return top.get("tran") == "usb" or truthy(top.get("rm")) or truthy(top.get("hotplug"))


def in_raid_stack(n, anc):
    return any(a.get("fstype") in ("linux_raid_member", "LVM2_member") for a in anc) \
        or str(n.get("type", "")).startswith("raid") or n.get("type") == "lvm"


def is_system_part(n):
    pt = (n.get("parttype") or "").lower()
    if pt in SYS_PARTTYPES:
        return True
    size = int(n.get("size") or 0)
    lab = (n.get("label") or "").strip().lower()
    return n.get("fstype") in ("vfat", "ntfs") and size <= int(1.5 * 1024 ** 3) and lab in SYS_LABELS


def detect_os(root):
    try:
        names = set(os.listdir(root))
    except OSError:
        return ""
    if "Windows" in names and ("Users" in names or "Program Files" in names):
        return "윈도우"
    if {"etc", "usr"} <= names:
        return "리눅스"
    return ""


def discover(tree):
    """lsblk 결과에서 (읽기 전용으로 열 디스크, USB 디스크, 알림)을 가려낸다."""
    srcs, usb, notes, seen = [], [], [], set()
    for n, anc in walk_tree(tree):
        if n["path"] in seen:
            continue
        seen.add(n["path"])
        t = str(n.get("type", ""))
        if not (t in ("disk", "part", "lvm") or t.startswith("raid") or (ALLOW_LOOP and t == "loop")):
            continue
        top = anc[0] if anc else n
        fs = n.get("fstype")
        if is_boot_disk(top):
            continue
        if fs in ENCRYPTED_FS:
            notes.append({"kind": "encrypted", "dev": n["path"],
                          "text": "%s로 암호화된 디스크가 있어요(%s). 이 버전에서는 열 수 없어요." % (ENCRYPTED_FS[fs], n["path"])})
            continue
        if fs not in SRC_FS:
            continue
        if in_raid_stack(n, anc):
            srcs.append(("raid", n, anc))
        elif is_external(top):
            usb.append((n, anc))
        else:
            srcs.append(("disk", n, anc))
    return srcs, usb, notes


def mdstat_info(path):
    """md 장치의 상태(저하 여부, 디스크 수)를 읽는다."""
    name = os.path.basename(os.path.realpath(path))
    base = "/sys/block/%s/md" % name
    info = {"dev": name}
    try:
        def rd(f):
            with open(os.path.join(base, f)) as fh:
                return fh.read().strip()
        info["level"] = rd("level")
        info["disks"] = int(rd("raid_disks"))
        try:
            info["degraded"] = int(rd("degraded"))
        except Exception:
            info["degraded"] = 0
        info["state"] = rd("array_state")
    except Exception:
        return None
    return info


def set_readonly(paths):
    for p in paths:
        run(["blockdev", "--setro", p])


def prepare_config():
    """시놀로지 RAID 를 이름과 상관없이 조립하도록 설정. 디스크에는 아무것도 쓰지 않는다."""
    os.makedirs("/etc/mdadm", exist_ok=True)
    with open("/etc/mdadm/mdadm.conf", "w") as f:
        f.write("HOMEHOST <ignore>\nDEVICE partitions\nAUTO +all\n")
    write_lvm_config(metadata_read_only=True, reject=[])


LVM_STATE = {"mro": True, "reject": []}


def write_lvm_config(metadata_read_only=None, reject=None):
    """LVM 설정 파일을 쓴다(디스크가 아니라 부팅 USB 의 메모리 안 파일).
    reject: LVM 이 열어 보지 않을 장치(디스크가 없는 카드리더 칸 등). 'No medium found' 잡음과 지연을 막는다."""
    if metadata_read_only is not None:
        LVM_STATE["mro"] = bool(metadata_read_only)
    if reject is not None:
        LVM_STATE["reject"] = sorted(set(reject))
    text = ("global {\n  metadata_read_only = %d\n  use_lvmetad = 0\n}\n"
            "activation {\n  udev_sync = 0\n  udev_rules = 0\n  verify_udev_operations = 0\n}\n"
            % int(LVM_STATE["mro"]))
    if LVM_STATE["reject"]:
        items = ['"r|^%s$|"' % re.escape(p) for p in LVM_STATE["reject"]] + ['"a|.*|"']
        text += "devices {\n  filter = [ %s ]\n}\n" % ", ".join(items)
    try:
        os.makedirs("/etc/lvm", exist_ok=True)
        with open("/etc/lvm/lvmlocal.conf", "w") as f:
            f.write(text)
    except OSError as e:
        scan_log("LVM 설정 파일을 쓰지 못했어요: %s" % e)


def empty_slots(tree):
    """디스크가 들어 있지 않은 칸(카드리더, 빈 광학 드라이브)의 장치 경로."""
    out = []
    for n in tree:
        if n.get("type") in ("disk", "rom") and int(n.get("size") or 0) == 0:
            out.append(n["path"])
    return out


def kernel_messages(dev):
    """연결에 실패한 까닭은 커널 기록에만 남는다. 방금 연결 시도와 관련된 줄을 고른다."""
    code, out = run(["dmesg"], timeout=20)
    if code != 0:
        return []
    names = {os.path.basename(dev), os.path.basename(os.path.realpath(dev))}
    keys = ("btrfs", "ext4-fs", "xfs", "i/o error", "corrupt")
    lines = [l for l in out.splitlines()
             if any(k in l.lower() for k in keys) or any(re.search(r"\b%s\b" % re.escape(n), l) for n in names)]
    return lines[-15:]


def log_environment():
    """실패했을 때 원인을 가릴 수 있도록 커널·모듈·묶음·볼륨 상태를 기록에 남긴다."""
    for cmd in (["uname", "-r"], ["modinfo", "-n", "btrfs"], ["mdadm", "--version"], ["cat", "/proc/mdstat"],
                ["lvs", "-o", "vg_name,lv_name,lv_size,lv_attr"]):
        code, out = run(cmd, timeout=30)
        scan_log("$ %s\n%s" % (" ".join(cmd), out[-1500:]))


def kernel_version():
    m = re.match(r"(\d+)\.(\d+)", os.uname().release)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def mount_ro(dev, fstype, target):
    """읽기 전용으로 연결. (성공 여부, 사용한 옵션 또는 오류 메시지)"""
    os.makedirs(target, exist_ok=True)
    if fstype == "btrfs" and kernel_version() < (5, 9):
        # 'rescue=' 는 커널 5.9 부터 있다. 부팅 USB(커널 5.3)에서는 예전 이름을 쓴다
        trials = [("btrfs", "ro,nologreplay"), ("btrfs", "ro,nologreplay,usebackuproot")]
    elif fstype == "btrfs":
        trials = [("btrfs", "ro,rescue=nologreplay"), ("btrfs", "ro,rescue=nologreplay,usebackuproot"),
                  ("btrfs", "ro,rescue=all")]
    elif fstype in ("ext4", "ext3", "ext2"):
        trials = [(fstype, "ro,noload"), (fstype, "ro,noload,errors=continue"), (fstype, "ro")]
    elif fstype == "xfs":
        trials = [("xfs", "ro,norecovery")]
    elif fstype == "ntfs":
        trials = [("ntfs-3g", "ro"), ("ntfs3", "ro")]
    elif fstype == "exfat":
        trials = [("exfat", "ro,iocharset=utf8"), ("exfat", "ro")]   # exfat-fuse 는 iocharset 을 모른다
    elif fstype == "vfat":
        trials = [("vfat", "ro,utf8,shortname=mixed"), ("vfat", "ro")]
    else:
        trials = [(fstype, "ro")]
    last = ""
    for t, opts in trials:
        code, out = run(["mount", "-t", t, "-o", opts, dev, target])
        if code == 0:
            return True, opts
        last = out
    try:
        os.rmdir(target)
    except OSError:
        pass
    return False, last


def detect_encrypted(mount):
    """시놀로지 공유 폴더 암호화(eCryptfs) 흔적이 있는 최상위 폴더 이름 목록."""
    found = []
    try:
        for e in os.scandir(mount):
            if not e.is_dir(follow_symlinks=False) or e.name.startswith(("@", "#", ".")):
                continue
            try:
                for i, f in enumerate(os.scandir(e.path)):
                    if f.name.startswith("ECRYPTFS_FNEK_ENCRYPTED."):
                        found.append(e.name)
                        break
                    if i > 40:
                        break
            except OSError:
                pass
    except OSError:
        pass
    return found


def read_dsm_version(mount):
    p = os.path.join(mount, "etc.defaults", "VERSION")
    try:
        d = {}
        with open(p) as f:
            for line in f:
                m = re.match(r'(\w+)="?([^"\n]*)"?', line.strip())
                if m:
                    d[m.group(1)] = m.group(2)
        return "DSM %s" % d.get("productversion", "")
    except OSError:
        return None


def inactive_arrays():
    """시작하지 못한 디스크 묶음(필요한 디스크가 모자란 경우) 목록."""
    out = []
    try:
        with open("/proc/mdstat") as f:
            for line in f:
                m = re.match(r"(md\d+)\s*:\s*inactive\s+(.*)", line)
                if m:
                    out.append({"dev": m.group(1), "members": len(m.group(2).split())})
    except OSError:
        pass
    return out


# ----------------------------------------------------------------------------
# LVM 볼륨 열기 (SHR/Basic 볼륨은 LVM 위에 만들어진다)
#
# 왜 직접 여는 방법이 필요한가:
#   시놀로지 디스크의 LVM 정보는 구형 형식(PV 머리글 확장 0)이다. 부팅 USB 의 LVM(2.03.02)은 볼륨을 열 때
#   이 머리글을 새 형식으로 '고쳐 쓰려' 한다. 그런데 디스크 묶음(md)은 읽기 전용이라 쓰기가 막혀
#   "Failed to write mda header / Failed to update old PV extension headers" 로 모든 볼륨이 안 열린다.
#   원본에 쓰지 않으려면 이 쓰기를 허용할 수 없으므로, LVM 이 '읽기'로 알려 주는 정보(pvs/vgs/lvs)만으로
#   읽기 전용 장치 매핑(dmsetup)을 직접 만든다. 이 방법은 디스크에 아무것도 쓰지 않는다.
# ----------------------------------------------------------------------------
LVM_PARTIAL = {}   # dm 이름 -> 일부 구간을 읽을 수 없다는 안내 문구


def lvm_env():
    return dict(os.environ, LVM_SUPPRESS_FD_WARNINGS="1", LC_ALL="C")


def lvm_num(text):
    try:
        return int(float(str(text).strip() or 0))
    except ValueError:
        return 0


def lvm_report(tool, fields, extra=()):
    """pvs/vgs/lvs 조회. (코드, 줄 목록[dict], 오류 출력). 경고 줄이 섞이지 않게 표준 출력만 읽는다."""
    cmd = [tool] + list(extra) + ["--noheadings", "--separator", "|", "--units", "s", "--nosuffix",
                                  "-o", ",".join(fields)]
    code, out, err = run_split(cmd, timeout=90, env=lvm_env())
    rows = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.strip().split("|")]
        if len(parts) == len(fields):
            rows.append(dict(zip(fields, parts)))
    return code, rows, err


def lvm_inventory():
    """LVM 이 읽기로 알려 주는 정보 전부. 디스크에 쓰지 않는다."""
    errs = []
    c, pvs, e = lvm_report("pvs", ["pv_name", "pv_uuid", "vg_name", "vg_uuid", "pe_start", "pv_pe_count"])
    errs.append(e if c else "")
    c, vgs, e = lvm_report("vgs", ["vg_name", "vg_uuid", "vg_extent_size", "vg_missing_pv_count"])
    errs.append(e if c else "")
    c, lvs, e = lvm_report("lvs", ["vg_name", "vg_uuid", "lv_name", "lv_uuid", "lv_attr", "segtype", "seg_start",
                                   "seg_size", "stripes", "stripe_size", "seg_pe_ranges"], extra=["--segments"])
    errs.append(e if c else "")
    return {"pvs": pvs, "vgs": vgs, "lvs": lvs, "errors": [x for x in errs if x]}


def dm_name(vg, lv):
    """LVM 과 같은 규칙의 장치 이름(이름 속 '-' 는 '--'). 이래야 LVM 도 같은 볼륨으로 인식한다."""
    return "%s-%s" % (vg.replace("-", "--"), lv.replace("-", "--"))


def lv_is_active(attr):
    return len(attr) >= 5 and attr[4] == "a"


def plan_dm_tables(inv):
    """조회 결과로 장치 매핑 표를 계산한다(순수 계산: 장치를 건드리지 않는다).

    반환: {"lvs": [{vg, lv, name, uuid, table[줄], missing, active, sectors}], "skipped": [{vg, lv, reason}]}
    - 선형(linear)/줄무늬(striped)만 지원. 캐시·씬·스냅숏·미러 등은 건너뛰고 사유를 남긴다.
    - 빠진 디스크(PV)에 걸친 구간은 error 대상으로 둔다(읽으면 오류가 날 뿐 나머지는 읽힌다).
    """
    pv_start, pv_count = {}, {}
    for p in inv["pvs"]:
        if not p["pv_name"].startswith("/"):
            continue   # 빠진 디스크는 pvs 에도 '[unknown]' 으로 나온다. 장치 경로가 아니면 디스크로 보지 않는다
        pv_start[p["pv_name"]] = lvm_num(p["pe_start"])
        pv_count[p["pv_name"]] = lvm_num(p["pv_pe_count"])
    extent = {v["vg_uuid"]: lvm_num(v["vg_extent_size"]) for v in inv["vgs"]}
    groups = {}
    for r in inv["lvs"]:
        groups.setdefault((r["vg_uuid"], r["vg_name"], r["lv_name"], r["lv_uuid"]), []).append(r)
    out = {"lvs": [], "skipped": []}
    for (vg_uuid, vg, lv, lv_uuid), segs in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][2])):
        segs.sort(key=lambda r: lvm_num(r["seg_start"]))
        ext = extent.get(vg_uuid, 0)
        lines, missing, reason, pos = [], False, "", 0
        for r in segs:
            kind = r["segtype"]
            start, length = lvm_num(r["seg_start"]), lvm_num(r["seg_size"])
            ranges = re.findall(r"(\S+):(\d+)-(\d+)", r["seg_pe_ranges"])
            nstripe = max(lvm_num(r["stripes"]), 1)
            if kind not in ("linear", "striped"):
                reason = "이 저장 공간은 '%s' 방식(SSD 캐시, 씬, 스냅숏 등)이라 직접 열 수 없어요." % kind
                break
            if not ext or length <= 0 or len(ranges) != nstripe or start != pos:
                reason = "저장 공간 구성 정보가 이상해서 직접 열 수 없어요."
                break
            devs = []
            for name, first, last in ranges:
                # 구간 번호가 그 디스크의 구간 수를 넘으면 이상한 정보로 보고 읽지 않는다(엉뚱한 곳을 읽지 않도록)
                if name in pv_start and (not pv_count.get(name) or int(last) < pv_count[name]):
                    devs.append((name, pv_start[name] + int(first) * ext))
                else:
                    devs.append(None)      # 빠졌거나 이상한 디스크
            if any(d is None for d in devs):
                missing = True
                lines.append("%d %d error" % (start, length))
            elif nstripe == 1:
                lines.append("%d %d linear %s %d" % (start, length, devs[0][0], devs[0][1]))
            else:
                chunk = lvm_num(r["stripe_size"])
                if chunk <= 0:
                    reason = "줄무늬 크기를 알 수 없어서 직접 열 수 없어요."
                    break
                lines.append("%d %d striped %d %d %s" % (start, length, nstripe, chunk,
                                                         " ".join("%s %d" % d for d in devs)))
            pos = start + length
        if reason:
            out["skipped"].append({"vg": vg, "lv": lv, "reason": reason})
            continue
        out["lvs"].append({"vg": vg, "lv": lv, "name": dm_name(vg, lv), "missing": missing, "table": lines,
                           "uuid": "LVM-%s%s" % (vg_uuid.replace("-", ""), lv_uuid.replace("-", "")),
                           "active": lv_is_active(segs[0]["lv_attr"]), "sectors": pos})
    return out


def dm_existing():
    """이미 있는 장치 매핑: {이름: uuid}."""
    code, out, _ = run_split(["dmsetup", "info", "-c", "--noheadings", "--separator", "|", "-o", "name,uuid"], timeout=30)
    res = {}
    if code == 0:
        for line in out.splitlines():
            parts = line.strip().split("|")
            if parts and parts[0]:
                res[parts[0]] = parts[1] if len(parts) > 1 else ""
    return res


def dm_error_text(text):
    t = text or ""
    if "control" in t or "No such device" in t or "not available" in t or "driver" in t.lower():
        return "커널의 장치 매핑 기능(dm)을 쓸 수 없어요."
    if "Device or resource busy" in t or "already" in t:
        return "같은 이름의 장치가 이미 쓰이고 있어요."
    return (t[-200:] or "알 수 없는 오류")


def dm_direct_open(plan):
    """아직 열리지 않은 볼륨을 읽기 전용 장치 매핑으로 연다. (열린 이름 목록, [(볼륨, 사유)])"""
    opened, failed = [], []
    todo = [x for x in plan["lvs"] if not x["active"]]
    if not todo:
        return opened, failed
    run(["modprobe", "dm_mod"], timeout=30)
    existing = dm_existing()
    for x in todo:
        if existing.get(x["name"]) == x["uuid"]:
            opened.append(x["name"])   # 이미 열려 있음
            continue
        name = x["name"]
        if name in existing:           # 같은 이름의 다른 볼륨(다른 NAS 의 같은 VG 이름 등)
            name = "%s-%s" % (name, x["uuid"][-6:].lower())
        code, out, err = run_split(["dmsetup", "create", name, "--readonly", "--uuid", x["uuid"],
                                    "--noudevsync", "--noudevrules"],
                                   timeout=60, input_text="\n".join(x["table"]) + "\n")
        if code != 0:
            scan_log("dmsetup create %s 실패: %s" % (name, (err or out)[-300:]))
            failed.append(("%s/%s" % (x["vg"], x["lv"]), dm_error_text(err or out)))
            continue
        existing[name] = x["uuid"]
        x["name"] = name
        opened.append(name)
        scan_log("직접 열기: %s (%d구간, %.1fGB%s)" % (name, len(x["table"]), x["sectors"] * 512 / 1024.0 ** 3,
                                                  ", 일부 구간 없음" if x["missing"] else ""))
    run(["dmsetup", "mknodes"], timeout=30)
    return opened, failed


def open_lvm(force_direct=False):
    """LVM 볼륨을 읽기 전용으로 연다. 열지 못한 볼륨의 알림 목록을 돌려준다."""
    LVM_PARTIAL.clear()
    run(["modprobe", "dm_mod"], timeout=30)
    run(["vgscan", "--mknodes"], timeout=60, env=lvm_env())
    if force_direct:
        scan_log("(시험) LVM 의 활성화를 건너뛰고 장치 매핑을 직접 만듭니다")
    else:
        code, out = run(["vgchange", "-ay", "--activationmode", "degraded"], timeout=120, env=lvm_env())
        if code != 0 and "metadata_read_only" in out:
            # 부팅 USB 의 LVM(2.03.02)은 이 설정이 있으면 볼륨을 열지도 못한다. 설정만 빼고 연다.
            # 원본은 장치 수준(blockdev --setro)과 RAID(--readonly)에서 이미 쓰기가 막혀 있다.
            write_lvm_config(metadata_read_only=False)
            code, out = run(["vgchange", "-ay", "--activationmode", "degraded"], timeout=120, env=lvm_env())
        scan_log("vgchange: %s" % out[-500:])
        if code != 0:
            # 일부 구성원이 없는 경우: 읽을 수 있는 부분만 열어 본다(읽기 전용)
            code, out = run(["vgchange", "-ay", "--partial"], timeout=120, env=lvm_env())
            scan_log("vgchange(부분): %s" % out[-500:])
    run(["udevadm", "settle", "--timeout=20"])

    # LVM 이 열지 못한 볼륨은 조회 결과만으로 직접 연다(원본에 쓰지 않는 방법)
    inv = lvm_inventory()
    for e in inv["errors"]:
        scan_log("LVM 조회 경고: %s" % e[-300:])
    scan_log("LVM: 구성원 %d개, 묶음(VG) %d개, 볼륨 구간 %d개" % (len(inv["pvs"]), len(inv["vgs"]), len(inv["lvs"])))
    plan = plan_dm_tables(inv)
    notes = []
    for x in plan["lvs"]:
        if x["missing"]:
            LVM_PARTIAL[x["name"]] = "일부 디스크가 없어서 이 볼륨의 일부 구간은 읽을 수 없어요. 읽을 수 있는 파일만 복사돼요."
    if any(not x["active"] for x in plan["lvs"]):
        scan_log("LVM 이 열지 못한 볼륨을 직접 엽니다: %s" % ", ".join(
            "%s/%s" % (x["vg"], x["lv"]) for x in plan["lvs"] if not x["active"]))
        _, failed = dm_direct_open(plan)
        for lv, why in failed:
            notes.append({"kind": "lvm_fail", "dev": lv, "text": "저장 공간 %s을(를) 열지 못했어요. %s" % (lv, why)})
    for s in plan["skipped"]:
        notes.append({"kind": "lvm_fail", "dev": "%s/%s" % (s["vg"], s["lv"]),
                      "text": "저장 공간 %s/%s: %s" % (s["vg"], s["lv"], s["reason"])})
    if not inv["lvs"] and inv["pvs"]:
        notes.append({"kind": "lvm_fail", "dev": "", "text": "LVM 저장 공간 정보를 읽지 못했어요. 디스크 묶음이 열리지 않았거나 정보가 손상됐을 수 있어요."})
    miss = [v["vg_name"] for v in inv["vgs"] if lvm_num(v["vg_missing_pv_count"]) > 0]
    if miss:
        scan_log("빠진 디스크가 있는 묶음(VG): %s" % ", ".join(miss))
    return notes


def do_scan(force=False):
    """디스크를 찾고 RAID/LVM 을 읽기 전용으로 조립한 뒤 연결한다."""
    with LOCK:
        SCAN.update(state="running", started=time.time(), finished=0, log=[], notes=[], forced=bool(force), steps=[
            {"key": "disk", "label": "디스크 찾기", "state": "run", "detail": ""},
            {"key": "raid", "label": "디스크 묶음(RAID) 읽기 전용으로 열기", "state": "wait", "detail": ""},
            {"key": "lvm", "label": "저장 공간(볼륨) 찾기", "state": "wait", "detail": ""},
            {"key": "mount", "label": "읽기 전용으로 연결", "state": "wait", "detail": ""},
        ])
    try:
        if DEV_ROOT:
            return dev_scan()
        if IS_WIN:
            return win_scan()
        scan_inner(force)
    except Exception as e:  # 화면에 보여 주기 위해 기록
        scan_log("오류: %s" % e)
        scan_log(traceback.format_exc())
        with LOCK:
            for s in SCAN["steps"]:
                if s["state"] == "run":
                    s["state"] = "fail"
                    s["detail"] = str(e)
    finally:
        with LOCK:
            SCAN["state"] = "done"
            SCAN["finished"] = time.time()
        threading.Thread(target=do_health, daemon=True).start()


def scan_inner(force=False):
    prepare_config()
    run(["udevadm", "settle", "--timeout=20"])
    tree = lsblk_tree()
    members = [n for n, _ in walk_tree(tree)
               if n.get("fstype") in ("linux_raid_member", "LVM2_member")]
    disks_total = [n for n in tree if n.get("type") == "disk"]
    scan_log("디스크 %d개 발견, 묶음/LVM 구성원 %d개" % (len(disks_total), len(members)))
    # 안전장치: 시놀로지 구성원 디스크는 장치 수준에서도 쓰기 금지
    ro_paths = set()
    for n, anc in walk_tree(tree):
        if n.get("fstype") in ("linux_raid_member", "LVM2_member"):
            ro_paths.add(n["path"])
            for a in anc:
                if a.get("type") == "disk":
                    ro_paths.add(a["path"])
    set_readonly(sorted(ro_paths))
    set_step("disk", "ok", "디스크 %d개" % len(disks_total))

    # RAID 조립 (읽기 전용 / 일부 디스크가 없어도 시작)
    set_step("raid", "run")
    if any(n.get("fstype") == "linux_raid_member" for n in members):
        cmd = ["mdadm", "--assemble", "--scan", "--readonly", "--run"]
        if force:
            cmd.append("--force")   # 사용자가 직접 허용한 경우에만(RAID 관리 정보를 갱신할 수 있음)
        # MDADM_NO_UDEV: udev 가 장치 이름표를 만들어 주기를 기다리지 않는다(이 환경은 udev 규칙을 비워 둠)
        code, out = run(cmd, timeout=180, env=dict(os.environ, MDADM_NO_UDEV="1"))
        scan_log("mdadm%s: %s" % (" (강제)" if force else "", out[-500:]))
        if "failed" in out:   # 거부한 까닭은 커널 기록에 남는다
            lines = [l for l in run(["dmesg"], timeout=20)[1].splitlines() if re.search(r"\bmd[:/_]|\bmd\d|raid", l)]
            scan_log("커널 기록 (RAID):\n%s" % ("\n".join(lines[-12:]) or "(관련 줄 없음)"))
        notes = []
        for a in inactive_arrays():
            notes.append({"kind": "inactive_md", "dev": a["dev"],
                          "text": "디스크 묶음(%s)을 시작하지 못했어요. 필요한 디스크가 모자라거나 디스크 기록이 서로 맞지 않아요." % a["dev"]})
        with LOCK:
            SCAN["notes"] = notes
        for p in glob_md():
            run(["blockdev", "--setro", p])
        set_step("raid", "ok", "묶음 조립 완료")
    else:
        set_step("raid", "ok", "해당 없음")

    # LVM 활성화 (SHR 은 LVM 위에 만들어진다)
    set_step("lvm", "run")
    lvm_tree = lsblk_tree()
    # 디스크가 없는 칸(카드리더 등)은 LVM 이 열어 보지 않게 한다
    write_lvm_config(reject=empty_slots(lvm_tree))
    if any(n.get("fstype") == "LVM2_member" for n, _ in walk_tree(lvm_tree)):
        try:
            lvm_notes = open_lvm(os.environ.get("NASX_LVM_DIRECT") == "1")
        except Exception as e:   # 여기서 실패해도 연결 단계는 계속한다(열린 볼륨이라도 보여 주기 위해)
            scan_log("LVM 오류: %s\n%s" % (e, traceback.format_exc()))
            lvm_notes = [{"kind": "lvm_fail", "dev": "", "text": "저장 공간(LVM)을 여는 중 오류가 났어요: %s" % e}]
        for p in glob_dm() + glob_mapper():
            run(["blockdev", "--setro", p])
        with LOCK:
            SCAN["notes"] = SCAN.get("notes", []) + lvm_notes
        for d in lvm_notes:
            scan_log(d["text"])
        if lvm_notes:
            set_step("lvm", "fail", "열지 못한 저장 공간 %d개" % len(lvm_notes))
        else:
            set_step("lvm", "ok", "볼륨 열림")
    else:
        set_step("lvm", "ok", "해당 없음")

    # 연결
    set_step("mount", "run")
    log_environment()
    tree = lsblk_tree()
    # 안전장치: 내장 디스크는 종류와 상관없이 장치 수준에서 쓰기 금지
    set_readonly([d["path"] for d in tree if d.get("type") == "disk" and not is_boot_disk(d) and not is_external(d)])
    srcs, usb, notes = discover(tree)
    srcs.sort(key=lambda t: (t[0] != "raid", t[1]["path"]))
    counters = {"vol": 0, "disk": 0}
    for origin, n, anc in srcs:
        register_source(n, anc, origin, counters)
    with LOCK:
        SCAN["notes"] = SCAN.get("notes", []) + notes
    for d in notes:
        scan_log(d["text"])
    count = sum(1 for s_ in SOURCES.values() if s_["kind"] == "nas" and s_.get("mount"))
    set_step("mount", "ok", "%d개 연결" % count if count else "연결할 디스크를 찾지 못했습니다")


def register_source(n, anc, origin, counters):
    """디스크(파티션/볼륨) 하나를 읽기 전용으로 연결하고 목록에 올린다."""
    sid = safe_id(os.path.relpath(n["path"], "/dev"))
    with LOCK:
        # 이미 연결된 것은 그대로 쓴다. 단, 지난번에 연결하지 못한 것은 '다시 찾기'에서 다시 시도한다
        # (그 사이 디스크를 더 꽂았거나 장치가 새로 열렸을 수 있다)
        if sid in SOURCES and SOURCES[sid].get("role") != "broken":
            return SOURCES[sid]
    top = anc[0] if anc else n
    model = (top.get("model") or "").strip()
    label = (n.get("label") or "").strip()
    if origin != "raid":
        set_readonly([top["path"], n["path"]])
    target = os.path.join(MNT_NAS, sid)
    ok, how = mount_ro(n["path"], n["fstype"], target)
    base = {"id": sid, "kind": "nas", "device": n["path"], "fs": n["fstype"], "ro": True,
            "origin": origin, "model": model, "hint": "", "encrypted": [], "raid": []}
    if not ok:
        scan_log("연결 실패 %s: %s" % (n["path"], how))
        kernel = kernel_messages(n["path"])
        scan_log("커널 기록 %s:\n%s" % (n["path"], "\n".join(kernel) or "(관련 줄 없음)"))
        base.update(role="broken", name=label or "열 수 없는 저장 공간", mount=None,
                    total=int(n.get("size") or 0), used=0, free=0,
                    warnings=["연결하지 못했습니다: %s" % friendly_mount_error(n["fstype"], how)])
        with LOCK:
            SOURCES[sid] = base
        return base
    warnings, raid = [], []
    for a in list(anc) + [n]:
        if str(a.get("type", "")).startswith("raid"):
            info = mdstat_info(a["path"])
            if info:
                raid.append(info)
    for r in raid:
        if r.get("degraded"):
            warnings.append("디스크 묶음(%s)이 일부 디스크 없이 열렸습니다. 읽기는 가능하지만 자료를 빨리 옮겨 두세요." % r["dev"])
    for a in list(anc) + [n]:
        partial = LVM_PARTIAL.get(os.path.basename(a.get("path") or ""))
        if partial:
            warnings.append(partial)
    enc = []
    hint = ""
    if origin == "raid":
        dsm = read_dsm_version(target)
        if dsm:
            name, role = "시스템 영역 (%s)" % dsm, "system"
        else:
            counters["vol"] += 1
            name, role = "볼륨 %d" % counters["vol"], "data"
            enc = detect_encrypted(target)
            if enc:
                warnings.append("암호화된 공유 폴더가 있습니다(%s). 이 버전에서는 내용을 볼 수 없습니다." % ", ".join(enc))
        hint = "시놀로지"
    else:
        hint = detect_os(target)
        if is_system_part(n):
            name, role = label or "시스템 영역", "system"
        else:
            counters["disk"] += 1
            name = label or ("%s %d" % (model or "내장 디스크", counters["disk"]))
            role = "data"
    total, used, free = usage(target)
    base.update(role=role, name=name, mount=target, total=total, used=used, free=free, mount_opts=how,
                warnings=warnings, encrypted=enc, raid=raid, hint=hint)
    with LOCK:
        SOURCES[sid] = base
    return base


def glob_md():
    out = []
    try:
        for n in os.listdir("/dev"):
            if re.match(r"md\d+$", n):
                out.append("/dev/" + n)
    except OSError:
        pass
    return out


def glob_dm():
    out = []
    try:
        for n in os.listdir("/dev"):
            if re.match(r"dm-\d+$", n):
                out.append("/dev/" + n)
    except OSError:
        pass
    return out


def glob_mapper():
    """/dev/mapper 의 장치 이름표(udev 없이 직접 만든 것 포함). control 은 장치가 아니다."""
    out = []
    try:
        for n in os.listdir("/dev/mapper"):
            p = os.path.join("/dev/mapper", n)
            if n != "control" and stat.S_ISBLK(os.stat(p).st_mode):
                out.append(p)
    except OSError:
        pass
    return out


def usage(path):
    if IS_WIN:
        try:
            du = shutil.disk_usage(path)
            return du.total, du.used, du.free
        except OSError:
            return 0, 0, 0
    try:
        st = os.statvfs(path)
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        return total, total - st.f_bfree * st.f_frsize, free
    except OSError:
        return 0, 0, 0


def dev_scan():
    """개발 모드: 폴더를 디스크처럼 보여 준다."""
    time.sleep(0.4)
    for s in SCAN["steps"]:
        s["state"] = "ok"
    if os.path.isdir(os.path.join(DEV_ROOT, "_inactive")):   # 화면 시험용
        SCAN["notes"] = [{"kind": "inactive_md", "dev": "md2", "text": "디스크 묶음(md2)을 시작하지 못했어요. 필요한 디스크가 모자라거나 디스크 기록이 서로 맞지 않아요."}]
    with LOCK:
        for d in sorted(os.listdir(DEV_ROOT)):
            p = os.path.join(DEV_ROOT, d)
            if not os.path.isdir(p):
                continue
            total, used, free = usage(p)
            if d.startswith("nas"):
                SOURCES[d] = {"id": d, "kind": "nas", "role": "data", "name": "볼륨 %s" % d[3:] if d[3:] else "볼륨",
                              "origin": "raid", "model": "", "hint": "시놀로지", "device": "/dev/dev-" + d, "fs": "btrfs", "mount": p, "ro": True,
                              "total": 8 * 1024 ** 4, "used": 3 * 1024 ** 4, "free": 5 * 1024 ** 4,
                              "warnings": ["디스크 묶음(md2)이 일부 디스크 없이 열렸습니다. 읽기는 가능하지만 자료를 빨리 옮겨 두세요."] if d.endswith("2") else [],
                              "encrypted": [], "raid": [{"dev": "md2", "level": "raid5", "disks": 4, "degraded": 1 if d.endswith("2") else 0}]}
            elif d.startswith("win"):
                SOURCES[d] = {"id": d, "kind": "nas", "role": "data", "name": "Windows", "origin": "disk", "model": "Samsung SSD 870",
                              "hint": "윈도우", "device": "/dev/dev-" + d, "fs": "ntfs", "mount": p, "ro": True,
                              "total": 476 * 1024 ** 3, "used": 212 * 1024 ** 3, "free": 264 * 1024 ** 3,
                              "warnings": [], "encrypted": [], "raid": []}
            elif d.startswith("sys"):
                SOURCES[d] = {"id": d, "kind": "nas", "role": "system", "name": "시스템 영역 (DSM 7.2)",
                              "device": "/dev/dev-" + d, "fs": "ext4", "mount": p, "ro": True,
                              "total": 2 * 1024 ** 3, "used": 1024 ** 3, "free": 1024 ** 3,
                              "warnings": [], "encrypted": [], "raid": []}


# ----------------------------------------------------------------------------
# 복사 대상 (USB 외장 디스크 / 네트워크 공유 폴더)
# ----------------------------------------------------------------------------
def list_dest_devices():
    """꽂혀 있는 USB 디스크 목록 (아직 연결하지 않은 것)."""
    if DEV_ROOT:
        out = []
        for d in sorted(os.listdir(DEV_ROOT)):
            if d.startswith("dest") and d not in SOURCES:
                out.append({"dev": "/dev/dev-" + d, "name": "개발용 외장 디스크 %s" % d, "fs": "ntfs",
                            "size": 2 * 1024 ** 4, "label": d, "model": "TEST DISK"})
        return out
    if IS_WIN:
        return win_dest_devices()
    with LOCK:
        mounted = {s.get("device") for s in SOURCES.values()}
    out = []
    for n, anc in discover(lsblk_tree())[1]:
        if n["path"] in mounted:
            continue
        mp = n.get("mountpoint") or ""
        if mp and not mp.startswith((MNT_DEST, MNT_NAS)):
            continue
        top = anc[0] if anc else n
        model = (top.get("model") or "").strip()
        label = (n.get("label") or "").strip()
        out.append({"dev": n["path"], "fs": n["fstype"], "size": int(n.get("size") or 0),
                    "label": label, "model": model, "system": is_system_part(n),
                    "name": label or model or os.path.basename(n["path"])})
    return out


def friendly_mount_error(fs, text):
    t = text or ""
    low = t.lower()
    if "scheduled for check" in low or "unclean" in low or "hibernat" in low or "fast restarting" in low or "dirty" in low:
        return "윈도우에서 '안전하게 제거'를 하지 않았거나 빠른 시작이 켜진 디스크예요. 윈도우 PC에 한 번 연결해 오류 검사를 한 뒤 다시 시도해 주세요."
    if "wrong fs type" in low or "bad superblock" in low:
        return "디스크의 파일 방식을 읽을 수 없습니다."
    return t[-300:] or "연결하지 못했습니다."


def mount_usb_readonly(dev):
    """USB 디스크를 '꺼낼 곳'(읽기 전용)으로 연다."""
    if DEV_ROOT:
        name = os.path.basename(dev).replace("dev-", "")
        p = os.path.join(DEV_ROOT, name)
        total, used, free = usage(p)
        with LOCK:
            SOURCES[name] = {"id": name, "kind": "nas", "role": "data", "name": "USB 디스크 (읽기 전용)", "origin": "usb",
                             "model": "TEST DISK", "hint": "", "device": dev, "fs": "ntfs", "mount": p, "ro": True,
                             "total": total, "used": used, "free": free, "warnings": [], "encrypted": [], "raid": []}
        return SOURCES[name]
    if IS_WIN:
        return win_open_drive(dev, readonly=True)
    for n, anc in discover(lsblk_tree())[1]:
        if n["path"] == dev:
            src = register_source(n, anc, "usb", {"vol": 0, "disk": 90 + len(SOURCES)})
            if src.get("role") == "broken":
                raise ApiError(400, (src.get("warnings") or ["연결하지 못했습니다."])[0])
            return src
    raise ApiError(404, "그 디스크를 찾을 수 없습니다. 다시 꽂아 보세요.")


def mount_dest_device(dev):
    if DEV_ROOT:
        name = os.path.basename(dev).replace("dev-", "")
        p = os.path.join(DEV_ROOT, name)
        total, used, free = usage(p)
        with LOCK:
            SOURCES[name] = {"id": name, "kind": "dest", "role": "usb", "name": "외장 디스크 (%s)" % name,
                             "device": dev, "fs": "ntfs", "mount": p, "ro": False,
                             "total": total, "used": used, "free": free, "warnings": [], "encrypted": [], "raid": []}
        return SOURCES[name]
    if IS_WIN:
        return win_open_drive(dev, readonly=False)
    info = None
    for d in list_dest_devices():
        if d["dev"] == dev:
            info = d
    if not info:
        raise ApiError(404, "그 디스크를 찾을 수 없습니다. 다시 꽂아 보세요.")
    fs = info["fs"]
    sid = "usb-" + safe_id(os.path.basename(dev))
    target = os.path.join(MNT_DEST, sid)
    os.makedirs(target, exist_ok=True)
    if fs == "ntfs":
        cmd = ["mount", "-t", "ntfs-3g", "-o", "rw,windows_names,big_writes", dev, target]
    elif fs == "exfat":
        cmd = ["mount", "-t", "exfat", "-o", "rw,iocharset=utf8", dev, target]
    elif fs == "vfat":
        cmd = ["mount", "-t", "vfat", "-o", "rw,utf8,shortname=mixed", dev, target]
    else:
        cmd = ["mount", "-t", fs, "-o", "rw", dev, target]
    code, out = run(cmd, timeout=60)
    if code != 0 and fs == "exfat":   # exfat-fuse(부팅 USB)는 iocharset 을 모른다
        code, out = run(["mount", "-t", "exfat", "-o", "rw", dev, target], timeout=60)
    if code != 0:
        try:
            os.rmdir(target)
        except OSError:
            pass
        raise ApiError(400, friendly_mount_error(fs, out))
    total, used, free = usage(target)
    src = {"id": sid, "kind": "dest", "role": "usb", "name": "외장 디스크 (%s)" % info["name"],
           "device": dev, "fs": fs, "mount": target, "ro": False,
           "total": total, "used": used, "free": free, "warnings": [], "encrypted": [], "raid": []}
    with LOCK:
        SOURCES[sid] = src
    return src


def smb_error_text(code, out):
    low = out.lower()
    if "error(13)" in low or "permission denied" in low or "logon failure" in low:
        return "아이디나 비밀번호가 맞지 않습니다."
    if "error(2)" in low or "no such file" in low or "bad_network_name" in low:
        return "공유 폴더 이름을 찾을 수 없습니다. 이름을 확인해 주세요."
    if "error(113)" in low or "error(112)" in low or "no route" in low or "host is down" in low:
        return "그 주소의 장치에 닿지 않습니다. 주소와 랜선을 확인해 주세요."
    if "error(110)" in low or "timed out" in low:
        return "응답이 없습니다. 주소를 확인해 주세요."
    if "error(95)" in low or "error(22)" in low or "protocol" in low:
        return "서버와 연결 방식이 맞지 않습니다."
    if "error(115)" in low:
        return "연결을 시도하는 중에 멈췄습니다. 주소를 확인해 주세요."
    return out[-300:] or "연결하지 못했습니다."


def mount_smb(host, share, user, password, domain):
    if DEV_ROOT:
        raise ApiError(400, "개발 모드에서는 네트워크 연결을 시험할 수 없습니다.")
    host = host.strip().strip("\\/ ")
    share = share.strip().strip("\\/ ")
    if not host or not share or not re.match(r"^[A-Za-z0-9._\-:\[\]]+$", host):
        raise ApiError(400, "주소와 공유 폴더 이름을 확인해 주세요.")
    if IS_WIN:
        return win_mount_share(host, share, user, password, domain)
    if "/" in share or "\\" in share:
        share = share.replace("\\", "/")
    sid = "smb-" + safe_id("%s-%s" % (host, share))
    with LOCK:
        if sid in SOURCES:
            return SOURCES[sid]
    target = os.path.join(MNT_DEST, sid)
    os.makedirs(target, exist_ok=True)
    os.makedirs(RUN_DIR, exist_ok=True)
    cred = os.path.join(RUN_DIR, "cred-" + sid)
    last = ""
    try:
        # 비밀번호가 명령줄(ps)에 보이지 않도록 임시 파일 사용
        fd = os.open(cred, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            if user:
                f.write("username=%s\npassword=%s\n" % (user, password))
                if domain:
                    f.write("domain=%s\n" % domain)
        for vers in (None, "3.0", "2.1", "2.0"):
            opts = ["rw", "iocharset=utf8", "file_mode=0666", "dir_mode=0777", "nounix", "noserverino"]
            opts.append("credentials=" + cred if user else "guest")
            if vers:
                opts.append("vers=" + vers)
            code, out = run(["mount", "-t", "cifs", "//%s/%s" % (host, share), target, "-o", ",".join(opts)], timeout=40)
            if code == 0:
                break
            last = out
            if "error(13)" in out.lower() or "error(2)" in out.lower():
                break  # 계정/이름 문제는 버전을 바꿔도 같다
        else:
            code = 1
    finally:
        try:
            os.remove(cred)
        except OSError:
            pass
    if code != 0:
        try:
            os.rmdir(target)
        except OSError:
            pass
        raise ApiError(400, smb_error_text(code, last))
    total, used, free = usage(target)
    src = {"id": sid, "kind": "dest", "role": "smb", "name": "공유 폴더 (%s/%s)" % (host, share),
           "device": "//%s/%s" % (host, share), "fs": "cifs", "mount": target, "ro": False,
           "total": total, "used": used, "free": free, "warnings": [], "encrypted": [], "raid": []}
    with LOCK:
        SOURCES[sid] = src
    return src


def list_smb_shares(host, user, password, domain):
    if IS_WIN:
        raise ApiError(400, "윈도우 버전은 공유 폴더 목록을 불러오지 않아요. 공유 폴더 이름을 직접 적어 주세요.")
    if DEV_ROOT:
        return []
    cmd = ["smbclient", "-g", "-L", "//" + host.strip()]
    if user:
        cmd += ["-U", ("%s\\%s" % (domain, user)) if domain else user]
    else:
        cmd += ["-N"]
    env = dict(os.environ)
    if user:
        env["PASSWD"] = password
    code, out = run(cmd, timeout=20, env=env)
    shares = []
    for line in out.splitlines():
        parts = line.split("|")
        if len(parts) >= 2 and parts[0] == "Disk" and not parts[1].endswith("$"):
            shares.append(parts[1])
    if code != 0 and not shares:
        raise ApiError(400, smb_error_text(code, out) if "NT_STATUS" not in out else
                       ("아이디나 비밀번호가 맞지 않습니다." if "LOGON_FAILURE" in out else "공유 목록을 가져오지 못했습니다. 이름을 직접 입력해 주세요."))
    return shares


def unmount_dest(sid):
    with LOCK:
        s = SOURCES.get(sid)
    if not s or s["kind"] != "dest":
        raise ApiError(404, "연결된 곳을 찾을 수 없습니다.")
    with LOCK:
        for j in JOBS.values():
            if j.state in ("running", "planning") and j.dest_id == sid:
                raise ApiError(409, "복사가 진행 중입니다. 끝난 뒤에 제거해 주세요.")
    if IS_WIN:
        win_drop_share(s)
    elif not DEV_ROOT:
        run(["sync"], timeout=300)
        code, out = run(["umount", s["mount"]], timeout=60)
        if code != 0:
            raise ApiError(400, "아직 사용 중이라 제거하지 못했습니다. 잠시 뒤 다시 시도해 주세요.")
        try:
            os.rmdir(s["mount"])
        except OSError:
            pass
    with LOCK:
        SOURCES.pop(sid, None)


def prune_missing():
    """뽑힌 디스크의 연결 정보를 정리한다."""
    if DEV_ROOT:
        return
    if IS_WIN:
        with LOCK:
            gone = [i for i, s in SOURCES.items() if s.get("mount") and not os.path.isdir(s["mount"])]
            for i in gone:
                SOURCES.pop(i, None)
        return
    with LOCK:
        items = list(SOURCES.items())
    for sid, s in items:
        dev = s.get("device", "")
        if s.get("mount") and dev.startswith("/dev/") and not os.path.exists(dev):
            run(["umount", "-l", s["mount"]], timeout=20)
            try:
                os.rmdir(s["mount"])
            except OSError:
                pass
            with LOCK:
                SOURCES.pop(sid, None)


def network_info():
    if IS_WIN:
        return []
    code, out = run(["ip", "-j", "-4", "addr"], timeout=5)
    addrs = []
    try:
        for i in json.loads(out):
            if i.get("ifname") == "lo":
                continue
            for a in i.get("addr_info", []):
                addrs.append({"ifname": i["ifname"], "ip": a["local"]})
    except Exception:
        pass
    return addrs


# ----------------------------------------------------------------------------
# 윈도우용 (exe): 윈도우가 이미 열어 둔 드라이브를 쓴다
# ----------------------------------------------------------------------------
WIN_FS_NAMES = {"NTFS": "ntfs", "EXFAT": "exfat", "FAT32": "vfat", "FAT": "vfat", "REFS": "refs", "CDFS": "iso9660", "UDF": "udf"}
WIN_EXTERNAL_BUS = {4, 7, 0xC, 0xD}   # 1394, USB, SD, MMC
_win_state = {"init": False}


def _win_k32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    if not _win_state["init"]:
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.CreateFileW.restype = wintypes.HANDLE
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k.DeviceIoControl.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.SetErrorMode(0x0001 | 0x8000)   # 빈 카드 리더에서 '디스크를 넣으세요' 창이 뜨지 않게
        _win_state["init"] = True
    return k


def win_bus_info(letter):
    """(버스 종류, 제품 이름). 알 수 없으면 (None, "")."""
    import ctypes
    from ctypes import wintypes
    try:
        k = _win_k32()
        h = k.CreateFileW("\\\\.\\%s:" % letter, 0, 3, None, 3, 0, None)
        if h in (None, 0, ctypes.c_void_p(-1).value):
            return None, ""
        try:
            query = struct.pack("<II4s", 0, 0, b"\0" * 4)   # StorageDeviceProperty
            buf = ctypes.create_string_buffer(1024)
            got = wintypes.DWORD(0)
            ok = k.DeviceIoControl(h, 0x002D1400, query, len(query), buf, 1024, ctypes.byref(got), None)
            if not ok or got.value < 32:
                return None, ""
            raw = buf.raw[:got.value]
            bus = struct.unpack_from("<I", raw, 28)[0]

            def text(off):
                if not off or off >= len(raw):
                    return ""
                return raw[off:raw.index(b"\0", off)].decode("ascii", "replace").strip()
            vendor = text(struct.unpack_from("<I", raw, 12)[0])
            product = text(struct.unpack_from("<I", raw, 16)[0])
            return bus, (vendor + " " + product).strip()
        finally:
            k.CloseHandle(h)
    except Exception:
        return None, ""


def win_drives():
    """현재 보이는 드라이브 목록."""
    import ctypes
    k = _win_k32()
    mask = k.GetLogicalDrives()
    sysdrive = (os.environ.get("SystemDrive") or "C:").upper().rstrip("\\")
    out = []
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = chr(65 + i)
        root = letter + ":\\"
        dtype = k.GetDriveTypeW(root)   # 2 이동식, 3 고정, 4 네트워크, 5 CD, 6 램디스크
        if dtype not in (2, 3, 4):
            continue
        label = ctypes.create_unicode_buffer(261)
        fsn = ctypes.create_unicode_buffer(261)
        if not k.GetVolumeInformationW(root, label, 261, None, None, None, fsn, 261):
            continue   # 비어 있는 리더, 열 수 없는 드라이브
        total, used, free = usage(root)
        if not total:
            continue
        bus, model = (None, "") if dtype == 4 else win_bus_info(letter)
        fs = WIN_FS_NAMES.get(fsn.value.upper(), fsn.value.lower() or "?")
        out.append({"letter": letter, "root": root, "type": dtype, "label": label.value, "fs": fs, "bus": bus,
                    "model": model, "total": total, "used": used, "free": free, "system": (letter + ":") == sysdrive})
    return out


def win_is_source(d):
    """내장 드라이브(윈도우가 설치된 디스크 포함)면 '꺼낼 곳'."""
    if d["type"] == 4:
        return False
    if d["type"] == 2 or d["bus"] in WIN_EXTERNAL_BUS:
        return False
    return True


def win_is_dest(d):
    """윈도우가 설치된 드라이브(C:)만 빼고 모두 '옮길 곳' 후보. 내장 보조 디스크로 옮기는 경우도 있다."""
    return not d["system"]


def win_name(d):
    base = d["label"] or ("Windows" if d["system"] else "로컬 디스크")
    return "%s (%s:)" % (base, d["letter"])


def win_scan():
    """내장 드라이브를 '꺼낼 곳'으로 등록한다."""
    SCAN["steps"] = [
        {"key": "disk", "label": "드라이브 찾기", "state": "run", "detail": ""},
        {"key": "mount", "label": "목록 만들기", "state": "wait", "detail": ""},
    ]
    drives = win_drives()
    set_step("disk", "ok", "%d개" % len(drives))
    set_step("mount", "run")
    n = 0
    with LOCK:
        for d in drives:
            if not win_is_source(d):
                continue
            sid = "drive-" + d["letter"]
            role = "data"
            if d["total"] < 1024 ** 3 and re.search(r"recovery|복구|reserved|예약|efi|esp", d["label"], re.I):
                role = "system"
            SOURCES[sid] = {"id": sid, "kind": "nas", "role": role, "name": win_name(d), "origin": "disk",
                            "model": d["model"], "hint": "윈도우" if d["system"] else "", "device": d["letter"] + ":",
                            "fs": d["fs"], "mount": d["root"], "ro": True,
                            "total": d["total"], "used": d["used"], "free": d["free"],
                            "warnings": [], "encrypted": [], "raid": []}
            n += 1
    set_step("mount", "ok", "%d개 연결" % n if n else "읽을 수 있는 드라이브가 없습니다")


def win_dest_devices():
    with LOCK:
        taken = {s.get("device") for s in SOURCES.values()}
    out = []
    for d in win_drives():
        if not win_is_dest(d) or d["root"] in taken:
            continue
        out.append({"dev": d["root"], "fs": d["fs"], "size": d["total"], "label": d["label"], "model": d["model"],
                    "system": False, "name": win_name(d)})
    return out


def win_open_drive(dev, readonly):
    """드라이브를 '복사할 곳'(쓰기 가능) 또는 '꺼낼 곳'(읽기만)으로 연다."""
    info = None
    for d in win_drives():
        if d["root"] == dev and win_is_dest(d):
            info = d
    if not info:
        raise ApiError(404, "그 드라이브를 찾을 수 없습니다. 다시 꽂아 보세요.")
    letter = info["letter"]
    if readonly:
        sid = "usb-" + letter
        src = {"id": sid, "kind": "nas", "role": "data", "name": win_name(info) + " (읽기만)", "origin": "usb",
               "model": info["model"], "hint": "", "device": dev, "fs": info["fs"], "mount": dev, "ro": True,
               "total": info["total"], "used": info["used"], "free": info["free"],
               "warnings": [], "encrypted": [], "raid": []}
    else:
        sid = "dest-" + letter
        src = {"id": sid, "kind": "dest", "role": "usb", "name": "외장 디스크 (%s)" % win_name(info), "origin": "",
               "device": dev, "fs": info["fs"], "mount": dev, "ro": False,
               "total": info["total"], "used": info["used"], "free": info["free"],
               "warnings": [], "encrypted": [], "raid": []}
    with LOCK:
        SOURCES[sid] = src
    return src


WIN_NET_ERRORS = {
    5: "접근이 거부되었습니다. 아이디와 비밀번호를 확인해 주세요.",
    53: "그 주소의 컴퓨터를 찾지 못했습니다. 주소와 네트워크 연결을 확인해 주세요.",
    67: "공유 폴더 이름을 찾지 못했습니다. 이름을 확인해 주세요.",
    86: "비밀번호가 맞지 않습니다.",
    1219: "이미 같은 컴퓨터에 다른 계정으로 연결되어 있습니다. 윈도우의 '네트워크 드라이브 연결 끊기' 후 다시 시도해 주세요.",
    1326: "아이디나 비밀번호가 맞지 않습니다.",
    1203: "그 주소로 연결할 수 없습니다.",
}


def win_mount_share(host, share, user, password, domain):
    """공유 폴더(\\\\서버\\이름)를 연결한다. 아이디가 없으면 지금 로그인한 계정으로 연결한다."""
    import ctypes
    from ctypes import wintypes

    class NETRESOURCE(ctypes.Structure):
        _fields_ = [("dwScope", wintypes.DWORD), ("dwType", wintypes.DWORD), ("dwDisplayType", wintypes.DWORD),
                    ("dwUsage", wintypes.DWORD), ("lpLocalName", wintypes.LPWSTR), ("lpRemoteName", wintypes.LPWSTR),
                    ("lpComment", wintypes.LPWSTR), ("lpProvider", wintypes.LPWSTR)]
    unc = "\\\\%s\\%s" % (host, share.replace("/", "\\"))
    nr = NETRESOURCE(0, 1, 0, 0, None, unc, None, None)
    login = None
    if user.strip():
        login = (domain.strip() + "\\" if domain.strip() else "") + user.strip()
    mpr = ctypes.WinDLL("mpr")
    mpr.WNetAddConnection2W.argtypes = [ctypes.POINTER(NETRESOURCE), wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    code = mpr.WNetAddConnection2W(ctypes.byref(nr), password or None, login, 0)
    if code not in (0, 1219) or (code == 1219 and not os.path.isdir(unc)):
        raise ApiError(400, WIN_NET_ERRORS.get(code, "공유 폴더에 연결하지 못했습니다. (오류 번호 %d)" % code))
    if not os.path.isdir(unc):
        raise ApiError(400, "연결은 됐지만 폴더를 열 수 없습니다. 공유 폴더 이름을 확인해 주세요.")
    sid = "smb-" + safe_id("%s-%s" % (host, share))
    total, used, free = usage(unc)
    src = {"id": sid, "kind": "dest", "role": "smb", "name": "공유 폴더 (%s)" % unc, "origin": "",
           "device": unc, "fs": "cifs", "mount": unc, "ro": False,
           "total": total, "used": used, "free": free, "warnings": [], "encrypted": [], "raid": []}
    with LOCK:
        SOURCES[sid] = src
    return src


def win_drop_share(s):
    """공유 폴더를 목록에서 뺀다. 윈도우 연결은 그대로 둔다."""
    return None


# ----------------------------------------------------------------------------
# 경로 / 목록
# ----------------------------------------------------------------------------
def get_source(sid):
    with LOCK:
        s = SOURCES.get(sid)
    if not s or not s.get("mount"):
        raise ApiError(404, "연결된 디스크를 찾을 수 없습니다.")
    return s


def inside(path, root):
    """path 가 root 안(또는 root 자신)인지. 윈도우/리눅스 모두 같은 규칙."""
    p = os.path.normcase(os.path.abspath(path))
    r = os.path.normcase(os.path.abspath(root))
    if p == r:
        return True
    return p.startswith(r if r.endswith(os.sep) else r + os.sep)


def relurl(full, root):
    """화면에 보낼 경로: 항상 '/' 로 시작하고 '/' 로 구분한다."""
    if os.path.normcase(os.path.abspath(full)) == os.path.normcase(os.path.abspath(root)):
        return "/"
    return "/" + os.path.relpath(full, root).replace(os.sep, "/")


WIN_HIDDEN_NAMES = {"system volume information", "pagefile.sys", "hiberfil.sys", "swapfile.sys", "dumpstack.log.tmp"}


def is_reparse_dir(path):
    """윈도우의 정션/심볼릭 링크 폴더(같은 폴더를 빙글빙글 도는 원인)."""
    if not IS_WIN:
        return False
    try:
        return bool(os.lstat(path).st_file_attributes & 0x400)
    except (OSError, AttributeError):
        return False


def prune_dirs(dp, dns):
    """걷는 중 들어가면 안 되는 폴더를 뺀다(윈도우 링크 폴더)."""
    if IS_WIN:
        dns[:] = [d for d in dns if not is_reparse_dir(os.path.join(dp, d))]


def resolve(sid, rel):
    s = get_source(sid)
    root = s["mount"]
    rel = (rel or "").replace("\\", "/").lstrip("/")
    if IS_WIN and ":" in rel:
        raise ApiError(400, "허용되지 않는 경로입니다.")
    full = os.path.normpath(os.path.join(root, rel))
    if not inside(full, root):
        raise ApiError(400, "허용되지 않는 경로입니다.")
    if not inside(os.path.realpath(full), os.path.realpath(root)):
        raise ApiError(400, "허용되지 않는 경로입니다.")
    return s, full


def entry_info(e):
    try:
        st = e.stat(follow_symlinks=False)
    except OSError:
        return {"name": e.name, "type": "other", "size": 0, "mtime": 0, "error": True}
    attrs = getattr(st, "st_file_attributes", 0) if IS_WIN else 0
    if e.is_symlink() or (attrs & 0x400 and e.is_dir(follow_symlinks=False)):
        t = "link"
    elif e.is_dir(follow_symlinks=False):
        t = "dir"
    elif e.is_file(follow_symlinks=False):
        t = "file"
    else:
        t = "other"
    return {"name": e.name, "type": t, "size": st.st_size if t == "file" else 0, "mtime": int(st.st_mtime),
            "meta": e.name.startswith(META_PREFIX) or e.name.startswith("$") or bool(attrs & 0x6)
                    or (IS_WIN and e.name.lower() in WIN_HIDDEN_NAMES),
            "recycle": e.name == "#recycle", "snap": e.name == "#snapshot"}


def api_ls(q):
    sid = q.get("src", "")
    s, full = resolve(sid, q.get("path", ""))
    try:
        entries = [entry_info(e) for e in os.scandir(full)]
    except NotADirectoryError:
        raise ApiError(400, "폴더가 아닙니다.")
    except PermissionError:
        raise ApiError(403, "이 폴더를 열 권한이 없습니다.")
    except OSError as e:
        raise ApiError(500, "폴더를 읽지 못했습니다: %s" % describe_oserror(e))
    show_meta = q.get("meta") == "1"
    hidden_count = 0
    if not show_meta:
        kept = []
        for e in entries:
            if e.get("meta"):
                hidden_count += 1
            else:
                kept.append(e)
        entries = kept
    key = q.get("sort", "name")
    desc = q.get("order", "asc") == "desc"
    def k(e):
        d = 0 if e["type"] == "dir" else 1
        if key == "size":
            return (d, e["size"], e["name"].casefold())
        if key == "mtime":
            return (d, e["mtime"], e["name"].casefold())
        return (d, natural_key(e["name"]))
    dirs = sorted([e for e in entries if e["type"] == "dir"], key=k, reverse=desc)
    files = sorted([e for e in entries if e["type"] != "dir"], key=k, reverse=desc)
    entries = dirs + files
    total = len(entries)
    off = int(q.get("offset", "0") or 0)
    lim = min(int(q.get("limit", "2000") or 2000), 5000)
    rel = relurl(full, s["mount"])
    return {"path": rel, "entries": entries[off:off + lim], "total": total, "offset": off, "hidden": hidden_count}


def natural_key(name):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r"(\d+)", name)]


def describe_oserror(e):
    if e.errno == errno.EIO:
        return "디스크를 읽는 중 오류가 났습니다(불량 부분이 있을 수 있어요)"
    if e.errno == errno.ENOSPC:
        return "복사할 곳의 공간이 부족합니다"
    if e.errno == errno.EFBIG:
        return "파일이 너무 커서 이 디스크에 저장할 수 없습니다(FAT32는 4GB까지)"
    if e.errno == errno.ENAMETOOLONG:
        return "파일 이름이 너무 깁니다"
    if e.errno == errno.EINVAL:
        return "이 디스크에서 쓸 수 없는 이름이나 형식입니다"
    if e.errno in (errno.EACCES, errno.EPERM):
        return "권한이 없습니다"
    if e.errno == errno.EROFS:
        return "쓰기가 막혀 있습니다(읽기 전용)"
    return e.strerror or str(e)


def api_search(q):
    s, full = resolve(q.get("src", ""), q.get("path", ""))
    needle = (q.get("q") or "").strip().casefold()
    if not needle:
        return {"results": [], "truncated": False}
    deadline = time.time() + 20
    results = []
    truncated = False
    root = s["mount"]
    for dp, dns, fns in os.walk(full, followlinks=False):
        dns[:] = [d for d in dns if not d.startswith(META_PREFIX)]
        prune_dirs(dp, dns)
        for name in dns + fns:
            if needle in name.casefold():
                p = os.path.join(dp, name)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                isdir = name in dns
                results.append({"name": name, "path": relurl(p, root), "type": "dir" if isdir else "file",
                                "size": 0 if isdir else st.st_size, "mtime": int(st.st_mtime)})
                if len(results) >= 300:
                    truncated = True
                    break
        if truncated or time.time() > deadline:
            truncated = True
            break
    return {"results": results, "truncated": truncated}


def api_text(q):
    s, full = resolve(q.get("src", ""), q.get("path", ""))
    try:
        with open(full, "rb") as f:
            data = f.read(65536)
            more = bool(f.read(1))
    except OSError as e:
        raise ApiError(400, describe_oserror(e))
    for enc in ("utf-8", "cp949", "utf-16"):
        try:
            return {"text": data.decode(enc), "encoding": enc, "truncated": more}
        except UnicodeDecodeError:
            continue
    return {"text": data.decode("utf-8", "replace"), "encoding": "utf-8", "truncated": more}


def api_mkdir(body):
    s, full = resolve(body.get("src", ""), body.get("path", ""))
    if s["kind"] != "dest":
        raise ApiError(403, "이 디스크에는 폴더를 만들 수 없습니다.")
    name = (body.get("name") or "").strip()
    if not name or "/" in name or "\\" in name or name in (".", "..") or (IS_WIN and ":" in name):
        raise ApiError(400, "폴더 이름을 확인해 주세요.")
    try:
        os.mkdir(os.path.join(full, name))
    except FileExistsError:
        raise ApiError(409, "같은 이름의 폴더가 이미 있습니다.")
    except OSError as e:
        raise ApiError(400, describe_oserror(e))
    return {"ok": True}


# ----------------------------------------------------------------------------
# 복사
# ----------------------------------------------------------------------------
def sanitize_name(name):
    n = BAD_WIN_CHARS.sub("_", name).rstrip(" .")
    return n or "_"


# 윈도우에는 없는 오류 번호가 있어서, 있는 것만 모은다
RETRYABLE_ERRNO = {getattr(errno, n) for n in ("EIO", "ETIMEDOUT", "ENODEV", "ENXIO", "EREMOTEIO", "EAGAIN", "EBUSY",
                                              "ESTALE", "ECONNRESET", "EHOSTDOWN") if hasattr(errno, n)}
ECANCELED = getattr(errno, "ECANCELED", 125)


def _pread(fd, n, pos):
    if hasattr(os, "pread"):
        return os.pread(fd, n, pos)
    os.lseek(fd, pos, os.SEEK_SET)
    return os.read(fd, n)


def read_chunk(fd, pos, n, fsize, salvage):
    """pos 위치에서 n 바이트 읽기. (데이터, 읽지 못해 0으로 채운 바이트 수)
    salvage 가 켜져 있으면 불량 부분을 4KB 단위로 건너뛰고 나머지를 최대한 읽는다."""
    try:
        return _pread(fd, n, pos), 0
    except OSError as e:
        if e.errno != errno.EIO or not salvage:
            raise
    end = min(pos + n, fsize)
    out = bytearray()
    bad = 0
    off = pos
    while off < end:
        step = min(4096, end - off)
        try:
            part = _pread(fd, step, off)
            if not part:
                break
        except OSError as e:
            if e.errno != errno.EIO:
                raise
            part = b"\0" * step
            bad += step
        out += part
        off += len(part)
    return bytes(out), bad


class Job:
    CHUNK = 4 * 1024 * 1024

    def __init__(self, items, dest_id, dest_rel, skip_meta=True):
        self.id = uuid.uuid4().hex[:12]
        self.items = items
        self.dest_id = dest_id
        self.dest_rel = dest_rel
        self.skip_meta = skip_meta
        self.state = "planning"   # planning ready running done failed cancelled
        self.message = ""
        self.files = []           # (src, reldest, size, mtime)
        self.dirs = []
        self.total_files = 0
        self.total_bytes = 0
        self.done_files = 0
        self.done_bytes = 0
        self.skipped_files = 0
        self.skipped_bytes = 0
        self.errors = []          # 화면에 보여 줄 오류
        self.failed = []          # 다시 시도할 수 있는 파일 정보
        self.damaged = []         # 일부만 읽어 저장한 파일
        self.renamed = []
        self.scan_errors = []
        self.current = ""
        self.started = 0
        self.finished = 0
        self.cancel = False
        self.opts = {}
        self.dest_free = 0
        self.dest_fs = ""
        self.warnings = []
        self.report_path = ""
        self.report = ""
        self.is_retry = False
        self.dest_dir = ""

    # ----- 계획 -----
    def plan(self):
        try:
            ds, dfull = resolve(self.dest_id, self.dest_rel)
            if ds["kind"] != "dest":
                raise ApiError(403, "복사할 수 없는 곳입니다.")
            self.dest_dir = dfull
            self.dest_fs = ds["fs"]
            self.dest_free = usage(dfull)[2]
            for it in self.items:
                s, sfull = resolve(it["src"], it["path"])
                if s["kind"] == "dest":
                    raise ApiError(400, "복사 대상을 원본으로 고를 수 없습니다.")
                base = os.path.basename(sfull.rstrip("/\\")) or s["name"]
                self._collect(sfull, base)
                if self.cancel:
                    break
            self._finish_plan()
        except ApiError as e:
            self.state, self.message = "failed", e.message
        except Exception as e:
            self.state, self.message = "failed", "준비 중 오류: %s" % e

    def _finish_plan(self):
        self.total_files = len(self.files)
        self.total_bytes = sum(f[2] for f in self.files)
        if self.dest_fs in FAT_FS:
            big = [f for f in self.files if f[2] >= 4 * 1024 ** 3]
            if big:
                self.warnings.append("4GB 이상 파일 %d개는 이 디스크(FAT32)에 저장할 수 없습니다." % len(big))
        if self.total_bytes > self.dest_free:
            self.warnings.append("복사할 곳의 남은 공간(%s)이 복사할 용량(%s)보다 작습니다." % (human(self.dest_free), human(self.total_bytes)))
        self.state = "cancelled" if self.cancel else "ready"

    @classmethod
    def retry_of(cls, prev):
        """이전 작업에서 실패한 파일만 모아 새 작업을 만든다."""
        j = cls(prev.items, prev.dest_id, prev.dest_rel, prev.skip_meta)
        j.is_retry = True
        j.dest_dir, j.dest_fs = prev.dest_dir, prev.dest_fs
        j.dest_free = usage(prev.dest_dir)[2]
        dirs = set()
        for f in prev.failed:
            if not f["retryable"]:
                continue
            j.files.append((f["src"], f["rel"], f["size"], f["mtime"]))
            dirs.add(os.path.dirname(f["rel"]))
        j.dirs = sorted(d for d in dirs if d)
        j._finish_plan()
        return j

    def _collect(self, sfull, base):
        if os.path.islink(sfull):
            return
        if os.path.isdir(sfull):
            def onerr(err):
                self.scan_errors.append({"path": getattr(err, "filename", "") or "", "message": describe_oserror(err)})
            for dp, dns, fns in os.walk(sfull, followlinks=False, onerror=onerr):
                if self.skip_meta:
                    dns[:] = [d for d in dns if d not in SKIP_COPY_NAMES]
                prune_dirs(dp, dns)
                rel_dir = os.path.join(base, os.path.relpath(dp, sfull)) if dp != sfull else base
                self.dirs.append(os.path.normpath(rel_dir))
                for fn in fns:
                    p = os.path.join(dp, fn)
                    try:
                        st = os.lstat(p)
                    except OSError as e:
                        self.scan_errors.append({"path": p, "message": describe_oserror(e)})
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    self.files.append((p, os.path.normpath(os.path.join(rel_dir, fn)), st.st_size, st.st_mtime))
                if self.cancel:
                    return
        else:
            try:
                st = os.stat(sfull)
            except OSError as e:
                self.scan_errors.append({"path": sfull, "message": describe_oserror(e)})
                return
            self.files.append((sfull, base, st.st_size, st.st_mtime))

    # ----- 실행 -----
    def start(self, opts):
        self.opts = opts
        self.state = "running"
        self.started = time.time()
        threading.Thread(target=self._run, daemon=True).start()

    def _dest_path(self, rel):
        parts = rel.split(os.sep)
        if self.dest_fs in WINDOWS_FS:
            fixed = [sanitize_name(p) for p in parts]
            if fixed != parts:
                self.renamed.append({"from": rel, "to": os.sep.join(fixed)})
            parts = fixed
        return os.path.join(self.dest_dir, *parts)

    def _fail(self, src, rel, size, mtime, e, text=None):
        msg = text or describe_oserror(e)
        retry = isinstance(e, OSError) and e.errno in RETRYABLE_ERRNO
        self.errors.append({"path": rel, "message": msg, "retryable": retry})
        self.failed.append({"src": src, "rel": rel, "size": size, "mtime": mtime, "retryable": retry})

    def _run(self):
        conflict = self.opts.get("conflict", "rename")
        verify = self.opts.get("verify", "size")
        salvage = bool(self.opts.get("salvage"))
        try:
            for d in self.dirs:
                try:
                    os.makedirs(self._dest_path(d), exist_ok=True)
                except OSError as e:
                    self.errors.append({"path": d, "message": "폴더를 만들지 못했습니다: %s" % describe_oserror(e), "retryable": False})
            for src, rel, size, mtime in self.files:
                if self.cancel:
                    break
                self.current = rel
                dest = self._dest_path(rel)
                try:
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.lexists(dest):
                        try:
                            dst = os.stat(dest)
                            same = dst.st_size == size and abs(dst.st_mtime - mtime) <= 2.5
                        except OSError:
                            same = False
                        if same or conflict == "skip":
                            self.skipped_files += 1
                            self.skipped_bytes += size
                            self.done_bytes += size
                            self.done_files += 1
                            continue
                        if conflict == "rename":
                            dest = unique_name(dest)
                    bad = self._copy_one(src, dest, size, mtime, verify, salvage)
                    if bad:
                        final = damaged_name(dest)
                        if os.path.lexists(final):
                            final = unique_name(final)
                        os.replace(dest, final)
                        self.damaged.append({"path": rel, "saved_as": os.path.relpath(final, self.dest_dir), "bytes": bad})
                    self.done_files += 1
                except OSError as e:
                    if e.errno == ECANCELED:
                        break
                    self._fail(src, rel, size, mtime, e)
                    self.done_files += 1
                    if e.errno == errno.ENOSPC:
                        self.message = "복사할 곳의 공간이 가득 차서 멈췄습니다."
                        self.state = "failed"
                        break
                except Exception as e:
                    self._fail(src, rel, size, mtime, e, "알 수 없는 오류: %s" % e)
                    self.done_files += 1
            if self.state == "running":
                self.state = "cancelled" if self.cancel else "done"
            if not DEV_ROOT and not IS_WIN:
                self.current = "디스크에 마무리하는 중…"
                run(["sync"], timeout=600)
        except Exception as e:
            self.state, self.message = "failed", "복사 중 오류: %s" % e
            traceback.print_exc()
        finally:
            self.current = ""
            self.finished = time.time()
            self._make_report()

    def _copy_one(self, src, dest, size, mtime, verify, salvage):
        """파일 하나를 복사한다. 읽지 못해 0으로 채운 바이트 수를 돌려준다."""
        tmp = os.path.join(os.path.dirname(dest), ".nx-%s.part" % self.id)
        h_src = hashlib.sha256() if verify == "hash" and not salvage else None
        before = self.done_bytes
        bad_total = 0
        fd = os.open(src, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            fsize = os.fstat(fd).st_size
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
            except Exception:
                pass
            with open(tmp, "wb", buffering=0) as fo:
                pos = 0
                while pos < fsize or fsize == 0 and pos == 0:
                    if self.cancel:
                        raise OSError(ECANCELED, "취소됨")
                    buf, bad = read_chunk(fd, pos, self.CHUNK, fsize, salvage)
                    if not buf:
                        break
                    bad_total += bad
                    if h_src:
                        h_src.update(buf)
                    fo.write(buf)
                    pos += len(buf)
                    self.done_bytes += len(buf)
                fo.flush()
                os.fsync(fo.fileno())
            got = os.stat(tmp).st_size
            if got != fsize:
                raise OSError(errno.EIO, "복사한 크기가 원본과 다릅니다")
            if h_src:
                with open(tmp, "rb", buffering=0) as f2:
                    try:
                        os.posix_fadvise(f2.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                    except Exception:
                        pass
                    h2 = hashlib.sha256()
                    while True:
                        b = f2.read(self.CHUNK)
                        if not b:
                            break
                        h2.update(b)
                if h2.digest() != h_src.digest():
                    raise OSError(errno.EIO, "복사한 내용이 원본과 다릅니다")
            os.replace(tmp, dest)
            try:
                os.utime(dest, (mtime, mtime))
            except OSError:
                pass
            return bad_total
        except OSError:
            self.done_bytes = before
            raise
        finally:
            os.close(fd)
            if os.path.lexists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ----- 보고서 -----
    def _make_report(self):
        lines = []
        lines.append("시놀로지 디스크 탐색기 복사 결과" + (" (실패한 파일 다시 시도)" if self.is_retry else ""))
        lines.append("=" * 50)
        lines.append("시작  : %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)))
        lines.append("끝    : %s" % time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.finished)))
        lines.append("결과  : %s" % {"done": "완료", "failed": "중단", "cancelled": "취소"}.get(self.state, self.state))
        if self.message:
            lines.append("메모  : %s" % self.message)
        lines.append("파일  : %d개 중 %d개 처리 (이미 있어 건너뜀 %d개)" % (self.total_files, self.done_files, self.skipped_files))
        lines.append("용량  : %s" % human(self.total_bytes))
        lines.append("오류  : %d건 / 일부 손상 %d개" % (len(self.errors) + len(self.scan_errors), len(self.damaged)))
        lines.append("")
        lines.append("[복사한 항목]")
        for it in self.items:
            lines.append("  %s : %s" % (it["src"], it["path"]))
        if self.damaged:
            lines.append("")
            lines.append("[일부만 읽어서 저장한 파일] (읽지 못한 부분은 0으로 채워져 있어 열리지 않을 수 있습니다)")
            for d in self.damaged:
                lines.append("  %s -> %s  (읽지 못한 부분 %s)" % (d["path"], d["saved_as"], human(d["bytes"])))
        if self.errors or self.scan_errors:
            lines.append("")
            lines.append("[오류 목록]")
            for e in self.scan_errors + self.errors:
                lines.append("  %s  -> %s" % (e["path"], e["message"]))
        if self.renamed:
            lines.append("")
            lines.append("[이름을 바꾼 파일] (복사할 디스크에서 쓸 수 없는 글자를 _ 로 바꿈)")
            for r in self.renamed[:500]:
                lines.append("  %s -> %s" % (r["from"], r["to"]))
        self.report = "\n".join(lines) + "\n"

    def public(self):
        now = time.time()
        elapsed = (self.finished or now) - self.started if self.started else 0
        speed = 0
        copied = self.done_bytes - self.skipped_bytes
        if elapsed > 1 and self.state == "running":
            speed = copied / elapsed
        remain = max(self.total_bytes - self.done_bytes, 0)
        eta = int(remain / speed) if speed > 1 else 0
        return {
            "id": self.id, "state": self.state, "message": self.message, "is_retry": self.is_retry,
            "total_files": self.total_files, "total_bytes": self.total_bytes,
            "done_files": self.done_files, "done_bytes": self.done_bytes,
            "skipped_files": self.skipped_files, "current": self.current,
            "errors": self.errors[:200], "error_count": len(self.errors) + len(self.scan_errors),
            "retryable": sum(1 for f in self.failed if f["retryable"]),
            "damaged": self.damaged[:100], "damaged_count": len(self.damaged),
            "scan_errors": self.scan_errors[:50], "renamed_count": len(self.renamed),
            "elapsed": int(elapsed), "speed": int(speed), "eta": eta,
            "dest_free": self.dest_free, "dest_fs": self.dest_fs, "warnings": self.warnings,
            "report_path": self.report_path, "dest_id": self.dest_id,
            "dest_dir": self.dest_rel,
        }


def damaged_name(path):
    d, f = os.path.split(path)
    stem, ext = os.path.splitext(f)
    return os.path.join(d, "%s (일부 손상)%s" % (stem, ext))


def unique_name(path):
    d, f = os.path.split(path)
    stem, ext = os.path.splitext(f)
    i = 2
    while True:
        p = os.path.join(d, "%s (%d)%s" % (stem, i, ext))
        if not os.path.lexists(p):
            return p
        i += 1


def active_job():
    with LOCK:
        for j in JOBS.values():
            if j.state in ("planning", "running"):
                return j
    return None


# ----------------------------------------------------------------------------
# 디스크 건강 상태 (SMART)
# ----------------------------------------------------------------------------
HEALTH = {"state": "idle", "disks": [], "updated": 0}


def judge_smart(j):
    """smartctl JSON 을 읽어 '양호/주의/위험' 로 판단한다."""
    reasons = []
    level = "ok"

    def up(new):
        nonlocal level
        order = {"ok": 0, "warn": 1, "bad": 2}
        if order[new] > order[level]:
            level = new

    d = {"temp": (j.get("temperature") or {}).get("current"),
         "hours": (j.get("power_on_time") or {}).get("hours"),
         "realloc": None, "pending": None, "uncorrectable": None, "crc": None}
    passed = (j.get("smart_status") or {}).get("passed")
    if passed is False:
        up("bad")
        reasons.append("디스크 스스로 '곧 고장 날 수 있다'고 알리고 있어요.")
    table = (j.get("ata_smart_attributes") or {}).get("table") or []
    if table:
        attrs = {a["id"]: (a.get("raw") or {}).get("value", 0) for a in table}
        d["realloc"], d["pending"] = attrs.get(5), attrs.get(197)
        d["uncorrectable"], d["crc"] = attrs.get(198), attrs.get(199)
        if d["uncorrectable"]:
            up("bad")
            reasons.append("읽을 수 없는 부분이 %d곳 있어요." % d["uncorrectable"])
        if d["pending"]:
            up("bad" if d["pending"] >= 8 else "warn")
            reasons.append("읽기가 불안정한 부분이 %d곳 있어요." % d["pending"])
        if d["realloc"]:
            up("bad" if d["realloc"] >= 100 else "warn")
            reasons.append("불량 부분을 다른 곳으로 옮긴 기록이 %d건 있어요." % d["realloc"])
        if d["crc"]:
            up("warn")
            reasons.append("케이블이나 연결 오류 기록이 %d건 있어요. 케이블을 다시 꽂아 보세요." % d["crc"])
    nv = j.get("nvme_smart_health_information_log")
    if nv:
        if nv.get("critical_warning"):
            up("bad")
            reasons.append("저장장치가 위험 신호를 보내고 있어요.")
        if nv.get("media_errors"):
            up("warn")
            reasons.append("읽기/쓰기 오류 기록이 %d건 있어요." % nv["media_errors"])
        if (nv.get("percentage_used") or 0) >= 90:
            up("warn")
            reasons.append("수명의 %d%%를 썼어요." % nv["percentage_used"])
        d["temp"] = nv.get("temperature", d["temp"])
    if d["temp"] is not None and d["temp"] >= 55:
        up("warn")
        reasons.append("온도가 높아요(%d도). 식혀 주면 좋아요." % d["temp"])
    d["level"], d["reasons"] = level, reasons
    return d


def parse_json_loose(text):
    """앞뒤에 경고 문구가 섞여 있어도 그 안의 JSON 한 덩어리를 읽는다."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    a, b = text.find("{"), text.rfind("}")
    if 0 <= a < b:
        try:
            return json.loads(text[a:b + 1])
        except ValueError:
            return None
    return None


SMART_TRIALS = ([], ["-d", "sat"], ["-d", "sat,12"], ["-d", "sat,16"], ["-d", "scsi"], ["-d", "usbsunplus"])


def smart_read(path):
    """건강 정보를 읽는다. (JSON 또는 None, 읽지 못한 까닭)
    오류 출력과 표준 출력을 나눠서 읽고, 방식을 바꿔 가며 시도한다(내장 SATA, USB 변환기 등)."""
    why = ""
    for extra in SMART_TRIALS:
        code, out, err = run_split(["smartctl", "-j", "-a"] + extra + [path], timeout=40)
        if code == 127:
            return None, "건강 검사 프로그램(smartctl)이 없어요."
        j = parse_json_loose(out)
        if j is None:
            why = why or (err or out or "")[-160:]
            continue
        sup = (j.get("smart_support") or {}).get("available")
        if sup or j.get("ata_smart_attributes") or j.get("nvme_smart_health_information_log"):
            return j, ""
        msgs = " ".join(m.get("string", "") for m in (j.get("smartctl") or {}).get("messages", []) if isinstance(m, dict))
        why = why or msgs[-160:]
    return None, why


def smart_unavailable_reason(path, model, why):
    """읽지 못한 까닭을 알기 쉬운 말로. 기록에는 원문을 남긴다."""
    low = (why or "").lower()
    if path.startswith("/dev/vd") or re.search(r"qemu|vbox|vmware|virtual|msft", model or "", re.I):
        return "가상 디스크라서 건강 정보가 없어요."
    if "smartctl" in low and "없" in low:
        return "건강 검사 프로그램이 없어서 확인하지 못했어요."
    if "permission" in low or "not permitted" in low or "denied" in low:
        return "권한이 없어 건강 정보를 읽지 못했어요."
    if "i/o error" in low or "input/output" in low:
        return "디스크가 응답하지 않아 건강 정보를 읽지 못했어요. 디스크 상태를 의심해 볼 만해요."
    if "unsupported" in low or "unknown usb" in low or "unable to detect" in low or not low:
        return "이 장치는 건강 정보를 알려 주지 않아요. USB 케이스나 RAID 카드를 거치면 읽지 못하는 경우가 있어요."
    return "건강 정보를 읽지 못했어요. '자세한 기록 보기'에서 원인을 볼 수 있어요."


def do_health():
    with LOCK:
        if HEALTH["state"] == "running":
            return
        HEALTH.update(state="running")
    disks = []
    try:
        if IS_WIN:
            pass   # 윈도우 버전은 디스크 건강 검사를 하지 않는다
        elif DEV_ROOT:
            time.sleep(0.5)
            demo = [("ST4000VN006", 4000787030016, "ok", [], 34, 21000, 0, 0, 0),
                    ("ST4000VN006", 4000787030016, "warn", ["불량 부분을 다른 곳으로 옮긴 기록이 24건 있어요."], 41, 30310, 24, 0, 0),
                    ("WD40EFRX", 4000787030016, "bad", ["읽기가 불안정한 부분이 48곳 있어요.", "읽을 수 없는 부분이 3곳 있어요."], 47, 52100, 310, 48, 3)]
            for i, (model, size, lv, rs, t, h_, ra, pe, un) in enumerate(demo):
                disks.append({"path": "/dev/sd%s" % "abc"[i], "model": model, "size": size, "serial": "WX%07d" % (1234567 + i),
                              "level": lv, "reasons": rs, "temp": t, "hours": h_, "realloc": ra, "pending": pe,
                              "uncorrectable": un, "crc": 0, "supported": True, "nas": True})
        else:
            tree = lsblk_tree()
            for disk in tree:
                if disk.get("type") != "disk":
                    continue
                with LOCK:
                    src_devs = {x.get("device") for x in SOURCES.values() if x["kind"] == "nas"}
                nas = any(n.get("fstype") in ("linux_raid_member", "LVM2_member") or n.get("path") in src_devs
                          for n, _ in walk_tree([disk]))
                if not nas or is_boot_disk(disk):
                    continue
                item = {"path": disk["path"], "model": (disk.get("model") or "").strip(),
                        "size": int(disk.get("size") or 0), "serial": (disk.get("serial") or "").strip(),
                        "nas": True, "supported": False, "level": "unknown", "reasons": []}
                try:
                    j, why = smart_read(disk["path"])
                except Exception as e:   # 한 디스크의 검사 오류가 다른 디스크의 검사를 막지 않게 한다
                    j, why = None, "검사 중 오류: %s" % e
                if j:
                    try:
                        item.update(judge_smart(j))
                        item["supported"] = True
                        item["model"] = j.get("model_name") or item["model"]
                    except Exception as e:
                        j, why = None, "결과를 해석하지 못했어요: %s" % e
                if not j:
                    scan_log("건강 정보를 읽지 못함 %s: %s" % (disk["path"], why or "(원인 기록 없음)"))
                    item["reasons"] = [smart_unavailable_reason(disk["path"], item["model"], why)]
                disks.append(item)
    except Exception as e:
        scan_log("건강 검사 오류: %s" % e)
    finally:
        with LOCK:
            HEALTH.update(state="done", disks=disks, updated=time.time())


# ----------------------------------------------------------------------------
# 폴더 크기 / 파일 수 미리 보기
# ----------------------------------------------------------------------------
MEASURES = {}


class Measure:
    def __init__(self, sid, rel):
        self.id = uuid.uuid4().hex[:10]
        self.sid, self.rel = sid, rel
        self.state = "running"
        self.bytes = 0
        self.files = 0
        self.dirs = 0
        self.errors = 0
        self.cancel = False
        self.started = time.time()

    def run(self):
        try:
            s, full = resolve(self.sid, self.rel)

            def onerr(e):
                self.errors += 1
            for dp, dns, fns in os.walk(full, followlinks=False, onerror=onerr):
                dns[:] = [d for d in dns if d not in SKIP_COPY_NAMES]
                prune_dirs(dp, dns)
                self.dirs += len(dns)
                for fn in fns:
                    try:
                        st = os.lstat(os.path.join(dp, fn))
                    except OSError:
                        self.errors += 1
                        continue
                    if stat.S_ISREG(st.st_mode):
                        self.bytes += st.st_size
                        self.files += 1
                if self.cancel:
                    self.state = "cancelled"
                    return
            self.state = "done"
        except Exception:
            self.state = "failed"

    def public(self):
        return {"id": self.id, "state": self.state, "bytes": self.bytes, "files": self.files,
                "dirs": self.dirs, "errors": self.errors, "path": self.rel, "src": self.sid}


def start_measure(sid, rel):
    resolve(sid, rel)
    with LOCK:
        running = [m for m in MEASURES.values() if m.state == "running"]
        if len(running) >= 3:
            raise ApiError(429, "크기를 계산하는 폴더가 너무 많아요. 잠시 뒤에 눌러 주세요.")
        m = Measure(sid, rel)
        MEASURES[m.id] = m
        if len(MEASURES) > 400:
            for k in [k for k, v in MEASURES.items() if v.state != "running"][:100]:
                MEASURES.pop(k, None)
    threading.Thread(target=m.run, daemon=True).start()
    return m


# ----------------------------------------------------------------------------
# 전원
# ----------------------------------------------------------------------------
def power(action):
    if DEV_ROOT:
        return
    if IS_WIN:   # 윈도우 버전은 컴퓨터를 끄지 않고 이 프로그램만 끝낸다
        threading.Thread(target=lambda: (time.sleep(0.8), os._exit(0)), daemon=True).start()
        return
    def go():
        time.sleep(1)
        run(["sync"], timeout=300)
        with LOCK:
            ids = [i for i, s in SOURCES.items() if s.get("mount")]
        for i in ids:
            run(["umount", SOURCES[i]["mount"]], timeout=30)
        run(["systemctl", "reboot" if action == "reboot" else "poweroff"])
    threading.Thread(target=go, daemon=True).start()


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
def public_source(s):
    keys = ("id", "kind", "role", "name", "device", "fs", "ro", "total", "used", "free", "warnings", "encrypted", "raid",
            "origin", "model", "hint")
    d = {k: s.get(k) for k in keys}
    d["online"] = bool(s.get("mount"))
    if s.get("mount") and s["kind"] == "dest":
        d["total"], d["used"], d["free"] = usage(s["mount"])
    return d


STATIC_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json"}


class Handler(BaseHTTPRequestHandler):
    server_version = "SynoExplorer/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[http] %s\n" % (fmt % args))

    def _json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=True).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _check_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]") and not self.server.allow_remote:
            self.send_error(403, "forbidden")
            return False
        return True

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        if not self._check_host():
            return
        u = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
        try:
            if u.path.startswith("/api/"):
                body = {}
                if method == "POST":
                    if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                        raise ApiError(415, "잘못된 요청입니다.")
                    org = self.headers.get("Origin")
                    if org and urllib.parse.urlparse(org).netloc != self.headers.get("Host"):
                        raise ApiError(403, "허용되지 않는 요청입니다.")
                    n = int(self.headers.get("Content-Length") or 0)
                    if n:
                        body = json.loads(self.rfile.read(n).decode("utf-8"))
                self._api(method, u.path[5:], q, body)
            else:
                self._static(u.path)
        except ApiError as e:
            self._json({"error": e.message}, e.status)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            self._json({"error": "서버 오류: %s" % e}, 500)

    def _static(self, path):
        if path == "/":
            path = "/index.html"
        fp = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not inside(fp, STATIC) or not os.path.isfile(fp):
            self.send_error(404)
            return
        ctype = STATIC_TYPES.get(os.path.splitext(fp)[1].lower()) or mimetypes.guess_type(fp)[0] or "application/octet-stream"
        with open(fp, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or ctype.endswith("javascript") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _raw(self, q):
        s, full = resolve(q.get("src", ""), q.get("path", ""))
        if not os.path.isfile(full):
            raise ApiError(404, "파일이 아닙니다.")
        size = os.path.getsize(full)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype in ("text/html", "image/svg+xml", "application/xhtml+xml") or ctype.startswith("text/"):
            if ctype != "image/svg+xml":
                ctype = "text/plain; charset=utf-8"
        start, end = 0, size - 1
        status = 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                elif m.group(2):
                    start = max(size - int(m.group(2)), 0)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "sandbox")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with open(full, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                b = f.read(min(1024 * 1024, left))
                if not b:
                    break
                self.wfile.write(b)
                left -= len(b)

    def _api(self, method, route, q, body):
        if route == "state":
            prune_missing()
            with LOCK:
                srcs = [public_source(s) for s in SOURCES.values()]
                scan = dict(SCAN)
                scan["steps"] = [dict(x) for x in SCAN["steps"]]
                scan["log"] = SCAN["log"][-30:]
            return self._json({"sources": srcs, "scan": scan, "dev": bool(DEV_ROOT), "platform": "windows" if IS_WIN else "linux",
                               "busy": bool(active_job())})
        if route == "scan" and method == "POST":
            with LOCK:
                if SCAN["state"] == "running":
                    return self._json({"ok": True, "already": True})
            threading.Thread(target=do_scan, args=(bool(body.get("force")),), daemon=True).start()
            return self._json({"ok": True})
        if route == "ls":
            return self._json(api_ls(q))
        if route == "search":
            return self._json(api_search(q))
        if route == "text":
            return self._json(api_text(q))
        if route == "raw":
            return self._raw(q)
        if route == "mkdir" and method == "POST":
            return self._json(api_mkdir(body))
        if route == "devices":
            return self._json({"devices": list_dest_devices(), "net": network_info()})
        if route == "dest/mount" and method == "POST":
            if body.get("readonly"):
                return self._json(public_source(mount_usb_readonly(body.get("dev", ""))))
            return self._json(public_source(mount_dest_device(body.get("dev", ""))))
        if route == "dest/unmount" and method == "POST":
            unmount_dest(body.get("id", ""))
            return self._json({"ok": True})
        if route == "smb/shares" and method == "POST":
            return self._json({"shares": list_smb_shares(body.get("host", ""), body.get("user", ""),
                                                         body.get("password", ""), body.get("domain", ""))})
        if route == "smb/mount" and method == "POST":
            return self._json(public_source(mount_smb(body.get("host", ""), body.get("share", ""),
                                                      body.get("user", ""), body.get("password", ""),
                                                      body.get("domain", ""))))
        if route == "copy/plan" and method == "POST":
            if active_job():
                raise ApiError(409, "다른 복사가 진행 중입니다.")
            items = body.get("items") or []
            if not items:
                raise ApiError(400, "복사할 항목을 먼저 담아 주세요.")
            j = Job(items, body.get("dest", ""), body.get("dest_path", "/"), body.get("skip_meta", True))
            with LOCK:
                JOBS[j.id] = j
            threading.Thread(target=j.plan, daemon=True).start()
            return self._json(j.public())
        m = re.match(r"jobs/([0-9a-f]+)(?:/(\w+))?$", route)
        if m:
            with LOCK:
                j = JOBS.get(m.group(1))
            if not j:
                raise ApiError(404, "작업을 찾을 수 없습니다.")
            act = m.group(2)
            if not act:
                return self._json(j.public())
            if act == "start" and method == "POST":
                if j.state != "ready":
                    raise ApiError(409, "시작할 수 없는 상태입니다.")
                j.start({"conflict": body.get("conflict", "rename"), "verify": body.get("verify", "size")})
                return self._json(j.public())
            if act == "cancel" and method == "POST":
                j.cancel = True
                return self._json(j.public())
            if act == "retry" and method == "POST":
                if j.state in ("planning", "ready", "running"):
                    raise ApiError(409, "작업이 끝난 뒤에 다시 시도할 수 있습니다.")
                if active_job():
                    raise ApiError(409, "다른 복사가 진행 중입니다.")
                nj = Job.retry_of(j)
                if nj.total_files == 0:
                    raise ApiError(400, "다시 시도할 수 있는 파일이 없습니다.")
                with LOCK:
                    JOBS[nj.id] = nj
                nj.start({"conflict": "rename", "verify": body.get("verify", "size"), "salvage": bool(body.get("salvage"))})
                return self._json(nj.public())
            if act == "report" and method == "POST":
                if j.state in ("planning", "ready", "running"):
                    raise ApiError(409, "작업이 끝난 뒤에 저장할 수 있습니다.")
                ds, dfull = resolve(j.dest_id, j.dest_rel)
                name = "복사결과_%s.txt" % time.strftime("%Y%m%d_%H%M%S")
                try:
                    with open(os.path.join(dfull, name), "w", encoding="utf-8") as f:
                        f.write(j.report)
                except OSError as e:
                    raise ApiError(400, describe_oserror(e))
                j.report_path = name
                return self._json({"ok": True, "name": name})
            if act == "report" and method == "GET":
                return self._json({"report": getattr(j, "report", "")})
        if route == "health":
            with LOCK:
                return self._json(dict(HEALTH))
        if route == "health/refresh" and method == "POST":
            threading.Thread(target=do_health, daemon=True).start()
            return self._json({"ok": True})
        if route == "measure" and method == "POST":
            return self._json(start_measure(body.get("src", ""), body.get("path", "/")).public())
        m2 = re.match(r"measure/([0-9a-f]+)(?:/(\w+))?$", route)
        if m2:
            with LOCK:
                mm = MEASURES.get(m2.group(1))
            if not mm:
                raise ApiError(404, "계산 작업을 찾을 수 없습니다.")
            if m2.group(2) == "cancel" and method == "POST":
                mm.cancel = True
            return self._json(mm.public())
        if route == "power" and method == "POST":
            if body.get("action") not in (("quit",) if IS_WIN else ("poweroff", "reboot")):
                raise ApiError(400, "알 수 없는 동작입니다.")
            if active_job():
                raise ApiError(409, "복사가 진행 중입니다. 끝난 뒤에 눌러 주세요.")
            power(body["action"])
            return self._json({"ok": True})
        raise ApiError(404, "없는 주소입니다.")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_remote = False
    request_queue_size = 64


def main():
    global DEV_ROOT
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--dev", help="개발용: 이 폴더 아래 nas*, dest* 폴더를 디스크처럼 사용")
    ap.add_argument("--no-autoscan", action="store_true")
    ap.add_argument("--no-browser", action="store_true", help="윈도우: 브라우저를 자동으로 열지 않음")
    args = ap.parse_args()
    if args.dev:
        DEV_ROOT = os.path.abspath(args.dev)
    if not IS_WIN and os.geteuid() != 0 and not DEV_ROOT:
        sys.stderr.write("관리자 권한(root)으로 실행해야 합니다.\n")
        sys.exit(1)
    if IS_WIN:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    srv = None
    port = args.port
    for _ in range(30 if IS_WIN else 1):   # 윈도우: 이미 쓰는 번호면 다음 번호로
        try:
            srv = Server((args.bind, port), Handler)
            break
        except OSError:
            port += 1
    if srv is None:
        sys.stderr.write("프로그램을 시작하지 못했습니다. 이미 실행 중인지 확인해 주세요.\n")
        sys.exit(1)
    srv.allow_remote = args.bind not in ("127.0.0.1", "localhost")
    if not args.no_autoscan:
        threading.Thread(target=do_scan, daemon=True).start()
    url = "http://127.0.0.1:%d/" % port
    if IS_WIN:
        print("=" * 56)
        print("  디스크 꺼내기 (윈도우용)")
        print("  브라우저가 열리지 않으면 이 주소를 주소창에 넣으세요:")
        print("  " + url)
        print("  이 창을 닫으면 프로그램이 끝납니다. 복사 중에는 닫지 마세요.")
        print("=" * 56)
        if not args.no_browser:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    else:
        sys.stderr.write("열림: http://%s:%d\n" % (args.bind, port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
