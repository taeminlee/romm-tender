"""Fork addition (0.33.1-msu33): read a game's identity from its ROM file, for per-game save sync.

Pure standard library, Python 3.9+ (it also runs on macOS's own python3 in HB Play).
Only headers and a few sectors are read; nothing is ever written.

- GameCube / Wii: the 6-character game id (``GALE01``) and the disc kind from the disc
  header (magic at 0x18 Wii / 0x1C GameCube). Plain ISO/GCM, RVZ/WIA (the disc header is
  copied into the file's header 2), WBFS, CISO and GCZ. A Wii ``.wad`` gives its TMD title id.
- 3DS: the 64-bit program id. NCSD (``.3ds``/``.cci``, partition 0's NCCH), NCCH
  (``.cxi``/``.app``) and CIA (from the TMD).
- PS2: the disc serial (``SLUS-20062``) from ``SYSTEM.CNF``'s ``BOOT2`` line in the
  ISO 9660 image. Plain ISO, CSO (CISO v1) and CHD v5 (DVD: zlib/lzma/huff codecs; CD:
  cdzl/cdlz; flac too). zstd and CD flac (cdfl) are reported as unsupported.

An ``.m3u`` playlist is followed to its first entry.
"""

from __future__ import annotations

import binascii
import lzma
import os
import re
import struct
import zlib
from typing import Any, BinaryIO

# --------------------------------------------------------------------------- helpers


def _read_at(f: BinaryIO, off: int, n: int) -> bytes:
    f.seek(off)
    return f.read(n)


def follow_m3u(path: str) -> str:
    """The first entry of an ``.m3u`` (relative to it), else the path itself."""
    if not path.lower().endswith(".m3u"):
        return path
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip().lstrip("﻿")
                if line and not line.startswith("#"):
                    return os.path.join(os.path.dirname(path), line)
    except OSError:
        pass
    return path


# --------------------------------------------------------------------------- GameCube / Wii

WII_MAGIC = 0x5D1C9EA3
GC_MAGIC = 0xC2339F3D
_GAME_ID_RE = re.compile(r"^[0-9A-Z]{6}$")


def _gcz_first_block(f: BinaryIO) -> bytes | None:
    hdr = _read_at(f, 0, 32)
    if len(hdr) < 32:
        return None
    _magic, _sub, comp_size, _data_size, block_size, num_blocks = struct.unpack("<IIQQII", hdr)
    if num_blocks == 0 or block_size == 0:
        return None
    ptrs = _read_at(f, 32, 16)
    p0 = struct.unpack("<Q", ptrs[:8])[0]
    p1 = struct.unpack("<Q", ptrs[8:16])[0] if num_blocks > 1 else comp_size
    data_off = 32 + num_blocks * 8 + num_blocks * 4
    raw = p0 & ~(1 << 63)
    end = (p1 & ~(1 << 63)) if num_blocks > 1 else comp_size
    blob = _read_at(f, data_off + raw, max(0, min(end - raw, block_size + 1024)))
    if p0 & (1 << 63):  # stored uncompressed
        return blob
    try:
        return zlib.decompressobj().decompress(blob, block_size)
    except zlib.error:
        return None


def disc_header(path: str) -> bytes | None:
    """The first 0x80 bytes of a GameCube/Wii disc image, whatever the container."""
    path = follow_m3u(path)
    try:
        with open(path, "rb") as f:
            head = f.read(0x100)
            magic = head[:4]
            if magic in (b"WIA\x01", b"RVZ\x01"):
                return head[0x58 : 0x58 + 0x80]
            if magic == b"WBFS":
                return _read_at(f, 1 << head[8], 0x80)
            if magic == b"CISO":
                return _read_at(f, 0x8000, 0x80)
            if magic == b"\x01\xc0\x0b\xb1":  # GCZ, 0xB10BC001 little-endian
                blk = _gcz_first_block(f)
                return blk[:0x80] if blk else None
            return head[:0x80]
    except OSError:
        return None


