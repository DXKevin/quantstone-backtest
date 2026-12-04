"""Build and install the optional Rust preparation/statistics executable into this Python env."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument('--cargo', default='cargo')
    parser.add_argument('--target-dir', type=Path, default=root/'var/native-target')
    parser.add_argument('--offline', action='store_true')
    args = parser.parse_args()
    command = [args.cargo, 'build', '--release', '--locked', '--manifest-path',
               str(root/'native/factor-data/Cargo.toml'), '--target-dir', str(args.target_dir)]
    if args.offline:
        command.append('--offline')
    subprocess.run(command, check=True)
    destination = Path(sys.prefix)/'bin/quantstone-factor-data'
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.new')
    shutil.copy2(args.target_dir/'release/quantstone-factor-data', temporary)
    os.replace(temporary, destination)
    print(f'Installed {destination}')


if __name__ == '__main__':
    main()
