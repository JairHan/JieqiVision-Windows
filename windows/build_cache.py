"""Per-target fingerprints for the Windows build. The caller holds vendor/build.lock."""
import hashlib
import json
from pathlib import Path


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_hashes(paths):
    # Include names and order: renaming a source or changing link order matters.
    return [(str(path), sha256(path)) for path in paths]


def build_target(cache_dir: Path, name, inputs, outputs, recipe, action, *, force=False):
    """Reuse only a successful build with the same recipe, inputs AND outputs."""
    stamp = cache_dir / (name + '.sha256')
    inputs_hashes = file_hashes(inputs)

    def fingerprint():
        data = json.dumps([1, recipe, inputs_hashes, file_hashes(outputs)], sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest().encode('ascii')

    if (not force and stamp.is_file() and all(p.is_file() for p in outputs)
            and stamp.read_bytes() == fingerprint()):
        print(f'[cached] {name}', flush=True)
        return

    print(f'[build] {name}', flush=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # A failed forced rebuild must not leave a previous success marker behind.
    stamp.unlink(missing_ok=True)
    action()
    for path in outputs:
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f'{name} did not produce {path}')
    temporary = stamp.with_suffix('.tmp')
    temporary.write_bytes(fingerprint())
    temporary.replace(stamp)
