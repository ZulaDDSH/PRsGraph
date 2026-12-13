#!/usr/bin/env python3
"""Builds the "terms" list of .pr-review/one-off.json from Fallout 4 game data (see docs/code-notes/pr-review.md)."""
import argparse
import collections
import json
import pathlib
import re
import struct
import sys
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import one_off_scan  # noqa: E402

QUESTS_AND_PLACES = {b"QUST", b"CELL", b"WRLD", b"LCTN"}
ITEMS = {b"WEAP", b"ARMO"}
WANTED = QUESTS_AND_PLACES | ITEMS | {b"NPC_"}
COMPRESSED, LOCALIZED, UNIQUE_NPC = 0x00040000, 0x80, 0x20
SHARED_NAME = 3
GENERIC = frozenset("""actor armor attack base bed body book boss box camp car cat center chair child city companion computer container
control corpse dead debug default desk diamond dog door dummy empty enemy entrance exit farm female friend game ghoul guard gun
house item key lab leader light location mail male man marker merchant mine none object office old park player power radio raider
robot room safe script settler shop site soldier station store synth system table target terminal test the town trader trap
unknown vault vendor water weapon woman workshop world bunker cave church common crafting dependency director factory follower
followers garage greenhouse handler hypothesis junkyard lane operations parking pilot pinned resident sewer shelter slim spare
split spot stash storage strike tutorial worker""".split())
NOT_NAMES = frozenset("""achievements arena bullet commonproperties debugrange fahrenheit father gene highrise markercell outoftime
reparent thefirststep virtuallocation brahmin deathclaw gunners minuteman mrhandy sentrybot""".split())
LOOKS_LIKE_A_UNIT = re.compile(r"(ms|min)\d+")


def subrecords(data):
    i, long = 0, None
    while i + 6 <= len(data):
        kind, size = data[i:i + 4], struct.unpack_from("<H", data, i + 4)[0]
        size, long = long if long is not None else size, None
        body = data[i + 6:i + 6 + size]
        i += 6 + size
        if kind == b"XXXX":
            long = struct.unpack("<I", body)[0]
        else:
            yield kind, body


def records(raw):
    """(type, subrecords) for every wanted record; a group header is stepped into, not skipped."""
    i = 0
    while i + 24 <= len(raw):
        kind = raw[i:i + 4]
        size, flags = struct.unpack_from("<II", raw, i + 4)
        if kind == b"GRUP":
            i += 24
            continue
        if kind in WANTED or kind == b"TES4":
            data = raw[i + 24:i + 24 + size]
            if flags & COMPRESSED:
                data = zlib.decompress(data[4:])
            yield kind, flags, dict(reversed(list(subrecords(data))))
        i += 24 + size


def from_archive(path, name):
    """The bytes of one file in a general BA2 archive, or None."""
    with open(path, "rb") as f:
        magic, version, kind, count, names_at = struct.unpack("<4sI4sIQ", f.read(24))
        if magic != b"BTDX" or kind != b"GNRL":
            return None
        f.seek({2: 32, 3: 36}.get(version, 24))
        rows = [struct.unpack("<I4sIIQIII", f.read(36)) for _ in range(count)]
        f.seek(names_at)
        for row in rows:
            entry = f.read(struct.unpack("<H", f.read(2))[0]).decode("utf-8", "replace")
            if entry.replace("\\", "/").lower() == name.lower():
                at = f.tell()
                f.seek(row[4])
                data = zlib.decompress(f.read(row[5])) if row[5] else f.read(row[6])
                f.seek(at)
                return data
    return None


def string_table(data_dir, plugin):
    name = f"Strings/{pathlib.Path(plugin).stem}_en.STRINGS"
    loose = data_dir / name
    raw = loose.read_bytes() if loose.is_file() else None
    for archive in sorted(data_dir.glob("*.ba2")):
        if raw is not None:
            break
        if "Textures" not in archive.name:
            raw = from_archive(archive, name)
    if raw is None:
        sys.exit(f"{name} was not found loose or in an archive under {data_dir}")
    count = struct.unpack_from("<I", raw)[0]
    start = 8 + count * 8
    table = {}
    for n in range(count):
        key, offset = struct.unpack_from("<II", raw, 8 + n * 8)
        table[key] = raw[start + offset:raw.index(b"\0", start + offset)].decode("utf-8", "replace")
    return table


