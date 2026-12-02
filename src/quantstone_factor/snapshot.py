"""Private, immutable-by-API project archives; datasets are never included."""
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import zipfile

from .storage import read, write

SKIP = {'.git', '.venv', 'venv', 'target', 'node_modules', '__pycache__', 'data', 'datasets', '.cache', '.pytest_cache'}
EXTENSIONS = {'.py', '.rs', '.toml', '.lock', '.md', '.txt', '.sh', '.c', '.h', '.cpp', '.hpp', '.yml', '.yaml'}
NAMES = {'Makefile', 'Dockerfile', 'rust-toolchain', 'requirements.txt'}


def files(root):
    root = Path(root)
    for parent, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP and not (Path(parent)/d).is_symlink())
        for name in sorted(names):
            path = Path(parent)/name
            if path.is_symlink() or not path.is_file():
                continue
            if name.startswith('.env') or name in {'factor.json', 'credentials.json'}:
                continue
            if path.suffix in EXTENSIONS or name in NAMES:
                yield path


def copy_sources(root, target):
    root, target = Path(root), Path(target)
    for path in files(root):
        dest = target/path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def capture(project, run, factor):
    source = run/'source'
    copy_sources(project, source)
    native = factor.get('source_directory', '').strip()
    if factor['runtime'] == 'native' and native:
        location = Path(native).expanduser().resolve()
        if not location.is_dir():
            raise ValueError('源码目录不存在')
        copy_sources(location, source/'native')
    versions = {'python': platform.python_version()}
    if factor['runtime'] == 'native':
        for command in ('rustc', 'cargo'):
            try:
                result = subprocess.run([command, '--version'], capture_output=True, text=True, timeout=3)
                versions[command] = result.stdout.strip() if result.returncode == 0 else '不可用'
            except (OSError, subprocess.TimeoutExpired):
                versions[command] = '不可用'
    hashes = {p.relative_to(source).as_posix(): digest(p) for p in files(source)}
    manifest = dict(version=1, files=hashes, environment=versions,
                    build_command=factor.get('build_command', ''), native_sources=bool(native),
                    note='环境版本为提交时记录；未验证可执行文件由这些源码构建。外部依赖与数据不在快照中。')
    write(run/'snapshot.json', manifest)
    return hashes


def inspect(run):
    config = read(run/'config.json')
    manifest = read(run/'snapshot.json') if (run/'snapshot.json').exists() else {'version': 0, 'note': '历史记录仅展示当时保存的文件，未保存的源码无法恢复。'}
    entries = [dict(path=p.relative_to(run/'source').as_posix(), size=p.stat().st_size) for p in files(run/'source')]
    return dict(manifest=manifest, files=entries, runtime=config['runtime'], params=config.get('params', {}), universe=config.get('universe', {}), executable_hash=config.get('hashes', {}).get('program'))


def source_file(run, name):
    source = (run/'source').resolve()
    path = (source/name).resolve()
    allowed = {p.relative_to(source).as_posix() for p in files(source)}
    if name not in allowed or not path.is_relative_to(source):
        raise ValueError('快照文件不存在')
    return path.read_text(encoding='utf-8', errors='replace')


def archive(run, destination):
    with zipfile.ZipFile(destination, 'w', zipfile.ZIP_DEFLATED) as out:
        for path in files(run/'source'):
            out.write(path, path.relative_to(run))
        for name in ('config.json', 'snapshot.json', 'program'):
            if (run/name).is_file():
                out.write(run/name, name)
