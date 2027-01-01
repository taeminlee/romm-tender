"""Fork addition (0.33.2-msu50): PS2 saves between a PCSX2 folder card and a memory card image.

Standalone PCSX2 can keep a *folder* memory card, which is what :mod:`fork_pcsx2_saves` syncs. Its
RetroArch core (LRPS2, ``pcsx2_libretro``) has no folder card code (``FileMcd_EmuOpen`` makes every
slot a file): it only opens the raw card image ``Mcd001.ps2``. So a game saved in one is not seen by
the other. This module reads and writes both forms and keeps one game's saves the same in both.

**Card image** (raw, with ECC): pages of 512 bytes plus 16 spare bytes, two pages per cluster.
Superblock in page 0; ``ifc_list`` → indirect FAT → FAT (one u32 per data cluster, relative to
``alloc_offset``; bit 31 = allocated, ``0xFFFFFFFF`` = last); directories are files of 512-byte
entries. **Folder card**: one host directory per save with ``_pcsx2_index`` (order and times),
``_pcsx2_meta/<file>`` and ``_pcsx2_meta_directory`` (the raw entry, only when it is not the
default). Both as in PCSX2 v2.6.3 ``MemoryCardFolder.cpp`` / ``MemoryCardFile.cpp``.

A card image is never patched in place. The whole image is rebuilt with every other game's saves
carried over, read back and compared, backed up, then swapped in with a rename. A card that does
not read cleanly is left alone and reported.

:func:`reconcile` decides the direction from the contents both sides had after the last run. Times
are only used when both sides changed: the two emulators set the console clock the same way
(GMT+9), so their save times can be compared. The side that is replaced is backed up first.

Pure standard library, Python 3.11+.
"""

from __future__ import annotations

import calendar
import functools
import gzip
import hashlib
import itertools
import json
import os
import re
import shutil
import struct
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

PAGE = 512
SPARE = 16
RAW_PAGE = PAGE + SPARE
CLUSTER = 1024
BLOCK_PAGES = 16
CARD_CLUSTERS = 8192  # 8 MB, the only size the core creates
MAGIC = b"Sony PS2 Memory Card Format "

ALLOCATED = 0x80000000
CHAIN_END = 0xFFFFFFFF
FREE = 0x7FFFFFFF

MODE_FILE = 0x0010
MODE_DIR = 0x0020
MODE_USED = 0x8000
DEFAULT_DIR_MODE = 0x8427
DEFAULT_FILE_MODE = 0x8497
ROOT_PARENT_MODE = 0xA426

LIBRETRO_CORE = "pcsx2_libretro"
SUPERBLOCK = "_pcsx2_superblock"
INDEX = "_pcsx2_index"
META_DIR = "_pcsx2_meta"
META_SELF = "_pcsx2_meta_directory"
_TMP = "_pcsx2_tender_tmp"  # PCSX2 skips every name that starts with _pcsx2_
KEEP_BACKUPS = 10
MAX_DEPTH = 8


class CardError(Exception):
    """The card cannot be read or written safely; nothing was changed."""


class CardFull(CardError):
    pass


class Node:
    """One file or directory of a card. ``entry`` is the raw 512-byte directory entry."""

    __slots__ = ("children", "data", "entry")

    def __init__(self, entry: bytes, data: bytes = b"", children: list[Node] | None = None) -> None:
        self.entry = entry
        self.data = data
        self.children = children

    @property
    def is_dir(self) -> bool:
        return self.children is not None

    @property
    def mode(self) -> int:
        return struct.unpack_from("<I", self.entry, 0)[0]

    @property
    def attr(self) -> int:
        return struct.unpack_from("<I", self.entry, 32)[0]

    @property
    def name(self) -> bytes:
        return self.entry[64:96].split(b"\0", 1)[0]

    @property
    def created(self) -> int:
        return _tod_to_time(self.entry[8:16])

    @property
    def modified(self) -> int:
        return _tod_to_time(self.entry[24:32])


def _tod_to_time(raw: bytes) -> int:
    _, sec, minute, hour, day, month, year = struct.unpack("<6BH", raw)
    return calendar.timegm((max(year, 1970), max(month, 1), max(day, 1), hour, minute, sec))


