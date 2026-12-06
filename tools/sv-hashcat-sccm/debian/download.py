import argparse
import fcntl
import hashlib
import json
import multiprocessing
import os
import pathlib
import shutil
import subprocess
import tempfile


STATE_ROOT = pathlib.Path('/var/lib/svent')
PAYLOAD_ROOT = pathlib.Path('/usr/share/svent/downloads')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def command(arguments, cwd=None):
    return subprocess.check_output(arguments, text=True, cwd=cwd).strip()


def clone_pinned(url, commit, destination, license_file):
    subprocess.run(['git', 'init', '-q', str(destination)], check=True)
    subprocess.run(['git', '-C', str(destination), 'remote', 'add', 'origin', url], check=True)
    subprocess.run(['git', '-C', str(destination), 'fetch', '--depth', '1', 'origin', commit], check=True)
    subprocess.run(['git', '-C', str(destination), 'checkout', '-q', '--detach', 'FETCH_HEAD'], check=True)
    if command(['git', '-C', str(destination), 'rev-parse', 'HEAD']) != commit:
        raise RuntimeError('Repository commit mismatch: ' + url)
    if not (destination / license_file).is_file():
        raise RuntimeError('Upstream license missing: ' + url)


def configure(manifest):
    root = pathlib.Path(manifest['root'])
    state = STATE_ROOT / manifest['package']
    root.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or state.is_symlink():
        raise RuntimeError('Refusing a symlink installation directory')
    build = manifest['build']
    version = build['version']
    target = root / version
    payload_dir = PAYLOAD_ROOT / manifest['package']
    with (state / 'configure.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if target.exists():
            if target.is_symlink():
                raise RuntimeError('Existing installation preserved: ' + str(target))
        else:
            with tempfile.TemporaryDirectory(prefix='.svent-build-', dir=root) as temporary:
                staging = pathlib.Path(temporary) / 'hashcat'
                clone_pinned(build['repository'], build['commit'], staging, build['license_file'])
                for item in manifest['module_files']:
                    payload = payload_dir / item['payload']
                    if digest(payload) != item['sha256']:
                        raise RuntimeError('Bundled module file failed verification: ' + item['payload'])
                    destination = staging / item['dest']
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(payload, destination)
                environment = dict(os.environ)
                environment['LC_ALL'] = 'C'
                subprocess.run(
                    ['make', '-j', str(multiprocessing.cpu_count())],
                    check=True,
                    cwd=staging,
                    env=environment,
                )
                for name in build['executables']:
                    executable = staging / name
                    if not executable.is_file():
                        raise RuntimeError('Missing executable after build: ' + name)
                    executable.chmod(executable.stat().st_mode | 0o111)
                for name in build.get('prune', []):
                    doomed = staging / name
                    if doomed.exists() and not doomed.is_symlink():
                        shutil.rmtree(doomed)
                os.replace(staging, target)
        target.chmod(0o1777)
        current = root / 'current'
        temporary_link = root / '.current.tmp'
        if temporary_link.is_symlink() or temporary_link.exists():
            temporary_link.unlink()
        temporary_link.symlink_to(version)
        os.replace(temporary_link, current)
        record_path = state / 'managed.json'
        temporary_record = state / 'managed.json.tmp'
        temporary_record.write_text(json.dumps({'version': version, 'commit': build['commit']}, indent=2) + '\n')
        os.replace(temporary_record, record_path)
    check(manifest)


def check(manifest):
    root = pathlib.Path(manifest['root'])
    build = manifest['build']
    current = root / 'current'
    if not current.is_symlink() or os.readlink(current) != build['version']:
        raise RuntimeError('current symlink does not match the pinned version')
    target = root / build['version']
    for name in build['executables']:
        executable = target / name
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError('Missing or non-executable file: ' + str(executable))
    print('[+] Built and verified successfully.')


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
