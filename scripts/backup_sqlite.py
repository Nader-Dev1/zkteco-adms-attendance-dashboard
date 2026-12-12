"""Local SQLite only. For Turso use its supported export/backup tools."""
import argparse
import sqlite3
import os
from pathlib import Path

def backup(source,destination):
    source=Path(source).resolve()
    destination=Path(destination).resolve()
    if not source.is_file() or source==destination or destination.exists():
        raise ValueError("Source must exist and destination must be a new file")
    fd=os.open(destination,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(fd)
    try:
        with sqlite3.connect(source.as_uri()+"?mode=ro",uri=True) as src, sqlite3.connect(destination) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
                raise RuntimeError("Backup integrity check failed")
    except Exception:
        destination.unlink(missing_ok=True)
        raise

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source")
    p.add_argument("destination")
    a=p.parse_args()
    backup(a.source,a.destination)
    print("Backup integrity check passed")