def _time_to_tod(t: int) -> bytes:
    g = time.gmtime(max(0, int(t)))
    return struct.pack("<6BH", 0, g.tm_sec, g.tm_min, g.tm_hour, g.tm_mday, g.tm_mon, g.tm_year)


def make_entry(name: bytes, mode: int, created: int, modified: int) -> bytes:
    if not name or len(name) > 31:
        raise CardError(f"bad name on card: {name!r}")
    head = struct.pack("<II8sII8sI", mode, 0, _time_to_tod(created), 0, 0, _time_to_tod(modified), 0)
    return (head.ljust(64, b"\0") + name).ljust(PAGE, b"\0")


# ---------------------------------------------------------------------------------- ECC


def _ecc_table() -> list[int]:
    # Per byte value: the column parity (bits 0-2, 4-6) and, in bit 7, the byte's parity.
    masks = (0x87, 0x96, 0xA5, 0xB4, 0xC3, 0xD2, 0xE1, 0xF0)
    out = []
    for b in range(256):
        v = 0
        for i, m in enumerate(masks):
            if b >> i & 1:
                v ^= m
        out.append(v)
    return out


_ECC = _ecc_table()


@functools.lru_cache(maxsize=16384)
def _spare(page: bytes) -> bytes:
    """The 16 spare bytes of a written page: 3 ECC bytes per 128 bytes, then zeros."""
    out = bytearray()
    for base in range(0, PAGE, 128):
        col = lines = 0
        ones = 0
        for i, b in enumerate(page[base : base + 128]):
            c = _ECC[b]
            col ^= c
            if c & 0x80:
                lines ^= i
                ones ^= 0x7F
        out.append(~col & 0x77)
        out.append(~(lines ^ ones) & 0x7F)
        out.append(~lines & 0x7F)
    return bytes(out) + b"\0\0\0\0"


# ---------------------------------------------------------------------------------- card image


class _Geometry:
    def __init__(self, superblock: bytes) -> None:
        if superblock[:28] != MAGIC:
            raise CardError("not a formatted PS2 memory card")
        page_len, per_cluster, per_block = struct.unpack_from("<HHH", superblock, 0x28)
        if (page_len, per_cluster, per_block) != (PAGE, 2, BLOCK_PAGES):
            raise CardError("unsupported card geometry")
        self.clusters, self.alloc_offset, self.alloc_end, self.root = struct.unpack_from("<4I", superblock, 0x30)
        self.ifc = struct.unpack_from("<32I", superblock, 0x50)
        if not 0 < self.alloc_offset < self.clusters <= 0x80000:
            raise CardError("bad superblock")
        self.usable = min(self.alloc_end, self.clusters - self.alloc_offset)
        if not 0 <= self.root < self.usable:
            raise CardError("bad superblock")
        limit = struct.unpack_from("<I", superblock, 0x170)[0]
        self.allocatable = limit if 0 < limit <= self.usable else self.usable


def default_superblock() -> bytes:
    """The superblock block of a freshly formatted 8 MB card (8192 bytes, no spare areas)."""
    head = bytearray(b"\xff" * PAGE)
    head[:0x154] = b"\0" * 0x154
    head[:28] = MAGIC
    head[0x1C:0x23] = b"1.2.0.0"
    struct.pack_into("<HHHH", head, 0x28, PAGE, 2, BLOCK_PAGES, 0xFF00)
    struct.pack_into("<6I", head, 0x30, CARD_CLUSTERS, 41, 8135, 0, 1023, 1022)
    struct.pack_into("<I", head, 0x50, 8)
    head[0xD0:0x150] = b"\xff" * 128
    head[0x150:0x152] = b"\x02\x2b"
    # As the PS2 BIOS formats it: cluster size, FAT entries per cluster, clusters per block,
    # card form, and the number of clusters it lets games allocate.
    struct.pack_into("<12I", head, 0x154, CLUSTER, 256, 8, CHAIN_END, 0, 0, 0, 8001, 0, 0, CHAIN_END, 0)
    return bytes(head).ljust(PAGE * BLOCK_PAGES, b"\xff")


