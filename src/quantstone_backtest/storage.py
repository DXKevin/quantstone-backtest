import json
import os
from pathlib import Path
from uuid import uuid4

from .models import jsonable


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temp.write_text(json.dumps(jsonable(value), ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def file_revision(paths):
    """Cheap version token for atomically replaced JSON and appended logs."""
    from hashlib import sha256
    parts = []
    for path in paths:
        try:
            stat = path.stat()
            parts.append((str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        except FileNotFoundError:
            parts.append((str(path), None))
    return '"' + sha256(repr(parts).encode()).hexdigest() + '"'


def read_tail(path: Path, limit=16000):
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - limit * 4))
            return stream.read().decode("utf-8", errors="replace")[-limit:]
    except FileNotFoundError:
        return ""
