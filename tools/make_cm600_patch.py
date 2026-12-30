"""make_cm600_patch.py: derive patches/cm600_v1819w.sncpatch.json from the CM110 patch.

On a CM600 the scan image is kept in heap 3, at 0x4xxxxxxx (seen: 0x4359ad14). The vendor read
handler (0xC0/0xC1, in the code cave at 0x843e2200) only accepts 0x84000000..0x85000000 (flash)
and 0x88000000..0x8c000000 (CM110 RAM), so the scan cannot be downloaded.

The CM600 patch is the CM110 patch with the 31-word range check of that handler
(0x843e2344..0x843e23bc, inside the cave's "raw" hunk, i.e. SnowCut's own bytes) rewritten to
also accept 0x40000000..0x50000000. Nothing else changes: the code that follows (0x843e23c0) is
untouched. No vendor bytes are read from or written into the patch file; the stock .upf is only
used to compute and check output_sha256.

    python -m tools.make_cm600_patch SNC0001V1819W.upf
    python -m tools.apply_patch SNC0001V1819W.upf -o SNC0001V1819W_cm600.upf \\
        --patch patches/cm600_v1819w.sncpatch.json

Checks: the CM110 patch reproduces its own output_sha256 first, then the CM600 image differs
from it only in the 124 rewritten bytes and the header checksum.
"""
import argparse, copy, hashlib, json, os

from tools import apply_patch

SRC = os.path.join("patches", "cm110_v1819w.sncpatch.json")
DST = os.path.join("patches", "cm600_v1819w.sncpatch.json")

MEMBASE, HDR = 0x84060000, 0x100
CAVE = 0x843e2200                       # where the cave's raw hunk lands in memory
START, OK, REJ = 0x843e2344, 0x843e23c0, 0x843e245c
REGIONS = [(0x8400, 0x8500), (0x8800, 0x8c00), (0x4000, 0x5000)]   # [lo, hi) upper halves
T0, T1, T2, S1 = 8, 9, 10, 17


def lui(rt, imm): return 0x3C000000 | rt << 16 | imm
def sltu(rd, rs, rt): return rs << 21 | rt << 16 | rd << 11 | 0x2B
def br(op, pc, target):
    off = (target - (pc + 4)) >> 2
    assert -0x8000 <= off < 0x8000 and (target - pc) % 4 == 0
    return op | (off & 0xFFFF)
def bnez(rs, pc, t): return br(0x14000000 | rs << 21, pc, t)
def beqz(rs, pc, t): return br(0x10000000 | rs << 21, pc, t)


def range_check():
    """s1 = address, t2 = end (address + length). Accepted range -> OK, else -> REJ.
    Per region (9 words): address < lo -> next; address >= hi -> next; end > hi -> reject (the
    end must stay in the same region); else OK. Delay slots only preload t0/t1."""
    words = [0, 0, 0, 0]                # 0x2344..0x2350: nop (t2 is computed at 0x2340)
    pc = START + 16
    for i, (lo, hi) in enumerate(REGIONS):
        last = i == len(REGIONS) - 1
        nxt = REJ if last else pc + 36
        code = [lambda p: lui(T0, lo), lambda p: sltu(T1, S1, T0), lambda p: bnez(T1, p, nxt),
                lambda p: lui(T0, hi), lambda p: sltu(T1, S1, T0), lambda p: beqz(T1, p, nxt),
                lambda p: sltu(T1, T0, T2)]
        code += ([lambda p: bnez(T1, p, REJ), lambda p: 0] if last
                 else [lambda p: beqz(T1, p, OK), lambda p: 0])
        for f in code:
            words.append(f(pc))
            pc += 4
    assert pc == OK, hex(pc)
    return b"".join(w.to_bytes(4, "big") for w in words)


def sha(b): return hashlib.sha256(bytes(b)).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("stock", help="your original firmware .upf (only used to check the result)")
    ap.add_argument("--src", default=SRC)
    ap.add_argument("-o", "--out", default=DST)
    a = ap.parse_args(argv)

    patch = json.load(open(a.src, encoding="utf-8"))
    stock = open(a.stock, "rb").read()
    target = apply_patch.find_target(patch, stock)
    ref = apply_patch.apply_to_bytes(stock, target)
    if sha(ref) != target["output_sha256"]:
        raise apply_patch.PatchError("the CM110 patch does not reproduce its own output")

    out_patch = copy.deepcopy(patch)
    t2 = apply_patch.find_target(out_patch, stock)
    raw = [h for h in t2["hunks"] if h["kind"] == "raw"]
    assert len(raw) == 1, "expected one raw hunk (the code cave)"
    raw = raw[0]
    assert CAVE == MEMBASE + raw["file_offset"] - HDR, "the cave is not where expected"
    blob = bytearray(bytes.fromhex(raw["new"]))
    off = START - CAVE
    old, new = bytes(blob[off:OK - CAVE]), range_check()
    assert len(new) == len(old) == OK - START == 124
    if old[-36:-32] != bytes.fromhex("3c088c00"):
        raise apply_patch.PatchError("range check in the cave is not the one this script rewrites")
    blob[off:off + len(new)] = new
    raw["new"] = blob.hex()

    data = apply_patch.apply_to_bytes(stock, t2)
    lo, hi = raw["file_offset"] + off, raw["file_offset"] + off + len(new)
    outside = [i for i in range(len(ref)) if ref[i] != data[i] and not lo <= i < hi]
    assert len(ref) == len(data) and all(i < HDR for i in outside), \
        "bytes changed outside the range check and the header"
    t2["output_sha256"] = sha(data)
    out_patch["targets"] = [t2]
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out_patch, f, indent=1)
        f.write("\n")
    print("wrote %s (output sha256 %s)" % (a.out, t2["output_sha256"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