class CardImage:
    """The saves of a raw card image (``roots``: the root directory's entries)."""

    def __init__(self, superblock: bytes, roots: list[Node], root_self: bytes, root_parent: bytes) -> None:
        self.superblock = superblock
        self.roots = roots
        self.root_self = root_self
        self.root_parent = root_parent

    @classmethod
    def blank(cls, superblock: bytes | None = None) -> CardImage:
        now = int(time.time()) + 9 * 3600
        return cls(
            superblock or default_superblock(),
            [],
            make_entry(b".", DEFAULT_DIR_MODE, now, now),
            make_entry(b"..", ROOT_PARENT_MODE, now, now),
        )

    @classmethod
    def parse(cls, raw: bytes) -> CardImage | None:
        """``None`` for a card that was never formatted (what the core creates on first use)."""
        if len(raw) < RAW_PAGE * BLOCK_PAGES or len(raw) % (RAW_PAGE * 2):
            raise CardError(f"not a raw memory card image ({len(raw)} bytes)")
        if raw[:28] != MAGIC:
            if raw.count(b"\xff") >= len(raw) - 16:  # the core may leave its checksum in it
                return None
            raise CardError("not a formatted PS2 memory card")

        def page(n: int) -> bytes:
            return raw[n * RAW_PAGE : n * RAW_PAGE + PAGE]

        def cluster(n: int) -> bytes:
            return page(2 * n) + page(2 * n + 1)

        superblock = b"".join(page(i) for i in range(BLOCK_PAGES))
        geo = _Geometry(superblock)
        if geo.clusters * 2 * RAW_PAGE != len(raw):
            raise CardError("card size does not match its superblock")

        fat: list[int] = []
        for ifc in geo.ifc:
            if len(fat) >= geo.usable:
                break
            if not 0 < ifc < geo.clusters:
                raise CardError("bad indirect FAT")
            for fc in struct.unpack("<256I", cluster(ifc)):
                if len(fat) >= geo.usable:
                    break
                if not 0 < fc < geo.clusters:
                    raise CardError("bad indirect FAT")
                fat.extend(struct.unpack("<256I", cluster(fc)))
        if len(fat) < geo.usable:
            raise CardError("FAT is too short")

        seen: set[int] = set()

        def chain(first: int, count: int) -> Iterator[int]:
            cur = first
            for i in range(count):
                if not 0 <= cur < geo.usable or cur in seen:
                    raise CardError("broken cluster chain")
                seen.add(cur)
                yield cur
                nxt = fat[cur]
                if nxt == CHAIN_END:
                    if i + 1 != count:
                        raise CardError("cluster chain is too short")
                    return
                if not nxt & ALLOCATED:
                    raise CardError("cluster chain runs into free space")
                cur = nxt & ~ALLOCATED

        def content(first: int, length: int) -> bytes:
            n = (length + CLUSTER - 1) // CLUSTER
            if n > geo.usable:
                raise CardError("entry is larger than the card")
            return b"".join(cluster(geo.alloc_offset + c) for c in chain(first, n))[:length]

        def entries(first: int, count: int, depth: int) -> tuple[bytes, bytes, list[Node]]:
            if depth > MAX_DEPTH or count < 2:
                raise CardError("bad directory")
            data = content(first, count * PAGE)
            raws = [data[i : i + PAGE] for i in range(0, len(data), PAGE)]
            out: list[Node] = []
            for e in raws[2:]:
                mode, length = struct.unpack_from("<II", e, 0)
                if mode == 0xFFFFFFFF or not mode & MODE_USED:
                    continue
                start = struct.unpack_from("<I", e, 16)[0]
                if mode & MODE_DIR:
                    out.append(Node(e, children=entries(start, length, depth + 1)[2]))
                elif mode & MODE_FILE:
                    out.append(Node(e, data=content(start, length) if length else b""))
                else:
                    raise CardError("entry is neither a file nor a directory")
            return raws[0], raws[1], out

        root_len = struct.unpack_from("<I", cluster(geo.alloc_offset + geo.root), 4)[0]
        dot, dotdot, roots = entries(geo.root, root_len, 0)
        return cls(superblock, roots, dot, dotdot)

    def build(self) -> bytes:
        geo = _Geometry(self.superblock)
        pages: dict[int, bytes] = {i: self.superblock[i * PAGE : (i + 1) * PAGE] for i in range(BLOCK_PAGES)}
        fat = [FREE] * geo.usable
        free = iter(c for c in range(geo.allocatable) if c != geo.root)

        def put_cluster(n: int, data: bytes) -> None:
            pages[2 * n] = data[:PAGE]
            pages[2 * n + 1] = data[PAGE:]

        def allocate(count: int, first: int | None = None) -> list[int]:
            got = [] if first is None else [first]
            got += itertools.islice(free, count - len(got))
            if len(got) < count:
                raise CardFull("the memory card is full")
            for a, b in itertools.pairwise(got):
                fat[a] = b | ALLOCATED
            fat[got[-1]] = CHAIN_END
            return got

        def write(where: list[int], data: bytes) -> None:
            data = data.ljust(len(where) * CLUSTER, b"\0")
            for i, c in enumerate(where):
                put_cluster(geo.alloc_offset + c, data[i * CLUSTER : (i + 1) * CLUSTER])

        def directory(nodes: list[Node], dot: bytes, dotdot: bytes, first: int | None) -> tuple[int, int]:
            count = len(nodes) + 2
            need = (count + 1) // 2
            where = allocate(need, first)
            out = [dot, dotdot]
            for i, n in enumerate(nodes):
                if n.children is not None:
                    sub_dot = _located(make_entry(b".", DEFAULT_DIR_MODE, n.created, n.modified), 0, where[0], i + 2)
                    sub_up = make_entry(b"..", DEFAULT_DIR_MODE, n.created, n.modified)
                    start, length = directory(n.children, sub_dot, sub_up, None)
                elif n.data:
                    clusters = allocate((len(n.data) + CLUSTER - 1) // CLUSTER)
                    write(clusters, n.data)
                    start, length = clusters[0], len(n.data)
                else:
                    start, length = CHAIN_END, 0
                out.append(_located(n.entry, length, start, 0))
            write(where, b"".join(out))
            return where[0], count

        root_dot = _located(self.root_self, len(self.roots) + 2, 0, 0)
        directory(self.roots, root_dot, self.root_parent, geo.root)

        raw_fat = struct.pack(f"<{len(fat)}I", *fat)
        fat_clusters = [raw_fat[i : i + CLUSTER].ljust(CLUSTER, b"\xff") for i in range(0, len(raw_fat), CLUSTER)]
        # The FAT sits directly before the data; its clusters are listed by the indirect FAT.
        start = geo.alloc_offset - len(range(0, geo.clusters, 256))
        listed = b""
        for i, data in enumerate(fat_clusters):
            put_cluster(start + i, data)
            listed += struct.pack("<I", start + i)
        for i in range(0, len(listed), CLUSTER):
            if start <= geo.ifc[i // CLUSTER] or geo.ifc[i // CLUSTER] < BLOCK_PAGES // 2:
                raise CardError("unsupported card layout")
            put_cluster(geo.ifc[i // CLUSTER], listed[i : i + CLUSTER].ljust(CLUSTER, b"\xff"))

        out = bytearray(b"\xff" * (geo.clusters * 2 * RAW_PAGE))
        for n, data in pages.items():
            # The unused rest of the superblock's block stays erased, spare areas included.
            if n >= BLOCK_PAGES or data.count(b"\xff") != PAGE:
                out[n * RAW_PAGE : (n + 1) * RAW_PAGE] = data + _spare(data)
        return bytes(out)


def _located(entry: bytes, length: int, cluster: int, parent_index: int) -> bytes:
    return entry[:4] + struct.pack("<I", length) + entry[8:16] + struct.pack("<II", cluster, parent_index) + entry[24:]


# ---------------------------------------------------------------------------------- folder card

_ILLEGAL = bytes.maketrans(b'\\%:|"<>', b"_______")


def clean_name(name: bytes) -> bytes:
    """``FileAccessHelper::CleanMemcardFilename``: the host name of a card entry."""
    out = name.translate(_ILLEGAL)
    stripped = out.rstrip(b" .")
    return stripped + b"_" * (len(out) - len(stripped))


def _host_name(name: bytes) -> str:
    host = clean_name(name)
    if not host or b"/" in host or host.startswith(b"_pcsx2_"):
        raise CardError(f"name cannot be stored in a folder card: {name!r}")
    return os.fsdecode(host)


_KEY = r"""("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s,{}'"][^,{}\n]*?)"""
_FLOW_RE = re.compile(_KEY + r"\s*:\s*\{([^{}]*)\}")
_BLOCK_RE = re.compile(r"^" + _KEY + r"\s*:[ \t]*\n((?:[ \t]+\w+\s*:.*(?:\n|$))+)", re.M)


def parse_index(raw: bytes) -> dict[bytes, dict[str, int]]:
    """``_pcsx2_index`` as PCSX2 writes it (one-line YAML; block style from other versions)."""
    text = raw.decode("utf-8", "surrogateescape")
    out: dict[bytes, dict[str, int]] = {}
    for key, body in _FLOW_RE.findall(text) or _BLOCK_RE.findall(text):
        if key[0] == "'":
            key = key[1:-1].replace("''", "'")
        elif key[0] == '"':
            key = re.sub(r"\\(.)", r"\1", key[1:-1])
        vals = {k: int(v) for k, v in re.findall(r"(\w+)\s*:\s*(-?\d+)", body)}
        out[key.rstrip("\0").encode("utf-8", "surrogateescape")] = vals
    return out


def _index_key(name: bytes) -> bytes:
    if re.fullmatch(rb"[A-Za-z0-9_][A-Za-z0-9_.+ -]*", name) and not name.endswith(b" "):
        return name
    return b"'" + name.replace(b"'", b"''") + b"'"


def _read_file(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _load_entry(meta: str, name: bytes, mode: int, created: int, modified: int) -> bytes:
    raw = _read_file(meta)
    if raw is not None and len(raw) >= 0x60:
        return raw[:PAGE].ljust(PAGE, b"\0")
    return make_entry(name, mode, created, modified)


def read_folder_save(path: str, depth: int = 0) -> Node:
    """One save directory of a folder card, the way ``FolderMemoryCard::AddFolder`` loads it."""
    if depth > MAX_DEPTH:
        raise CardError("folders are nested too deeply")
    index = parse_index(_read_file(os.path.join(path, INDEX)) or b"")
    st = os.stat(path)
    mine = index.get(b"$ROOT") or index.get(b"%ROOT") or {}
    dirs: list[Node] = []
    files: list[tuple[int, Node]] = []
    legacy = -1
    for host in sorted(os.listdir(path)):
        if host.startswith("_pcsx2_"):
            continue
        p = os.path.join(path, host)
        if os.path.islink(p):
            continue
        if os.path.isdir(p):
            dirs.append(read_folder_save(p, depth + 1))
            continue
        name = os.fsencode(host)
        info = index.get(name, {})
        fst = os.stat(p)
        with open(p, "rb") as f:
            data = f.read()
        entry = _load_entry(
            os.path.join(path, META_DIR, host),
            name,
            DEFAULT_FILE_MODE,
            info.get("timeCreated", int(fst.st_mtime)),
            info.get("timeModified", int(fst.st_mtime)),
        )
        files.append((info.get("order", legacy), Node(entry, data=data)))
        legacy -= 1
    entry = _load_entry(
        os.path.join(path, META_SELF),
        os.fsencode(os.path.basename(path)),
        DEFAULT_DIR_MODE,
        mine.get("timeCreated", int(st.st_mtime)),
        mine.get("timeModified", int(st.st_mtime)),
    )
    return Node(entry, children=dirs + [n for _, n in sorted(files, key=lambda t: t[0])])


def write_folder_save(parent: str, node: Node) -> None:
    """Write a save directory below ``parent``; the caller made sure the name is free."""
    base = os.path.join(parent, _host_name(node.name))
    os.makedirs(base)
    if clean_name(node.name) != node.name or node.mode != DEFAULT_DIR_MODE or node.attr:
        with open(os.path.join(base, META_SELF), "wb") as f:
            f.write(node.entry)
    items = [b"$ROOT: {timeCreated: %d,timeModified: %d}" % (node.created, node.modified)]
    order = 0
    for child in node.children or []:
        if child.is_dir:
            write_folder_save(base, child)
            continue
        order += 1
        host = _host_name(child.name)
        p = os.path.join(base, host)
        with open(p, "xb") as f:
            f.write(child.data)
        if clean_name(child.name) != child.name or child.mode != DEFAULT_FILE_MODE or child.attr:
            os.makedirs(os.path.join(base, META_DIR), exist_ok=True)
            with open(os.path.join(base, META_DIR, host), "wb") as f:
                f.write(child.entry)
        items.append(
            b"%s: {order: %d,timeCreated: %d,timeModified: %d}"
            % (_index_key(clean_name(child.name)), order, child.created, child.modified)
        )
    with open(os.path.join(base, INDEX), "wb") as f:
        f.write(b"{" + b",".join(items) + b"}\n")


# ---------------------------------------------------------------------------------- one game


def _mine(serial: str, name: bytes) -> bool:
    return serial.encode() in name and not name.startswith(b"_pcsx2")


def folder_saves(card: str, serial: str) -> list[Node]:
    out = []
    for host in sorted(os.listdir(card)) if os.path.isdir(card) else []:
        p = os.path.join(card, host)
        if _mine(serial, os.fsencode(host)) and os.path.isdir(p) and not os.path.islink(p):
            out.append(read_folder_save(p))
    return out


def _walk(nodes: list[Node], prefix: bytes = b"") -> Iterator[tuple[bytes, bytes]]:
    for n in nodes:
        path = prefix + b"/" + n.name
        if n.children is not None:
            yield path + b"/", b""
            yield from _walk(n.children, path)
        else:
            yield path, n.data


def digest(nodes: list[Node]) -> str | None:
    """Names and contents, whatever the order and the times; ``None`` for no save."""
    if not nodes:
        return None
    h = hashlib.sha256()
    for path, data in sorted(_walk(nodes)):
        h.update(struct.pack("<II", len(path), len(data)) + path + data)
    return h.hexdigest()


def newest(nodes: list[Node]) -> int:
    return max((max(n.modified, newest(n.children or [])) for n in nodes), default=0)


def _formatted(card: str) -> bool:
    raw = _read_file(os.path.join(card, SUPERBLOCK)) or b""
    return len(raw) > 0x16 and raw[0x16] == 0x6F


def replace_in_folder(card: str, serial: str, nodes: list[Node]) -> None:
    tmp = os.path.join(card, _TMP)
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    try:
        for n in nodes:
            write_folder_save(tmp, n)
        if digest(folder_saves(tmp, serial)) != digest(nodes):
            raise CardError("the folder card copy does not match")
        if not _formatted(card):
            with open(os.path.join(card, SUPERBLOCK), "wb") as f:
                f.write(default_superblock())
        for host in os.listdir(card):
            p = os.path.join(card, host)
            if _mine(serial, os.fsencode(host)) and os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
        for host in os.listdir(tmp):
            os.rename(os.path.join(tmp, host), os.path.join(card, host))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_card(path: str) -> CardImage | None:
    """The card image at ``path``; ``None`` when there is none yet or it was never formatted."""
    try:
        with open(path, "rb") as f:
            raw = f.read(64 << 20)
    except FileNotFoundError:
        return None
    return CardImage.parse(raw) if raw else None


def card_saves(image: CardImage | None, serial: str) -> list[Node]:
    return [n for n in image.roots if n.is_dir and _mine(serial, n.name)] if image else []


def _backup(state_dir: str, name: str, write: Any) -> None:
    folder = os.path.join(state_dir, ".tender-card-backups")
    os.makedirs(folder, exist_ok=True)
    write(os.path.join(folder, "{}-{}".format(time.strftime("%Y%m%d-%H%M%S"), name)))
    kind = name.rsplit(".", 2)[-2:]
    old = sorted(n for n in os.listdir(folder) if n.rsplit(".", 2)[-2:] == kind)
    for n in old[:-KEEP_BACKUPS]:
        os.remove(os.path.join(folder, n))


def replace_in_card(path: str, serial: str, nodes: list[Node], image: CardImage | None, state_dir: str) -> None:
    path = os.path.realpath(path)
    had = os.path.exists(path)
    image = image or CardImage.blank()
    others = [n for n in image.roots if not (n.is_dir and _mine(serial, n.name))]
    new = CardImage(image.superblock, others + nodes, image.root_self, image.root_parent)
    raw = new.build()
    back = CardImage.parse(raw)
    if back is None or sorted(_walk(back.roots)) != sorted(_walk(new.roots)):
        raise CardError("the rebuilt card does not match")
    if had:

        def save(dest: str) -> None:
            with open(path, "rb") as src, gzip.open(dest, "wb", 6) as dst:
                shutil.copyfileobj(src, dst)

        _backup(state_dir, f"{os.path.basename(path)}.card.gz", save)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tender-tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    if had:
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def _state_path(state_dir: str) -> str:
    return os.path.join(state_dir, ".tender-card-bridge.json")


def _load_state(state_dir: str) -> dict[str, Any]:
    try:
        with open(_state_path(state_dir), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state_dir: str, st: dict[str, Any]) -> None:
    tmp = _state_path(state_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1, sort_keys=True)
    os.replace(tmp, _state_path(state_dir))


def reconcile(folder_card: str, card_file: str, serial: str, state_dir: str) -> dict[str, Any]:
    """Make one game's saves the same in the folder card and in the card image.

    Must not run while either emulator has a card open. ``direction`` in the answer is ``same``,
    ``to_card`` (folder → image) or ``to_folder`` (image → folder). An empty side never replaces
    the other unless it is the only one that changed since the last run (the save was deleted).
    """
    image = read_card(card_file)
    in_folder = folder_saves(folder_card, serial)
    in_card = card_saves(image, serial)
    a, b = digest(in_folder), digest(in_card)
    st = _load_state(state_dir)
    key = f"{serial}|{os.path.realpath(card_file)}"
    known = key in st
    last = st.get(key)
    if a == b:
        direction = "same"
    elif known and b == last:
        direction = "to_card"
    elif known and a == last:
        direction = "to_folder"
    elif a is None or b is None:
        direction = "to_card" if b is None else "to_folder"
    else:
        direction = "to_card" if newest(in_folder) >= newest(in_card) else "to_folder"
    if direction == "to_card":
        replace_in_card(card_file, serial, in_folder, image, state_dir)
    elif direction == "to_folder":
        if in_folder:
            _backup_folder(folder_card, serial, state_dir)
        replace_in_folder(folder_card, serial, in_card)
    now = b if direction == "to_folder" else a
    if not known or last != now:
        st[key] = now
        _save_state(state_dir, st)
    return {"direction": direction, "saves": len(in_card if direction == "to_folder" else in_folder)}


def _backup_folder(folder_card: str, serial: str, state_dir: str) -> None:
    import zipfile

    def save(dest: str) -> None:
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for host in sorted(os.listdir(folder_card)):
                p = os.path.join(folder_card, host)
                if not (_mine(serial, os.fsencode(host)) and os.path.isdir(p)):
                    continue
                for d, _, names in os.walk(p):
                    for n in names:
                        full = os.path.join(d, n)
                        z.write(full, os.path.relpath(full, folder_card))

    _backup(state_dir, f"{serial}.folder.zip", save)


def adopt_file_card(folder_card: str, file_card: str, serial: str, state_dir: str) -> dict[str, Any] | None:
    """Bring a game's saves over from the image standalone PCSX2 used before its folder card.

    Once per game, and only when the folder card has nothing for it; the image is not changed.
    """
    st = _load_state(state_dir)
    key = f"adopted:{serial}|{os.path.realpath(file_card)}"
    if key in st or not os.path.isfile(file_card):
        return None
    if folder_saves(folder_card, serial):
        return None
    nodes = card_saves(read_card(file_card), serial)
    if nodes:
        replace_in_folder(folder_card, serial, nodes)
    st[key] = len(nodes)
    _save_state(state_dir, st)
    return {"adopted": len(nodes)} if nodes else None


def core_image_path(retroarch_dir: str, system_dir: str, save_dir: str | None, rom_path: str | None) -> str | None:
    """Slot 1's image by the core's own rule (libretro/ps2 ``main.cpp``, ``Pcsx2Config.cpp``).

    Shared cards (the default): ``<system dir>/pcsx2/memcards/Mcd001.ps2``; with
    ``pcsx2_shared_memory_cards = "disabled"``: ``<save dir>/<rom name>.ps2``. ``None`` when the
    folder the core would use is not there.
    """
    shared = True
    for name in ("retroarch-core-options.cfg", os.path.join("config", "LRPS2", "LRPS2.opt")):
        raw = _read_file(os.path.join(retroarch_dir, name)) or b""
        m = re.search(rb'^\s*pcsx2_shared_memory_cards\s*=\s*"(\w+)"', raw, re.M)
        if m:
            shared = m.group(1) != b"disabled"
    if shared:
        folder = os.path.join(system_dir, "pcsx2", "memcards")
        return os.path.join(folder, "Mcd001.ps2") if os.path.isdir(folder) else None
    if not save_dir or not rom_path or not os.path.isdir(save_dir):
        return None
    return os.path.join(save_dir, os.path.splitext(os.path.basename(rom_path))[0] + ".ps2")
