import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import homestead_disk_setup as SETUP
import homestead_disks as DISKS
from fakes.disk_guards import disk_guards

TOOLS = "TOOL mkfs.ext4\nTOOL mkfs.xfs\nTOOL wipefs\nTOOL chattr\nTOOL findmnt\nEND"


def seen(**lines):
    base = {"SIZE": str(1000 * 1024 ** 3), "FS": "", "UUID": "", "BYID": "/dev/disk/by-id/nvme-Samsung_990_S123"}
    base.update(lines)
    parts = [f"{k} {v}" for k, v in base.items() if k != "PART"]
    parts += [f"PART {p}" for p in lines.get("PART", [])]
    return "\n".join(parts) + "\n" + TOOLS


def no_v2(case):
    """Longhorn has no V2 devices here - whatever another test bound."""
    patcher = mock.patch.object(SETUP, "longhorn_block_paths", lambda node: [])
    patcher.start()
    case.addCleanup(patcher.stop)


def reviewed(out, device="/dev/nvme0n1"):
    """The identity the Add disk dialog showed and sends back (#TBD-disk-erase-and-v2-disks)."""
    return SETUP.parse(device, out)["identity"]


class Host:
    """What the host says: inspect output, then what set-up printed."""

    def __init__(self, inspect_out, setup_out="OK 1234 ext4 /mnt/nvme0n1\n"):
        self.inspect_out, self.setup_out, self.scripts, self.changes = inspect_out, setup_out, [], {}

    def run(self, node, script, timeout=60, change=""):
        self.scripts.append(script)
        self.changes[script] = change
        return (self.setup_out if "set -e" in script else self.inspect_out), ""


class InspectTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)

    def facts(self, out):
        return SETUP.parse("/dev/nvme0n1", out)

    def test_what_it_holds_decides_what_is_offered(self):
        cases = {
            "blank": (seen(), ["format"]),
            "longhorn": (seen(FS="ext4", LONGHORN='{"diskUUID":"8f1c"}', REPLICAS="3"), ["import", "erase"]),
            "data": (seen(FS="ext4", ENTRIES="4"), ["erase"]),
            "partitioned": (seen(PART=["nvme0n1|disk||", "nvme0n1p1|part|ntfs|"]), ["erase"]),
            "system": (seen(PART=["nvme0n1|disk||", "nvme0n1p2|part|ext4|/"]), []),
            "mounted": (seen(PART=["nvme0n1|disk|ext4|/srv/media"]), []),
            "missing": ("ERR /dev/nvme0n1 is not a block device on this host\n", []),
        }
        for state, (out, offered) in cases.items():
            with self.subTest(state=state):
                facts = self.facts(out)
                self.assertEqual((state, offered), (facts["state"], SETUP.choices(facts)))

    def test_looking_changes_nothing(self):
        script = SETUP.inspect_script("/dev/nvme0n1")
        # mkfs and wipefs are only looked for (command -v), never run.
        for action in ("mkfs.ext4 -", "mkfs.xfs -", "wipefs -a", "/etc/fstab", "chattr +i"):
            self.assertNotIn(action, script)
        self.assertIn("ro,noload", script, "ext4 is looked at without replaying its journal")
        self.assertIn("umount", script)

    def test_only_whole_disk_devices(self):
        for bad in ("/dev/sda1", "/dev/../etc/passwd", "sda", "/dev/sda; rm -rf /"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                SETUP._device(bad)
        self.assertEqual("/dev/nvme0n1", SETUP._device("/dev/nvme0n1"))


class SetupTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)
        self.addCleanup(SETUP.bind, SETUP.hostrun)

    def test_formatting_needs_the_device_typed(self):
        SETUP.bind(Host(seen()))
        with self.assertRaisesRegex(ValueError, "type /dev/nvme0n1 to confirm"):
            SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "")

    def test_a_blank_disk_is_formatted_and_mounted_the_safe_way(self):
        host = Host(seen())
        SETUP.bind(host)
        result = SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1", reviewed(seen()))
        self.assertEqual(("/mnt/nvme0n1", False), (result["path"], result["kept_data"]))
        script = host.scripts[-1]
        for part in ("mkfs.ext4 -F", "wipefs -a", "chattr +i", "nofail", "x-systemd.device-timeout=10s", "UUID=$U",
                     "/etc/fstab.homestead-backup", "findmnt"):
            self.assertIn(part, script)
        # Formatting takes the host's lease; looking at the disk first does not (#597).
        self.assertEqual("Prepare /dev/nvme0n1 on k3s", host.changes[script])
        self.assertEqual("", host.changes[host.scripts[0]])

    def test_longhorn_data_is_kept_without_formatting(self):
        host = Host(seen(FS="ext4", LONGHORN='{"diskUUID":"8f1c"}'))
        SETUP.bind(host)
        result = SETUP.setup("k3s", "/dev/nvme0n1", "import", "ext4", "", reviewed(seen(FS="ext4", LONGHORN='{"diskUUID":"8f1c"}')))
        self.assertTrue(result["kept_data"])
        self.assertNotIn("mkfs", host.scripts[-1])
        self.assertNotIn("wipefs", host.scripts[-1])

    def test_a_disk_holding_something_else_is_not_formatted_as_blank(self):
        SETUP.bind(Host(seen(FS="ntfs", ENTRIES="9")))
        with self.assertRaisesRegex(ValueError, "not blank"):
            SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1")

    def test_the_system_disk_is_refused(self):
        SETUP.bind(Host(seen(PART=["nvme0n1|disk||", "nvme0n1p2|part|ext4|/"])))
        with self.assertRaisesRegex(ValueError, "system disk"):
            SETUP.setup("k3s", "/dev/nvme0n1", "erase", "ext4", "/dev/nvme0n1")

    def test_a_disk_multipathd_claimed_is_released_and_only_it_blacklisted(self):
        host = Host(seen(HOLDER="dm-0|mpatha|mpath-36001405b1a2c3d4e"))
        SETUP.bind(host)
        facts = SETUP.inspect("k3s", "/dev/nvme0n1")
        self.assertEqual(("blank", ["format"]), (facts["state"], facts["choices"]))
        SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1", facts["identity"])
        script = host.scripts[-1]
        self.assertIn('wwid "36001405b1a2c3d4e"', script)
        self.assertNotIn("devnode", script, "no blanket blacklist of every sd disk")
        self.assertLess(script.index("multipath -f mpatha"), script.index("wipefs -a"))

    def test_a_disk_in_lvm_or_raid_is_refused_naming_what_holds_it(self):
        for holder, word in (("dm-1|data-vg--lv|LVM-abc", "LVM"), ("md0||", "RAID")):
            with self.subTest(word=word):
                SETUP.bind(Host(seen(FS="ext4", HOLDER=holder)))
                with self.assertRaisesRegex(ValueError, f"in use by {word}"):
                    SETUP.setup("k3s", "/dev/nvme0n1", "erase", "ext4", "/dev/nvme0n1")

    def test_a_disk_longhorns_v2_engine_uses_raw_is_never_formatted(self):
        # No filesystem, no partitions: it would look blank.
        host = Host(seen(LHBLOCK="/dev/disk/by-id/nvme-Samsung_990_S123"))
        SETUP.bind(host)
        paths = mock.patch.object(SETUP, "longhorn_block_paths", lambda node: ["/dev/disk/by-id/nvme-Samsung_990_S123"])
        with paths:
            facts = SETUP.inspect("k3s", "/dev/nvme0n1")
            self.assertEqual(("longhorn-v2", []), (facts["state"], facts["choices"]))
            self.assertIn('readlink -f "/dev/disk/by-id/nvme-Samsung_990_S123"', host.scripts[-1])
            for mode in ("format", "erase"):
                with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "V2 engine keeps data"):
                    SETUP.setup("k3s", "/dev/nvme0n1", mode, "ext4", "/dev/nvme0n1")
        self.assertFalse(any("mkfs.ext4 -F" in s or "wipefs -a" in s for s in host.scripts), "only looked at")

    def test_nothing_is_changed_when_longhorn_cannot_be_read(self):
        SETUP.bind(Host(seen()))
        with mock.patch.object(SETUP, "longhorn_block_paths", lambda node: None), \
                self.assertRaisesRegex(ValueError, "could not be read"):
            SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1")

    def test_a_disk_that_is_not_the_one_reviewed_is_left_alone(self):
        # Reviewed as one drive; after a restart the kernel gave its name to another.
        shown = seen(FS="ext4", ENTRIES="4")
        cases = {
            "another drive": seen(FS="ext4", ENTRIES="4", BYID="/dev/disk/by-id/ata-WDC_WD40_WX11"),
            "another size": seen(FS="ext4", ENTRIES="4", SIZE=str(4000 * 1024 ** 3)),
            "another filesystem": seen(FS="ext4", ENTRIES="4", UUID="9d0e-other"),
        }
        for case, now in cases.items():
            for mode in ("erase", "format"):
                with self.subTest(case=case, mode=mode):
                    host = Host(now if mode == "erase" else now.replace("FS ext4", "FS "))
                    SETUP.bind(host)
                    with self.assertRaisesRegex(ValueError, "/dev/nvme0n1 has changed since you reviewed it.*Check it again"):
                        SETUP.setup("k3s", "/dev/nvme0n1", mode, "ext4", "/dev/nvme0n1",
                                    reviewed(shown if mode == "erase" else shown.replace("FS ext4", "FS ")))
                    self.assertFalse(any("set -e" in s for s in host.scripts), "nothing was written")

    def test_a_request_that_does_not_say_which_disk_was_reviewed_is_refused(self):
        for mode, out in (("format", seen()), ("erase", seen(FS="ext4", ENTRIES="4")),
                          ("import", seen(FS="ext4", LONGHORN='{"diskUUID":"8f1c"}'))):
            with self.subTest(mode=mode):
                host = Host(out)
                SETUP.bind(host)
                # A page left open over an upgrade sends no identity: reopening the dialog there would not help.
                with self.assertRaisesRegex(ValueError, "^Reload the page and check /dev/nvme0n1 again"):
                    SETUP.setup("k3s", "/dev/nvme0n1", mode, "ext4", "/dev/nvme0n1")
                self.assertFalse(any("set -e" in s for s in host.scripts), "nothing was written")

    def test_the_dialog_is_given_the_identity_it_sends_back(self):
        SETUP.bind(Host(seen(FS="ext4", UUID="5a1b")))
        facts = SETUP.inspect("k3s", "/dev/nvme0n1")
        self.assertEqual({"by_id": "/dev/disk/by-id/nvme-Samsung_990_S123", "size_gb": 1000.0, "fstype": "ext4", "uuid": "5a1b"},
                         facts["identity"])

    def test_a_same_size_disk_with_no_hardware_id_is_never_erased(self):
        # Two blank drives of one size, neither with a /dev/disk/by-id name: after a
        # swap the other one takes /dev/nvme0n1 and looks exactly the same.
        for mode, out in (("format", seen(BYID="")), ("erase", seen(BYID="", FS="ext4", ENTRIES="4")),
                          ("erase", seen(BYID="/dev/disk/by-id/lvm-pv-uuid-Ab12Cd-34Ef", FS="ext4", ENTRIES="4")),
                          ("wipe", old_ubuntu().replace("BYID /dev/disk/by-id/nvme-Samsung_990_S123", "BYID "))):
            with self.subTest(mode=mode, by_id=out.split("BYID ", 1)[1].split("\n", 1)[0]):
                host = Host(out)
                SETUP.bind(host)
                with self.assertRaisesRegex(ValueError, "^/dev/nvme0n1 cannot be identified safely, so nothing is changed"):
                    SETUP.setup("k3s", "/dev/nvme0n1", mode, "ext4", "/dev/nvme0n1", reviewed(out))
                self.assertFalse(any("set -e" in s or "WIPED" in s for s in host.scripts), "nothing was written")

    def test_a_hardware_id_seen_at_review_but_gone_now_is_refused(self):
        host = Host(seen(BYID=""))
        SETUP.bind(host)
        with self.assertRaisesRegex(ValueError, "^/dev/nvme0n1 has changed since you reviewed it"):
            SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1", reviewed(seen()))
        self.assertFalse(any("set -e" in s for s in host.scripts), "nothing was written")

    def test_longhorn_data_on_a_disk_with_no_hardware_id_is_kept_by_its_filesystem_uuid(self):
        # Keeping the data writes nothing to the disk, and the filesystem UUID tells it apart.
        out = seen(BYID="", FS="ext4", UUID="5a1b", LONGHORN='{"diskUUID":"8f1c"}')
        host = Host(out)
        SETUP.bind(host)
        self.assertTrue(SETUP.setup("k3s", "/dev/nvme0n1", "import", "ext4", "", reviewed(out))["kept_data"])
        self.assertNotIn("mkfs", host.scripts[-1])

    def test_a_mount_that_is_not_this_disk_stops_it(self):
        SETUP.bind(Host(seen(), setup_out="ERR /mnt/nvme0n1 is not /dev/nvme0n1 after mounting (/dev/sda1)\n"))
        with self.assertRaisesRegex(ValueError, "is not /dev/nvme0n1"):
            SETUP.setup("k3s", "/dev/nvme0n1", "format", "ext4", "/dev/nvme0n1", reviewed(seen()))


