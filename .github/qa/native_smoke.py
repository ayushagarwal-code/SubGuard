"""Smoke-test the packaged Windows executable in an isolated runner profile."""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request


def available_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def isolated_env(profile):
    env = os.environ.copy()
    for name in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME'):
        folder = profile / name
        folder.mkdir()
        env[name] = str(folder)
    return env


def stop_tree(process):
    if process.poll() is None:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, timeout=30, check=False)
        else:
            process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def smoke(exe, app, command):
    exe = Path(exe).resolve(strict=True)
    port = available_port()
    args = [arg.replace('{port}', str(port)) for arg in command]
    with tempfile.TemporaryDirectory(prefix='native-qa-') as tmp:
        profile = Path(tmp)
        env = isolated_env(profile)
        help_result = subprocess.run([str(exe), '--help'], cwd=profile, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
        if help_result.returncode != 0 or b'usage' not in help_result.stdout.lower():
            raise RuntimeError(f'EXE --help failed ({help_result.returncode}): {help_result.stdout[-2000:]!r}')
        logfile = profile / 'app.log'
        with logfile.open('wb') as out:
            process = subprocess.Popen([str(exe), *args], cwd=profile, env=env, stdout=out, stderr=subprocess.STDOUT)
            try:
                url = f'http://127.0.0.1:{port}/'
                start = time.monotonic()
                while time.monotonic()-start < 120:
                    if process.poll() is not None:
                        raise RuntimeError(f'EXE exited early ({process.returncode})')
                    try:
                        with urllib.request.urlopen(url, timeout=3) as response:
                            data = response.read(2 * 1024 * 1024)
                            if response.status == 200 and app.lower().encode() in data.lower():
                                print(f'{app}: packaged EXE help and dashboard passed (HTTP 200 from isolated profile).')
                                return
                    except (OSError, urllib.error.URLError):
                        pass
                    time.sleep(1)
                raise RuntimeError('Timed out waiting for a successful app dashboard')
            except Exception:
                print(logfile.read_text(encoding='utf-8', errors='replace')[-4000:])
                raise
            finally:
                stop_tree(process)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe')
    parser.add_argument('app')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    smoke(args.exe, args.app, args.command)
