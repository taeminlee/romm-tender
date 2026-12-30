"""Shared PC-98 achievement evaluator (RomM RA and Tender)."""

import hb_ra_rc

VSPAN = 1 << 20
ACH_BASE = 900_000_000

def _true_any(d, logic, files, state):
    """logic 이 쓰는 영역마다, 그 영역의 파일 하나씩 올려 평가 → 하나라도 참이면 True"""
    groups = hb_ra_rc.parse(logic)
    used = sorted({a // VSPAN for a in hb_ra_rc.addresses(logic)})
    regs = d["regions"]
    names = []
    for ri in used:
        for f in regs[ri]["files"]:
            if f not in names and files.get(f):
                names.append(f)
        if regs[ri]["state"] and state and "<state>" not in names:
            names.append("<state>")
    for f in names:
        data = state if f == "<state>" else files[f]
        mounted = {ri for ri in used if (f == "<state>" and regs[ri]["state"]) or f in regs[ri]["files"]}

        def read(addr, n, data=data, mounted=mounted):
            ri, off = addr // VSPAN, addr % VSPAN
            return data[off:off + n] if ri in mounted else b""

        if hb_ra_rc.evaluate(groups, read):
            return True
    return False


def earned_ids(rom_id, d, files, state=None):
    """디스크 파일들(+ 스테이트 변수표)로 달성한 도전과제 ID"""
    out = []
    for a in d["achievements"]:
        dk = a.get("disk")
        if dk and dk.get("none"):
            continue
        if dk and "count" in dk:
            ok = sum(1 for c in dk["count"] if _true_any(d, c, files, state)) >= dk["need"] and dk["count"]
        else:
            ok = bool(a.get("logic")) and _true_any(d, a["logic"], files, state)
        if ok:
            out.append(ACH_BASE + int(rom_id) * 1000 + a["k"])
    return out


