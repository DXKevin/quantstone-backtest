import json
import os
from pathlib import Path
from uuid import uuid4


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f'.{uuid4().hex}.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    os.replace(temp, path)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def tail(path):
    if not path.exists():
        return ''
    with path.open('rb') as stream:
        stream.seek(0, 2)
        stream.seek(max(0, stream.tell() - 32000))
        return stream.read().decode('utf-8', errors='replace')
