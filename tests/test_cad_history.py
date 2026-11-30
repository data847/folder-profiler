"""Build-history check (cad_history.py) and its place in the CAD scan workbook, on synthetic Solid Edge parts.
Run: python tests/test_cad_history.py"""
import io
import os
import re
import struct
import sys
import tempfile
import uuid
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cad_history as ch  # noqa: E402
import cad_scan as cs  # noqa: E402
import file_profiler as fp  # noqa: E402

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
FREE, ENDC = 0xFFFFFFFF, 0xFFFFFFFE
PART = "23c52e80-4698-11ce-b307-0800363a1e02"
SHEET = "dd8522e0-2375-11d0-ac05-080036fd1802"
ASM = "00c6bf00-483b-11ce-951a-08003601be52"
bad = []


def check(label, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + f"{label}: {got}" + ("" if ok else f"   (wanted {want})"))
    bad.append(not ok)


def ole(clsid, streams=None, storages=None):
    """Compound file with a root class id, top-level streams and one level of storages. Every stream is padded to 4096 bytes (no mini-stream)."""
    streams, storages = streams or {}, storages or {}
    top = [(n, "s", v) for n, v in streams.items()] + [(n, "d", v) for n, v in storages.items()]
    ents = [None]                                   # root, filled in below
    plan = []                                       # (index, name, type, bytes, child index)
    for n, kind, v in top:
        ents.append((n, kind, v))
    flat = [("Root Entry", 5, b"", FREE)]
    idx = {}
    # entries: root, top-level items, then storage children
    for n, kind, v in top:
        idx[n] = len(flat)
        flat.append((n, 1 if kind == "d" else 2, b"" if kind == "d" else v, FREE))
    children = {}
    for n, kind, v in top:
        if kind == "d":
            first = len(flat)
            for k, (cn, cv) in enumerate(v.items()):
                flat.append((cn, 2, cv, FREE))
            children[n] = (first, len(v))
    nd = len(flat)
    dir_secs = (nd * 128 + 511) // 512
    padded = {i: (e[2].ljust(4096, b"\x00") if len(e[2]) < 4096 else e[2]) for i, e in enumerate(flat) if e[1] == 2}
    sizes = {i: max(len(flat[i][2]), 4096) for i in padded}
    nxt = 1 + dir_secs
    starts, nsec = {}, {}
    for i in padded:
        nsec[i] = (len(padded[i]) + 511) // 512
        starts[i] = nxt
        nxt += nsec[i]
    assert nxt <= 128, "test file too big for one FAT sector"
    fat = [FREE] * 128
    fat[0] = 0xFFFFFFFD
    for k in range(dir_secs):
        fat[1 + k] = 2 + k if k < dir_secs - 1 else ENDC
    for i in padded:
        for k in range(nsec[i]):
            fat[starts[i] + k] = starts[i] + k + 1 if k < nsec[i] - 1 else ENDC

    def entry(name, typ, start, size, left=FREE, right=FREE, child=FREE, clsid=None):
        nb = name.encode("utf-16le") + b"\x00\x00"
        e = bytearray(128)
        e[:len(nb)] = nb
        struct.pack_into("<H", e, 0x40, len(nb))
        e[0x42] = typ
        struct.pack_into("<III", e, 0x44, left, right, child)
        if clsid:
            e[0x50:0x60] = uuid.UUID(clsid).bytes_le
        struct.pack_into("<IQ", e, 0x74, start if typ in (2,) else (ENDC if typ == 5 else 0), size)
        return bytes(e)
    out = []
    top_idx = [idx[n] for n, _k, _v in top]
    out.append(entry("Root Entry", 5, 0, 0, child=top_idx[0] if top_idx else FREE, clsid=clsid))
    for i in range(1, len(flat)):
        n, typ, v, _c = flat[i]
        right = FREE
        if i in top_idx and top_idx.index(i) + 1 < len(top_idx):
            right = top_idx[top_idx.index(i) + 1]
        child = FREE
        for sn, (first, cnt) in children.items():
            if idx[sn] == i:
                child = first
        for sn, (first, cnt) in children.items():           # siblings inside a storage
            if first <= i < first + cnt and i + 1 < first + cnt:
                right = i + 1
        out.append(entry(n, typ, starts.get(i, 0), sizes.get(i, 0), right=right, child=child))
    dirb = b"".join(out).ljust(dir_secs * 512, b"\x00")
    hdr = bytearray(512)
    hdr[:8] = MAGIC
    struct.pack_into("<HH", hdr, 0x18, 0x3E, 3)
    struct.pack_into("<H", hdr, 0x1C, 0xFFFE)
    struct.pack_into("<HH", hdr, 0x1E, 9, 6)
    struct.pack_into("<8I", hdr, 0x2C, 1, 1, 0, 4096, ENDC, 0, ENDC, 0)
    struct.pack_into("<109I", hdr, 0x4C, *([0] + [FREE] * 108))
    body = b"".join(padded[i].ljust(nsec[i] * 512, b"\x00") for i in padded)
    return bytes(hdr) + struct.pack("<128I", *fat) + dirb + body