def old_ubuntu(root="ROOTUUID-9999-aaaa", attr="-wi-a-----", extra=(), mount=""):
    """A drive from an earlier Ubuntu install: EFI, /boot, and ubuntu-vg on
    partition 3 - which this host switched on at boot, as Ubuntu does."""
    out = seen(PART=["nvme0n1|disk||", "nvme0n1p1|part|vfat|", "nvme0n1p2|part|ext4|",
                     "nvme0n1p3|part|LVM2_member|", f"ubuntu--vg-ubuntu--lv|lvm|ext4|{mount}"],
               HOLDER="dm-0|ubuntu--vg-ubuntu--lv|LVM-OLDVGUUID")
    lines = ["TOOL pvs", "PV /dev/nvme0n1p3|ubuntu-vg|OLDUUID-1234-abcd", "VGPV OLDUUID-1234-abcd|/dev/nvme0n1p3",
             f"LV OLDUUID-1234-abcd|ubuntu-vg|ubuntu-lv|{attr}",
             # The running system has a ubuntu-vg of its own, on another drive.
             "VGPV ROOTUUID-9999-aaaa|/dev/sda3", "LV ROOTUUID-9999-aaaa|ubuntu-vg|ubuntu-lv|-wi-ao----",
             f"ROOTVG {root}", *extra]
    return out.replace("\nEND", "\n" + "\n".join(lines) + "\nEND")


