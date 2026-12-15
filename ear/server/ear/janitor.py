"""Housekeeping for Capture-Private/tmp (runs with the hourly job).

Every Ear temp folder lives inside the encrypted volume (config.py points tempfile there). A job that is killed mid-run
(power cut, restart) leaves its folder behind: 79 of them, 704 MB, after the power cuts on 2026-09-29. This removes
temp FOLDERS made by tempfile (names like ear-xxxx, ear-meet-xxxx, ear-line-xxxx, tmpxxxx) that are older than 12 h.
No Ear job runs that long, and Teach / voice clips are cut fresh on every request. Loose files are never touched.

  python -m ear.janitor            remove
  python -m ear.janitor --dry-run  list only
"""
from __future__ import annotations
import json, re, shutil, sys, time
from . import config, db

NAME = re.compile(r"^(ear-meet-|ear-line-|ear-|tmp)[A-Za-z0-9_]{6,}$")


def clean_tmp(max_age_h: float = 12, dry: bool = False) -> dict:
    root = config.cp("tmp")
    cutoff = time.time() - max_age_h * 3600
    gone, freed = [], 0
    for d in root.iterdir() if root.exists() else []:
        if not d.is_dir() or d.is_symlink() or not NAME.match(d.name) or d.stat().st_mtime > cutoff:
            continue
        size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
        if not dry:
            shutil.rmtree(d, ignore_errors=True)
            if d.exists():
                continue
        gone.append(d.name)
        freed += size
    res = {"removed": len(gone), "freed_mb": round(freed / 1e6, 1), "dry_run": dry}
    if gone and not dry:
        db.event("info", "tmp_cleaned", json.dumps(res))
    return res


if __name__ == "__main__":
    print(json.dumps(clean_tmp(dry="--dry-run" in sys.argv), indent=1))
