# 디스크 꺼내기

디스크가 연결된 PC를 USB로 부팅하면, 연결된 **모든 디스크를 자동으로 찾아 읽기 전용으로 열고**, 바로 탐색기 화면을 보여 줍니다. 필요한 폴더·파일을 담아 **USB 외장 디스크나 네트워크 공유 폴더로 복사**합니다.

대상 디스크: 시놀로지(헤놀로지) 디스크(RAID·LVM 위의 btrfs/ext4), 윈도우 디스크(NTFS), 단독 ext4/btrfs/xfs 디스크, exFAT/FAT32 디스크

## 어느 쪽을 쓰나

| 상황 | 쓸 것 | 이유 |
|---|---|---|
| 시놀로지에서 빼낸 디스크(RAID·LVM·btrfs) | **부팅 USB(ISO)** | 윈도우는 이 디스크를 읽지 못하고, 연결하면 "초기화" 안내가 나옵니다. **초기화하면 자료가 지워지니 누르지 마세요.** |
| 윈도우 PC가 켜지고, 윈도우가 이미 읽는 디스크(NTFS, USB, 공유 폴더)의 자료를 옮길 때 | **윈도우용 exe** | 부팅할 필요 없이 같은 화면으로 둘러보고 복사·검증합니다. |
| 윈도우가 안 켜지는 PC의 디스크 | **부팅 USB(ISO)** | 디스크를 읽기 전용으로 열어 둘러봅니다. |

## 사용 흐름 (부팅 USB)

1. USB(ISO)로 부팅합니다. 부팅 메뉴에서 기본 항목을 고릅니다.
2. 디스크를 자동으로 찾아 읽기 전용으로 열고, 가장 큰 데이터 디스크의 폴더가 바로 보입니다.
3. 왼쪽 목록에서 디스크를 바꿔 가며 폴더·파일을 바구니에 담습니다.
4. USB 외장 디스크를 꽂으면 왼쪽 "복사할 곳"에 나타납니다. **복사용으로 연결**을 누릅니다.
5. "옮길 곳 고르기" → 폴더 선택 → "복사 시작". 끝나면 "안전하게 제거"를 누르고 뽑습니다.

내장 디스크는 자동으로 열리지만, **USB 디스크는 자동으로 열지 않습니다.** 복사용으로 쓸지(쓰기 가능), 꺼낼 곳으로 쓸지(읽기 전용) 직접 고르게 해서 자료가 든 디스크에 실수로 쓰지 않도록 했습니다.

## 현재 상태

| 항목 | 상태 | 확인 방법 |
|---|---|---|
| 부팅 직후 바로 탐색기, 왼쪽 디스크 목록, USB 연결 | 완료 | 브라우저 자동 시험 통과(모니터 화면 기준) |
| 윈도우(NTFS)·단독 ext4·btrfs 디스크 자동 인식 | 완료 | 가상 디스크로 인식·읽기 전용 연결·쓰기 차단 확인 |
| 부팅 USB 제외, 시스템 예약 영역 구분 | 완료 | 가상 디스크로 확인 |
| 복사(검증·건너뛰기·취소·보고서), 실패 파일 다시 시도, 일부 손상 파일 저장 | 완료 | 개발용 폴더·불량 섹터 흉내로 시험 |
| 폴더 크기·파일 수 미리 보기 | 완료 | 화면 시험 |
| exFAT / FAT32 연결 | 코드 작성 | **미검증** (제작 환경 커널에 해당 기능 없음) |
| 시놀로지 RAID(mdadm)·LVM 조립 | 코드 작성 | **미검증** (제작 환경 커널에 해당 기능 없음). `iso/make-test-disks.sh`로 시험 가능 |
| 디스크 건강 상태(SMART) | 판정 규칙·화면 완료 | **실제 디스크 연동 미검증** |
| 네트워크 공유 폴더(SMB) | 코드 작성 | **미검증** |
| 한글 입력(ibus-hangul) | 설정 작성 | **미검증** |
| 윈도우용 exe (DiskExplorer.exe) | 코드·빌드 설정·시험 스크립트 완료 | **exe 파일은 제작 환경에서 만들 수 없음.** GitHub Actions(윈도우 서버)에서 만들고 실행 시험까지 함. 드라이브 찾기·공유 폴더 연결은 윈도우에서 처음 돌려 봐야 확인됨 |
| 부팅용 ISO | 빌드 스크립트 완료 | **제작 환경에서는 만들 수 없음.** 아래 방법으로 만들기 |

## 윈도우용 exe 만들기

exe는 윈도우에서만 만들 수 있어서(제작 환경은 리눅스), 아래 두 방법 중 하나를 씁니다.

### 방법 1. GitHub에서 자동으로 만들기