def part(features, geo=b"solid", geo_name="STREAM0.P_B", clsid=PART, fmt=110, sketch=True):
    streams = {"DocVersion2": struct.pack("<HH", 0, fmt), "PSMcluster1": b"\x00" + b"\x00".join(f.encode() for f in features) + b"\x00"}
    if sketch:
        streams["PSMtypetable"] = b"CLSID_JProfile"
    return ole(clsid, streams, {"PARASOLID": {geo_name: geo}} if geo is not None else None)


def res(name, data):
    r = ch.check_bytes(name, data)
    return r["result"] if r else None


# ---- the decision rules, one part each
check("sketch protrusion + cutout + hole: HISTORY", res("a.par", part(["JMProtrusionFunction", "JMCutoutFunction", "JMHoleFunction", "JMCoordinateSystemBindFunction"])), "HISTORY")
r = ch.check_bytes("a.par", part(["JMProtrusionFunction", "JMHoleFunction"]))
check("evidence names the features and the format", (sorted(r["evidence"]["design_features"]), r["evidence"]["format"]), (["extruded protrusion", "hole"], 110))
check("sheet metal tab: HISTORY", res("a.psm", part(["JMBaseTabFunction", "JMSheetMetalCutoutFunction"], clsid=SHEET)), "HISTORY")
check("imported body + features on top: PARTIAL_HISTORY", res("a.par", part(["JMBodyFeatureAssocFunc", "JMRoundFunction"])), "PARTIAL_HISTORY")
check("features + Direct Edit: PARTIAL_HISTORY (never HISTORY)", res("a.par", part(["JMProtrusionFunction", "SEDirectEditFeatureAssocFunc"])), "PARTIAL_HISTORY")
check("only an imported body: NO_HISTORY", res("a.par", part(["JMBodyFeatureAssocFunc"])), "NO_HISTORY")
check("only a Direct Edit solid: NO_HISTORY", res("a.par", part(["SEDirectEditFeatureAssocFunc"])), "NO_HISTORY")
check("copy of another part (Part Copy): NO_HISTORY", res("a.par", part(["JMPartCopyFunction"])), "NO_HISTORY")
check("protrusion but import tags in the geometry: PARTIAL_HISTORY", res("a.par", part(["JMProtrusionFunction"], geo=b"x ATTRIB_XPARASOLID y")), "PARTIAL_HISTORY")
check("protrusion but the body is a plain solid (STREAM0.X_B): not HISTORY", res("a.par", part(["JMProtrusionFunction"], geo_name="STREAM0.X_B")) != "HISTORY", True)
check("a feature type never seen: UNKNOWN, never HISTORY", res("a.par", part(["JMProtrusionFunction", "JMBrandNewFeatureFunction"])), "UNKNOWN")
check("only holes and rounds (nothing creates the solid): UNKNOWN", res("a.par", part(["JMHoleFunction", "JMRoundFunction"])), "UNKNOWN")
check("no model data at all (empty part): NO_HISTORY", res("a.par", ole(PART, {"DocVersion2": struct.pack("<HH", 0, 110)})), "NO_HISTORY")
check("assembly document: ASSEMBLY", res("a.asm", ole(ASM, {"Contents": b"x"})), "ASSEMBLY")
check("a cut-short file named .par: UNREADABLE", res("a.par", part(["JMProtrusionFunction"])[:700]), "UNREADABLE")
check("text named .par: UNREADABLE", res("a.par", b"hello, not a CAD file"), "UNREADABLE")
check("0-byte named .par: UNREADABLE", res("a.par", b""), "UNREADABLE")
check("STEP: NO_HISTORY", res("a.stp", b"ISO-10303-21;\nDATA;\nENDSEC;\n"), "NO_HISTORY")
check("same bytes, same answer (deterministic)", res("a.par", part(["JMProtrusionFunction"])), res("b.par", part(["JMProtrusionFunction"])))
check("the name is never used: a part saved as .txt is still judged", res("renamed.txt", part(["JMProtrusionFunction"])), "HISTORY")

