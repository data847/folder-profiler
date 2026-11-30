"""Build-history check for Solid Edge parts (does the part remember how it was built?).

Adapted from cad_history_check.py 3.0 (2026-11-30), supplied by the LH2 team (README: "for the sales and data team"). The analysis code below
(the OLE reader, the reviewed feature-class lists and the decision rules) is theirs and is kept unchanged; only the folder walking, the zip handling
and the report writing of the original were left out, because the CAD scan already does those.

check_bytes(name, data) -> {"kind", "result", "reason", "evidence"} or None (not CAD):
    HISTORY / PARTIAL_HISTORY / NO_HISTORY / UNKNOWN / UNREADABLE   for Solid Edge parts and sheet metal,
    ASSEMBLY / DRAWING for other Solid Edge documents, NO_HISTORY for STEP / IGES / Parasolid, OTHER_CAD for other CAD formats.
HISTORY needs positive evidence (a feature that creates material from a sketch, no imported / copied solid, no import marks, no Direct Edit);
an unknown feature type gives UNKNOWN, never HISTORY. Read-only, standard library only, the same bytes always give the same answer.
"""
import collections
import os
import re
import struct
import uuid

VERSION = "cad_history_check 3.0 (2026-11-30)"
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
END = 0xFFFFFFFA
NOSTREAM = 0xFFFFFFFF
MAX_FILE = 2 * 1024 ** 3            # a single file (or archive member) above 2 GB is reported, not read
# internal Solid Edge format numbers whose results were checked against Solid Edge itself (feature lists read on Windows, 2026-11-30)
VERIFIED_FORMATS = {17, 104, 106, 107, 108, 110}    # 295 parts: 106 x179, 107 x63, 108 x27, 17 x21, 104 x3, 110 x2

