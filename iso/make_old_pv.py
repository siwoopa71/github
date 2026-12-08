#!/usr/bin/env python3
"""시험용: 최신 LVM 이 만든 PV(물리 볼륨)를 시놀로지(구형 LVM)가 만든 것처럼 되돌린다.

최신 LVM 은 PV 머리글 끝에 '확장 영역(버전 2)'을 붙이지만, 시놀로지 디스크에는 이것이 없다(버전 0).
부팅 USB 의 LVM(2.03.02)은 이런 PV 의 볼륨을 열 때 머리글을 새 형식으로 고쳐 쓰려 하고,
디스크 묶음이 읽기 전용이면 "Failed to update old PV extension headers" 로 실패한다.
이 도구가 그 상황을 시험용 디스크에서 그대로 만든다.

LVM 정보 영역이나 파일 시스템은 건드리지 않고, PV 머리글(라벨) 한 섹터의 확장 버전만 0 으로 바꾼다.
사용법: make_old_pv.py <장치 또는 디스크 파일>      (예: /dev/md100)
"""
import struct
import sys

SECTOR = 512
CRC_TABLE = [0, 0x1db71064, 0x3b6e20c8, 0x26d930ac, 0x76dc4190, 0x6b6b51f4, 0x4db26158, 0x5005713c,
             0xedb88320, 0xf00f9344, 0xd6d6a3e8, 0xcb61b38c, 0x9b64c2b0, 0x86d3d2d4, 0xa00ae278, 0xbdbdf21c]


def lvm_crc(buf):
    """LVM 라벨 검사값(초기값 0xf597a6cf 인 표준 CRC32)."""
    c = 0xF597A6CF
    for b in buf:
        c ^= b
        c = (c >> 4) ^ CRC_TABLE[c & 0xF]
        c = (c >> 4) ^ CRC_TABLE[c & 0xF]
    return c


def convert(path):
    with open(path, "r+b") as f:
        for sector in range(4):                       # 라벨은 처음 4개 섹터 중 하나에 있다
            f.seek(sector * SECTOR)
            lab = bytearray(f.read(SECTOR))
            if lab[:8] == b"LABELONE":
                break
        else:
            sys.exit("LVM 라벨(LABELONE)을 찾지 못했습니다: %s" % path)
        off = struct.unpack_from("<I", lab, 20)[0]     # 라벨 머리글 안의 PV 머리글 위치
        pos = off + 32 + 8                             # pv_uuid(32) + device_size(8)
        for _ in range(2):                             # 자료 영역 목록, 정보 영역 목록(각각 0,0 으로 끝남)
            while True:
                a, b = struct.unpack_from("<QQ", lab, pos)
                pos += 16
                if a == 0 and b == 0:
                    break
        ver, flags = struct.unpack_from("<II", lab, pos)
        print("%s: 섹터 %d, PV 머리글 확장 버전 %d -> 0" % (path, sector, ver))
        struct.pack_into("<II", lab, pos, 0, 0)        # 확장 버전, 표시값
        lab[pos + 8:pos + 24] = bytes(16)              # 확장 안의 부팅 영역 목록
        struct.pack_into("<I", lab, 16, lvm_crc(bytes(lab[20:SECTOR])))
        f.seek(sector * SECTOR)
        f.write(lab)


for p in sys.argv[1:]:
    convert(p)