def wad_title_id(path: str) -> str | None:
    """A Wii WAD's 16-hex title id from its TMD."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(0x20)
            hsize, _typ, cert, _res, tik, tmd = struct.unpack(">IIIIII", hdr[:24])
            if hsize != 0x20:
                return None
            al = lambda n: (n + 0x3F) & ~0x3F  # noqa: E731
            tmd_off = al(hsize) + al(cert) + al(tik)
            tid = _read_at(f, tmd_off + 0x18C, 8)
            return tid.hex() if len(tid) == 8 and tmd else None
    except (OSError, struct.error):
        return None


def dolphin_game(path: str) -> tuple[str, str] | None:
    """``("gc"|"wii", id)``: a disc's 6-char game id, or a WAD's 16-hex title id."""
    path = follow_m3u(path)
    if path.lower().endswith(".wad"):
        tid = wad_title_id(path)
        return ("wii", tid) if tid else None
    h = disc_header(path)
    if not h or len(h) < 0x20:
        return None
    gid = h[:6].decode("ascii", "replace")
    if not _GAME_ID_RE.match(gid):
        return None
    if struct.unpack(">I", h[0x18:0x1C])[0] == WII_MAGIC:
        return ("wii", gid)
    if struct.unpack(">I", h[0x1C:0x20])[0] == GC_MAGIC:
        return ("gc", gid)
    return None


# --------------------------------------------------------------------------- 3DS


def _ncch_program_id(f: BinaryIO, base: int) -> str | None:
    h = _read_at(f, base + 0x100, 0x20)
    if h[:4] != b"NCCH":
        return None
    pid = struct.unpack("<Q", h[0x18:0x20])[0]
    return "%016x" % pid if pid else None


def n3ds_title_id(path: str) -> str | None:
    """A 3DS game's program id as 16 lowercase hex digits (``0004000000xxxxxx``)."""
    path = follow_m3u(path)
    try:
        with open(path, "rb") as f:
            head = f.read(0x200)
            if head[0x100:0x104] == b"NCSD":
                unit = 0x200 << head[0x188 + 6]
                p0 = struct.unpack("<I", head[0x120:0x124])[0] * unit
                pid = _ncch_program_id(f, p0) if p0 else None
                if pid:
                    return pid
                mid = struct.unpack("<Q", head[0x108:0x110])[0]
                return "%016x" % mid if mid else None
            if head[0x100:0x104] == b"NCCH":
                return _ncch_program_id(f, 0)
            if path.lower().endswith(".cia") and len(head) >= 0x20:
                hsize, _t, _v, cert, tik, tmd = struct.unpack("<IHHIII", head[:20])
                if hsize != 0x2020 or not tmd:
                    return None
                al = lambda n: (n + 0x3F) & ~0x3F  # noqa: E731
                tmd_off = al(hsize) + al(cert) + al(tik)
                sig = struct.unpack(">I", _read_at(f, tmd_off, 4))[0]
                sig_len = {0x10003: 0x200 + 0x3C, 0x10004: 0x100 + 0x3C, 0x10005: 0x3C + 0x40}.get(sig)
                if sig_len is None:
                    return None
                tid = _read_at(f, tmd_off + 4 + sig_len + 0x4C, 8)
                return tid.hex() if len(tid) == 8 else None
    except (OSError, struct.error, IndexError):
        return None
    return None


# --------------------------------------------------------------------------- CHD v5


class ChdError(Exception):
    pass


class _Bits:
    """MSB-first bit reader (libchdr bitstream), zero past the end."""

    def __init__(self, data: bytes) -> None:
        self.d = data
        self.pos = 0

    def peek(self, n: int) -> int:
        if n == 0:
            return 0
        b = self.pos >> 3
        chunk = self.d[b : b + 5]
        if len(chunk) < 5:
            chunk = chunk + b"\0" * (5 - len(chunk))
        v = int.from_bytes(chunk, "big")
        return (v >> (40 - (self.pos & 7) - n)) & ((1 << n) - 1)

    def read(self, n: int) -> int:
        v = self.peek(n)
        self.pos += n
        return v

    def overflow(self) -> bool:
        return self.pos > len(self.d) * 8