# ---- inside the scan workbook
with tempfile.TemporaryDirectory() as t:
    src = os.path.join(t, "Supplier")

    def put(rel, data):
        p = os.path.join(src, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
    def gb(seed):                                   # distinct solid bodies: near-equal ones are merged as re-saved copies (rule 1.4)
        return bytes((seed * 31 + i * 7) % 251 for i in range(20000))
    hist = part(["JMProtrusionFunction", "JMHoleFunction"], geo=gb(1))
    put("JobA/3D/BRACKET.par", hist)
    put("JobA/3D/BRACKET COPY.par", hist)                                                     # identical: a copy, not counted twice
    put("JobA/3D/PLATE.par", part(["JMProtrusionFunction", "JMCutoutFunction"], geo=gb(2)))   # second HISTORY part (different body)
    put("JobA/3D/SOLIDBODY.par", part(["JMBodyFeatureAssocFunc"], geo=gb(3)))          # NO_HISTORY
    put("JobA/3D/HYBRID.par", part(["JMBodyFeatureAssocFunc", "JMHoleFunction"], geo=gb(4)))  # PARTIAL_HISTORY
    put("JobA/3D/ODD.par", part(["JMProtrusionFunction", "JMOddThingFunction"], geo=gb(5)))      # UNKNOWN
    put("JobA/3D/BLANK.par", ole(PART, {"Contents": b"x" * 100}))                              # no body: blank, never assessed
    put("JobA/3D/BASE.sldprt", b"SW" * 50)                                                      # other CAD format: not assessed
    put("JobA/3D/TOP.asm", ole(ASM, {"Components": "PLATE.par".encode("utf-16le") + b"\x00\x00\x00\x00"}))
    xlsx, nproj, nfiles, problems = cs.scan(src, os.path.join(t, "out"), log=lambda *_: None, workers=2, host=fp, checkpoint=lambda: None)
    with open(xlsx, "rb") as fh:
        z = zipfile.ZipFile(io.BytesIO(fh.read()))

    def sheet(n):
        xml = z.read(f"xl/worksheets/sheet{n}.xml").decode()
        rows = []
        for rw in re.findall(r"<row [^>]*>(.*?)</row>", xml, re.S):
            cells = {}
            for m in re.finditer(r'<c r="([A-Z]+)\d+"[^>]*?(?:/>|>(.*?)</c>)', rw, re.S):
                inner = m.group(2) or ""
                t_ = re.search(r"<t[^>]*>(.*?)</t>", inner, re.S)
                v = re.search(r"<v>(.*?)</v>", inner, re.S)
                cells[m.group(1)] = (t_.group(1) if t_ else (v.group(1) if v else "")).replace("&amp;", "&")
            rows.append(cells)
        return rows
    wbx = z.read("xl/workbook.xml").decode()
    names = [s.split('"')[0] for s in wbx.split('<sheet name="')[1:]]
    check("Part History is the last sheet", names[-1], "Part History")
    proj = sheet(3)
    prows = [r for r in proj[3:] if r.get("A")]
    print("projects:", [(r.get("A"), r.get("B")) for r in prows])
    a = prows[0]
    check("Projects: five build-history columns AR..AV (HISTORY, PARTIAL, NO_HISTORY, UNKNOWN, UNREADABLE)",
          [int(float(a.get(c) or 0)) for c in ("AR", "AS", "AT", "AU", "AV")], [2, 1, 1, 1, 0])
    check("Projects: header names", [proj[2].get(c) for c in ("AR", "AV")], ["HISTORY", "UNREADABLE"])
    tot = proj[-1]
    check("All-projects row sums the columns", [int(float(tot.get(c) or 0)) for c in ("AR", "AS", "AT", "AU", "AV")], [2, 1, 1, 1, 0])
    ph = sheet(len(names))
    rows = {r.get("C"): r for r in ph[1:]}
    check("Part History lists exactly the real Solid Edge parts (no copy, no blank, no SolidWorks)",
          sorted(k for k in rows if not k.startswith("BRACKET")), ["HYBRID.par", "ODD.par", "PLATE.par", "SOLIDBODY.par"])
    check("copies are excluded from Part History (one of the two identical files)", sum(1 for k in rows if k.startswith("BRACKET")), 1)
    check("results per part", {k: v.get("F") for k, v in rows.items() if not k.startswith("BRACKET")},
          {"PLATE.par": "HISTORY", "SOLIDBODY.par": "NO_HISTORY", "HYBRID.par": "PARTIAL_HISTORY", "ODD.par": "UNKNOWN"})
    check("a reason is given for every row", all(v.get("G") for v in rows.values()), True)
    check("blank and other-format parts are not in Part History", any(k in rows for k in ("BLANK.par", "BASE.sldprt")), False)
    rm = " ".join(c for r in sheet(1) for c in r.values())
    check("Read Me explains the added metric", "Part build history (added)" in rm and "not in Field Logic" in rm, True)

print()
print("FAILED" if any(bad) else "all ok")
sys.exit(1 if any(bad) else 0)
