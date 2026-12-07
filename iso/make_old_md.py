#!/usr/bin/env python3
"""시험용: 최신 리눅스가 만든 RAID 시험 디스크를 시놀로지(구형 커널)가 만든 것처럼 되돌린다.

최신 커널은 RAID 관리 기록(superblock 1.2)의 예비 칸에 새 값을 쓰는데,
구형 커널은 예비 칸이 비어 있지 않으면 'Invalid argument' 로 거부한다. 그 칸을 비우고 검사값을 다시 계산한다.
사용법: make_old_md.py <디스크 파일>...
"""
import struct
import sys

SB = 4096                   # superblock 1.2 의 위치
MAGIC = 0xA92B4EFC


def checksum(sb, size):
    data = bytearray(sb[:size])
    data[216:220] = b"\0\0\0\0"
    total = sum(struct.unpack_from("<%dI" % (size // 4), data))
    if size % 4 == 2:
        total += struct.unpack_from("<H", data, size - 2)[0]
    return ((total & 0xFFFFFFFF) + (total >> 32)) & 0xFFFFFFFF


for path in sys.argv[1:]:
    with open(path, "r+b") as f:
        f.seek(SB)
        sb = bytearray(f.read(4096))
        if struct.unpack_from("<I", sb, 0)[0] != MAGIC:
            sys.exit("RAID 관리 기록이 없습니다: %s" % path)
        size = 256 + struct.unpack_from("<I", sb, 220)[0] * 2
        if checksum(sb, size) != struct.unpack_from("<I", sb, 216)[0]:
            sys.exit("검사값 계산이 맞지 않습니다: %s" % path)
        print("%s: feature_map=0x%x, 예비 칸=%s" % (path, struct.unpack_from("<I", sb, 8)[0], bytes(sb[224:256]).hex()))
        sb[224:256] = bytes(32)
        struct.pack_into("<I", sb, 216, checksum(sb, size))
        f.seek(SB)
        f.write(sb)