CLSID_TYPES = {
    "23c52e80-4698-11ce-b307-0800363a1e02": "part",
    "dd8522e0-2375-11d0-ac05-080036fd1802": "sheet_metal",
    "00c6bf00-483b-11ce-951a-08003601be52": "assembly",
    "016b11fb-cdc0-11ce-a035-08003601e53b": "drawing",
}
# reviewed function classes. DESIGN: (readable name, creates the base material from a sketch?)
DESIGN = {
    "JMProtrusionFunction": ("extruded protrusion", True), "JMRevolvedProtrusionFunction": ("revolved protrusion", True),
    "JMMultiSweepProtrusionFunction": ("swept protrusion", True), "JMLoftedProtrusionFunction": ("lofted protrusion", True),
    "JMHelixProtrusionFunction": ("helix protrusion", True), "JMBaseTabFunction": ("sheet metal tab", True),
    "JMBaseContourFlangeFunction": ("contour flange", True), "JMContourFlangeFunction": ("contour flange", True),
    "JMLoftedFlangeAssocFunc": ("lofted flange", True), "JMSyncFlatFeatureAssocFunction": ("sheet metal flat (synchronous tab)", True),
    "JMThickenAssocFunc": ("thicken", True), "JMThickenBindFunc": ("thicken", True),
    "JMCutoutFunction": ("extruded cutout", False), "JMRevolvedCutoutFunction": ("revolved cutout", False),
    "JMMultiSweepCutoutFunction": ("swept cutout", False), "JMLoftedCutoutFunction": ("lofted cutout", False),
    "JMHelixCutoutFunction": ("helix cutout", False), "JMSheetMetalCutoutFunction": ("sheet metal cutout", False),
    "JMHoleFunction": ("hole", False), "JMThreadFunction": ("thread", False), "JMSlotAssocFunction": ("slot", False),
    "JMRoundFunction": ("round", False), "JMChamferFunction": ("chamfer", False), "JMBreakCornerFunction": ("break corner", False),
    "JMCloseCornerAssocFunction": ("close corner", False), "JMHemAssocFunction": ("hem", False), "JMDimpleAssocFunction": ("dimple", False),
    "JMFlangeFunction": ("flange", False), "JMThinwallAssocFunctionNew": ("thin wall", False),
    "JMUserDefinedPatternFunction": ("pattern", False), "JMSmartPatternFunction": ("pattern", False), "JMFastPatternFunction": ("pattern", False),
    "JMFastPatternBindFunc": ("pattern", False), "JMGroupDummyFastPatternFunction": ("pattern", False), "SEPatternDefRectCircAssocFunc": ("pattern", False),
    "JMPattern3dCurveAssocFunc": ("pattern along a curve", False), "JMMirrorCopyFunction": ("mirror", False), "JMFastMirrorFunction": ("mirror", False),
    "JMExtrudedSurfaceAssocFunc": ("extruded surface", False), "JMRevolvedSurfaceAssocFunc": ("revolved surface", False),
}
SOURCE = {    # the solid comes from somewhere else
    "JMBodyFeatureAssocFunc": "imported solid body (Body feature, e.g. from STEP/IGES/Parasolid)",
    "JMPartCopyFunction": "copy of another part file (Part Copy): the history is in that other file",
}
DIRECT_EDIT = "SEDirectEditFeatureAssocFunc"
EDIT = {    # change an existing solid; never create one from a sketch
    "SEMoveFaceAssocFunction": "face move (synchronous edit)", DIRECT_EDIT: "direct edit",
    "JMScaleBodyFunction": "scale body", "JMBodyPatternFunction": "body pattern",
    "SEConvertPartToSMAssocFunction": "convert part to sheet metal", "SEConvertPartToSMSideThicknessFaceBindFunction": "convert part to sheet metal",
}
HELPER = {    # bookkeeping objects present in every kind of part (seen in all test data); they say nothing about history
    "JMCoordinateSystemBindFunction", "JMPartOwnerTransFunction", "JMTransmigrateAssocFunction", "SEPartSolveFunction",
    "JMDimToHoleDataUpdateFunc", "JMHoleDataToHole2dUpdateFunc", "SEMoveFaceAutoDimAssocFunction", "JMDummyComputeFunction",
    "JMCoordinateSystemAssocFunction", "JMThreadParamsToHoleDataUpdateFunc", "JMAutoDimCutSizeAssocFunc", "JMLoftAndSweepBindFunc",
    "JMPropertyAssocFunc", "JMLinearKeyPointFunction", "JMVertexMapComputeFunc", "JMSimplifiedBaseFeatureAssocCFunction",
    "SEVirtualEdgeBindingFunction", "JMProfileChainBindFunc", "JMFlangeBpFunc", "JMNewBRBpFunc", "JMNailBindFunction",
    "JMRoundPatchBindFunction", "JMCnstAssocFunc", "JMLoadAssocFunc", "JMCoordinateSystemAssocFunctionNotify", "JMCoordinateSystemAssocFunctionAsm",
}
FUNC_RE = re.compile(rb"(?:JM|SE|JS)[A-Za-z0-9_]*(?:Func|Function)[A-Za-z0-9_]*")
CLUSTER_RE = re.compile(r"PSMcluster\d+")
PART_NAME_RE = re.compile(r"\.(par|psm)( \(\d+\))?$", re.I)
SE_NAME_RE = re.compile(r"\.(par|psm|asm|dft)( \(\d+\))?$", re.I)
NEUTRAL_EXT = (".stp", ".step", ".igs", ".iges", ".x_t", ".x_b", ".xmt_txt", ".xmt_bin", ".sat", ".sab", ".stl", ".jt", ".3mf", ".obj", ".wrl", ".3dxml")
OTHER_CAD_EXT = {".sldprt": "SolidWorks part", ".sldasm": "SolidWorks assembly", ".slddrw": "SolidWorks drawing", ".catpart": "CATIA part",
                 ".catproduct": "CATIA assembly", ".catdrawing": "CATIA drawing", ".prt": "Creo or NX part", ".ipt": "Inventor part",
                 ".iam": "Inventor assembly", ".idw": "Inventor drawing", ".f3d": "Fusion part", ".dwg": "AutoCAD drawing", ".dxf": "DXF drawing",
                 ".3dm": "Rhino model", ".skp": "SketchUp model"}
ARCHIVE_EXT = (".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".cab", ".iso")
SKIP_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}


