"""rcheevos 조건 문자열의 작은 부분집합 — 서버(디스크 판정)와 RetroArch(메모리 판정)가 같은 정의를 쓰도록.

지원: 조건 '_' 로 잇기, 그룹 'S' (첫 그룹 = 코어, 나머지 = 대안 중 하나), 플래그 A:(AddSource) B:(SubSource)
I:(AddAddress) N:(AndNext) O:(OrNext), 메모리 크기 ' '(16) H(8) W(24) X(32) L/U(니블) M~T(비트) K(비트 수),
값(10진, h16진), 비교 = != < <= > >=, 수정 연산 * / &. 히트 수(.N.)·델타·prior 는 안 씀(오류).
"""

import re

SIZES = {" ": 2, "": 2, "H": 1, "W": 3, "X": 4, "L": 1, "U": 1, "K": 1}
SIZES.update({c: 1 for c in "MNOPQRST"})
_MEM = r"0x([ HWXLUKMNOPQRST]?)([0-9a-fA-F]{1,8})"
_VAL = r"(?:-?\d+|h[0-9a-fA-F]{1,8})"
_OPERAND = rf"(?:{_MEM}|{_VAL})"
_COND = re.compile(rf"^(?:([ABINO]):)?({_OPERAND})(?:(=|!=|<=|>=|<|>|\*|/|&)({_OPERAND}))?$")
MEMREF = re.compile(_MEM)


class RcError(ValueError):
    pass


def _operand(s):
    m = re.fullmatch(_MEM, s)
    if m:
        return ("mem", m.group(1), int(m.group(2), 16))
    if s.startswith("h"):
        return ("val", int(s[1:], 16))
    return ("val", int(s))


def parse(logic):
    """조건 문자열 → [그룹[(플래그, 왼쪽, 연산자, 오른쪽)]]. 지원하지 않는 문법이면 RcError."""
    if not isinstance(logic, str) or not logic or len(logic) > 20000:
        raise RcError("조건이 비었거나 너무 김")
    groups = []
    for gi, g in enumerate(logic.split("S")):
        if not g and gi == 0:  # "S..." 로 시작하면 빈 코어
            groups.append([])
            continue
        conds = []
        for c in g.split("_"):
            m = _COND.match(c)
            if not m:
                raise RcError(f"지원하지 않는 조건: {c[:60]}")
            flag, left, op, right = m.group(1) or "", m.group(2), m.group(5), m.group(6)
            if flag in ("A", "B", "I") and op in ("=", "!=", "<", "<=", ">", ">="):
                raise RcError(f"{flag}: 에 비교 연산자: {c[:60]}")
            if not flag and op in ("*", "/", "&"):
                raise RcError(f"비교가 아닌 조건: {c[:60]}")
            if flag not in ("A", "B", "I") and not op:
                raise RcError(f"비교가 없는 조건: {c[:60]}")
            conds.append((flag, _operand(left), op, _operand(right) if right else None))
        if conds and conds[-1][0] in ("A", "B", "I", "N", "O"):
            raise RcError("그룹이 수정 조건으로 끝남")
        groups.append(conds)
    return groups


def _read(read, size, addr):
    n = SIZES[size]
    b = read(addr, n)
    v = int.from_bytes(b.ljust(n, b"\0")[:n], "little")
    if size == "L":
        return v & 15
    if size == "U":
        return v >> 4 & 15
    if size == "K":
        return bin(v).count("1")
    if size in "MNOPQRST" and size:
        return v >> "MNOPQRST".index(size) & 1
    return v


def _value(o, read, offset):
    if o[0] == "val":
        return o[1]
    return _read(read, o[1], o[2] + offset)


def _cmp(a, op, b):
    return {"=": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _group_true(conds, read):
    add, offset, chain = 0, 0, None  # chain: (이전 결과, 'N'|'O')
    for flag, left, op, right in conds:
        lv = _value(left, read, offset)
        if flag in ("A", "B", "I") and op:
            rv = _value(right, read, offset)
            lv = lv * rv if op == "*" else (lv // rv if rv else 0) if op == "/" else lv & rv
        if flag == "A":
            add += lv
            offset = 0
            continue
        if flag == "B":
            add -= lv
            offset = 0
            continue
        if flag == "I":
            offset += lv
            continue
        r = _cmp(add + lv, op, _value(right, read, offset))
        add, offset = 0, 0
        if chain is not None:
            r = (chain[0] and r) if chain[1] == "N" else (chain[0] or r)
        if flag in ("N", "O"):
            chain = (r, flag)
            continue
        chain = None
        if not r:
            return False
    return True


def evaluate(groups, read):
    """read(addr, n) -> bytes. 코어가 참이고 (대안이 있으면) 대안 하나가 참이면 True."""
    core, alts = groups[0], groups[1:]
    if not _group_true(core, read):
        return False
    return not alts or any(_group_true(a, read) for a in alts)


def addresses(logic):
    """조건 안의 메모리 주소들"""
    return [int(m.group(2), 16) for m in MEMREF.finditer(logic)]


def rewrite(logic, mapper, prefix=""):
    """메모리 주소를 mapper(가상 주소)->실제 주소 로 바꾸고, 조건마다 prefix(AddAddress 등)를 붙인다.
    그룹이 하나인 조건만 (네이티브 변환은 코어 조건만)."""
    if "S" in logic:
        raise RcError("네이티브 변환은 그룹 하나만")
    out = []
    for c in logic.split("_"):
        c = MEMREF.sub(lambda m: f"0x{m.group(1)}{mapper(int(m.group(2), 16)):06x}", c)
        out.append(prefix + c)
    return "_".join(out)
