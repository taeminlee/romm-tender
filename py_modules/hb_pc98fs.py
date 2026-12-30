"""PC-98 디스크 이미지(HDI/FDI 등)의 FAT 파일 읽기 — 원본 이미지 위에 세이브 블록을 겹친 상태로.

np2kai-disk 세이브(zip: manifest.json + blocks/*.bin, 64KiB 블록)를 원본 파일에 덮어 읽는다.
원본 파일은 건드리지 않는다. 외부 도구(mtools) 없이 FAT12/16 만 직접 읽는다.

  img = Overlay(path, {block_index: bytes})
  for part in partitions(img): for f in walk(img, part): ...
  changed_files(path, blocks) -> {"DIR/FILE": bytes}  원본과 내용이 다른(또는 새로 생긴) 파일
"""

import hashlib
import io
import json
import struct
import zipfile

BLOCK = 65536


class Overlay:
    def __init__(self, path, blocks=None):
        self.f = open(path, "rb")
        self.blocks = blocks or {}
        self.f.seek(0, 2)
        size = self.f.tell()
        if self.blocks:
            last = max(self.blocks)
            size = max(size, last * BLOCK + len(self.blocks[last]))
        self.size = size

    def close(self):
        self.f.close()

    def read(self, off, n):
        out = bytearray()
        while n > 0 and off < self.size:
            i, o = divmod(off, BLOCK)
            take = min(n, BLOCK - o)
            if i in self.blocks:
                chunk = self.blocks[i][o:o + take]
            else:
                self.f.seek(off)
                chunk = self.f.read(take)
            if not chunk:
                break
            out += chunk
            off += len(chunk)
            n -= len(chunk)
        return bytes(out)


