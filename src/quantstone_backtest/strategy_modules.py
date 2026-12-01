"""Import paths and checkpoint fingerprints for trusted local strategy modules."""
import hashlib
import os
from pathlib import Path
import sys


def module_directories():
    configured = os.environ.get("QUANTSTONE_STRATEGY_PATH")
    paths = (configured.split(os.pathsep) if configured is not None else
             [])
    if local := os.environ.get("QUANTSTONE_STRATEGY_DIRECTORY"):
        paths = [local, *paths]
    return tuple(dict.fromkeys(Path(path).expanduser().resolve() for path in paths if path))


def configure_strategy_imports():
    # Append rather than prepend: custom modules must not shadow engine/stdlib packages.
    for path in module_directories():
        if path.is_dir() and str(path) not in sys.path:
            sys.path.append(str(path))


def modules_fingerprint():
    """Conservatively invalidate checkpoints when any local helper source changes."""
    digest = hashlib.sha256()
    for root in module_directories():
        digest.update(str(root).encode())
        if root.is_dir():
            for path in sorted(root.rglob("*.py")):
                # The executed entry point is frozen in RunConfig.strategy.
                if path == root / "strategy.py":
                    continue
                digest.update(str(path.relative_to(root)).encode())
                digest.update(path.read_bytes())
    return digest.digest()
