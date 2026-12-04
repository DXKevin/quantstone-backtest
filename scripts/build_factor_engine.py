"""Build and install the Rust factor detection engine into this Python env."""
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
               str(root/'native/factor-engine/Cargo.toml'), '--target-dir', str(args.target_dir)]
    if args.offline:
        command.append('--offline')
    subprocess.run(command, check=True)
    destination = Path(sys.prefix)/'bin/quantstone-factor-engine'
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.new')
    shutil.copy2(args.target_dir/'release/quantstone-factor-engine', temporary)
    os.replace(temporary, destination)
    # Keep existing deployments' explicit executable paths working.
    legacy = destination.with_name('quantstone-factor-data')
    alias = legacy.with_suffix('.new')
    alias.unlink(missing_ok=True)
    alias.symlink_to(destination.name)
    os.replace(alias, legacy)
    print(f'Installed {destination}')


if __name__ == '__main__':
    main()
