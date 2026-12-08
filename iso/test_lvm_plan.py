#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LVM 볼륨 열기(장치 매핑 직접 만들기) 시험. 어떤 컴퓨터에서든(root, 커널 기능 없이) 돈다.

  - plan_dm_tables : LVM 조회 결과 -> 장치 매핑 표 계산이 맞는지 (여러 디스크/구간, 줄무늬, 빠진 디스크 ...)
  - dm_direct_open : dmsetup 를 부르는 방식(읽기 전용, 같은 이름 충돌, 실패 사유)
  - open_lvm       : 사진 속 오류('Failed to update old PV extension headers')로 vgchange 가 실패해도 볼륨이 열리는지

사용법: python3 iso/test_lvm_plan.py
"""
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("server", os.path.join(HERE, "..", "app", "server.py"))
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)

EXT = 8192   # 4MB


def pv(name, count=1000, start=2048, vg_uuid="VG-A"):
    return {"pv_name": name, "pv_uuid": "pv-" + name, "vg_name": "vg1", "vg_uuid": vg_uuid,
            "pe_start": str(start), "pv_pe_count": str(count)}


def vg(name="vg1", uuid="VG-A", missing=0):
    return {"vg_name": name, "vg_uuid": uuid, "vg_extent_size": str(EXT), "vg_missing_pv_count": str(missing)}


def seg(lv="volume_1", vg_name="vg1", vg_uuid="VG-A", lv_uuid="LV-1", start=0, size=EXT * 10, ranges="/dev/md2:0-9",
        kind="linear", stripes=1, stripe_size=0, attr="-wi-------"):
    return {"vg_name": vg_name, "vg_uuid": vg_uuid, "lv_name": lv, "lv_uuid": lv_uuid, "lv_attr": attr,
            "segtype": kind, "seg_start": str(start), "seg_size": str(size), "stripes": str(stripes),
            "stripe_size": str(stripe_size), "seg_pe_ranges": ranges}


def inv(pvs, vgs, lvs):
    return {"pvs": pvs, "vgs": vgs, "lvs": lvs, "errors": []}


class Plan(unittest.TestCase):
    def one(self, i):
        p = S.plan_dm_tables(i)
        self.assertEqual(len(p["lvs"]) + len(p["skipped"]), 1, p)
        return p

    def test_single_linear(self):
        p = self.one(inv([pv("/dev/md2")], [vg()], [seg()]))
        x = p["lvs"][0]
        self.assertEqual(x["table"], ["0 81920 linear /dev/md2 2048"])
        self.assertFalse(x["missing"])
        self.assertFalse(x["active"])
        self.assertEqual(x["name"], "vg1-volume_1")
        self.assertEqual(x["uuid"], "LVM-VGALV1")        # LVM 이 쓰는 형식: LVM-<VG uuid><LV uuid>(하이픈 뺌)
        self.assertEqual(x["sectors"], 81920)

    def test_start_extent_offset(self):
        # 3번째 구간부터 시작: 디스크 안 위치 = 머리글(pe_start) + 3 * 구간 크기
        p = self.one(inv([pv("/dev/md2")], [vg()], [seg(ranges="/dev/md2:3-12")]))
        self.assertEqual(p["lvs"][0]["table"], ["0 81920 linear /dev/md2 %d" % (2048 + 3 * EXT)])

    def test_two_segments_two_disks(self):
        # SHR: 한 볼륨이 서로 다른 디스크 묶음(md2, md3)에 이어서 놓임
        lvs = [seg(start=0, size=EXT * 10, ranges="/dev/md2:0-9"),
               seg(start=EXT * 10, size=EXT * 5, ranges="/dev/md3:100-104")]
        p = self.one(inv([pv("/dev/md2"), pv("/dev/md3", start=4096)], [vg()], lvs))
        self.assertEqual(p["lvs"][0]["table"], ["0 81920 linear /dev/md2 2048",
                                                 "81920 40960 linear /dev/md3 %d" % (4096 + 100 * EXT)])
        self.assertEqual(p["lvs"][0]["sectors"], 81920 + 40960)

    def test_segments_given_out_of_order(self):
        lvs = [seg(start=EXT * 10, size=EXT * 5, ranges="/dev/md3:0-4"), seg(start=0, ranges="/dev/md2:0-9")]
        p = self.one(inv([pv("/dev/md2"), pv("/dev/md3")], [vg()], lvs))
        self.assertTrue(p["lvs"][0]["table"][0].startswith("0 "))

    def test_striped(self):
        s = seg(kind="striped", stripes=2, stripe_size=1024, size=EXT * 20, ranges="/dev/md2:0-9 /dev/md3:5-14")
        p = self.one(inv([pv("/dev/md2"), pv("/dev/md3")], [vg()], [s]))
        self.assertEqual(p["lvs"][0]["table"], ["0 163840 striped 2 1024 /dev/md2 2048 /dev/md3 %d" % (2048 + 5 * EXT)])

    def test_missing_disk_becomes_error_target_but_rest_is_readable(self):
        # 빠진 디스크: lvs 는 [unknown] 으로 보여 준다. 그 구간만 error, 나머지는 그대로 읽혀야 한다
        lvs = [seg(start=0, size=EXT * 10, ranges="/dev/md2:0-9"),
               seg(start=EXT * 10, size=EXT * 5, ranges="[unknown]:0-4")]
        p = self.one(inv([pv("/dev/md2")], [vg(missing=1)], lvs))
        x = p["lvs"][0]
        self.assertTrue(x["missing"])
        self.assertEqual(x["table"], ["0 81920 linear /dev/md2 2048", "81920 40960 error"])

    def test_real_lvm_output_with_unknown_pv_listed(self):
        # 실제 LVM 은 빠진 디스크도 pvs 에 '[unknown]' 으로 올린다(구간 수, 시작 위치까지 그럴듯하게 나옴).
        # 이것을 디스크로 착각해 'linear [unknown] ...' 표를 만들면 안 된다.
        pvs = [pv("/dev/md2", count=24), pv("[unknown]", count=24)]
        lvs = [seg(start=0, size=EXT * 10, ranges="/dev/md2:0-9"),
               seg(start=EXT * 10, size=EXT * 5, ranges="[unknown]:3-7")]
        p = self.one(inv(pvs, [vg(missing=1)], lvs))
        self.assertEqual(p["lvs"][0]["table"], ["0 81920 linear /dev/md2 2048", "81920 40960 error"])
        self.assertNotIn("unknown", " ".join(p["lvs"][0]["table"]))

    def test_real_lvm_output_two_disks_striped_and_linear(self):
        # 실제 LVM(2.03.16) 출력 그대로: 두 디스크, 이어 붙인 볼륨과 줄무늬 볼륨
        pvs = [pv("/dev/loop0", count=24), pv("/dev/loop1", count=24)]
        lvs = [seg(lv="linearlv", lv_uuid="LA", start=0, size=81920, ranges="/dev/loop0:0-9"),
               seg(lv="linearlv", lv_uuid="LA", start=81920, size=40960, ranges="/dev/loop1:3-7"),
               seg(lv="stripedlv", lv_uuid="LB", kind="striped", start=0, size=81920, stripes=2, stripe_size=128,
                   ranges="/dev/loop0:10-14 /dev/loop1:10-14")]
        p = S.plan_dm_tables(inv(pvs, [vg()], lvs))
        t = {x["lv"]: x["table"] for x in p["lvs"]}
        self.assertEqual(t["linearlv"], ["0 81920 linear /dev/loop0 2048", "81920 40960 linear /dev/loop1 %d" % (2048 + 3 * EXT)])
        self.assertEqual(t["stripedlv"], ["0 81920 striped 2 128 /dev/loop0 %d /dev/loop1 %d" % (2048 + 10 * EXT, 2048 + 10 * EXT)])

    def test_striped_with_a_missing_disk_is_all_error(self):
        s = seg(kind="striped", stripes=2, stripe_size=1024, size=EXT * 20, ranges="/dev/md2:0-9 [unknown]:0-9")
        p = self.one(inv([pv("/dev/md2")], [vg(missing=1)], [s]))
        self.assertEqual(p["lvs"][0]["table"], ["0 163840 error"])

    def test_range_beyond_disk_is_not_read(self):
        # 정보가 이상해서 디스크 끝을 넘는 구간 -> 엉뚱한 곳을 읽지 않고 error
        p = self.one(inv([pv("/dev/md2", count=5)], [vg()], [seg(ranges="/dev/md2:0-9")]))
        self.assertEqual(p["lvs"][0]["table"], ["0 81920 error"])

    def test_unsupported_types_are_skipped_with_reason(self):
        for kind in ("cache", "thin", "thin-pool", "snapshot", "raid1", "mirror"):
            p = self.one(inv([pv("/dev/md2")], [vg()], [seg(kind=kind)]))
            self.assertEqual(p["lvs"], [])
            self.assertIn(kind, p["skipped"][0]["reason"])

    def test_gap_between_segments_is_skipped(self):
        lvs = [seg(start=0, size=EXT * 10), seg(start=EXT * 12, size=EXT * 5, ranges="/dev/md2:20-24")]
        p = self.one(inv([pv("/dev/md2")], [vg()], lvs))
        self.assertEqual(p["lvs"], [])

    def test_broken_numbers_do_not_crash(self):
        bad = seg(size=0)
        p = self.one(inv([pv("/dev/md2")], [vg()], [bad]))
        self.assertEqual(p["lvs"], [])
        s = seg()
        s["seg_pe_ranges"] = ""
        self.one(inv([pv("/dev/md2")], [vg()], [s]))
        self.one(inv([pv("/dev/md2")], [], [seg()]))     # VG 정보가 없음

    def test_active_volume_is_marked_active(self):
        p = self.one(inv([pv("/dev/md2")], [vg()], [seg(attr="-wi-a-----")]))
        self.assertTrue(p["lvs"][0]["active"])

    def test_same_vg_name_from_two_nas_units(self):
        # 다른 NAS 두 대의 디스크를 함께 꽂으면 VG 이름(vg1000)이 같을 수 있다. 구분은 uuid 로 한다
        pvs = [pv("/dev/md2", vg_uuid="VG-A"), pv("/dev/md3", vg_uuid="VG-B")]
        lvs = [seg(vg_uuid="VG-A", lv_uuid="LV-1", ranges="/dev/md2:0-9"),
               seg(vg_uuid="VG-B", lv_uuid="LV-2", ranges="/dev/md3:0-9")]
        p = S.plan_dm_tables(inv(pvs, [vg(uuid="VG-A"), vg(uuid="VG-B")], lvs))
        self.assertEqual(len(p["lvs"]), 2)
        self.assertEqual({x["table"][0] for x in p["lvs"]}, {"0 81920 linear /dev/md2 2048", "0 81920 linear /dev/md3 2048"})

    def test_dm_name_escapes_dash_like_lvm(self):
        self.assertEqual(S.dm_name("vg1000", "lv"), "vg1000-lv")
        self.assertEqual(S.dm_name("my-vg", "vol-1"), "my--vg-vol--1")


class FakeRun:
    """run / run_split 를 가짜로 바꿔 명령 호출을 기록한다."""

    def __init__(self, existing=None, create_fail=None):
        self.calls, self.inputs = [], []
        self.existing = dict(existing or {})
        self.create_fail = create_fail

    def run(self, cmd, **kw):
        self.calls.append(cmd)
        return 0, ""

    def run_split(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[:2] == ["dmsetup", "info"]:
            return 0, "\n".join("%s|%s" % kv for kv in self.existing.items()), ""
        if cmd[:2] == ["dmsetup", "create"]:
            self.inputs.append((cmd, kw.get("input_text")))
            if self.create_fail:
                return 1, "", self.create_fail
            self.existing[cmd[2]] = cmd[cmd.index("--uuid") + 1]
        return 0, "", ""


class Direct(unittest.TestCase):
    def setUp(self):
        self.orig = (S.run, S.run_split, S.scan_log)
        S.scan_log = lambda m: None

    def tearDown(self):
        S.run, S.run_split, S.scan_log = self.orig

    def use(self, fake):
        S.run, S.run_split = fake.run, fake.run_split

    def plan(self, n=1, **kw):
        lvs, pvs = [], []
        for i in range(n):
            lvs.append(seg(lv="volume_%d" % (i + 1), lv_uuid="LV-%d" % (i + 1), ranges="/dev/md%d:0-9" % (i + 2), **kw))
            pvs.append(pv("/dev/md%d" % (i + 2)))
        return S.plan_dm_tables(inv(pvs, [vg()], lvs))

    def test_creates_readonly_mapping_with_table_on_stdin(self):
        f = FakeRun()
        self.use(f)
        opened, failed = S.dm_direct_open(self.plan())
        self.assertEqual((opened, failed), (["vg1-volume_1"], []))
        cmd, table = f.inputs[0]
        self.assertIn("--readonly", cmd)                       # 읽기 전용 표
        self.assertIn("--noudevsync", cmd)                      # udev 를 기다리며 멈추지 않음
        self.assertEqual(cmd[cmd.index("--uuid") + 1], "LVM-VGALV1")
        self.assertEqual(table, "0 81920 linear /dev/md2 2048\n")
        self.assertIn(["dmsetup", "mknodes"], f.calls)

    def test_already_active_volume_is_left_alone(self):
        f = FakeRun()
        self.use(f)
        opened, failed = S.dm_direct_open(self.plan(attr="-wi-a-----"))
        self.assertEqual(f.inputs, [])
        self.assertEqual((opened, failed), ([], []))

    def test_already_mapped_by_us_is_not_created_twice(self):
        f = FakeRun(existing={"vg1-volume_1": "LVM-VGALV1"})     # '다시 찾기' 에서 다시 실행된 경우
        self.use(f)
        opened, failed = S.dm_direct_open(self.plan())
        self.assertEqual(f.inputs, [])
        self.assertEqual(opened, ["vg1-volume_1"])

    def test_name_taken_by_another_volume_gets_a_suffix(self):
        f = FakeRun(existing={"vg1-volume_1": "LVM-OTHER"})
        self.use(f)
        opened, failed = S.dm_direct_open(self.plan())
        self.assertEqual(len(opened), 1)
        self.assertNotEqual(opened[0], "vg1-volume_1")
        self.assertTrue(opened[0].startswith("vg1-volume_1-"))

    def test_two_volumes_with_same_name_do_not_collide(self):
        pvs = [pv("/dev/md2", vg_uuid="VG-A"), pv("/dev/md3", vg_uuid="VG-B")]
        lvs = [seg(vg_uuid="VG-A", lv_uuid="LV-1", ranges="/dev/md2:0-9"), seg(vg_uuid="VG-B", lv_uuid="LV-2", ranges="/dev/md3:0-9")]
        f = FakeRun()
        self.use(f)
        opened, failed = S.dm_direct_open(S.plan_dm_tables(inv(pvs, [vg(uuid="VG-A"), vg(uuid="VG-B")], lvs)))
        self.assertEqual(len(set(opened)), 2)

    def test_failure_gives_plain_reason_and_continues(self):
        f = FakeRun(create_fail="/dev/mapper/control: open failed: No such device")
        self.use(f)
        opened, failed = S.dm_direct_open(self.plan(n=2))
        self.assertEqual(opened, [])
        self.assertEqual(len(failed), 2)                      # 하나가 실패해도 나머지를 시도한다
        self.assertIn("dm", failed[0][1])


class Flow(unittest.TestCase):
    """사진의 상황: vgchange 가 'Failed to update old PV extension headers' 로 실패한다."""

    def setUp(self):
        self.orig = (S.run, S.run_split, S.lvm_inventory, S.scan_log, S.write_lvm_config)
        S.scan_log = lambda m: None
        S.write_lvm_config = lambda **kw: None
        self.created = []

    def tearDown(self):
        S.run, S.run_split, S.lvm_inventory, S.scan_log, S.write_lvm_config = self.orig

    def fake(self, vgchange_out, inventory):
        def run(cmd, **kw):
            if cmd[0] == "vgchange":
                return 5, vgchange_out
            return 0, ""

        def run_split(cmd, **kw):
            if cmd[:2] == ["dmsetup", "create"]:
                self.created.append((cmd[2], kw.get("input_text")))
            return 0, "", ""
        S.run, S.run_split = run, run_split
        S.lvm_inventory = lambda: inventory

    PHOTO = ("vgchange:  Failed to write mda header to /dev/md4 fd -1\n"
             "  Failed to update old PV extension headers in VG vg3.\n"
             "  Error writing device /dev/md2 at 4096 length 512.\n"
             "  bcache_invalidate: block (3, 0) still dirty")

    def inventory4(self, attr="-wi-------"):
        """사진의 볼륨 4개: vg1 921G / vg3 101G / vg4 455G / vg5 455G"""
        specs = [("vg1", "volume_1", "/dev/md2", 921), ("vg3", "volume_3", "/dev/md4", 101),
                 ("vg4", "volume_4", "/dev/md3", 455), ("vg5", "volume_5", "/dev/md6", 455)]
        pvs, vgs, lvs = [], [], []
        for n, lv, dev, gb in specs:
            ext = gb * 1024 // 4
            pvs.append(dict(pv(dev, count=ext, vg_uuid="U-" + n), vg_name=n))
            vgs.append(vg(n, "U-" + n))
            lvs.append(seg(lv=lv, vg_name=n, vg_uuid="U-" + n, lv_uuid="L-" + lv, size=ext * EXT,
                           ranges="%s:0-%d" % (dev, ext - 1), attr=attr))
        return {"pvs": pvs, "vgs": vgs, "lvs": lvs, "errors": []}

    def test_photo_case_all_four_volumes_open(self):
        self.fake(self.PHOTO, self.inventory4())
        notes = S.open_lvm()
        self.assertEqual(notes, [])
        self.assertEqual(sorted(n for n, _ in self.created), ["vg1-volume_1", "vg3-volume_3", "vg4-volume_4", "vg5-volume_5"])

    def test_volumes_lvm_already_opened_are_not_touched(self):
        self.fake("", self.inventory4(attr="-wi-a-----"))
        self.assertEqual(S.open_lvm(), [])
        self.assertEqual(self.created, [])

    def test_unsupported_volume_gives_a_note_but_others_open(self):
        i = self.inventory4()
        i["lvs"][0]["segtype"] = "cache"
        self.fake(self.PHOTO, i)
        notes = S.open_lvm()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["kind"], "lvm_fail")
        self.assertIn("vg1/volume_1", notes[0]["text"])
        self.assertEqual(len(self.created), 3)

    def test_nothing_readable_gives_a_note(self):
        self.fake("", {"pvs": [pv("/dev/md2")], "vgs": [], "lvs": [], "errors": ["x"]})
        notes = S.open_lvm()
        self.assertEqual(len(notes), 1)

    def test_missing_disk_volume_is_flagged_partial(self):
        i = self.inventory4()
        i["lvs"][0]["seg_pe_ranges"] = "[unknown]:0-10"
        self.fake(self.PHOTO, i)
        S.open_lvm()
        self.assertIn("vg1-volume_1", S.LVM_PARTIAL)
        self.assertNotIn("vg3-volume_3", S.LVM_PARTIAL)

    def test_force_direct_skips_vgchange(self):
        calls = []
        self.fake("", self.inventory4())
        inner = S.run
        S.run = lambda cmd, **kw: (calls.append(cmd[0]), inner(cmd, **kw))[1]
        S.open_lvm(force_direct=True)
        self.assertNotIn("vgchange", calls)
        self.assertEqual(len(self.created), 4)


class EmptySlots(unittest.TestCase):
    def test_card_reader_slots_are_rejected(self):
        tree = [{"path": "/dev/sda", "type": "disk", "size": "500107862016"}, {"path": "/dev/sdc", "type": "disk", "size": "0"},
                {"path": "/dev/sr0", "type": "rom", "size": 0}]
        self.assertEqual(S.empty_slots(tree), ["/dev/sdc", "/dev/sr0"])


class Smart(unittest.TestCase):
    """건강 검사: 경고 문구가 섞인 출력, 방식 바꿔 재시도, 읽지 못한 까닭 안내"""

    GOOD = '{"smart_support": {"available": true}, "smart_status": {"passed": true}, "model_name": "ST500DM002"}'

    def setUp(self):
        self.orig = S.run_split

    def tearDown(self):
        S.run_split = self.orig

    def test_json_with_noise_is_read(self):
        self.assertEqual(S.parse_json_loose("Warning: x\n" + self.GOOD + "\ntrailing")["model_name"], "ST500DM002")
        self.assertIsNone(S.parse_json_loose("no json here"))
        self.assertIsNone(S.parse_json_loose("{broken"))

    def test_second_method_works_after_first_fails(self):
        seen = []

        def fake(cmd, **kw):
            seen.append(cmd)
            if "sat" in cmd:
                return 0, self.GOOD, ""
            return 2, "", "Smartctl open device: /dev/sda failed: Operation not supported"
        S.run_split = fake
        j, why = S.smart_read("/dev/sda")
        self.assertEqual(j["model_name"], "ST500DM002")
        self.assertGreaterEqual(len(seen), 2)

    def test_noise_before_json_no_longer_hides_the_result(self):
        S.run_split = lambda cmd, **kw: (0, "", "") if False else (0, self.GOOD, "Warning: something on stderr")
        j, _ = S.smart_read("/dev/sda")
        self.assertIsNotNone(j)

    def test_not_installed_is_reported(self):
        S.run_split = lambda cmd, **kw: (127, "", "smartctl 명령이 없습니다")
        j, why = S.smart_read("/dev/sda")
        self.assertIsNone(j)
        self.assertIn("건강 검사 프로그램", S.smart_unavailable_reason("/dev/sda", "ST500", why))

    def test_reasons_are_plain_korean(self):
        r = S.smart_unavailable_reason
        self.assertIn("가상", r("/dev/vda", "", ""))
        self.assertIn("권한", r("/dev/sda", "x", "Permission denied"))
        self.assertIn("USB", r("/dev/sda", "x", ""))
        self.assertIn("자세한 기록", r("/dev/sda", "x", "something odd happened"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
