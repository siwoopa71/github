#!/bin/bash
# 시험용 '가상 시놀로지 디스크' 3개(RAID5 + LVM + btrfs)를 만든다. (리눅스 PC, root)
# 만든 .img 파일을 가상 컴퓨터(QEMU/VirtualBox)에 디스크로 달고 ISO 로 부팅하면,
# 실제 시놀로지 디스크 없이도 RAID/LVM 조립과 탐색을 시험할 수 있다.
# 필요: mdadm lvm2 btrfs-progs
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "root 권한이 필요합니다 (sudo)"; exit 1; }
OUT="${1:-./testdisks}"; mkdir -p "$OUT"
LOOPS=()
for i in 1 2 3; do
  truncate -s 400M "$OUT/disk$i.img"
  LOOPS+=("$(losetup -f --show "$OUT/disk$i.img")")
done
cleanup() { umount "$OUT/.mnt" 2>/dev/null || true; vgchange -an vg1000 >/dev/null 2>&1 || true
            mdadm --stop /dev/md100 >/dev/null 2>&1 || true; for l in "${LOOPS[@]}"; do losetup -d "$l" 2>/dev/null || true; done; }
trap cleanup EXIT
mdadm --create /dev/md100 --level=5 --raid-devices=3 --metadata=1.2 --homehost=DiskStation --name=2 --run --force "${LOOPS[@]}"
# 처음 동기화가 끝나야 깨끗한 상태로 멈춘다(끝나기 전에 멈추면 "깨끗하지 않은" 묶음이 되어 디스크가 빠졌을 때 시작하지 못한다)
mdadm --wait /dev/md100 || true
pvcreate -ff -y /dev/md100
vgcreate vg1000 /dev/md100
lvcreate -y -l 100%FREE -n lv vg1000
mkfs.btrfs -q -L volume1 /dev/vg1000/lv
mkdir -p "$OUT/.mnt"; mount /dev/vg1000/lv "$OUT/.mnt"
mkdir -p "$OUT/.mnt/공유폴더/사진" "$OUT/.mnt/공유폴더/문서" "$OUT/.mnt/@eaDir"
echo "시험용 문서" > "$OUT/.mnt/공유폴더/문서/시험.txt"
head -c 3000000 /dev/urandom > "$OUT/.mnt/공유폴더/사진/IMG_0001.jpg"
( cd "$OUT/.mnt" && sha256sum "공유폴더/문서/시험.txt" "공유폴더/사진/IMG_0001.jpg" ) > "$OUT/expected.sha256"
sync; umount "$OUT/.mnt"; rmdir "$OUT/.mnt"
# 시놀로지 디스크처럼 '구형 PV 머리글'로 되돌린다. 최신 LVM 이 만든 PV 에는 확장 영역(버전 2)이 있지만
# 시놀로지 디스크에는 없고, 부팅 USB 의 구형 LVM 은 이것을 고쳐 쓰려다 읽기 전용 묶음에서 실패한다(실제로 겪은 오류).
# 시험 디스크가 이 조건을 갖춰야 같은 오류를 시험에서 만날 수 있다. OLD_PV=0 이면 새 형식 그대로 둔다.
vgchange -an vg1000 >/dev/null
if [ "${OLD_PV:-1}" = 1 ]; then python3 "$(dirname "$0")/make_old_pv.py" /dev/md100; fi
echo "완료: $OUT/disk1.img disk2.img disk3.img"
echo "가상 컴퓨터 예:  qemu-system-x86_64 -m 4096 -cdrom synology-explorer.iso -boot d \\"
echo "  -drive file=$OUT/disk1.img,format=raw,if=virtio -drive file=$OUT/disk2.img,format=raw,if=virtio -drive file=$OUT/disk3.img,format=raw,if=virtio"
echo "디스크 하나를 빼고(-drive 두 개만) 부팅하면 '디스크 일부 없음' 상태도 시험할 수 있습니다."
