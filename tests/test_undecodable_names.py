"""A Windows file or folder name can hold a lone UTF-16 surrogate (e.g. '\\udcaf'): Python lists it, but strict UTF-8 cannot write it. Such a name must
not stop Step 1 or Step 2 (it crashed Step 1 while writing Paths/<type>.csv: "UnicodeEncodeError ... surrogates not allowed"). It is written as the
escape '\\udcaf', and every other file is still listed. macOS / Linux file systems cannot hold such a name, so the listing is faked: the marker
ZQXBAD in a real name is shown to the profiler as the surrogate."""
import os as _os, tempfile as _tf; _os.environ["PROFILER_NAME_KEY_FILE"] = _os.path.join(_tf.mkdtemp(), "name_key")   # tests never touch the real key
import csv, io, os, sys, tempfile, zipfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
import file_profiler as fp
bad = []
def check(l, g, w):
    ok = g == w; print(("ok   " if ok else "FAIL ") + f"{l}: {g}" + ("" if ok else f" (wanted {w})")); bad.append(not ok)
def rd(z, n): return list(csv.DictReader(io.StringIO(z.read(n).decode("utf-8-sig"))))
def blob(z): return b"".join(z.read(n) for n in z.namelist())

MARK, SUR = "ZQXBAD", "\udcaf"
real_scandir = os.scandir

class Entry:
    """A DirEntry whose name and path show the surrogate; everything else is the real entry's."""
    def __init__(self, e): self._e = e; self.name = e.name.replace(MARK, SUR); self.path = e.path.replace(MARK, SUR)
    def __getattr__(self, a): return getattr(self._e, a)
    def __fspath__(self): return self.path

class Lister:
    def __init__(self, p): self._it = real_scandir(p if isinstance(p, int) else os.fspath(p).replace(SUR, MARK))
    def __enter__(self): return self
    def __exit__(self, *a): self._it.close()
    def __iter__(self): return (Entry(e) for e in self._it)
    def close(self): self._it.close()

with tempfile.TemporaryDirectory() as t:
    root = os.path.join(t, "Root")
    for rel in ("Alpha/good.dwg", f"Alpha/bad{MARK}name.dwg", f"Alpha/sub{MARK}dir/inner.step", "Beta/plain.txt"):
        p = os.path.join(root, *rel.split("/")); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(b"x" * 10)
    os.scandir = Lister
    try:
        for label, kw in (("step 1 (quick count, path lists)", {}), ("step 1 anonymised", {"anonymize_names": True})):
            try:
                z = zipfile.ZipFile(fp.quick_scan(root, os.path.join(t, "q" + str(len(kw))), log=lambda *_: None, list_paths=True, **kw)[0]); err = None
            except Exception as e:
                z, err = None, repr(e)
            check(f"{label}: no crash", err, None)
            if z and not kw:
                paths = {r["path"] for n in z.namelist() if n.startswith("Paths/") for r in rd(z, n)}
                check(f"{label}: every file listed, the odd name escaped", sorted(paths), sorted(["good.dwg", "bad\\udcafname.dwg", "sub\\udcafdir/inner.step", "plain.txt"]))
        for tier in (1, 2):
            try:
                z = zipfile.ZipFile(fp.profile(root, os.path.join(t, f"p{tier}"), log=lambda *_: None, tier=tier, resume=False)[0]); err = None
            except Exception as e:
                z, err = None, repr(e)
            check(f"step 2 level {tier}: no crash", err, None)
            if z:
                files = rd(z, "Files.csv")
                check(f"step 2 level {tier}: all 4 files in Files.csv", len(files), 4)
                check(f"step 2 level {tier}: the odd name is written as an escape", b"bad\\udcafname" in blob(z), True)
    finally:
        os.scandir = real_scandir
print("\nALL OK" if not any(bad) else f"\n{sum(bad)} FAILED"); sys.exit(1 if any(bad) else 0)
