"""Private factor projects and isolated runs; no backtest-engine dependency."""
import hashlib
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from uuid import uuid4

from .storage import read, write, tail
from .models import FactorInput
from . import snapshot as project_snapshot


def now():
    return datetime.now(timezone.utc).isoformat()


class Research:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.projects = self.root / 'factors'
        self.runs = self.root / 'factor-runs'
        self.detections = self.root / 'factor-detections'
        self.projects.mkdir(parents=True, exist_ok=True)
        self.runs.mkdir(parents=True, exist_ok=True)
        self.detections.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.active = {}
        self.active_detections = {}
        self.closed = False
        for path in self.runs.glob('*/run.json'):
            row = read(path)
            if row['status'] == 'running':
                row.update(status='interrupted', finished_at=now())
                write(path, row)
        for path in self.detections.glob('*/detection.json'):
            row = read(path)
            if row['status'] == 'running':
                row.update(status='interrupted', finished_at=now())
                write(path, row)
        self.migrate_legacy_detections()
        self.prepare_record_metadata()

    @staticmethod
    def detection_metrics(result):
        return {key: result.get(key) for key in
                ('mean_ic', 'icir', 'positive_ratio', 'direction', 'observations', 'stratification')}

    def prepare_record_metadata(self):
        # Persist numbers once, independently of table sorting or filtering.
        with self.lock:
            path = self.root / '.factor-record-sequences.json'
            self.record_sequences = read(path) if path.exists() else {}
            for kind, root, filename in [('C', self.runs, 'run.json'), ('D', self.detections, 'detection.json')]:
                rows = [(p, read(p)) for p in root.glob('*/'+filename)]
                self.record_sequences[kind] = max([self.record_sequences.get(kind, 0)] +
                    [r.get('record_number', 0) for _,r in rows])
                for item, row in sorted(rows, key=lambda pair: (pair[1]['created_at'], pair[1]['id'])):
                    changed = False
                    if not row.get('record_number'):
                        self.record_sequences[kind] += 1
                        row['record_number'] = self.record_sequences[kind]
                        changed = True
                    result_path = item.parent / 'result.json'
                    if kind == 'D' and 'metrics' not in row and result_path.exists():
                        row['metrics'] = self.detection_metrics(read(result_path))
                        changed = True
                    if changed:
                        write(item, row)
            write(path, self.record_sequences)

    def next_record_number(self, kind):
        with self.lock:
            self.record_sequences[kind] = self.record_sequences.get(kind, 0) + 1
            write(self.root / '.factor-record-sequences.json', self.record_sequences)
            return self.record_sequences[kind]

    def path(self, root, identifier):
        if len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier):
            raise KeyError(identifier)
        path = root / identifier
        if not path.is_dir():
            raise KeyError(identifier)
        return path

    def get(self, identifier):
        with self.lock:
            path = self.path(self.projects, identifier)
            row = read(path / 'factor.json')
            row.setdefault('folder', '默认目录')
            row.setdefault('tags', [])
            row['code'] = (path / 'factor.py').read_text(encoding='utf-8')
            row['directory'] = str(path)
            return row

    def running_tasks(self):
        # Read only active job metadata/progress, never result tables or logs.
        with self.lock:
            active = [('calculation', self.runs, 'run.json', key) for key in self.active]
            active += [('detection', self.detections, 'detection.json', key) for key in self.active_detections]
        tasks = []
        for kind, root, filename, identifier in active:
            path = root / identifier
            row = read(path / filename)
            if row['status'] != 'running':
                continue
            task = {key: row.get(key) for key in
                    ('id', 'record_number', 'factor_id', 'created_at', 'start', 'end', 'horizon', 'groups')}
            task.update(kind=kind, factor_name=row.get('factor_name', row.get('name', '')),
                        run_id=row.get('factor_run_id', identifier),
                        progress=read(path / 'progress.json') if (path / 'progress.json').exists() else None)
            tasks.append(task)
        return sorted(tasks, key=lambda task: task['created_at'], reverse=True)

    def list(self):
        with self.lock:
            factors = [read(p) for p in self.projects.glob('*/factor.json')]
            runs = [read(p) for p in self.runs.glob('*/run.json')]
            by_factor = {}
            detections_by_factor = {}
            for path in self.detections.glob('*/detection.json'):
                detection = read(path)
                factor_id = detection.get('factor_id')
                if factor_id:
                    detections_by_factor[factor_id] = detections_by_factor.get(factor_id, 0) + 1
            for run in runs:
                by_factor.setdefault(run['factor_id'], []).append(run)
            for factor in factors:
                factor.setdefault('folder', '默认目录')
                factor.setdefault('tags', [])
                history = sorted(by_factor.get(factor['id'], []),
                                 key=lambda x: x['created_at'], reverse=True)
                factor['run_count'] = len(history)
                factor['detection_count'] = detections_by_factor.get(factor['id'], 0)
                factor['latest_run'] = ({key: history[0].get(key) for key in
                                         ('id', 'status', 'created_at', 'start', 'end')}
                                        if history else None)
            return sorted(factors, key=lambda x: x['updated_at'], reverse=True)

    def folders(self):
        with self.lock:
            path = self.projects / '.folders' / 'registry.json'
            explicit = read(path) if path.exists() else []
            used = [read(p).get('folder', '默认目录') for p in self.projects.glob('*/factor.json')]
            return sorted(set(explicit + used))

    def create_folder(self, name):
        with self.lock:
            if name in self.folders():
                raise ValueError('同名目录已存在')
            path = self.projects / '.folders' / 'registry.json'
            path.parent.mkdir(exist_ok=True)
            write(path, self.folders() + [name])
            return {'name': name}

    def rename_folder(self, current, replacement):
        with self.lock:
            factors = [read(p) for p in self.projects.glob('*/factor.json')]
            for factor in factors:
                factor.setdefault('folder', '默认目录')
            matches = [factor for factor in factors if factor['folder'] == current]
            if current not in self.folders():
                raise KeyError(current)
            if current != replacement and replacement in self.folders():
                raise ValueError('同名因子目录已存在')
            path = self.projects / '.folders' / 'registry.json'
            path.parent.mkdir(exist_ok=True)
            write(path, sorted((set(self.folders()) - {current}) | {replacement}))
            updated_at = now()
            for factor in matches:
                factor['folder'] = replacement
                factor['updated_at'] = updated_at
                write(self.projects / factor['id'] / 'factor.json', factor)
        return {'current': current, 'replacement': replacement, 'factor_count': len(matches)}

    def rename(self, identifier, name):
        with self.lock:
            path = self.path(self.projects, identifier)
            row = read(path / 'factor.json')
            row['name'] = name
            row['updated_at'] = now()
            write(path / 'factor.json', row)
            return self.get(identifier)

    def delete(self, identifier):
        with self.lock:
            project = self.path(self.projects, identifier)
            run_paths = [path.parent for path in self.runs.glob('*/run.json')
                         if read(path).get('factor_id') == identifier]
            detection_paths = [path.parent for path in self.detections.glob('*/detection.json')
                               if read(path).get('factor_id') == identifier]
            running = [path.name for path in run_paths if path.name in self.active]
            running += [path.name for path in detection_paths if path.name in self.active_detections]
            if running:
                raise ValueError('因子存在运行中的计算或检测任务，请先取消后再删除')
            for path in detection_paths:
                shutil.rmtree(path)
            for path in run_paths:
                shutil.rmtree(path)
            shutil.rmtree(project)
            return {'deleted': identifier, 'deleted_runs': len(run_paths),
                    'deleted_detections': len(detection_paths)}

    def save(self, data, identifier=None):
        with self.lock:
            previous = self.get(identifier) if identifier else None
            identifier = identifier or uuid4().hex
            path = self.projects / identifier
            path.mkdir(exist_ok=True)
            row = data.model_dump(exclude={'code'})
            row.update(id=identifier, created_at=previous['created_at'] if previous else now(), updated_at=now())
            # API readers and submissions share the lock with edits.
            (path / 'factor.py').write_text(data.code, encoding='utf-8')
            write(path / 'factor.json', row)
            return self.get(identifier)

    def duplicate(self, identifier):
        """Copy a private definition and Python helpers, never calculated data."""
        with self.lock:
            original = self.get(identifier)
            names = {row['name'] for row in self.list()}
            index = 1
            while True:
                suffix = ' · 副本' + (f' {index}' if index > 1 else '')
                name = original['name'][:120-len(suffix)] + suffix
                if name not in names:
                    break
                index += 1
            data = FactorInput.model_validate(dict(original, name=name))
            copied = self.save(data)
            source, target = Path(original['directory']), Path(copied['directory'])
            try:
                for file in source.rglob('*.py'):
                    relative = file.relative_to(source)
                    if relative == Path('factor.py') or any(part in {'.venv', 'target', 'data', '.git', '__pycache__'} for part in relative.parts):
                        continue
                    if file.resolve().is_relative_to(source):
                        destination = target / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(file, destination)
            except OSError:
                shutil.rmtree(target)
                raise
            return copied

    def snapshot(self, identifier):
        return project_snapshot.inspect(self.path(self.runs, identifier))

    def snapshot_file(self, identifier, name):
        return project_snapshot.source_file(self.path(self.runs, identifier), name)

    def copy_snapshot(self, identifier):
        with self.lock:
            path = self.path(self.runs, identifier)
            config = read(path / 'config.json')
            data = FactorInput.model_validate(dict(config, name=config['name'][:100] + ' · 历史副本'))
            data.code = (path / 'source/factor.py').read_text(encoding='utf-8')
            copied = self.save(data)
            target = Path(copied['directory'])
            try:
                project_snapshot.copy_sources(path / 'source', target)
                if data.runtime == 'native':
                    shutil.copy2(path / 'program', target / 'program')
                    (target / 'program').chmod(0o700)
                    data.executable = str(target / 'program')
                    data.source_directory = str(target / 'native') if (target / 'native').is_dir() else ''
                return self.save(data, copied['id'])
            except Exception:
                shutil.rmtree(target)
                raise

    def history(self, identifier):
        self.path(self.projects, identifier)
        with self.lock:
            rows = [read(p) for p in self.runs.glob('*/run.json')]
            detection_counts = {}
            for path in self.detections.glob('*/detection.json'):
                detection = read(path)
                run_id = detection.get('factor_run_id')
                if run_id:
                    detection_counts[run_id] = detection_counts.get(run_id, 0) + 1
            history = []
            for row in rows:
                if row['factor_id'] != identifier:
                    continue
                row = dict(row)
                path = self.runs / row['id']
                if (path / 'summary.json').exists():
                    row['summary'] = read(path / 'summary.json')
                row['detection_count'] = detection_counts.get(row['id'], 0)
                history.append(row)
        return sorted(history, key=lambda r: r['created_at'], reverse=True)

    def compile(self, identifier):
        """Validate a factor project without producing values or a run record."""
        factor = self.get(identifier)
        if factor['runtime'] == 'native':
            executable = Path(factor['executable']).expanduser()
            if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
                raise ValueError('请选择存在且可执行的本地程序绝对路径')
            return {'ok': True, 'message': '本地程序路径与执行权限检查通过'}
        project = self.path(self.projects, identifier)
        validator = (
            "import runpy,sys\n"
            "namespace=runpy.run_path(sys.argv[1])\n"
            "entry=namespace.get('compute')\n"
            "if not callable(entry): raise RuntimeError('缺少可调用的 compute(context) 入口')\n"
            "print('Python 语法、依赖导入和 compute(context) 入口检查通过')\n"
        )
        try:
            result = subprocess.run(
                [sys.executable, '-c', validator, str(project / 'factor.py')],
                cwd=project, capture_output=True, text=True, timeout=15,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError('编译检查超过 15 秒，请检查模块顶层是否执行了耗时任务') from exc
        if result.returncode:
            message = (result.stderr or result.stdout or '代码加载失败').strip()
            raise ValueError(message[-8000:])
        return {'ok': True, 'message': (result.stdout.strip() or '编译检查通过')[-2000:]}

    def run(self, identifier, config):
        with self.lock:
            if self.closed:
                raise ValueError('研究服务正在关闭')
            if len(self.active) >= 2:
                raise ValueError('已有两个因子计算任务运行中，请等待或取消任务')
            self.compile(identifier)
            factor = self.get(identifier)
            executable = None
            if factor['runtime'] == 'native':
                executable = Path(factor['executable']).expanduser()
                if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
                    raise ValueError('请选择存在且可执行的本地程序绝对路径')
            run_id = uuid4().hex
            path = self.runs / run_id
            path.mkdir()
            source = path / 'source'
            source.mkdir()
            try:
                hashes = project_snapshot.capture(self.projects / identifier, path, factor)
            except Exception:
                shutil.rmtree(path)
                raise
            if executable:
                shutil.copyfile(executable, path / 'program')
                (path / 'program').chmod(0o700)
                with (path / 'program').open('rb') as stream:
                    hashes['program'] = hashlib.file_digest(stream, 'sha256').hexdigest()
            snapshot = dict(factor, **config.model_dump(mode='json', exclude_none=True), protocol=1, hashes=hashes)
            write(path / 'config.json', snapshot)
            row = dict(id=run_id, record_number=self.next_record_number('C'), factor_id=identifier, name=factor['name'], status='running',
                       display_format=factor.get('display_format', 'number'),
                       start=snapshot['start'], end=snapshot['end'], created_at=now())
            write(path / 'run.json', row)
            try:
                with (path / 'normal.log').open('ab') as out, (path / 'error.log').open('ab') as err:
                    process = subprocess.Popen([sys.executable, '-u', '-m', 'quantstone_factor.worker', str(path)],
                                               cwd=source, stdout=out, stderr=err, start_new_session=True)
            except OSError as exc:
                row.update(status='failed', error=str(exc), finished_at=now())
                write(path / 'run.json', row)
                return row
            self.active[run_id] = process
            threading.Thread(target=self._watch, args=(run_id, process), daemon=True).start()
            return row

    def _watch(self, identifier, process):
        process.wait()
        with self.lock:
            path = self.runs / identifier
            row = read(path / 'run.json')
            if row['status'] == 'running':
                row.update(status='completed' if process.returncode == 0 and (path / 'summary.json').exists() else 'failed', finished_at=now())
                write(path / 'run.json', row)
            self.active.pop(identifier, None)

    def cancel(self, identifier):
        with self.lock:
            path = self.path(self.runs, identifier)
            row = read(path / 'run.json')
            if row['status'] == 'running':
                row.update(status='cancelled', finished_at=now())
                write(path / 'run.json', row)
                process = self.active.get(identifier)
                if process and process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    except ProcessLookupError:
                        pass
            return row

    def detail(self, identifier):
        with self.lock:
            path = self.path(self.runs, identifier)
            row = read(path / 'run.json')
        for name in ['progress', 'summary']:
            if (path / f'{name}.json').exists():
                row[name] = read(path / f'{name}.json')
        row['logs'] = {level: tail(path / f'{level}.log') for level in ['normal', 'warning', 'error']}
        return row

    def migrate_legacy_detections(self):
        """Import old per-run cache files once, without changing or deleting them."""
        with self.lock:
            for legacy in self.runs.glob('*/detection-*-*.json'):
                run_path = legacy.parent / 'run.json'
                if not run_path.exists():
                    continue
                try:
                    _, horizon, groups = legacy.stem.split('-')
                    run = read(run_path)
                    result = read(legacy)
                except (ValueError, KeyError):
                    continue
                identifier = hashlib.sha256(f'{run["id"]}:{legacy.name}'.encode()).hexdigest()[:32]
                path = self.detections / identifier
                if (path / 'detection.json').exists():
                    continue
                path.mkdir(exist_ok=True)
                created_at = datetime.fromtimestamp(legacy.stat().st_mtime, timezone.utc).isoformat()
                row = dict(id=identifier, factor_run_id=run['id'], factor_id=run['factor_id'],
                           factor_name=run.get('name', ''), horizon=int(horizon), groups=int(groups),
                           status='completed', created_at=created_at, finished_at=created_at,
                           migrated=True)
                write(path / 'result.json', result)
                write(path / 'detection.json', row)

    def detection_history(self, run_identifier):
        self.path(self.runs, run_identifier)
        with self.lock:
            rows = [read(path) for path in self.detections.glob('*/detection.json')]
        return sorted((row for row in rows if row['factor_run_id'] == run_identifier),
                      key=lambda row: row['created_at'], reverse=True)

    def save_detection_defaults(self, identifier, config):
        with self.lock:
            path = self.path(self.projects, identifier) / 'factor.json'
            row = read(path)
            row['default_detection_schedule'] = config.schedule.model_dump() if config.schedule else None
            row['default_detection_price_limits'] = config.price_limits
            row['updated_at'] = now()
            write(path, row)
            return self.get(identifier)

    def begin_detection(self, run_identifier, config):
        with self.lock:
            run_path = self.path(self.runs, run_identifier)
            run = read(run_path / 'run.json')
            if run['status'] != 'completed':
                raise ValueError('计算与校验完成后可开始检测')
            identifier = uuid4().hex
            path = self.detections / identifier
            path.mkdir()
            row = dict(id=identifier, record_number=self.next_record_number('D'), factor_run_id=run_identifier, factor_id=run['factor_id'],
                       factor_name=run.get('name', ''), horizon=config.schedule.holding_days if config.schedule else config.horizon, groups=config.groups,
                       return_label=config.return_label, label_version=2 if config.schedule else 1,
                       schedule=config.schedule.model_dump() if config.schedule else None,
                       scope=config.scope.model_dump(), price_limits=config.price_limits,
                       calculation_universe=read(run_path / 'config.json').get('universe') if (run_path / 'config.json').exists() else None,
                       status='running', created_at=now())
            write(path / 'detection.json', row)
            return row

    def start_detection(self, run_identifier, config):
        with self.lock:
            if self.closed:
                raise ValueError('服务正在关闭')
            # Repeated clicks/re-entry attach to the existing active task.
            for item in self.detection_history(run_identifier):
                if item['status'] == 'running':
                    return item
            row = self.begin_detection(run_identifier, config)
            path = self.detections / row['id']
            try:
                with (path / 'normal.log').open('ab') as out, (path / 'error.log').open('ab') as err:
                    process = subprocess.Popen([sys.executable, '-u', '-m',
                        'quantstone_factor.detection_worker', str(path), str(self.runs / run_identifier)],
                        stdout=out, stderr=err, start_new_session=True)
            except OSError as exc:
                return self.fail_detection(row['id'], str(exc))
            self.active_detections[row['id']] = process
            threading.Thread(target=self._watch_detection, args=(row['id'], process), daemon=True).start()
            return row

    def _watch_detection(self, identifier, process):
        process.wait()
        with self.lock:
            path = self.detections / identifier
            row = read(path / 'detection.json')
            if row['status'] == 'running':
                if process.returncode == 0 and (path / 'result.json').exists():
                    row.update(status='completed', finished_at=now(),
                               metrics=self.detection_metrics(read(path / 'result.json')))
                else:
                    row.update(status='failed', finished_at=now(),
                               error=tail(path / 'error.log') or '检测进程异常退出')
                write(path / 'detection.json', row)
            self.active_detections.pop(identifier, None)

    def finish_detection(self, identifier, result):
        with self.lock:
            path = self.path(self.detections, identifier)
            row = read(path / 'detection.json')
            if row['status'] != 'running':
                raise ValueError('检测任务已经结束')
            write(path / 'result.json', result)
            row.update(status='completed', finished_at=now(), metrics=self.detection_metrics(result))
            write(path / 'detection.json', row)
            return self.detection_detail(identifier)

    def fail_detection(self, identifier, message):
        with self.lock:
            path = self.path(self.detections, identifier)
            row = read(path / 'detection.json')
            row.update(status='failed', error=str(message), finished_at=now())
            (path / 'error.log').write_text(str(message) + '\n', encoding='utf-8')
            write(path / 'detection.json', row)
            return row

    def detection_detail(self, identifier):
        with self.lock:
            path = self.path(self.detections, identifier)
            row = read(path / 'detection.json')
            if (path / 'progress.json').exists():
                row['progress'] = read(path / 'progress.json')
            if row['status'] == 'completed' and (path / 'result.json').exists():
                row['result'] = read(path / 'result.json')
            row['logs'] = {level: tail(path / f'{level}.log')
                           for level in ['normal', 'warning', 'error']}
            return row

    def close(self):
        with self.lock:
            self.closed = True
            for identifier, process in list(self.active_detections.items()):
                path = self.detections / identifier
                row = read(path / 'detection.json')
                row.update(status='interrupted', finished_at=now())
                write(path / 'detection.json', row)
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                    except ProcessLookupError:
                        pass
            for identifier in list(self.active):
                self.cancel(identifier)
