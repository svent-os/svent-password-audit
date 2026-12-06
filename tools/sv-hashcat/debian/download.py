import argparse
import fcntl
import hashlib
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import urllib.request


STATE_ROOT = pathlib.Path('/var/lib/svent')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def download(url, destination):
    if not url.startswith('https://'):
        raise RuntimeError('Downloads require HTTPS')
    request = urllib.request.Request(url, headers={'User-Agent': 'Svent-downloader'})
    with urllib.request.urlopen(request, timeout=600) as response, destination.open('wb') as stream:
        shutil.copyfileobj(response, stream)


def extracted_directory(staging):
    entries = [item for item in staging.iterdir() if item.is_dir()]
    if len(entries) != 1:
        raise RuntimeError('Expected a single top-level directory in the archive')
    return entries[0]


def configure(manifest):
    root = pathlib.Path(manifest['root'])
    state = STATE_ROOT / manifest['package']
    root.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or state.is_symlink():
        raise RuntimeError('Refusing a symlink installation directory')
    archive = manifest['archive']
    version = archive['version']
    target = root / version
    with (state / 'configure.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            if target.is_symlink():
                raise RuntimeError('Existing installation preserved: ' + str(target))
        else:
            with tempfile.TemporaryDirectory(prefix='.svent-download-', dir=root) as temporary:
                staging = pathlib.Path(temporary)
                payload = staging / 'archive.7z'
                download(archive['url'], payload)
                if payload.stat().st_size != archive['size'] or digest(payload) != archive['sha256']:
                    raise RuntimeError('Archive checksum mismatch')
                extracted = staging / 'extracted'
                extracted.mkdir()
                subprocess.run(
                    ['7z', 'x', '-y', '-o' + str(extracted), str(payload)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                )
                payload.unlink()
                source = extracted_directory(extracted)
                for name in archive['executables']:
                    executable = source / name
                    if not executable.is_file():
                        raise RuntimeError('Missing executable in archive: ' + name)
                    executable.chmod(executable.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                os.replace(source, target)
        target.chmod(0o1777)
        current = root / 'current'
        temporary_link = root / '.current.tmp'
        if temporary_link.is_symlink() or temporary_link.exists():
            temporary_link.unlink()
        temporary_link.symlink_to(version)
        os.replace(temporary_link, current)
        record_path = state / 'managed.json'
        temporary_record = state / 'managed.json.tmp'
        temporary_record.write_text(json.dumps({'version': version, 'sha256': archive['sha256']}, indent=2) + '\n')
        os.replace(temporary_record, record_path)
    check(manifest)


def check(manifest):
    root = pathlib.Path(manifest['root'])
    archive = manifest['archive']
    current = root / 'current'
    if not current.is_symlink() or os.readlink(current) != archive['version']:
        raise RuntimeError('current symlink does not match the pinned version')
    target = root / archive['version']
    for name in archive['executables']:
        executable = target / name
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError('Missing or non-executable file: ' + str(executable))
    print('[+] Downloaded files verified successfully.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('manifest')
    parser.add_argument('--configure', action='store_true')
    parser.add_argument('--check', action='store_true')
    arguments = parser.parse_args()
    manifest = json.loads(pathlib.Path(arguments.manifest).read_text())
    if arguments.configure:
        if os.geteuid() != 0:
            raise SystemExit('Configuration requires root')
        configure(manifest)
    elif arguments.check:
        check(manifest)
    else:
        print(manifest['root'])


if __name__ == '__main__':
    main()
