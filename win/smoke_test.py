#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""실행 중인 프로그램에 실제로 요청을 보내 복사까지 확인하는 시험 (윈도우 빌드 서버용).

사용법: python smoke_test.py --url http://127.0.0.1:8765 --windows
        (임시 폴더에 시험 파일을 만들고, 같은 드라이브 안의 다른 폴더로 복사해 내용을 비교한다)
"""
import argparse
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

for _s in (sys.stdout, sys.stderr):
    _s.reconfigure(encoding="utf-8", errors="replace")   # 윈도우 콘솔의 기본 글자표로는 한글이 안 나옴

ap = argparse.ArgumentParser()
ap.add_argument("--url", required=True)
ap.add_argument("--src-id")
ap.add_argument("--src-path", default="/nx-smoke/원본")
ap.add_argument("--dest-dev")
ap.add_argument("--dest-path", default="/nx-smoke/대상")
ap.add_argument("--src-dir")
ap.add_argument("--dest-dir")
ap.add_argument("--windows", action="store_true")
args = ap.parse_args()
BASE = args.url.rstrip("/")


def call(path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method="POST" if body is not None else "GET")
    if body is not None:
        req.add_header("Content-Type", "application/json")
        req.add_header("Origin", BASE)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise SystemExit("요청 실패 %s %s: %s" % (path, e.code, e.read().decode("utf-8", "replace")))


def check(ok, msg):
    print(("PASS " if ok else "FAIL ") + msg, flush=True)
    if not ok:
        sys.exit(1)


if args.windows:
    base = os.environ.get("RUNNER_TEMP") or tempfile.gettempdir()
    drive = os.path.splitdrive(os.path.abspath(base))[0]          # 예: D:
    root = drive + "\\"
    args.src_id = "drive-" + drive[0].upper()
    args.dest_dev = drive + "\\"
    args.src_dir = os.path.join(root, "nx-smoke", "원본")
    args.dest_dir = os.path.join(root, "nx-smoke", "대상")

os.makedirs(os.path.join(args.src_dir, "하위 폴더"), exist_ok=True)
os.makedirs(args.dest_dir, exist_ok=True)
text = "디스크 꺼내기 시험 " * 5000
with open(os.path.join(args.src_dir, "하위 폴더", "문서 1.txt"), "w", encoding="utf-8") as f:
    f.write(text)
with open(os.path.join(args.src_dir, "큰 파일.bin"), "wb") as f:
    f.write(os.urandom(9 * 1024 * 1024))

st = call("/api/state")
for _ in range(60):
    if st["scan"]["state"] == "done":
        break
    time.sleep(0.5)
    st = call("/api/state")
check(st["scan"]["state"] == "done", "드라이브 찾기 완료 (%s)" % st.get("platform"))
ids = [s["id"] for s in st["sources"]]
check(args.src_id in ids, "원본 드라이브가 목록에 있음: %s / 전체 %s" % (args.src_id, ids))

ls = call("/api/ls?src=%s&path=%s" % (args.src_id, urllib.parse.quote(args.src_path)))
names = sorted(e["name"] for e in ls["entries"])
check(names == ["큰 파일.bin", "하위 폴더"], "폴더 목록을 읽음: %s" % names)
check(ls["path"] == args.src_path, "경로가 '/' 형식으로 돌아옴: %s" % ls["path"])

def blocked(extra):
    try:
        call("/api/ls?src=%s&path=%s" % (args.src_id, urllib.parse.quote(args.src_path + extra)))
        return False
    except SystemExit:
        return True


if st.get("platform") == "windows":
    check(blocked("/C:/Windows"), "드라이브 문자를 끼운 경로 차단")
    check(blocked("/nx:stream"), "대체 데이터 스트림 이름 차단")
else:
    check(blocked("/" + "../" * 20 + "etc"), "원본 밖 경로 차단")

devs = call("/api/devices")["devices"]
check(any(d["dev"] == args.dest_dev for d in devs), "옮길 곳 후보에 드라이브가 있음: %s" % [d["dev"] for d in devs])
dest = call("/api/dest/mount", {"dev": args.dest_dev, "readonly": False})
check(dest["kind"] == "dest", "복사할 곳으로 연결: %s" % dest["name"])

job = call("/api/copy/plan", {"items": [{"src": args.src_id, "path": args.src_path}], "dest": dest["id"], "dest_path": args.dest_path})
for _ in range(60):
    job = call("/api/jobs/" + job["id"])
    if job["state"] != "planning":
        break
    time.sleep(0.3)
check(job["state"] == "ready" and job["total_files"] == 2, "복사 계획: 파일 %s개" % job.get("total_files"))
job = call("/api/jobs/%s/start" % job["id"], {"conflict": "rename", "verify": "hash"})
for _ in range(120):
    job = call("/api/jobs/" + job["id"])
    if job["state"] not in ("running",):
        break
    time.sleep(0.5)
check(job["state"] == "done" and not job["errors"], "복사 완료: %s %s" % (job["state"], job["errors"]))

out = os.path.join(args.dest_dir, "원본", "하위 폴더", "문서 1.txt")
check(os.path.isfile(out) and open(out, encoding="utf-8").read() == text, "복사한 텍스트 내용이 같음")
a = open(os.path.join(args.src_dir, "큰 파일.bin"), "rb").read()
b = open(os.path.join(args.dest_dir, "원본", "큰 파일.bin"), "rb").read()
check(a == b, "복사한 큰 파일(9MB) 내용이 같음")
left = [n for n in os.listdir(os.path.join(args.dest_dir, "원본")) if n.startswith(".nx-")]
check(not left, "임시 파일이 남지 않음")
print("모든 시험 통과")
