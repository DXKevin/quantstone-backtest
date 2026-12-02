"""Run expensive factor diagnostics outside the web server process."""
from pathlib import Path
import sys
import traceback
from .api import calculate_detection
from .storage import read, write


def run(directory, source):
    directory = Path(directory)
    config = read(directory / 'detection.json')
    def progress(stage, completed=0, total=None):
        write(directory / 'progress.json', dict(stage=stage, completed=completed, total=total))
    result = calculate_detection(Path(source), config['horizon'], config['groups'], progress=progress, return_label=config.get('return_label', 'close_close'), schedule=config.get('schedule'), scope=config.get('scope'), price_limits=config.get('price_limits', True))
    progress('保存检测结果')
    write(directory / 'result.json', result)


if __name__ == '__main__':
    try:
        run(sys.argv[1], sys.argv[2])
    except Exception as exc:
        print(getattr(exc, 'detail', str(exc)), file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
