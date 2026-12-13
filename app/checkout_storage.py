import os
import re
from pathlib import Path


def unescape(value):
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)


def verify(root, ceiling):
    root = Path(root)
    if ceiling <= 0 or not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("checkout storage needs an absolute filesystem mount without symlinks")
    entries = []
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        fields, details = before.split(), after.split()
        if len(fields) < 6 or len(details) < 3:
            raise ValueError("checkout mount information is incomplete")
        filesystem = details[0]
        entries.append((fields[2], unescape(fields[3]), Path(unescape(fields[4])), filesystem, fields[5]))
    exact = [entry for entry in entries if entry[2] == root]
    if len(exact) != 1:
        raise ValueError("checkout storage must be a dedicated exact mount")
    device, source_root, _, filesystem, options = exact[0]
    if source_root != "/" or filesystem not in {"ext4", "xfs"} or "rw" not in options.split(","):
        raise ValueError("checkout storage must bind the root of a writable ext4 or xfs filesystem")
    if any(entry != exact[0] and (entry[0] == device or entry[2].is_relative_to(root)) for entry in entries):
        raise ValueError("checkout storage has a nested mount or shares a mounted filesystem")
    stat = root.stat()
    if device != f"{os.major(stat.st_dev)}:{os.minor(stat.st_dev)}" or os.major(stat.st_dev) == 0:
        raise ValueError("checkout storage is not the expected disk filesystem")
    capacity = os.statvfs(root)
    if capacity.f_blocks <= 0 or capacity.f_frsize <= 0 or capacity.f_blocks * capacity.f_frsize > ceiling:
        raise ValueError("checkout filesystem capacity exceeds CHECKOUT_CAPACITY_BYTES")