class _Huffman:
    """libchdr's canonical Huffman decoder (huffman.c)."""

    def __init__(self, numcodes: int, maxbits: int) -> None:
        self.numcodes = numcodes
        self.maxbits = maxbits
        self.numbits = [0] * numcodes
        self.lookup: list[int] = []

    def _build(self) -> None:
        histo = [0] * 33
        for nb in self.numbits:
            if nb > self.maxbits:
                raise ChdError("huffman: code too long")
            histo[nb] += 1
        start = 0
        for ln in range(32, 0, -1):
            nxt = (start + histo[ln]) >> 1
            if ln != 1 and nxt * 2 != start + histo[ln]:
                raise ChdError("huffman: inconsistent tree")
            histo[ln] = start
            start = nxt
        lookup = [1] * (1 << self.maxbits)  # (0 << 5) | 1, as libchdr prefills
        for sym, nb in enumerate(self.numbits):
            if nb > 0:
                code = histo[nb]
                histo[nb] += 1
                shift = self.maxbits - nb
                val = (sym << 5) | (nb & 0x1F)
                lo = code << shift
                for i in range(lo, lo + (1 << shift)):
                    lookup[i] = val
        self.lookup = lookup

    def decode(self, bits: _Bits) -> int:
        v = self.lookup[bits.peek(self.maxbits)]
        bits.pos += v & 0x1F
        return v >> 5

    def import_rle(self, bits: _Bits) -> None:
        nb = 5 if self.maxbits >= 16 else 4 if self.maxbits >= 8 else 3
        cur = 0
        while cur < self.numcodes:
            v = bits.read(nb)
            if v != 1:
                self.numbits[cur] = v
                cur += 1
                continue
            v = bits.read(nb)
            if v == 1:
                self.numbits[cur] = v
                cur += 1
                continue
            rep = bits.read(nb) + 3
            if rep + cur > self.numcodes:
                raise ChdError("huffman: bad rle")
            for _ in range(rep):
                self.numbits[cur] = v
                cur += 1
        self._build()

    def import_huffman(self, bits: _Bits) -> None:
        small = _Huffman(24, 6)
        small.numbits[0] = bits.read(3)
        start = bits.read(3) + 1
        count = 0
        for i in range(1, 24):
            if i < start or count == 7:
                small.numbits[i] = 0
            else:
                count = bits.read(3)
                small.numbits[i] = 0 if count == 7 else count
        small._build()
        rlefull = 0
        t = self.numcodes - 9
        while t:
            t >>= 1
            rlefull += 1
        cur = 0
        last = 0
        while cur < self.numcodes:
            v = small.decode(bits)
            if v != 0:
                last = v - 1
                self.numbits[cur] = last
                cur += 1
            else:
                c = bits.read(3) + 2
                if c == 9:
                    c += bits.read(rlefull)
                while c and cur < self.numcodes:
                    self.numbits[cur] = last
                    cur += 1
                    c -= 1
        self._build()


_COMP_NONE, _COMP_SELF, _COMP_PARENT = 4, 5, 6
_RLE_SMALL, _RLE_LARGE, _SELF_0, _SELF_1, _PARENT_SELF, _PARENT_0, _PARENT_1 = 7, 8, 9, 10, 11, 12, 13
_CD_FRAME, _CD_SUB = 2352, 96
_ZERO_HUNK = 255  # an uncompressed CHD's map entry 0: the hunk is all zeros