class Host2:
    """A host whose disk is blank once wiped."""

    def __init__(self, before):
        self.state, self.scripts = before, []

    def run(self, node, script, timeout=60, change=""):
        self.scripts.append(script)
        if "echo WIPED" in script:
            self.state = seen()
            return "WIPED\n", ""
        if "set -e" in script:
            return "OK 1234 ext4 /mnt/nvme0n1\n", ""
        return self.state, ""


class OldDiskTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)
        self.addCleanup(SETUP.bind, SETUP.hostrun)

    def facts(self, out):
        return SETUP.parse("/dev/nvme0n1", out)

    def test_an_old_ubuntu_lvm_disk_can_be_wiped_and_says_what_is_on_it(self):
        facts = self.facts(old_ubuntu())
        self.assertEqual(("lvm", ["wipe"], []), (facts["state"], SETUP.choices(facts), facts["reasons"]))
        self.assertEqual([("ubuntu-vg", ["/dev/nvme0n1p3"], ["ubuntu-lv"], False)],
                         [(g["vg"], g["pvs"], [l["name"] for l in g["lvs"]], g["root"]) for g in facts["lvm"]])

    def test_what_makes_a_disk_unsafe_to_wipe_is_said_plainly(self):
        cases = {
            "running system": old_ubuntu(root="OLDUUID-1234-abcd"),
            "also uses /dev/sdb1": old_ubuntu(extra=["VGPV OLDUUID-1234-abcd|/dev/sdb1"]),
            "ubuntu-vg/ubuntu-lv is open": old_ubuntu(attr="-wi-ao----"),
        }
        for reason, out in cases.items():
            with self.subTest(reason=reason):
                facts = self.facts(out)
                self.assertEqual(("held", []), (facts["state"], SETUP.choices(facts)))
                self.assertTrue(any(reason in r for r in facts["reasons"]), facts["reasons"])
                SETUP.bind(Host2(out))
                with self.assertRaisesRegex(ValueError, reason):
                    SETUP.setup("k3s", "/dev/nvme0n1", "wipe", "ext4", "/dev/nvme0n1")
        self.assertEqual("system", self.facts(old_ubuntu(mount="/"))["state"], "its LVM root mounted is the system disk")
        self.assertEqual("mounted", self.facts(old_ubuntu(mount="[SWAP]"))["state"])
        self.assertIn("used as swap", SETUP.refusal(self.facts(old_ubuntu(mount="[SWAP]")), "wipe"))

    def test_raid_and_encryption_are_still_refused(self):
        facts = self.facts(seen(FS="ext4", HOLDER="md0||"))
        self.assertEqual("held", facts["state"])
        self.assertIn("RAID (md0) holds it", SETUP.refusal(facts, "wipe"))

    def test_wiping_removes_the_old_group_by_uuid_then_formats_only_once_blank(self):
        host = Host2(old_ubuntu())
        SETUP.bind(host)
        with self.assertRaisesRegex(ValueError, "type /dev/nvme0n1 to confirm"):
            SETUP.setup("k3s", "/dev/nvme0n1", "wipe", "ext4", "")
        result = SETUP.setup("k3s", "/dev/nvme0n1", "wipe", "ext4", "/dev/nvme0n1", reviewed(old_ubuntu()))
        self.assertEqual("/mnt/nvme0n1", result["path"])
        wipe = next(s for s in host.scripts if "echo WIPED" in s)
        for step in ("vgchange -an --select vg_uuid=OLDUUID-1234-abcd", "vgremove -ff -y --select vg_uuid=OLDUUID-1234-abcd",
                     'pvremove -ff -y "/dev/nvme0n1p3"', 'wipefs -a "$D"', "blockdev --rereadpt", 'lsblk -rno MOUNTPOINT "$D"'):
            self.assertIn(step, wipe)
        self.assertNotIn("ROOTUUID", wipe, "the running system's group is never named")
        self.assertLess(wipe.index("vgremove"), wipe.index('wipefs -a "$D"'))
        order = [i for i, s in enumerate(host.scripts) if "echo WIPED" in s or "mkfs.ext4 -F" in s]
        self.assertEqual(2, len(order), "wiped, looked at again, then formatted")
        self.assertTrue(any("echo END" in s for s in host.scripts[order[0]:order[1]]), "re-scanned between")

    def test_a_disk_still_not_blank_after_the_wipe_is_not_formatted(self):
        host = Host2(old_ubuntu())
        host.run = (lambda original: lambda node, script, timeout=60, change="": (
            ("WIPED\n", "") if "echo WIPED" in script else original(node, script, timeout, change)))(host.run)
        SETUP.bind(host)
        with self.assertRaisesRegex(ValueError, "wiped but is not blank"):
            SETUP.setup("k3s", "/dev/nvme0n1", "wipe", "ext4", "/dev/nvme0n1", reviewed(old_ubuntu()))
        self.assertFalse(any("mkfs.ext4 -F" in s for s in host.scripts))