class Ole:
    """Minimal read-only OLE compound file reader (the container Solid Edge uses). Every failure raises ValueError."""

    def __init__(self, data):
        if len(data) < 512 or data[:8] != OLE_MAGIC:
            raise ValueError("not an OLE compound file")
        self.d = data
        major = struct.unpack_from("<H", data, 26)[0]
        if struct.unpack_from("<H", data, 28)[0] != 0xFFFE:
            raise ValueError("damaged header (byte order mark)")
        shift = struct.unpack_from("<H", data, 30)[0]
        if (major, shift) not in ((3, 9), (4, 12)):
            raise ValueError("damaged header (version %d, sector shift %d)" % (major, shift))
        self.ssz = 1 << shift
        self.mssz = 1 << struct.unpack_from("<H", data, 32)[0]
        if self.mssz != 64:
            raise ValueError("damaged header (mini sector size)")
        n_fat = struct.unpack_from("<I", data, 44)[0]
        dir_start = struct.unpack_from("<I", data, 48)[0]
        self.cutoff = struct.unpack_from("<I", data, 56)[0]
        self.mfat_start = struct.unpack_from("<I", data, 60)[0]
        difat = struct.unpack_from("<I", data, 68)[0]
        n_difat = struct.unpack_from("<I", data, 72)[0]
        fat_secs = [x for x in struct.unpack_from("<109I", data, 76) if x < END]
        seen = set()
        for _ in range(n_difat):
            if difat >= END or difat in seen:
                break
            seen.add(difat)
            vals = struct.unpack("<%dI" % (self.ssz // 4), self.sec(difat))
            fat_secs += [x for x in vals[:-1] if x < END]
            difat = vals[-1]
        if n_fat != len(fat_secs):
            raise ValueError("damaged header (%d FAT sectors declared, %d listed)" % (n_fat, len(fat_secs)))
        self.fat = []
        for f in fat_secs:
            self.fat += struct.unpack("<%dI" % (self.ssz // 4), self.sec(f))
        dirb = b"".join(self.sec(x) for x in self.chain(dir_start))
        self.entries = []
        for k in range(len(dirb) // 128):
            e = dirb[k * 128:(k + 1) * 128]
            nl = struct.unpack_from("<H", e, 64)[0]
            if e[66] == 0 or nl < 2 or nl > 64:
                self.entries.append(None)
                continue
            left, right, child = struct.unpack_from("<III", e, 68)
            self.entries.append({"name": e[:nl - 2].decode("utf-16-le", "replace"), "type": e[66], "clsid": str(uuid.UUID(bytes_le=bytes(e[80:96]))),
                                 "left": left, "right": right, "child": child, "start": struct.unpack_from("<I", e, 116)[0],
                                 "size": struct.unpack_from("<Q", e, 120)[0] if self.ssz == 4096 else struct.unpack_from("<I", e, 120)[0]})
        if not self.entries or not self.entries[0] or self.entries[0]["type"] != 5:
            raise ValueError("damaged directory (no root entry)")
        self.root = self.entries[0]
        self._mini = None

    def sec(self, i):
        o = (i + 1) * self.ssz
        if o + self.ssz > len(self.d):
            raise ValueError("file is cut short (sector %d beyond the end)" % i)
        return self.d[o:o + self.ssz]

    def chain(self, s):
        out, seen = [], set()
        while s < END:
            if s >= len(self.fat) or s in seen:
                raise ValueError("broken sector chain")
            seen.add(s)
            out.append(s)
            s = self.fat[s]
        return out

    def top_level(self):
        """streams and storages directly under the root (the directory is a tree; nested storages are NOT included)."""
        out, todo, seen = [], [self.root["child"]], set()
        while todo:
            i = todo.pop()
            if i == NOSTREAM or i in seen:
                continue
            if i >= len(self.entries) or self.entries[i] is None:
                raise ValueError("damaged directory tree")
            seen.add(i)
            e = self.entries[i]
            out.append(e)
            todo += [e["left"], e["right"]]
        return sorted(out, key=lambda e: e["name"])

    def tree(self):
        """{"/name" or "/storage/name": entry} for the whole directory tree (loop-safe)."""
        out, todo, seen = {}, [(self.root["child"], "")], set()
        while todo:
            i, pre = todo.pop()
            if i == NOSTREAM or i in seen:
                continue
            if i >= len(self.entries) or self.entries[i] is None:
                raise ValueError("damaged directory tree")
            seen.add(i)
            e = self.entries[i]
            path = pre + "/" + e["name"]
            out[path] = e
            todo += [(e["left"], pre), (e["right"], pre)]
            if e["type"] == 1:
                todo.append((e["child"], path))
        return out

    def read(self, e):
        if e["size"] > len(self.d):
            raise ValueError("stream %s larger than the file" % e["name"])
        if e["size"] < self.cutoff:
            if self._mini is None:
                self._mini = b"".join(self.sec(x) for x in self.chain(self.root["start"]))
                self._mfat = []
                for x in self.chain(self.mfat_start):
                    self._mfat += struct.unpack("<%dI" % (self.ssz // 4), self.sec(x))
            buf, s, seen = [], e["start"], set()
            while s < END:
                if s >= len(self._mfat) or s in seen:
                    raise ValueError("broken mini-stream chain")
                seen.add(s)
                buf.append(self._mini[s * self.mssz:(s + 1) * self.mssz])
                s = self._mfat[s]
            out = b"".join(buf)[:e["size"]]
        else:
            out = b"".join(self.sec(x) for x in self.chain(e["start"]))[:e["size"]]
        if len(out) < e["size"]:
            raise ValueError("stream %s is cut short" % e["name"])
        return out


def analyse_part(ole, doc):
    """Part / sheet metal analysis -> (result, reason, evidence). Raises ValueError on damage."""
    tree = ole.tree()
    st = {p[1:]: e for p, e in tree.items() if e["type"] == 2 and p.count("/") == 1}    # top-level streams (model objects, version)
    geo = {p.split("/")[-1]: e for p, e in tree.items() if e["type"] == 2 and p.startswith("/PARASOLID/")}    # the solid geometry
    ev = {"format": None, "design_features": {}, "body_sources": [], "edits": [], "unknown_classes": [], "plain_solid_stream": "STREAM0.X_B" in geo,
          "import_tags": False, "sketches": False, "model_streams": 0}
    if "DocVersion2" in st:
        v = ole.read(st["DocVersion2"])
        if len(v) >= 4:
            ev["format"] = struct.unpack_from("<H", v, 2)[0]
    funcs = collections.Counter()
    clusters = [e for n, e in st.items() if CLUSTER_RE.fullmatch(n)]
    ev["model_streams"] = len(clusters)
    for e in clusters:
        funcs.update(m.decode() for m in FUNC_RE.findall(ole.read(e)))
    if "PSMtypetable" in st:
        ev["sketches"] = b"CLSID_JProfile" in ole.read(st["PSMtypetable"])
    for n, e in sorted(geo.items()):    # every body stream (STREAM0.P_B, STREAM0S2.P_B ...): import tags in any of them count
        if n.endswith(".P_B") and b"ATTRIB_XPARASOLID" in ole.read(e):
            ev["import_tags"] = True
    ev["plain_solid_stream"] = any(n.endswith(".X_B") for n in geo)
    design, base = collections.Counter(), False
    for fn, n in funcs.items():
        if fn in DESIGN:
            design[DESIGN[fn][0]] += n
            base = base or DESIGN[fn][1]
    ev["design_features"] = dict(sorted(design.items()))
    ev["edits"] = sorted(set(EDIT[f] for f in funcs if f in EDIT))
    ev["unknown_classes"] = sorted(f for f in funcs if f not in DESIGN and f not in SOURCE and f not in EDIT and f not in HELPER)
    marks = []
    if ev["plain_solid_stream"]:
        marks.append("body stored as a plain solid (STREAM0.X_B)")
    if ev["import_tags"]:
        marks.append("geometry carries import tags (ATTRIB_XPARASOLID)")
    srcs = [SOURCE[f] for f in sorted(SOURCE) if funcs.get(f)]
    # Direct Edit is how Solid Edge stores an imported solid that was edited; in a part built from features it is a change made outside the
    # feature tree. Either way the features do not describe the whole shape, so a Direct Edit never allows HISTORY.
    if funcs.get(DIRECT_EDIT):
        srcs.append("solid edited directly (Direct Edit): " + ("the shape was changed outside the feature tree" if base and not marks else "not built from features"))
    ev["body_sources"] = srcs
    ev["marks"] = marks
    feats = ", ".join(ev["design_features"]) or "none"
    note = (" Import marks: " + "; ".join(marks) + ".") if marks else ""
    if ev["edits"]:
        note += " Edits present: %s." % ", ".join(ev["edits"])
    dtxt = doc.replace("_", " ")
    if not clusters and not geo:
        return "NO_HISTORY", "no solid model inside the file (only %s): nothing to read." % (", ".join(sorted(st)[:4]) or "an empty container"), ev
    if not clusters or not funcs:
        return "UNKNOWN", "Solid Edge %s, but its model data was not found (no feature objects): check by hand.%s" % (dtxt, note), ev
    if ev["unknown_classes"]:
        return "UNKNOWN", ("feature type(s) never seen in the test data: %s. Check by hand (design features found: %s).%s"
                           % (", ".join(ev["unknown_classes"]), feats, note)), ev
    if base and funcs.get(DIRECT_EDIT) and not marks and len(srcs) == 1:
        return "PARTIAL_HISTORY", ("design features (%s) plus a Direct Edit: part of the shape was changed outside the feature tree, so the features do "
                                   "not describe the whole part.%s" % (feats, note)), ev
    if (srcs or marks) and base:
        return "PARTIAL_HISTORY", ("design features (%s), but the solid did not start from them: %s. The base shape cannot be rebuilt from features.%s"
                                   % (feats, "; ".join(srcs) or "import marks in the geometry", note)), ev
    if srcs or marks:
        if design:
            return "PARTIAL_HISTORY", ("some design features (%s) on top of a solid without history: %s.%s"
                                       % (feats, "; ".join(srcs) or "import marks in the geometry", note)), ev
        return "NO_HISTORY", "no design features; the solid is: %s.%s" % ("; ".join(srcs) or "a plain solid (see marks)", note), ev
    if base:
        why = "solid built by design features (%s)." % feats
        if not ev["sketches"]:
            why += " Note: no sketch objects found."
        return "HISTORY", why + (" Edits present: %s." % ", ".join(ev["edits"]) if ev["edits"] else ""), ev
    if design:
        return "UNKNOWN", "design features (%s) but no feature that creates the base solid and no imported body found: check by hand.%s" % (feats, note), ev
    if ev["edits"]:
        return "NO_HISTORY", "no design features; only edits (%s) without a solid built from features." % ", ".join(ev["edits"]), ev
    return "NO_HISTORY", "no design features and no solid source (empty part or reference geometry only).", ev


def sniff(name, data):
    """-> (kind, detail, ole) from the content first; the name is only used for files that are not CAD by content."""
    low = os.path.basename(name).lower()
    ext = os.path.splitext(low)[1]
    if data[:8] == OLE_MAGIC:
        try:
            ole = Ole(data)
        except ValueError as e:
            if SE_NAME_RE.search(low) or ext in OTHER_CAD_EXT:
                return "damaged", str(e), None
            return None, None, None    # an OLE file of another program (Office, .cfg ...): not CAD
        doc = CLSID_TYPES.get(ole.root["clsid"])
        if doc:
            return "solid_edge", doc, ole
        try:
            has_model = any(CLUSTER_RE.fullmatch(p[1:]) for p, e in ole.tree().items() if e["type"] == 2)
        except ValueError:
            has_model = False
        if has_model:
            return "se_unknown_type", ole.root["clsid"], None
        if ext in OTHER_CAD_EXT:
            return "other_cad", OTHER_CAD_EXT[ext], None
        if SE_NAME_RE.search(low):
            return "damaged", "named like a Solid Edge file but it is an OLE file of another program (class %s)" % ole.root["clsid"], None
        return None, None, None
    head = data[:2048]
    if head.startswith(b"ISO-10303-21"):
        return "neutral", "STEP", None
    if b"**ABCDEFGHIJKLMNOPQRSTUVWXYZ" in head[:200] or head.startswith(b"PS\x00\x00"):
        return "neutral", "Parasolid", None
    if re.match(rb"[^\r\n]{72}S[ 0]*1\s*[\r\n]", head):
        return "neutral", "IGES", None
    if ext in NEUTRAL_EXT:
        return "neutral", ext[1:].upper(), None
    for k, v in OTHER_CAD_EXT.items():
        if low.endswith(k):
            return "other_cad", v, None
    if SE_NAME_RE.search(low):
        return "damaged", "named like a Solid Edge file but its content is not (%s)" % (
            "empty file" if not data else ("all zero bytes" if not data.strip(b"\x00") else "unknown content")), None
    return None, None, None


def check_bytes(name, data):
    """-> row dict (result, reason, evidence ...) or None when the file is not CAD."""
    kind, detail, ole = sniff(name, data)
    if kind is None:
        return None
    if kind == "solid_edge":
        if detail in ("part", "sheet_metal"):
            try:
                res, why, ev = analyse_part(ole, detail)
            except ValueError as e:
                return {"kind": "Solid Edge %s" % detail.replace("_", " "), "result": "UNREADABLE", "reason": "damaged Solid Edge file: %s" % e, "evidence": {}}
            return {"kind": "Solid Edge %s" % detail.replace("_", " "), "result": res, "reason": why, "evidence": ev}
        label = {"assembly": "ASSEMBLY", "drawing": "DRAWING", "weldment": "WELDMENT"}[detail]
        return {"kind": "Solid Edge %s" % detail, "result": label, "reason": "no part history of its own; its part files are checked one by one", "evidence": {}}
    if kind == "se_unknown_type":
        return {"kind": "Solid Edge (unknown document type)", "result": "UNKNOWN",
                "reason": "Solid Edge model data, but a document type not in the test data (class %s): check by hand" % detail, "evidence": {}}
    if kind == "damaged":
        part = bool(PART_NAME_RE.search(os.path.basename(name)))
        return {"kind": "Solid Edge %s (damaged)" % ("part" if part else "file"), "result": "UNREADABLE", "reason": detail, "evidence": {}}
    if kind == "neutral":
        return {"kind": "neutral CAD (%s)" % detail, "result": "NO_HISTORY", "reason": "%s files carry shape only, never a feature history" % detail, "evidence": {}}
    return {"kind": detail, "result": "OTHER_CAD", "reason": "not a Solid Edge file; our pipeline does not read it (history not checked)", "evidence": {}}