1. 이 폴더 전체를 GitHub 저장소에 올립니다.
2. **Actions** 탭 → **윈도우 exe 만들기** → **Run workflow**.
3. 이 작업은 윈도우 서버에서 exe를 만든 뒤, **실제로 실행해 폴더 읽기·복사·내용 비교까지 시험**하고 통과해야 파일을 내놓습니다. 끝나면 Artifacts의 `DiskExplorer-windows`를 받습니다.

### 방법 2. 내 윈도우 PC에서 만들기

파이썬 3.10 이상을 설치한 뒤 `win\build-exe.bat`을 실행합니다. 결과는 `dist\DiskExplorer.exe`입니다.

### 쓰는 법

- `DiskExplorer.exe`를 더블클릭하면 검은 창이 뜨고 브라우저에 같은 화면이 열립니다. **검은 창을 닫으면 프로그램이 끝나니, 복사 중에는 닫지 마세요.**
- 내장 드라이브(C: 포함)는 "꺼낼 곳"으로 바로 보이고, USB·이동식·네트워크 드라이브와 C:가 아닌 드라이브는 "옮길 곳"에 나타납니다.
- 다른 사용자 폴더나 `Windows.old`가 "권한 없음"으로 안 열리면 exe를 **우클릭 → 관리자 권한으로 실행**하세요. 단, 관리자 권한으로 실행하면 윈도우가 네트워크 드라이브(Z: 등) 연결을 보여 주지 않을 수 있어, 그때는 화면의 "네트워크 공유 폴더 연결"에 `\\서버\공유이름`을 적어 주세요.
- 윈도우는 원본을 읽기 전용으로 잠글 수 없습니다. 이 프로그램은 **원본에 쓰는 기능이 없어서** 파일이 바뀌지 않지만, 장치 수준 보호(부팅 USB 쪽)는 없습니다.
- 윈도우 Defender나 백신이 처음 실행하는 exe를 검사하느라 몇 초 멈추거나 경고할 수 있습니다(서명되지 않은 exe의 일반적인 반응). 사내 보안 규정에 따라 허용 절차를 확인하세요.
- 빼는 것: 디스크 건강 상태(SMART), 시스템이 쓰는 `pagefile.sys` 등. 숨김·시스템 파일은 기본으로 숨기고 "숨김 폴더도 보기"로 볼 수 있습니다.

## ISO 만들기

### 방법 1. GitHub에서 자동으로 만들기 (내 PC에 도구 설치 불필요)

1. 이 폴더 전체를 GitHub 저장소에 올립니다(비공개 저장소 가능).
2. 저장소의 **Actions** 탭 → **ISO 만들기** → **Run workflow**.
3. 끝나면(보통 20~40분) 실행 결과 화면 아래 **Artifacts**에서 `synology-explorer-iso`를 내려받아 압축을 풉니다.

### 방법 2. 내 리눅스 PC(Ubuntu/Debian, 윈도우는 WSL)에서 만들기

```bash
sudo apt install debootstrap squashfs-tools xorriso grub-pc-bin grub-efi-amd64-bin mtools dosfstools debian-archive-keyring
sudo ./iso/build.sh ./synology-explorer.iso
```

- 인터넷 연결이 필요하고 작업 폴더로 약 4GB가 필요합니다.
- 빌드 도중 `chroot: failed to run command '/bin/true'` 로 멈추면, 압축 해제 도구가 링크 파일을 일반 파일로 바꿔 푸는 환경입니다(제작 환경이 그랬습니다). 일반 PC에서는 생기지 않습니다.

### USB에 굽기

Rufus는 **DD 이미지 모드**, 또는 balenaEtcher로 씁니다. 부팅 메뉴는 3가지입니다: 기본 / 화면이 안 나올 때(안전 화면) / 메모리에 올려서 실행(부팅 USB를 뽑아도 됨, 메모리 4GB 이상).

## RAID·LVM을 실제 디스크 없이 시험하기

리눅스 PC에서 시험용 가상 시놀로지 디스크 3개(RAID5 + LVM + btrfs)를 만들어 가상 컴퓨터로 부팅해 봅니다.

```bash
sudo apt install mdadm lvm2 btrfs-progs qemu-system-x86
sudo ./iso/make-test-disks.sh ./testdisks
qemu-system-x86_64 -m 4096 -cdrom synology-explorer.iso -boot d \
  -drive file=testdisks/disk1.img,format=raw,if=virtio \
  -drive file=testdisks/disk2.img,format=raw,if=virtio \
  -drive file=testdisks/disk3.img,format=raw,if=virtio
```

디스크 하나를 빼고(`-drive` 두 개만) 부팅하면 "디스크 일부 없음" 상태가 시험됩니다.

## 폴더 구성