def lvm(free_gb=135, size_gb=235, lvs=("ubuntu-lv 107374182400",), vg="ubuntu-vg"):
    g = 1024 ** 3
    lines = ["ROOT /dev/mapper/ubuntu--vg-ubuntu--lv", f"ROOTFREE {70 * g}"]
    if vg:
        lines += [f"VG {vg}", f"SIZE {size_gb * g}", f"FREE {free_gb * g}"] + [f"LV {row}" for row in lvs] + ["PV /dev/sda3"]
    lines += ["TOOL lvcreate", "TOOL mkfs.ext4", "TOOL chattr", "TOOL findmnt", "END"]
    return "\n".join(lines)


class OsSpaceTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)
        self.addCleanup(SETUP.bind, SETUP.hostrun)

    def test_free_space_in_the_system_volume_group_is_offered_less_a_reserve(self):
        SETUP.bind(Host(lvm()))
        facts = SETUP.os_space("k3s")
        self.assertEqual(("ubuntu-vg", 24, 111, ""), (facts["vg"], facts["reserve_gb"], facts["usable_gb"], facts["problem"]))

    def test_nothing_is_offered_without_lvm_or_room_or_twice(self):
        for out, words in ((lvm(vg=""), "not on LVM"), (lvm(free_gb=12), "too little"),
                           (lvm(lvs=("ubuntu-lv 1", "longhorn 2", "longhorn-v2 3")), "already exists")):
            with self.subTest(words=words):
                SETUP.bind(Host(out))
                self.assertIn(words, SETUP.os_space("k3s")["problem"])
                with self.assertRaises(ValueError):
                    SETUP.use_os_space("k3s", 20)

    def test_v2_gets_a_raw_volume_of_its_own_beside_v1s(self):
        host = Host(lvm(lvs=("ubuntu-lv 1", "longhorn 2")), setup_out="OK /dev/ubuntu-vg/longhorn-v2\n")
        SETUP.bind(host)
        facts = SETUP.os_space("k3s")
        self.assertEqual(("", ""), (facts["problem"], facts["lvm_problems"]["v2"]))
        self.assertIn("already exists", facts["lvm_problems"]["v1"])
        done = SETUP.use_os_space("k3s", 50, "v2")
        self.assertEqual(("/dev/ubuntu-vg/longhorn-v2", "v2"), (done["path"], done["engine"]))
        self.assertIn('lvcreate -y -L 50G -n longhorn-v2 "ubuntu-vg"', host.scripts[-1])
        self.assertNotIn("mkfs", host.scripts[-1], "V2 takes the device raw")

    def test_a_volume_of_its_own_is_made_and_mounted_the_safe_way_within_the_reserve(self):
        host = Host(lvm(), setup_out="OK 1234 ext4 /mnt/longhorn-os\n")
        SETUP.bind(host)
        with self.assertRaisesRegex(ValueError, "from 5 to 111 GiB"):
            SETUP.use_os_space("k3s", 120)
        self.assertEqual("/mnt/longhorn-os", SETUP.use_os_space("k3s", 100)["path"])
        script = host.scripts[-1]
        for part in ('lvcreate -y -L 100G -n longhorn "ubuntu-vg"', 'mkfs.ext4 -F -L hs-longhorn "/dev/ubuntu-vg/longhorn"',
                     "chattr +i", "nofail", "findmnt"):
            self.assertIn(part, script)
        for never in ("lvextend", "lvresize", "parted", "sgdisk", "wipefs"):
            self.assertNotIn(never, script, "nothing that exists is resized or wiped")


def regions(*rows, table="gpt", held=""):
    """The OS drive with no LVM, and the free space on each disk."""
    lines = ["ROOT /dev/sda2", "ROOTFREE 1", f"PT sda {table} 512", "PT nvme0n1 gpt 512"]
    lines += [f"HELD {held}"] if held else []
    lines += [f"REGION {row}" for row in rows]
    lines += ["TOOL mkfs.ext4", "TOOL chattr", "TOOL findmnt", "TOOL sfdisk", "TOOL partx", "END"]
    return "\n".join(lines)


