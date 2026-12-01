"""CAD scan (step 2): a zip member with an impossible date (month 0, day 32) must not stop the scan. It takes the archive's own date;
members with good dates keep theirs. Seen on a real 2.9 TB supplier folder, where one such member stopped a scan that cannot resume.
Run: python tests/test_cad_scan_zip_dates.py"""
import io
import os
import re
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import cad_scan as cs  # noqa: E402
import file_profiler as fp  # noqa: E402

bad = []


def check(label, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + f"{label}: {got}" + ("" if ok else f"   (wanted {want})"))
    bad.append(not ok)


# the helper on its own
check("good date is used", cs.zip_time((2020, 1, 2, 3, 4, 6), 5.0), 1577934246.0)
check("month 0 -> archive date", cs.zip_time((2020, 0, 1, 0, 0, 0), 5.0), 5.0)
check("day 32 -> archive date", cs.zip_time((2020, 1, 32, 0, 0, 0), 5.0), 5.0)
check("hour 25 -> archive date", cs.zip_time((2020, 1, 1, 25, 0, 0), 5.0), 5.0)
check("before 1980 -> archive date (unchanged rule)", cs.zip_time((1979, 12, 31, 0, 0, 0), 5.0), 5.0)

ARCHIVE_TIME = 1_700_000_000                                 # 2023-11-14T22:13:20Z, the zip files' own modified date


def member(name, date_time, data):
    i = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
    i.date_time = date_time                                  # set after construction: ZipInfo does not check the fields, as real zip tools don't
    return i, data


with tempfile.TemporaryDirectory() as t:
    src = os.path.join(t, "Supplier")
    job = os.path.join(src, "JobA")
    os.makedirs(job)
    top = os.path.join(job, "drawings.zip")
    with zipfile.ZipFile(top, "w") as z:
        z.writestr(*member("month0.dwg", (2019, 0, 15, 10, 0, 0), b"AC1027" + b"\x00" * 64))
        z.writestr(*member("good.dwg", (2021, 6, 1, 12, 0, 0), b"AC1027" + b"\x01" * 64))
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as zi:
            zi.writestr(*member("day32.dxf", (2018, 3, 32, 0, 0, 0), b"0\nSECTION\n2\nENTITIES\n0\nLINE\n0\nENDSEC\n0\nEOF\n"))
        z.writestr(*member("nested.zip", (2022, 2, 2, 2, 2, 2), inner.getvalue()))
    os.utime(top, (ARCHIVE_TIME, ARCHIVE_TIME))

    out = os.path.join(t, "out")
    try:
        xlsx, nproj, nfiles, problems = cs.scan(src, out, log=lambda *_: None, workers=2, host=fp, checkpoint=lambda: None)
    except Exception as e:                                   # before the fix: ValueError: month must be in 1..12
        xlsx = None
        print("scan crashed:", type(e).__name__, e)
    check("the scan finishes", xlsx is not None, True)

    if xlsx:
        with open(xlsx, "rb") as fh:
            z = zipfile.ZipFile(io.BytesIO(fh.read()))

        def sheet(n):
            xml = z.read(f"xl/worksheets/sheet{n}.xml").decode()
            rows = []
            for r in re.findall(r"<row [^>]*>(.*?)</row>", xml, re.S):
                cells = {}
                for m in re.finditer(r'<c r="([A-Z]+)\d+"[^>]*?(?:/>|>(.*?)</c>)', r, re.S):
                    inner_ = m.group(2) or ""
                    t_ = re.search(r"<t[^>]*>(.*?)</t>", inner_, re.S)
                    v = re.search(r"<v>(.*?)</v>", inner_, re.S)
                    cells[m.group(1)] = t_.group(1) if t_ else (v.group(1) if v else "")
                rows.append(cells)
            return rows

        dates = {r.get("D"): r.get("I") for r in sheet(4)[1:]}      # Real Files: D = File Name, I = Modified (UTC)
        check("month-0 member: archive's date", dates.get("month0.dwg"), "2023-11-14T22:13:20Z")
        check("good member: its own date", dates.get("good.dwg"), "2021-06-01T12:00:00Z")
        check("day-32 member of a nested zip: the nested zip's date", dates.get("day32.dxf"), "2022-02-02T02:02:02Z")
        nc = [r.get("B", "") for r in sheet(7)[1:]]                 # Not Checked
        check("nothing sent to Not Checked", nc, [])

sys.exit(1 if any(bad) else 0)
