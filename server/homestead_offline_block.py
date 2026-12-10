"""Linux-only host helper for one Longhorn V1 base snapshot. Run by Homestead."""
import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import struct
import sys
from pathlib import Path

BLOCK = 4096
WINDOW = 512


def require(condition, message):
    if not condition:
        raise ValueError(message)


def crc32c(seed, data):
    for byte in data:
        seed ^= byte
        for _ in range(8):
            seed = (seed >> 1) ^ (0x82f63b78 if seed & 1 else 0)
    return seed


def free_in_view(read, block, size):
    """Verify ext4 metadata checksums before trusting this view's allocation bit."""
    def u16(buf, offset):
        return struct.unpack_from("<H", buf, offset)[0]

    def u32(buf, offset):
        return struct.unpack_from("<I", buf, offset)[0]

    sb = read(0)[1024:2048]
    require(u16(sb, 56) == 0xef53 and u32(sb, 24) == 2 and
            crc32c(0xffffffff, sb[:1020]) == u32(sb, 1020), "Cannot verify a 4 KiB ext4 superblock.")
    inc, ro = u32(sb, 96), u32(sb, 100)
    # Limit the allocation proof to understood on-disk layouts (including flex_bg and csum_seed).
    require(inc & 0x80 and not inc & ~0x22c2 and ro & 0x400 and not ro & ~0x247b
            and not u32(sb, 92) & ~0x123c
            and u16(sb, 58) == 1 and not u32(sb, 232) and sb[373] == 1,
            "This filesystem view needs journal recovery or uses an unsupported ext4 layout.")
    total = u32(sb, 4) | (u32(sb, 336) << 32)
    per_group = u32(sb, 32)
    require(0 <= block < total <= size // BLOCK and u32(sb, 20) == 0 and
            0 < per_group <= BLOCK * 8 and per_group % 8 == 0 and
            u32(sb, 36) == per_group and u16(sb, 254) == 64, "Unsupported ext4 group geometry.")
    group, bit = divmod(block, per_group)
    table_block, offset = divmod(group * 64, BLOCK)
    desc = read(1 + table_block)[offset:offset + 64]
    seed = u32(sb, 624) if inc & 0x2000 else crc32c(0xffffffff, sb[104:120])
    crc = crc32c(seed, struct.pack("<I", group) + desc[:30] + bytes(2) + desc[32:])
    require(crc & 0xffff == u16(desc, 30) and not u16(desc, 18) & 2, "Cannot verify the ext4 block group.")
    bitmap_block = u32(desc, 0) | (u32(desc, 32) << 32)
    require(0 < bitmap_block < total, "Invalid ext4 bitmap location.")
    bits = read(bitmap_block)
    checksum = u16(desc, 24) | (u16(desc, 56) << 16)
    require(crc32c(seed, bits[:per_group // 8]) == checksum, "The ext4 allocation bitmap checksum failed.")
    require(not bits[bit // 8] & (1 << (bit % 8)), "The block is allocated in a filesystem view.")


def host_directory(config):
    require(os.geteuid() == 0, "Host inspection requires root to verify the replica.")
    disk = Path(config["disk"])
    root = disk / "replicas" / config["directory"]
    require(root.is_absolute() and root.resolve(strict=True) == root and root.parent.parent == disk
            and root.parent.name == "replicas" and disk != Path("/"), "Unexpected replica directory.")
    for parent in (root, *root.parents):
        owner = parent.stat()
        require(owner.st_uid == 0 and not owner.st_mode & 0o022, "Replica path is writable by another user.")
    marker = disk / "longhorn-disk.cfg"
    require(marker.resolve(strict=True) == marker and marker.is_file() and marker.stat().st_size <= 65536,
            "Cannot verify Longhorn's disk marker.")
    require(json.loads(marker.read_bytes())["diskUUID"] == config["disk_id"],
            "The host disk identity changed.")
    require(os.stat(root).st_dev == os.stat(disk).st_dev, "Replica is on a different filesystem.")
    dev = os.stat(root).st_dev
    major_minor = f"{os.major(dev)}:{os.minor(dev)}"
    filesystems = {line.partition(" - ")[2].split()[0] for line in Path("/proc/self/mountinfo").read_text().splitlines()
                   if line.split()[2] == major_minor}
    require(filesystems == {"ext4"}, "Sector mapping requires a whole disk with an ext4 host filesystem.")
    device = Path("/sys/dev/block") / major_minor
    require(device.resolve(strict=True).name == config["device"] and not (device / "partition").exists()
            and not any((device / "slaves").iterdir()), "The reported sector must belong to this whole unstacked host disk.")
    return root, dev


def run(config, approved=None):
    import fcntl
    import mmap
    import signal

    root, dev = host_directory(config)
    base, block, sector = config["snapshot"], config["block"], config["sector"]
    require(re.fullmatch(r"volume-snap-[A-Za-z0-9_-]+\.img", base) and type(block) is int and block >= 0
            and type(sector) is int and sector >= 0, "Invalid snapshot, block or physical sector.")

    def interrupted(*_):
        raise ValueError("Another process requested access to the replica. Check its state.")

    signal.signal(signal.SIGIO, interrupted)
    with contextlib.ExitStack() as stack:
        buf = stack.enter_context(mmap.mmap(-1, BLOCK))
        files, parents, ids = {}, {}, {}
        def inventory():
            result = {}
            for path in root.iterdir():
                require(path.name in ("volume.meta", "revision.counter") or
                        re.fullmatch(r"volume-(?:head-\d+|snap-[A-Za-z0-9_-]+)\.img(?:\.meta)?", path.name),
                        "Unrecognized replica files or recorded snapshot checksums require manual review.")
                st = path.lstat()
                require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid() and not st.st_mode & 0o022,
                        "The replica contains an unexpected file.")
                if path.name.endswith(".meta"):
                    require(st.st_size <= 65536, "Unexpected replica metadata size.")
                result[path.name] = [st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns]
            return result

        before = inventory()
        meta = json.loads((root / "volume.meta").read_bytes())
        size = meta.get("Size")
        require(type(size) is int and size == config["size"] and type(meta.get("SectorSize")) is int and meta["SectorSize"] in (512, BLOCK)
                and isinstance(meta.get("Head"), str) and re.fullmatch(r"volume-head-\d+\.img", meta["Head"])
                and meta.get("Dirty") is False and meta.get("Rebuilding") is False and meta.get("Error") == ""
                and meta.get("Encrypted", False) is False and meta.get("BackingFilePath") == ""
                and meta.get("BackingFileName", "") == "", "Unsupported or unclean replica metadata.")
        for name in sorted(n for n in before if n.endswith(".img")):
            mode = os.O_RDWR | os.O_DSYNC if approved and name == base else os.O_RDONLY
            fd = os.open(root / name, mode | os.O_DIRECT | os.O_NOFOLLOW)
            stack.callback(os.close, fd)
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK if approved and name == base else fcntl.F_RDLCK)
            st = os.fstat(fd)
            require([st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns] == before[name]
                    and st.st_size == size and st.st_dev == dev, "Replica image identity changed.")
            files[name] = fd
            ids[name] = [st.st_ino, st.st_ctime_ns]
            parent = json.loads((root / (name + ".meta")).read_bytes()).get("Parent")
            require(isinstance(parent, str) and (parent == "" or re.fullmatch(r"volume-snap-[A-Za-z0-9_-]+\.img", parent)),
                    "Invalid parent in snapshot metadata.")
            parents[name] = parent
        require({n for n in before if n.endswith(".img.meta")} == {n + ".meta" for n in files},
                "Snapshot metadata and images do not match.")
        require(meta["Head"] in parents and meta.get("Parent") == parents[meta["Head"]],
                "Volume metadata disagrees with the current head parent.")
        chain = []
        at = meta["Head"]
        while at:
            require(at in files and at not in chain, "Incomplete or cyclic snapshot chain.")
            chain.append(at)
            at = parents[at]
        require(set(chain) == set(files) and chain[-1] == base, "Repair requires one linear chain and its base snapshot.")
        fd = files[base]
        pos = block * BLOCK
        start = block // WINDOW * WINDOW
        require((start + WINDOW) * BLOCK <= size, "Verification range is outside the volume.")
        def physical_block(handle, offset):
            # A sparse hole inherits the parent. Unwritten, encoded or shared
            # extents cannot be treated as holes when reconstructing a view.
            extent = bytearray(struct.pack("=QQIIII", offset, BLOCK, 0, 0, 1, 0) + bytes(56))
            fcntl.ioctl(handle, 0xc020660b, extent, True)
            if not struct.unpack_from("=I", extent, 20)[0]:
                return None
            logical, physical, length = struct.unpack_from("=QQQ", extent, 32)
            flags = struct.unpack_from("=I", extent, 72)[0]
            require(logical <= offset and offset + BLOCK <= logical + length and not flags & ~1,
                    "Partial, shared or unsupported extent in a snapshot view.")
            return physical + offset - logical

        physical = physical_block(fd, pos)
        require(physical is not None and physical <= sector * 512 < physical + BLOCK,
                "The kernel sector does not map to this allocated snapshot block.")

        def read(handle, index):
            require(os.preadv(handle, [buf], index * BLOCK) == BLOCK, "Short direct read.")
            return buf[:]

        for depth in range(len(chain)):
            def view(index):
                offset = index * BLOCK
                for layer in chain[depth:]:
                    handle = files[layer]
                    if physical_block(handle, offset) is not None:
                        return read(handle, index)
                return bytes(BLOCK)
            free_in_view(view, block, size)

        def digest(substitute, written=False):
            h = hashlib.sha256()
            for index in range(start, start + WINDOW):
                try:
                    data = bytes(BLOCK) if substitute and index == block else read(fd, index)
                except OSError as error:
                    if error.errno != errno.EIO:
                        raise
                    outcome = "The write was issued. Its checksum is unverified." if written else "No block was written."
                    raise ValueError(f"Cannot verify the 2 MiB range. Read error at 4 KiB block {index}. {outcome}") from error
                h.update(data)
            return h.hexdigest()

        try:
            read(fd, block)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
        else:
            require(not approved, "The block became readable. Inspect again before any further action.")
            return {"readable": True, "checksum": digest(False), "views": len(chain)}
        expected = digest(True)
        proof = {"files": ids, "checksum": expected, "views": len(chain), "inventory": before}
        fingerprint = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
        require(inventory() == before, "The snapshot files changed during inspection.")
        if approved:
            require(approved == fingerprint and fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_WRLCK,
                    "The inspected files or their contents changed. Review again.")
            buf[:] = bytes(BLOCK)
            require(os.pwritev(fd, [buf], pos) == BLOCK, "Short write. Inspect the original before any retry.")
            os.fsync(fd)
            require(read(fd, block) == bytes(BLOCK) and digest(False, written=True) == expected,
                    "The write was issued but its readback failed. Inspect the original.")
        return {"readable": bool(approved), "fingerprint": fingerprint, "checksum": expected, "views": len(chain)}


if __name__ == "__main__":
    try:
        request = json.loads(sys.argv[1])
        print(json.dumps(run(request["config"], request.get("approved"))))
    except Exception as failure:
        sys.exit(str(failure))