def text(value):
    return value.split(b"\0")[0].decode("utf-8", "replace").strip()


def from_plugin(data_dir, plugin):
    """([editor IDs], [display names]) of quests, places, unique NPCs and unique items."""
    ids, names, table = [], [], None
    for kind, flags, sub in records((data_dir / plugin).read_bytes()):
        if kind == b"TES4":
            table = string_table(data_dir, plugin) if flags & LOCALIZED else None
            continue
        editor = text(sub.get(b"EDID", b""))
        if kind == b"NPC_" and not (len(sub.get(b"ACBS", b"")) >= 4 and struct.unpack_from("<I", sub[b"ACBS"])[0] & UNIQUE_NPC):
            continue
        if kind in ITEMS and "unique" not in editor.lower():
            continue
        full = sub.get(b"FULL", b"")
        name = table.get(struct.unpack("<I", full)[0], "") if table is not None and len(full) == 4 else text(full)
        ids.append(editor)
        names.append(name.strip())
    return ids, names


def usable(term):
    words = one_off_scan.parts(term)
    joined = "".join(words)
    if len(joined) < 4 or len(words) > 5 or not re.fullmatch(r"[A-Za-z0-9_ '.-]+", term):
        return False
    if joined in NOT_NAMES or LOOKS_LIKE_A_UNIT.fullmatch(joined):
        return False
    return not all(w in GENERIC or w.isdigit() for w in words)


def pick(ids, names):
    """The editor IDs and names specific enough to search for: a name many records share is a kind of thing, not one thing."""
    shared = collections.Counter(n.lower() for n in names if n)
    kept = {}
    for term in [i for i in ids if i] + [n for n in names if n and shared[n.lower()] <= SHARED_NAME]:
        if usable(term):
            kept.setdefault(term.lower(), term)
    return sorted(kept.values(), key=str.lower)


def drop_common(terms, code_dir, max_files):
    """(terms found in at most max_files product files of code_dir, the dropped ones with their file counts)."""
    index = one_off_scan.term_index(terms)
    files = collections.Counter()
    for path in code_dir.rglob("*"):
        rel = path.relative_to(code_dir).as_posix()
        if not path.is_file() or not one_off_scan.product(rel):
            continue
        found = set()
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            _, strings, bare = one_off_scan.split_line(line, rel)
            for token in one_off_scan.WORD_RE.findall(bare) + strings:
                found.update(one_off_scan.terms_in(token, index))
        files.update(found)
    return [t for t in terms if files[t] <= max_files], {t: n for t, n in files.items() if n > max_files}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("data", type=pathlib.Path, help="the game's Data folder")
    ap.add_argument("out", type=pathlib.Path, help="the one-off.json to write; its allowIds and skipPaths are kept")
    ap.add_argument("--plugin", action="append", help="plugin file to read (default Fallout4.esm); repeat for more")
    ap.add_argument("--code", type=pathlib.Path, help="a checkout of the reviewed repository: words it already uses widely are left out")
    ap.add_argument("--max-files", type=int, default=5, help="with --code, the most files a word may appear in (default 5)")
    ap.add_argument("--keep", action="append", default=[], help="a word to list whatever the other rules say")
    args = ap.parse_args()
    ids, names = [], []
    for plugin in args.plugin or ["Fallout4.esm"]:
        more_ids, more_names = from_plugin(args.data, plugin)
        ids += more_ids
        names += more_names
    terms = pick(ids, names)
    if args.code:
        terms, common = drop_common(terms, args.code, args.max_files)
        top = ", ".join(f"{t} ({n})" for t, n in sorted(common.items(), key=lambda x: -x[1])[:40])
        print(f"left out {len(common)} words the code uses widely: {top}", file=sys.stderr)
    terms = sorted(set(terms) | set(args.keep), key=str.lower)
    config = json.loads(args.out.read_text(encoding="utf-8")) if args.out.is_file() else {}
    config = {"terms": terms, "allowIds": config.get("allowIds", []), "skipPaths": config.get("skipPaths", [])}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(config, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {len(terms)} words to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