```
app/server.py                  서버(파이썬 표준 라이브러리만 사용)
app/static/                    화면(index.html, style.css, app.js)
iso/build.sh                   부팅용 ISO 만들기
iso/make-test-disks.sh         시험용 가상 시놀로지 디스크 만들기 (구형 PV 머리글)
iso/make_old_pv.py             PV 머리글을 시놀로지식(구형)으로 되돌리는 시험용 도구
iso/test_lvm_plan.py           LVM 열기 계산 시험(커널 기능 불필요)
iso/test_dm_direct.py          장치 매핑 직접 열기 실제 커널 시험
iso/overlay/                   ISO 안에 들어갈 설정 파일
win/build-exe.bat              윈도우용 exe 만들기
win/smoke_test.py              만든 exe를 실제로 돌려 복사까지 확인하는 시험
.github/workflows/build-exe.yml  GitHub에서 exe 자동 빌드와 시험
.github/workflows/build-iso.yml  GitHub에서 ISO 자동 빌드
```

## 개발용 실행 (실제 디스크를 건드리지 않음)

폴더 이름이 `nas`로 시작하면 시놀로지 볼륨, `win`은 윈도우 디스크, `dest`는 USB 외장 디스크처럼 보입니다.

```bash
mkdir -p /tmp/dev/nas1/공문서 /tmp/dev/win1/Users /tmp/dev/dest-usb1
python3 app/server.py --dev /tmp/dev --port 8099
```

## 안전 설계

원본 디스크에 쓰지 않도록 여러 겹으로 막았습니다.

1. 부팅 중 RAID·LVM 자동 조립 끔 (udev 규칙 제거, 초기 부팅 이미지의 자동 시작 끔, `AUTO -all`, `raid=noautodetect`).
2. 스왑·자동 연결 금지 (`noswap`, `systemd.gpt_auto=0`, 비어 있는 fstab).
3. 내장 디스크는 종류와 상관없이 **장치 수준에서 쓰기 금지**(`blockdev --setro`) 후 연결.
4. RAID는 `--readonly`로 조립. LVM은 먼저 `vgchange`로 열어 보고(`metadata_read_only = 1`을 쓰되, 부팅 USB의 구형 LVM은 이 설정으로는 볼륨을 열지 못해 빼고 장치 쓰기 금지로 막음), **그래도 열리지 않은 볼륨은 LVM 조회 결과(`pvs`/`vgs`/`lvs`)로 읽기 전용 장치 매핑(`dmsetup create --readonly`)을 직접 만들어 엽니다.** 이 방법은 디스크에 아무것도 쓰지 않습니다. 아래 "LVM 볼륨이 안 열리던 문제" 참고.
5. 파일 시스템은 읽기 전용으로 연결 (btrfs `ro,rescue=nologreplay`, ext4 `ro,noload`, xfs `ro,norecovery`, NTFS `ro`).
6. 서버는 원본 경로에 쓰는 기능이 없고, 쓰기는 복사 대상 안에서만 가능.
7. 화면 프로그램은 일반 계정(`kiosk`)으로 실행, 서버는 `127.0.0.1`에서만 열림. 다른 웹사이트에서 온 요청과 이상한 주소 요청은 차단.

예외: 사용자가 직접 누르는 **강제로 열기**는 RAID 관리 기록(디스크 안의 작은 영역)을 갱신할 수 있습니다. 파일 내용은 바뀌지 않습니다.

## 시놀로지 btrfs 가 "can't read superblock" 으로 안 열리던 문제

