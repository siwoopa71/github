#!/usr/bin/env python3
"""시험용: 일반 btrfs 디스크 파일에 시놀로지식 표시값(inode flags 0x40000000)을 넣는다.

표준 커널은 이 디스크를 거부하고, 고친 btrfs 모듈은 읽기 전용으로 열어야 한다.
사용법: make_syno_like.py <btrfs 디스크 파일>
"""
import struct
import sys

TABLE = []
for i in range(256):
    c = i
    for _ in range(8):
        c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
    TABLE.append(c)


def crc32c(data):
    c = 0xFFFFFFFF
    for b in data:
        c = TABLE[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


with open(sys.argv[1], "r+b") as f:
    img = bytearray(f.read())
    sb = 0x10000
    fsid = bytes(img[sb + 32:sb + 48])
    nodesize = struct.unpack_from("<I", img, sb + 148)[0]
    changed = 0
    for pos in range(0, len(img) - nodesize + 1, 4096):
        if img[pos + 32:pos + 48] != fsid or img[pos + 64:pos + 72] == b"_BHRfS_M":
            continue
        owner, nritems, level = struct.unpack_from("<QIB", img, pos + 88)
        if owner != 5 or level != 0 or crc32c(img[pos + 32:pos + nodesize]) != struct.unpack_from("<I", img, pos)[0]:
            continue
        for i in range(nritems):
            _, ktype, _, off, _ = struct.unpack_from("<QBQII", img, pos + 101 + i * 25)
            if ktype != 1:          # INODE_ITEM
                continue
            at = pos + 101 + off + 64
            struct.pack_into("<Q", img, at, struct.unpack_from("<Q", img, at)[0] | 0x40000000)
            changed += 1
        struct.pack_into("<I", img, pos, crc32c(img[pos + 32:pos + nodesize]))
    if not changed:
        sys.exit("바꿀 inode 를 찾지 못했습니다")
    f.seek(0)
    f.write(img)
print("표시값을 넣은 inode %d개" % changed)