G = 1024 ** 3 // 512       # sectors in a GiB


class RegionTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)
        self.addCleanup(SETUP.bind, SETUP.hostrun)

    def test_unallocated_space_on_a_gpt_disk_is_offered_without_lvm(self):
        SETUP.bind(Host(regions(f"sda 209717248 {200 * G}", f"sda 34 2014", f"nvme0n1 2048 {5 * G}")))
        facts = SETUP.os_space("k3s")
        self.assertEqual("", facts["problem"])
        self.assertEqual([("sda", 209717248, 200)], [(r["disk"], r["start"], r["size_gb"]) for r in facts["regions"]],
                         "slivers and small gaps are not offered")

    def test_mbr_and_held_disks_are_not_partitioned(self):
        for out in (regions(f"sda 2048 {200 * G}", table="dos"), regions(f"sda 2048 {200 * G}", held="sda")):
            SETUP.bind(Host(out))
            self.assertEqual([], SETUP.os_space("k3s")["regions"])

    def test_the_new_partition_is_aligned_and_inside_the_free_space(self):
        first, length = SETUP.region_plan({"sector": 512, "start": 209717249, "sectors": 100 * G}, 500)
        self.assertEqual(0, first % 2048)
        self.assertGreaterEqual(first, 209717249)
        self.assertLessEqual(first + length, 209717249 + 100 * G)
        self.assertEqual((0, 60 * G), (0, SETUP.region_plan({"sector": 512, "start": 2048, "sectors": 100 * G}, 60)[1]))
        with self.assertRaisesRegex(ValueError, "less than 5 GiB"):
            SETUP.region_plan({"sector": 512, "start": 2048, "sectors": 100 * G}, 2)

    def test_a_partition_is_added_live_without_touching_the_others(self):
        out = regions(f"sda 209717248 {200 * G}") + "\nPART /dev/sda4 6f1c-44\nOK 1234 ext4 /mnt/sda-longhorn\n"
        host = Host(out, setup_out=out)
        SETUP.bind(host)
        with self.assertRaisesRegex(ValueError, "type /dev/sda"):
            SETUP.use_region("k3s", "sda", 209717248, 100, "v1", "")
        done = SETUP.use_region("k3s", "sda", 209717248, 100, "v1", "/dev/sda")
        self.assertEqual(("/mnt/sda-longhorn", "/dev/sda4"), (done["path"], done["device"]))
        script = host.scripts[-1]
        for part in ("sfdisk --dump", "--append --no-reread --no-tell-kernel", 'partx --add --nr "$N"',
                     "changed since it was looked at", 'mkfs.ext4 -F -L hs-longhorn "$NEWP"', "nofail"):
            self.assertIn(part, script)
        for never in ("resize2fs", "xfs_growfs", "sfdisk --delete", "wipefs", "partprobe", "--move-data"):
            self.assertNotIn(never, script, "nothing existing is changed")

    def test_v2_is_given_the_new_partition_raw_by_its_partuuid(self):
        out = regions(f"sda 209717248 {200 * G}") + "\nPART /dev/sda4 6f1c-44\n"
        host = Host(out, setup_out=out)
        SETUP.bind(host)
        done = SETUP.use_region("k3s", "sda", 209717248, 100, "v2", "/dev/sda")
        self.assertEqual("/dev/disk/by-partuuid/6f1c-44", done["path"])
        self.assertNotIn("mkfs", host.scripts[-1])

    def test_a_disk_under_a_v2_device_is_not_partitioned(self):
        out = regions(f"sda 209717248 {200 * G}") + "\nLHBLOCK /dev/sda\n"
        host = Host(out, setup_out=out)
        SETUP.bind(host)
        with mock.patch.object(SETUP, "longhorn_block_paths", lambda node: ["/dev/sda"]), \
                self.assertRaisesRegex(ValueError, "V2 engine keeps data"):
            SETUP.use_region("k3s", "sda", 209717248, 100, "v1", "/dev/sda")
        self.assertFalse(any("sfdisk --append" in s for s in host.scripts))

    def test_free_space_that_moved_is_not_written(self):
        SETUP.bind(Host(regions(f"sda 209717248 {200 * G}")))
        with self.assertRaisesRegex(ValueError, "no longer there"):
            SETUP.use_region("k3s", "sda", 1234, 100, "v1", "/dev/sda")