class Chd:
    """Read-only CHD v5 reader: enough to read the first few hunks of a disc image.

    The compressed map is decoded only up to the highest hunk asked for (both passes stop
    early), so opening a 4 GB DVD image reads a few hundred KB at most.
    """

    def __init__(self, path: str) -> None:
        self.f = open(path, "rb")  # noqa: SIM115 - closed by close()
        h = self.f.read(124)
        if h[:8] != b"MComprHD":
            raise ChdError("not a CHD")
        if struct.unpack(">I", h[12:16])[0] != 5:
            raise ChdError("only CHD v5")
        self.codecs = [h[16 + i * 4 : 20 + i * 4] for i in range(4)]
        self.logical = struct.unpack(">Q", h[32:40])[0]
        self.mapoffset = struct.unpack(">Q", h[40:48])[0]
        self.metaoffset = struct.unpack(">Q", h[48:56])[0]
        self.hunkbytes, self.unitbytes = struct.unpack(">II", h[56:64])
        if not self.hunkbytes or not self.unitbytes:
            raise ChdError("bad CHD header")
        self.hunkcount = (self.logical + self.hunkbytes - 1) // self.hunkbytes
        if any(h[104:124]):  # parent sha1: a diff CHD needs its parent
            raise ChdError("CHD with a parent")
        self._map: list[tuple[int, int, int, int]] = []
        self._cache: dict[int, bytes] = {}
        self._mapped_upto = -1
        self._map_state: Any = None

    def close(self) -> None:
        self.f.close()

    def __enter__(self) -> Chd:
        return self

    def __exit__(self, *a: Any) -> None:
        self.close()

    def metadata(self) -> list[tuple[bytes, bytes]]:
        out = []
        off = self.metaoffset
        seen = 0
        while off and seen < 64:
            hdr = _read_at(self.f, off, 16)
            if len(hdr) < 16:
                break
            tag = hdr[:4]
            length = int.from_bytes(hdr[5:8], "big")
            nxt = struct.unpack(">Q", hdr[8:16])[0]
            out.append((tag, _read_at(self.f, off + 16, min(length, 4096))))
            off = nxt
            seen += 1
        return out

    def _ensure_map(self, upto: int) -> None:
        if upto <= self._mapped_upto:
            return
        if self.codecs[0] == b"\0\0\0\0":  # uncompressed: 4-byte entries
            raw = _read_at(self.f, self.mapoffset, (upto + 1) * 4)
            self._map = []
            for i in range(upto + 1):
                off = struct.unpack(">I", raw[i * 4 : i * 4 + 4])[0] * self.hunkbytes
                self._map.append((_COMP_NONE, self.hunkbytes, off, -1) if off else (_ZERO_HUNK, 0, 0, -1))
            self._mapped_upto = upto
            return
        if self._map_state is None:
            hdr = _read_at(self.f, self.mapoffset, 16)
            mapbytes = struct.unpack(">I", hdr[:4])[0]
            firstoffs = int.from_bytes(hdr[4:10], "big")
            lengthbits, selfbits, parentbits = hdr[12], hdr[13], hdr[14]
            if max(lengthbits, selfbits, parentbits) > 32:
                raise ChdError("bad map")
            bits = _Bits(_read_at(self.f, self.mapoffset + 16, mapbytes))
            dec = _Huffman(16, 8)
            dec.import_rle(bits)
            # pass 1: every hunk's compression type (must be complete before pass 2 starts)
            types = bytearray(self.hunkcount)
            rep = 0
            last = 0
            for i in range(self.hunkcount):
                if rep > 0:
                    types[i] = last
                    rep -= 1
                    continue
                v = dec.decode(bits)
                if v == _RLE_SMALL:
                    types[i] = last
                    rep = 2 + dec.decode(bits)
                elif v == _RLE_LARGE:
                    types[i] = last
                    rep = 2 + 16 + (dec.decode(bits) << 4)
                    rep += dec.decode(bits)
                else:
                    types[i] = last = v
                if bits.overflow():
                    raise ChdError("map overflow")
            self._map_state = {"bits": bits, "types": types, "cur": firstoffs, "last_self": 0, "last_parent": 0,
                               "lb": lengthbits, "sb": selfbits, "pb": parentbits}
        s = self._map_state
        bits = s["bits"]
        for i in range(self._mapped_upto + 1, upto + 1):
            t = s["types"][i]
            off = s["cur"]
            length = 0
            crc = -1
            if t <= 3:
                length = bits.read(s["lb"])
                crc = bits.read(16)
                s["cur"] += length
            elif t == _COMP_NONE:
                length = self.hunkbytes
                crc = bits.read(16)
                s["cur"] += length
            elif t == _COMP_SELF:
                off = s["last_self"] = bits.read(s["sb"])
            elif t == _COMP_PARENT:
                off = s["last_parent"] = bits.read(s["pb"])
            elif t in (_SELF_0, _SELF_1):
                if t == _SELF_1:
                    s["last_self"] += 1
                t, off = _COMP_SELF, s["last_self"]
            elif t == _PARENT_SELF:
                t = _COMP_PARENT
                off = s["last_parent"] = i * self.hunkbytes // self.unitbytes
            elif t in (_PARENT_0, _PARENT_1):
                if t == _PARENT_1:
                    s["last_parent"] += self.hunkbytes // self.unitbytes
                t, off = _COMP_PARENT, s["last_parent"]
            self._map.append((t, length, off, crc))
        self._mapped_upto = upto

    def _decompress(self, codec: bytes, data: bytes) -> bytes:
        n = self.hunkbytes
        if codec == b"zlib":
            return zlib.decompressobj(-15).decompress(data, n)
        if codec == b"lzma":
            return _lzma_raw(data, n)
        if codec == b"huff":
            bits = _Bits(data)
            dec = _Huffman(256, 16)
            dec.import_huffman(bits)
            return bytes(dec.decode(bits) for _ in range(n))
        if codec == b"flac":
            if not data or data[:1] not in (b"L", b"B"):
                raise ChdError("flac: bad endian byte")
            return _flac_decode(data[1:], n, data[:1] == b"L")
        if codec in (b"cdzl", b"cdlz"):
            return self._cd_decompress(codec, data)
        raise ChdError("unsupported CHD codec %r" % codec.decode("latin-1"))

    def _cd_decompress(self, codec: bytes, src: bytes) -> bytes:
        frames = self.hunkbytes // (_CD_FRAME + _CD_SUB)
        ecc_bytes = (frames + 7) // 8
        comp_bytes = 2 if self.hunkbytes < 65536 else 3
        hdr = ecc_bytes + comp_bytes
        base_len = int.from_bytes(src[ecc_bytes:hdr], "big")
        base = src[hdr : hdr + base_len]
        want = frames * _CD_FRAME
        sectors = zlib.decompressobj(-15).decompress(base, want) if codec == b"cdzl" else _lzma_raw(base, want)
        out = bytearray()
        sync = b"\x00" + b"\xff" * 10 + b"\x00"
        for fr in range(frames):
            sec = bytearray(sectors[fr * _CD_FRAME : (fr + 1) * _CD_FRAME])
            if src[fr // 8] & (1 << (fr % 8)):
                sec[0:12] = sync  # ECC itself is not regenerated: only user data is read here
            out += sec + b"\0" * _CD_SUB
        return bytes(out)

    def hunk(self, i: int, depth: int = 0) -> bytes:
        if i in self._cache:
            return self._cache[i]
        if i >= self.hunkcount or depth > 8:
            raise ChdError("hunk out of range")
        self._ensure_map(i)
        t, length, off, crc = self._map[i]
        if t <= 3:
            data = self._decompress(self.codecs[t], _read_at(self.f, off, length))
        elif t == _COMP_NONE:
            data = _read_at(self.f, off, self.hunkbytes)
        elif t == _ZERO_HUNK:
            data = bytes(self.hunkbytes)
        elif t == _COMP_SELF:
            if off >= i:
                raise ChdError("bad self reference")
            data = self.hunk(off, depth + 1)
        else:
            raise ChdError("CHD parent reference")
        if len(data) < self.hunkbytes:
            data = data + b"\0" * (self.hunkbytes - len(data))
        # CD hunks are not rebuilt bit for bit (subcode and ECC are left out), so only DVD/raw hunks are checked
        cd = t <= 3 and self.codecs[t].startswith(b"cd")
        if crc >= 0 and not cd and binascii.crc_hqx(data, 0xFFFF) != crc:
            raise ChdError("hunk %d fails its CRC" % i)
        self._cache[i] = data
        return data

    def read(self, off: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            h, o = divmod(off, self.hunkbytes)
            chunk = self.hunk(h)[o : o + n]
            if not chunk:
                break
            out += chunk
            off += len(chunk)
            n -= len(chunk)
        return bytes(out)


def _signed(v: int, n: int) -> int:
    return v - (1 << n) if n and v & (1 << (n - 1)) else v


def _unary(bits: _Bits) -> int:
    q = 0
    while bits.read(1) == 0:
        q += 1
        if q > 1 << 20:
            raise ChdError("flac: runaway unary code")
    return q


def _flac_residual(bits: _Bits, bs: int, order: int) -> list[int]:
    method = bits.read(2)
    if method > 1:
        raise ChdError("flac: bad residual coding")
    pbits, esc = (4, 15) if method == 0 else (5, 31)
    porder = bits.read(4)
    out: list[int] = []
    for p in range(1 << porder):
        n = (bs >> porder) - (order if p == 0 else 0)
        param = bits.read(pbits)
        if param == esc:
            nb = bits.read(5)
            out += [_signed(bits.read(nb), nb) for _ in range(n)]
            continue
        for _ in range(n):
            u = (_unary(bits) << param) | bits.read(param)
            out.append((u >> 1) ^ -(u & 1))
    return out


_FIXED = ((), (1,), (2, -1), (3, -3, 1), (4, -6, 4, -1))


def _flac_subframe(bits: _Bits, bs: int, bps: int) -> list[int]:
    if bits.read(1):
        raise ChdError("flac: bad subframe padding")
    typ = bits.read(6)
    wasted = 0
    if bits.read(1):
        wasted = _unary(bits) + 1
        bps -= wasted
    if typ == 0:
        s = [_signed(bits.read(bps), bps)] * bs
    elif typ == 1:
        s = [_signed(bits.read(bps), bps) for _ in range(bs)]
    elif 8 <= typ <= 12 or typ >= 32:
        if typ <= 12:
            order = typ - 8
            coefs = _FIXED[order]
            shift = 0
        else:
            order = typ - 31
        s = [_signed(bits.read(bps), bps) for _ in range(order)]
        if typ >= 32:
            prec = bits.read(4) + 1
            shift = _signed(bits.read(5), 5)
            coefs = tuple(_signed(bits.read(prec), prec) for _ in range(order))
        res = _flac_residual(bits, bs, order)
        for r in res:
            acc = 0
            for j, c in enumerate(coefs):
                acc += c * s[-1 - j]
            s.append(r + (acc >> shift))
    else:
        raise ChdError("flac: reserved subframe type")
    return [v << wasted for v in s] if wasted else s


def _flac_decode(data: bytes, nbytes: int, little: bool) -> bytes:
    """Decode CHD's headerless 16-bit stereo FLAC frames to ``nbytes`` of interleaved samples."""
    bits = _Bits(data)
    want = nbytes // 4
    left: list[int] = []
    right: list[int] = []
    while len(left) < want:
        bits.pos = (bits.pos + 7) & ~7
        if bits.read(14) != 0x3FFE:
            raise ChdError("flac: lost frame sync")
        bits.read(2)
        bsc, src, chc, ssc = bits.read(4), bits.read(4), bits.read(4), bits.read(3)
        bits.read(1)
        first = bits.read(8)
        extra = 0
        while first & (0x80 >> extra) and extra < 7:
            extra += 1
        for _ in range(max(0, extra - 1)):
            bits.read(8)
        if bsc == 1:
            bs = 192
        elif 2 <= bsc <= 5:
            bs = 576 << (bsc - 2)
        elif bsc == 6:
            bs = bits.read(8) + 1
        elif bsc == 7:
            bs = bits.read(16) + 1
        elif bsc >= 8:
            bs = 256 << (bsc - 8)
        else:
            raise ChdError("flac: reserved block size")
        if src == 12:
            bits.read(8)
        elif src in (13, 14):
            bits.read(16)
        bits.read(8)  # header CRC-8
        bps = {0: 16, 1: 8, 2: 12, 4: 16, 5: 20, 6: 24, 7: 32}.get(ssc)
        if bps is None:
            raise ChdError("flac: reserved sample size")
        if chc == 1:
            a = _flac_subframe(bits, bs, bps)
            b = _flac_subframe(bits, bs, bps)
        elif chc == 8:  # left/side
            a = _flac_subframe(bits, bs, bps)
            side = _flac_subframe(bits, bs, bps + 1)
            b = [x - y for x, y in zip(a, side)]
        elif chc == 9:  # side/right
            side = _flac_subframe(bits, bs, bps + 1)
            b = _flac_subframe(bits, bs, bps)
            a = [x + y for x, y in zip(side, b)]
        elif chc == 10:  # mid/side
            mid = _flac_subframe(bits, bs, bps)
            side = _flac_subframe(bits, bs, bps + 1)
            a, b = [], []
            for m, sd in zip(mid, side):
                m = (m << 1) | (sd & 1)
                a.append((m + sd) >> 1)
                b.append((m - sd) >> 1)
        else:
            raise ChdError("flac: CHD audio is stereo")
        bits.pos = (bits.pos + 7) & ~7
        bits.read(16)  # frame CRC-16
        if bits.overflow():
            raise ChdError("flac: truncated")
        left += a
        right += b
    inter = [0] * (want * 2)
    inter[0::2] = left[:want]
    inter[1::2] = right[:want]
    return struct.pack(("<%dh" if little else ">%dh") % (want * 2), *inter)


def _lzma_raw(data: bytes, n: int) -> bytes:
    dict_size = 1 << max(12, (max(n, 1) - 1).bit_length())
    d = lzma.LZMADecompressor(
        format=lzma.FORMAT_RAW,
        filters=[{"id": lzma.FILTER_LZMA1, "lc": 3, "lp": 0, "pb": 2, "dict_size": dict_size}],
    )
    try:
        return d.decompress(data, n)
    except lzma.LZMAError as e:
        raise ChdError("lzma: %s" % e) from e


# --------------------------------------------------------------------------- sector readers


class _Sectors:
    """2048-byte user-data sectors of a disc image: ISO, CSO or CHD (DVD or CD)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.kind = "iso"
        self.chd: Chd | None = None
        self.f: BinaryIO | None = None
        with open(path, "rb") as f:
            magic = f.read(12)
        self.raw = magic == b"\x00" + b"\xff" * 10 + b"\x00"  # a raw 2352-byte CD image (.bin)
        if magic[:8] == b"MComprHD":
            self.chd = Chd(path)
            self.kind = "chd"
            self.cd = any(tag in (b"CHT2", b"CHTR", b"CHCD", b"CHGD") for tag, _ in self.chd.metadata())
            if self.cd:
                self.frame = _CD_FRAME + _CD_SUB
        elif magic[:4] == b"CISO":
            self.kind = "cso"
            self.f = open(path, "rb")  # noqa: SIM115
            hdr = self.f.read(24)
            _m, _hs, self.total, self.bsize, _ver, self.align = struct.unpack("<4sIQIBB", hdr[:22])
            nblocks = (self.total + self.bsize - 1) // self.bsize
            self.index = struct.unpack("<%dI" % (nblocks + 1), self.f.read((nblocks + 1) * 4))
        else:
            self.f = open(path, "rb")  # noqa: SIM115

    def close(self) -> None:
        if self.chd:
            self.chd.close()
        if self.f:
            self.f.close()

    def _cso_read(self, off: int, n: int) -> bytes:
        out = bytearray()
        assert self.f is not None
        while n > 0 and off < self.total:
            b, o = divmod(off, self.bsize)
            e0, e1 = self.index[b], self.index[b + 1]
            plain = bool(e0 & 0x80000000)
            p0 = (e0 & 0x7FFFFFFF) << self.align
            p1 = (e1 & 0x7FFFFFFF) << self.align
            blob = _read_at(self.f, p0, p1 - p0)
            data = blob if plain else zlib.decompressobj(-15).decompress(blob, self.bsize)
            chunk = data[o : o + n]
            if not chunk:
                break
            out += chunk
            off += len(chunk)
            n -= len(chunk)
        return bytes(out)

    def sector(self, lba: int) -> bytes:
        if self.chd is not None:
            if not self.cd:
                return self.chd.read(lba * 2048, 2048)
            raw = self.chd.read(lba * self.frame, _CD_FRAME)
            return raw[24:2072] if raw[15:16] == b"\x02" else raw[16:2064]
        if self.kind == "cso":
            return self._cso_read(lba * 2048, 2048)
        assert self.f is not None
        if self.raw:
            raw = _read_at(self.f, lba * _CD_FRAME, _CD_FRAME)
            return raw[24:2072] if raw[15:16] == b"\x02" else raw[16:2064]
        return _read_at(self.f, lba * 2048, 2048)

    def read_extent(self, lba: int, size: int) -> bytes:
        out = bytearray()
        i = 0
        while len(out) < size:
            s = self.sector(lba + i)
            if not s:
                break
            out += s
            i += 1
        return bytes(out[:size])


def _iso_find(disc: _Sectors, name: str) -> tuple[int, int] | None:
    pvd = disc.sector(16)
    if pvd[1:6] != b"CD001":
        return None
    root = pvd[156:190]
    lba = struct.unpack("<I", root[2:6])[0]
    size = struct.unpack("<I", root[10:14])[0]
    data = disc.read_extent(lba, min(size, 64 * 2048))
    i = 0
    want = name.upper()
    while i < len(data):
        ln = data[i]
        if ln == 0:
            i = (i // 2048 + 1) * 2048
            continue
        rec = data[i : i + ln]
        nl = rec[32]
        fname = rec[33 : 33 + nl].decode("ascii", "replace").upper().split(";")[0]
        if fname == want:
            return struct.unpack("<I", rec[2:6])[0], struct.unpack("<I", rec[10:14])[0]
        i += ln
    return None


_BOOT_RE = re.compile(r"^\s*BOOT2?\s*=\s*cdrom0?:\\?\\?([^;\s]+)", re.I | re.M)
_SERIAL_RE = re.compile(r"([A-Z]{4})[_-](\d{3})\.?(\d{2})")


def ps2_serial(path: str) -> str | None:
    """The PS2 disc serial (``SLUS-20062``) from SYSTEM.CNF, or None."""
    return ps2_serial_detail(path)[0]


def ps2_serial_detail(path: str) -> tuple[str | None, str]:
    """``(serial, reason)``; reason says why there is none."""
    path = follow_m3u(path)
    try:
        disc = _Sectors(path)
    except (OSError, ChdError, struct.error) as e:
        return None, "unreadable: %s" % e
    try:
        hit = _iso_find(disc, "SYSTEM.CNF")
        if hit is None:
            return None, "no SYSTEM.CNF"
        cnf = disc.read_extent(hit[0], min(hit[1], 4096)).decode("ascii", "replace")
    except (ChdError, OSError, struct.error, IndexError) as e:
        return None, "unreadable: %s" % e
    finally:
        disc.close()
    m = _BOOT_RE.search(cnf)
    if not m:
        return None, "no BOOT2 line"
    s = _SERIAL_RE.search(m.group(1).upper())
    if not s:
        return None, "unrecognised boot file %s" % m.group(1)
    return "%s-%s%s" % (s.group(1), s.group(2), s.group(3)), "ok"
