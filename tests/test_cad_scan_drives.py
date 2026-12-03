"""CAD scan (step 2) with picked folders on different drives (Windows C: + D:, or a network share): they have no common parent, which
crashed 1.9 with "ValueError: Paths don't have the same drive". Run: python tests/test_cad_scan_drives.py"""
import ntpath
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cad_scan as cs  # noqa: E402
import file_profiler as fp  # noqa: E402

bad = []


def check(label, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + label + ("" if ok else f": got {got!r}, want {want!r}"))
    bad.append(not ok)


# path parts and their way back to disk, with Windows path rules
for path in (r"C:\Jobs\Pump A", r"D:\Archive\2019\Valve", r"\\srv\cad\Projects\Frame"):
    parts = cs.drive_parts(path, ntpath)
    check(f"drive is the first part: {path}", parts[0], ntpath.splitdrive(path)[0])
    check(f"parts map back to the folder: {path}", cs.disk_dir("", parts, ntpath), path)
    check(f"a file below maps back too: {path}", cs.disk_dir("", parts + ("sub",), ntpath), ntpath.join(path, "sub"))
check("same-drive scans keep joining under root", cs.disk_dir(r"C:\Jobs", ("Pump A", "sub"), ntpath), r"C:\Jobs\Pump A\sub")
try:
    ntpath.commonpath([r"C:\Jobs\Pump A", r"D:\Archive\Valve"])
    check("ntpath.commonpath raises across drives (the original crash)", False, True)
except ValueError:
    check("ntpath.commonpath raises across drives (the original crash)", True, True)

# a whole scan where the common-parent lookup fails as it does on Windows across drives
with tempfile.TemporaryDirectory() as tmp:
    a, b, out = os.path.join(tmp, "c", "JobA"), os.path.join(tmp, "d", "JobB"), os.path.join(tmp, "out")
    for d, name in ((a, "a.txt"), (b, "b.txt")):
        os.makedirs(d)
        with open(os.path.join(d, name), "w") as fh:
            fh.write("x")
    check("folder parts map back on this machine", cs.disk_dir("", cs.drive_parts(a)), a)

    real = os.path.commonpath

    def cross_drive(paths):
        if len(paths) > 1:
            raise ValueError("Paths don't have the same drive")
        return real(paths)

    os.path.commonpath = cross_drive
    try:
        xlsx, nproj, nfiles, problems = cs.scan(tmp, out, log=lambda *_: None, workers=2, host=fp, checkpoint=lambda: None, folders=[a, b])
    finally:
        os.path.commonpath = real
    check("scan finishes and writes the workbook", os.path.isfile(xlsx), True)
    check("both folders' files are read", nfiles, 2)
    check("nothing unreadable", problems, 0)
    check("workbook is named for the selection", os.path.basename(xlsx).startswith("scan_selected-folders_"), True)

print("\nFAILED" if any(bad) else "\nall ok")
sys.exit(1 if any(bad) else 0)