class Part:
    def __init__(self, off, bps, spc, res, nfat, nroot, total, spf):
        self.off, self.bps, self.spc = off, bps, spc
        self.fat_off = off + res * bps
        self.fat_len = spf * bps
        self.root_off = self.fat_off + nfat * spf * bps
        self.root_len = nroot * 32
        self.data_off = self.root_off + ((self.root_len + bps - 1) // bps) * bps
        clusters = (total - (self.data_off - off) // bps) // spc
        self.fat16 = clusters >= 4085
        self.csize = bps * spc


def partitions(img, limit=4 << 20):
    """BPB 가 그럴듯한 부트 섹터 위치들 (PC-98 HDD 는 파티션 표 대신 직접 찾는다)."""
    head = img.read(0, min(limit, img.size))
    out = []
    for off in range(0, len(head) - 64, 256):
        b = head[off:off + 64]
        if b[0] not in (0xEB, 0xE9):
            continue
        bps, spc, res, nfat, nroot, tot16, _media, spf = struct.unpack_from("<HBHBHHBH", b, 11)
        tot32 = struct.unpack_from("<I", b, 32)[0]
        total = tot16 or tot32
        if bps not in (256, 512, 1024, 2048) or not spc or spc & (spc - 1) or nfat not in (1, 2) \
                or not res or not spf or not nroot or not total:
            continue
        out.append(Part(off, bps, spc, res, nfat, nroot, total, spf))
    return out


def _fat(img, p):
    return img.read(p.fat_off, p.fat_len)


def _next(fat, p, c):
    if p.fat16:
        v = struct.unpack_from("<H", fat, c * 2)[0] if c * 2 + 2 <= len(fat) else 0xFFFF
        return None if v >= 0xFFF8 or v < 2 else v
    i = c + c // 2
    if i + 2 > len(fat):
        return None
    v = struct.unpack_from("<H", fat, i)[0]
    v = v >> 4 if c & 1 else v & 0xFFF
    return None if v >= 0xFF8 or v < 2 else v


def _chain(fat, p, c, limit=1 << 16):
    out = []
    while c is not None and len(out) < limit:
        out.append(c)
        c = _next(fat, p, c)
    return out


def _entries(raw):
    for i in range(0, len(raw) - 31, 32):
        e = raw[i:i + 32]
        if e[0] == 0:
            break
        if e[0] == 0xE5 or e[11] == 0x0F or e[11] & 0x08:
            continue
        name = e[0:8].decode("cp932", "replace").rstrip()
        ext = e[8:11].decode("cp932", "replace").rstrip()
        if name in (".", ".."):
            continue
        yield (name + ("." + ext if ext else "")), e[11], struct.unpack_from("<H", e, 26)[0], \
            struct.unpack_from("<I", e, 28)[0]


def walk(img, p, fat=None):
    """(경로, 크기, 클러스터 목록) — 디렉터리 제외"""
    fat = fat if fat is not None else _fat(img, p)
    stack = [("", img.read(p.root_off, p.root_len))]
    seen = set()
    while stack:
        prefix, raw = stack.pop()
        for name, attr, c, size in _entries(raw):
            path = prefix + name
            if attr & 0x10:
                if c and c not in seen:
                    seen.add(c)
                    data = b"".join(img.read(p.data_off + (k - 2) * p.csize, p.csize) for k in _chain(fat, p, c, 256))
                    stack.append((path + "/", data))
                continue
            yield path, size, (_chain(fat, p, c) if c else [])


def read_file(img, p, clusters, size, fat=None):
    data = b"".join(img.read(p.data_off + (k - 2) * p.csize, p.csize) for k in clusters)
    return data[:size]


def changed_files(path, blocks):
    """원본과 다른 파일들 {경로: 내용}. 바뀐 블록과 겹치는 파일과 새 파일만 비교한다."""
    return changed_files_with_orig(path, blocks)[0]


def changed_files_with_orig(path, blocks):
    """({경로: 새 내용}, {경로: 원본 내용 또는 None(새 파일)})"""
    if not blocks:
        return {}, {}
    orig, new = Overlay(path), Overlay(path, blocks)
    out, before_data = {}, {}
    try:
        # Silent Mobius R25 disk 1 saves two 400-byte records in a raw
        # sector, outside the FAT. Export only changed records; keep slot
        # names distinct so achievement rules can exclude original progress.
        if (0 in blocks and orig.size == 1261568
                and hashlib.sha256(orig.read(0, 1024)).hexdigest()
                == "12a8ede4c8521093387dd7c68c84d2c6c10937f81e255f002a63edd8f9dabf5e"
                and orig.read(0x2800, 6) == bytes.fromhex("111102000100")
                and new.read(0x2800, 6) == orig.read(0x2800, 6)):
            for slot, offset in enumerate((0x2818, 0x2a0c), 1):
                was, data = orig.read(offset, 400), new.read(offset, 400)
                if len(data) == 400 and data != was:
                    name = f"SILENT_MOBIUS/SLOT{slot}"
                    out[name], before_data[name] = data, was
        for p in partitions(orig):
            fa, fb = _fat(orig, p), _fat(new, p)
            before = {pth: (size, cl) for pth, size, cl in walk(orig, p, fa)}
            for pth, size, cl in walk(new, p, fb):
                spans = {(p.data_off + (k - 2) * p.csize) // BLOCK for k in cl} | \
                        {(p.data_off + (k - 2) * p.csize + p.csize - 1) // BLOCK for k in cl}
                old = before.get(pth)
                if old is not None and old[0] == size and old[1] == cl and not (spans & set(blocks)):
                    continue
                data = read_file(new, p, cl, size, fb)
                was = None if old is None else read_file(orig, p, old[1], old[0], fa)
                if was != data:
                    out[pth] = data
                    before_data[pth] = was
    finally:
        orig.close()
        new.close()
    return out, before_data


def read_save_zip(raw, sizes=None):
    """np2kai-disk 세이브 zip → {이미지 상대경로: {블록번호: bytes}}"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if z.getinfo("manifest.json").file_size > (1 << 20):
            raise ValueError("oversized disk manifest")
        man = json.loads(z.read("manifest.json"))
        if man.get("block") != BLOCK or not isinstance(man.get("files"), dict):
            raise ValueError("unknown save format")
        out = {}
        expanded = 0
        for rel, rec in man["files"].items():
            idx, lens = rec.get("blocks") or [], rec.get("sizes") or []
            if len(idx) != len(lens) or len(idx) > 4096:
                raise ValueError("bad manifest")
            expected = sum(int(n) for n in lens)
            expanded += expected
            member = z.getinfo(str(rec.get("data")))
            if expected != member.file_size or expanded > (64 << 20):
                raise ValueError("invalid or oversized disk evidence")
            data = io.BytesIO(z.read(member))
            blocks = {}
            for i, n in zip(idx, lens):
                i, n = int(i), int(n)
                if not (0 <= i < (1 << 20)) or not (0 < n <= BLOCK):
                    raise ValueError("bad block")
                blocks[i] = data.read(n)
            out[rel] = blocks
        return out


# Cache the original bytes' hashes for just the files a definition uses.
# A partition descriptor retains the original BPB geometry, matching the
# server's overlay evaluator even if a live image changes the boot sector.
def target_baseline(path, names):
    img = Overlay(path)
    try:
        result = {"partitions": [], "raw": []}
        for part in partitions(img):
            fat = _fat(img, part)
            targets = {}
            for name, size, clusters in walk(img, part, fat):
                if name in names:
                    targets[name] = hashlib.sha256(read_file(img, part, clusters, size, fat)).hexdigest()
            result["partitions"].append({"geometry": vars(part), "files": targets})
        if (img.size == 1261568
                and hashlib.sha256(img.read(0, 1024)).hexdigest()
                == "12a8ede4c8521093387dd7c68c84d2c6c10937f81e255f002a63edd8f9dabf5e"
                and img.read(0x2800, 6) == bytes.fromhex("111102000100")):
            for slot, offset in enumerate((0x2818, 0x2a0c), 1):
                name = f"SILENT_MOBIUS/SLOT{slot}"
                if name in names:
                    result["raw"].append({"name": name, "offset": offset, "size": 400,
                                          "sha256": hashlib.sha256(img.read(offset, 400)).hexdigest()})
        return result
    finally:
        img.close()


def changed_targets(path, names, baseline):
    """Read only definition files; compare against the pristine-image hashes."""
    from types import SimpleNamespace
    img = Overlay(path)
    out = {}
    try:
        for row in baseline.get("raw", []):
            if row["name"] not in names or img.read(0x2800, 6) != bytes.fromhex("111102000100"):
                continue
            data = img.read(row["offset"], row["size"])
            if len(data) == row["size"] and hashlib.sha256(data).hexdigest() != row["sha256"]:
                out[row["name"]] = data
        for row in baseline.get("partitions", []):
            part = SimpleNamespace(**row["geometry"])
            fat = _fat(img, part)
            for name, size, clusters in walk(img, part, fat):
                if name not in names:
                    continue
                data = read_file(img, part, clusters, size, fat)
                if len(data) == size and hashlib.sha256(data).hexdigest() != row["files"].get(name):
                    out[name] = data
        return out
    finally:
        img.close()