class LonghornTests(unittest.TestCase):
    def setUp(self):
        no_v2(self)
        disk_guards(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.patched = []
        # Adding a disk takes the operations lock in the data folder: this
        # test's own, never the real /data.
        data = mock.patch.object(DISKS.OPS, "DATA_DIR", self.tmp.name)
        data.start()
        self.addCleanup(data.stop)
        self.node = {"spec": {"disks": {"disk-mnt-nvme0n1": {"path": "/mnt/nvme0n1", "allowScheduling": True}}},
                     "status": {"diskStatus": {"disk-mnt-nvme0n1": {"conditions": [{"type": "Ready", "status": "False"}]}}}}
        # Patched for this test only: other tests use the same modules.
        for name, value in (("kget", lambda path: copy.deepcopy(self.node)),
                            ("_patch", lambda path, body, what: self.patched.append(body)),
                            ("autotag_state", lambda: str(Path(self.tmp.name, "tags.json"))),
                            ("setup_module", SETUP)):
            patcher = mock.patch.object(DISKS, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(SETUP, "hostrun", Host(seen()))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_failed_empty_entry_for_the_folder_is_replaced_and_the_disk_tagged(self):
        with mock.patch.object(DISKS, "_row", return_value={"device": "nvme0n1", "kind": "NVMe", "system": False}):
            result = DISKS.set_up({"node": "k3s", "device": "/dev/nvme0n1", "mode": "format", "confirm": "/dev/nvme0n1",
                                   "reviewed": reviewed(seen())})
        self.assertEqual({"allowScheduling": False}, self.patched[0]["spec"]["disks"]["disk-mnt-nvme0n1"])
        self.assertIsNone(self.patched[1]["spec"]["disks"]["disk-mnt-nvme0n1"])
        added = self.patched[2]["spec"]["disks"]["disk-mnt-nvme0n1"]
        self.assertEqual(("/mnt/nvme0n1", "filesystem", ["nvme", "ssd"]), (added["path"], added["diskType"], added["tags"]))
        self.assertEqual(["nvme", "ssd"], result["tags"])

    def test_a_v2_disk_that_is_not_the_one_reviewed_is_not_given_to_longhorn(self):
        other = reviewed(seen(BYID="/dev/disk/by-id/nvme-Other_970_S999"))
        self.enterContext(mock.patch.object(DISKS, "_row", return_value={"device": "nvme0n1", "kind": "NVMe", "system": False}))
        for body, said in (({"engine": "v2", "reviewed": other}, "^/dev/nvme0n1 has changed since you reviewed it"),
                           ({"engine": "v2"}, "^Reload the page and check /dev/nvme0n1 again")):
            with self.subTest(sent=sorted(body)), self.assertRaisesRegex(ValueError, said):
                DISKS.set_up({"node": "k3s", "device": "/dev/nvme0n1", "confirm": "/dev/nvme0n1", **body})
        self.assertEqual([], self.patched, "Longhorn was not changed")
        self.assertFalse(any("set -e" in s or "WIPED" in s for s in SETUP.hostrun.scripts), "the host was only looked at")

    def test_a_disk_with_no_hardware_id_is_not_erased_or_given_to_longhorn(self):
        # The same-size swap with empty IDs: what was reviewed and what is there now look alike.
        blank = seen(BYID="")
        self.enterContext(mock.patch.object(SETUP, "hostrun", Host(blank)))
        self.enterContext(mock.patch.object(DISKS, "_row", return_value={"device": "nvme0n1", "kind": "NVMe", "system": False}))
        for body in ({"engine": "v2"}, {"engine": "v1", "mode": "format"}):
            with self.subTest(**body), self.assertRaisesRegex(ValueError, "^/dev/nvme0n1 cannot be identified safely"):
                DISKS.set_up({"node": "k3s", "device": "/dev/nvme0n1", "confirm": "/dev/nvme0n1",
                              "reviewed": reviewed(blank), **body})
        self.assertEqual([], self.patched, "no disk was registered with Longhorn")
        self.assertFalse(any("set -e" in s or "WIPED" in s for s in SETUP.hostrun.scripts), "the host was only looked at")

    def test_a_v2_disk_whose_hardware_id_matches_is_given_to_longhorn_by_it(self):
        self.enterContext(mock.patch.object(DISKS, "_row", return_value={"device": "nvme0n1", "kind": "NVMe", "system": False}))
        DISKS.set_up({"node": "k3s", "device": "/dev/nvme0n1", "engine": "v2", "reviewed": reviewed(seen())})
        added = [d for body in self.patched for d in body["spec"]["disks"].values() if d]
        self.assertIn("/dev/disk/by-id/nvme-Samsung_990_S123", [d.get("path") for d in added])

    def test_a_new_v2_partition_on_the_system_disk_is_added_raw_and_tagged_os(self):
        made = {"path": "/dev/disk/by-partuuid/6f1c", "device": "/dev/sda4", "size_gb": 100, "engine": "v2"}
        with mock.patch.object(SETUP, "use_region", return_value=made) as use, \
             mock.patch.object(DISKS, "_row", return_value={"device": "sda", "kind": "SSD", "system": True}):
            result = DISKS.use_os_space({"node": "k3s", "source": "part:sda:209717248", "size_gb": 100,
                                         "engine": "v2", "confirm": "/dev/sda"})
        use.assert_called_once_with("k3s", "sda", 209717248, 100, "v2", "/dev/sda")
        added = self.patched[-1]["spec"]["disks"]
        disk = next(iter(added.values()))
        self.assertEqual(("/dev/disk/by-partuuid/6f1c", "block", ["os", "ssd"]), (disk["path"], disk["diskType"], disk["tags"]))
        self.assertIn("given to the V2 engine", result["detail"])

    def test_disks_are_tagged_by_kind_the_system_disk_os_as_well(self):
        # A machine whose only drive is the system one still has somewhere
        # for an SSD class; "os" lets a class leave it out.
        self.assertEqual(["os", "nvme", "ssd"], DISKS.kind_tags({"system": True, "kind": "NVMe"}))
        self.assertEqual(["os", "ssd"], DISKS.kind_tags({"system": True, "kind": "SSD"}))
        self.assertEqual(["nvme", "ssd"], DISKS.kind_tags({"system": False, "kind": "NVMe"}))
        self.assertEqual(["hdd"], DISKS.kind_tags({"system": False, "kind": "HDD"}))
        self.assertEqual([], DISKS.kind_tags({"system": False, "kind": ""}))

    def test_existing_disks_are_tagged_once_and_tags_someone_set_are_kept(self):
        rows = {"k3s": [{"device": "sda", "system": True, "kind": "SSD",
                         "longhorn": [{"id": "default", "tags": [], "ready": True}]},
                        {"device": "sdb", "system": False, "kind": "HDD",
                         "longhorn": [{"id": "big", "tags": ["media"], "ready": True}]},
                        {"device": "sdc", "system": False, "kind": "",
                         "longhorn": [{"id": "unknown", "tags": [], "ready": True}]}]}
        calls = []
        with mock.patch.object(DISKS, "inventory", return_value={"nodes": rows}), \
                mock.patch.object(DISKS, "set_disk_tags", lambda node, disk, tags: calls.append((node, disk, tags))):
            self.assertEqual([("k3s", "default", ["os", "ssd"])], DISKS.auto_tag())
            rows["k3s"][0]["longhorn"][0]["tags"] = []          # someone took the tag off
            self.assertEqual([], DISKS.auto_tag(), "once only")
            rows["k3s"][2]["kind"] = "SSD"                     # the probe has now said
            self.assertEqual([("k3s", "unknown", ["ssd"])], DISKS.auto_tag())

    def test_disks_tagged_by_an_earlier_release_are_brought_up_to_date_once(self):
        rows = {"k3s": [{"device": "nvme0n1", "system": True, "kind": "NVMe",
                         "longhorn": [{"id": "default", "tags": ["os"], "ready": True}]},
                        {"device": "nvme1n1", "system": False, "kind": "NVMe",
                         "longhorn": [{"id": "fast", "tags": ["ssd"], "ready": True}]},
                        {"device": "sdb", "system": False, "kind": "SSD",
                         "longhorn": [{"id": "mine", "tags": ["os", "media"], "ready": True}]}]}
        calls = []
        with mock.patch.object(DISKS, "inventory", return_value={"nodes": rows}),                 mock.patch.object(DISKS, "_tagged", return_value={"k3s/default", "k3s/fast", "k3s/mine"}),                 mock.patch.object(DISKS, "_note_tagged", lambda key: calls.append(key)),                 mock.patch.object(DISKS, "set_disk_tags", lambda node, disk, tags: None):
            self.assertEqual([("k3s", "default", ["os", "nvme", "ssd"]), ("k3s", "fast", ["nvme", "ssd"])], DISKS.auto_tag(),
                             "tags someone chose are left alone")
        self.assertEqual({"kinds:k3s/default", "kinds:k3s/fast"}, set(calls), "once each; the same under both rules needs nothing")

    def test_a_system_disk_of_unknown_kind_waits_rather_than_taking_os_alone(self):
        rows = {"k3s": [{"device": "sda", "system": True, "kind": "",
                         "longhorn": [{"id": "default", "tags": [], "ready": True}]}]}
        with mock.patch.object(DISKS, "inventory", return_value={"nodes": rows}),                 mock.patch.object(DISKS, "_tagged", return_value=set()),                 mock.patch.object(DISKS, "set_disk_tags", lambda *a: None):
            self.assertEqual([], DISKS.auto_tag())


if __name__ == "__main__":
    unittest.main()
