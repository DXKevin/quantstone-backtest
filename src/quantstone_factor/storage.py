import codecs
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
        start = max(0, stream.tell() - 32000)
        stream.seek(max(0, start - 1))
        previous = stream.read(1) if start else b'\n'
        data = stream.read()
        if start and previous != b'\n':
            # Drop the cut first line, including any partial UTF-8 character.
            boundary = data.find(b'\n')
            if boundary >= 0:
                data = data[boundary + 1:]
            else:
                # One oversized line: retain its tail on a character boundary.
                offset = 0
                while offset < len(data) and data[offset] & 0xC0 == 0x80:
                    offset += 1
                data = data[offset:]
        # A concurrent writer may not yet have written a character's last bytes.
        return codecs.getincrementaldecoder('utf-8')(errors='replace').decode(data, final=False)