시놀로지는 표준 리눅스에 없는 표시값을 btrfs 에 적고, 최신 커널은 이를 손상으로 보고 거부합니다. 그래서 ISO 는 [007revad/Synology_Recover_Data](https://github.com/007revad/Synology_Recover_Data) 에서 시놀로지 디스크가 열린 것과 같은 조합을 씁니다.

| 부품 | 버전 | 받는 곳 |
|---|---|---|
| 바탕 | Debian 10 (지원 종료) | archive.debian.org |
| 커널 | Ubuntu 19.10 의 5.3.0-18 | old-releases.ubuntu.com |
| btrfs 모듈 | 시놀로지용 `btrfs.ko` (v2.0.23) | 007revad 배포 파일 |
| RAID 도구 | mdadm 3.4 | kernel.org |

- 화면과 사용법은 그대로입니다. 007revad 스크립트의 강제 조립(`mdadm -f`)은 쓰지 않고 읽기 전용으로 엽니다.
- 커널이 오래돼 최신 PC의 일부 장치(그래픽·랜)는 인식하지 못할 수 있습니다. 화면이 안 나오면 "안전 화면 모드"를 고릅니다.
- **Secure Boot 는 꺼야 합니다.**
- 보안 지원이 끝난 구성이라 디스크를 꺼내는 데만 씁니다. 인터넷 검색용으로 쓰지 마세요.
- 가상 디스크로 시험하며, 실제 시놀로지 디스크에서는 확인 필요입니다. 안 열리면 "자세한 기록 보기"의 `커널 기록` 줄에 원인이 남습니다.

## LVM 볼륨이 안 열리던 문제 ("Failed to update old PV extension headers")

시놀로지 디스크의 LVM 정보는 구형 형식(PV 머리글 확장 버전 0)입니다. 부팅 USB의 LVM(2.03.02)은 볼륨을 열 때 이 머리글을 새 형식으로 **고쳐 쓰려** 하고, 디스크 묶음이 읽기 전용이면 쓰기가 막혀 `Failed to write mda header` → `Failed to update old PV extension headers in VG` 로 **볼륨이 전부 열리지 않았습니다**(시스템 영역만 열리고 자료 볼륨은 0개). 원본에 쓰기를 허용해서 풀지 않고, 다음과 같이 대응합니다.

| 경우 | 대응 |
|---|---|
| LVM 이 구형 PV 머리글 때문에 못 엶 | 조회 결과만으로 읽기 전용 장치 매핑을 직접 만들어 엶 (쓰기 없음) |
| 디스크가 빠져 일부 구간이 없음 | 그 구간만 `error` 로 두고 나머지는 읽음. 화면에 "일부 구간을 읽을 수 없어요" 표시. 줄무늬 볼륨이 빠진 디스크에 걸치면 전체가 오류 |
| 다른 NAS 두 대의 VG 이름이 같음(`vg1000`) | uuid 로 구분하고, 장치 이름이 겹치면 꼬리표를 붙임 |
| SSD 캐시·씬·스냅숏·미러 등 지원하지 않는 방식 | 건너뛰고 화면에 이유 표시 (LVM 자신이 열 수 있으면 그쪽이 먼저 열림) |
| 정보가 이상해 구간이 디스크 끝을 넘음 | 엉뚱한 곳을 읽지 않도록 `error` 처리 |
| 빈 카드리더 칸의 `No medium found` 잡음 | 크기 0인 장치는 LVM 이 열어 보지 않게 제외 |
| 한 번 실패한 볼륨이 '다시 찾기'에서도 계속 실패로 남음 | 실패한 연결은 다시 찾을 때 다시 시도 |
| 건강 검사가 전부 "확인 불가" | 오류 출력이 섞여 해석이 깨지던 것을 분리하고, 방식을 바꿔 가며 시도하며, 읽지 못한 까닭을 기록·표시 |

**시험:** `iso/test_lvm_plan.py`(커널 기능 없이 돌아가는 계산 시험 34건), `iso/test_dm_direct.py`(실제 커널에서 LVM 이 연 내용과 비교, 읽기 전용 디스크, 디스크 빠짐), 시험용 디스크는 시놀로지처럼 구형 PV 머리글(`iso/make_old_pv.py`)로 만들어 부팅 시험에서 같은 오류 경로를 지납니다. **실제 시놀로지 디스크에서는 확인 필요**입니다. 안 열리면 "자세한 기록 보기"의 `LVM`, `직접 열기` 줄을 확인하세요.

## 알려진 한계

- 휴대폰 크기 화면은 지원하지 않습니다. 부팅한 PC의 모니터 화면 기준입니다.
- 암호화된 디스크·공유 폴더(비트로커, LUKS, 시놀로지 암호화)는 열 수 없습니다. 발견하면 안내만 표시합니다.
- 삭제된 파일 복구는 하지 않습니다.
- 윈도우용 exe: 경로가 260자를 넘는 파일은 복사 오류로 표시될 수 있습니다. 링크 폴더(정션)는 같은 폴더를 반복해서 도는 것을 막으려고 따라가지 않습니다.
- 유선 네트워크만 자동 연결합니다(무선 랜 미지원).
- 윈도우가 '빠른 시작' 상태로 꺼진 NTFS 디스크는 읽기 전용으로는 열리지만, 최신 변경이 반영되지 않았을 수 있습니다.

## 참고 자료

- 시놀로지 공식 안내: [How can I use a PC to recover data when my Synology NAS malfunctions?](https://kb.synology.com/vi-vn/DSM/tutorial/How_can_I_recover_data_from_my_DiskStation_using_a_PC) (DSM 6.2 이상, btrfs·ext4 볼륨, `mdadm -AsfR && vgchange -ay` 후 읽기 전용 연결). 이 문서의 최종 수정일은 확인 필요.
- 커뮤니티 사례: [Unable to access to btrfs RAID 1 Disk access from Linux](https://community.synology.com/enu/forum/1/post/137617), [Obscure problem mounting diskstation raid on linux pc](https://community.synology.com/enu/forum/1/post/138563)
