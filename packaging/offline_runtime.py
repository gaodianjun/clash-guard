"""Maintainer-only acquisition. Never included in an installed worker or installer."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

PY = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-{}-install_only_stripped.tar.gz'
NODE = 'https://nodejs.org/dist/v22.24.0/node-v22.24.0-{}'
RUBY = 'https://github.com/oneclick/rubyinstaller2/releases/download/RubyInstaller-3.3.14-1/rubyinstaller-3.3.14-1-x64.7z'
ARCHIVES = {
    'arm64': [('python-arm64.tgz', PY.format('aarch64-apple-darwin'), 'd48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8'),
              ('node-arm64.tgz', NODE.format('darwin-arm64.tar.gz'), '3c50870c74752340f1413be9b5005f1b1d71dbbe8e1a890a9425568614a75b5b')],
    'x86_64': [('python-x86_64.tgz', PY.format('x86_64-apple-darwin'), 'f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0'),
               ('node-x86_64.tgz', NODE.format('darwin-x64.tar.gz'), 'c31d8e8e0312aa534472f9bbc08745cc00df11ec32038a29a52c34a486478741')],
    'win64': [('python-win64.tgz', PY.format('x86_64-pc-windows-msvc'), '8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932'),
              ('node-win64.zip', NODE.format('win-x64.zip'), '4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366'),
              ('ruby-win64.7z', RUBY, '03b6ed68fba9e632f0f6e93af99c1bc55315e1bfad0296a105268296cbcdb8ba')],
}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def bundle(platform, payload, cache):
    dest = payload / 'runtimes'
    dest.mkdir()
    for arch in (('win64',) if platform == 'windows' else ('arm64', 'x86_64')):
        manifest = []
        for name, url, expected in ARCHIVES[arch]:
            target = dest / name
            if cache:
                shutil.copyfile(cache / name, target)
            else:
                subprocess.run(['curl.exe' if os.name == 'nt' else 'curl', '--proto', '=https', '--proto-redir', '=https', '-fLsS', '--retry', '2', '--connect-timeout', '20', '--max-time', '600', '-o', str(target), url], check=True)
            if digest(target) != expected:
                raise ValueError('Wrong SHA-256 for ' + name)
            if name.endswith('.7z'):
                # Windows tar support for 7z varies. Convert on the build host, not on the end user's PC.
                with tempfile.TemporaryDirectory() as tmp:
                    if os.name == 'nt':
                        subprocess.run(['7z', 'x', str(target), '-o' + tmp, '-y'], check=True)
                    else:
                        subprocess.run(['tar', '-xf', str(target), '-C', tmp], check=True)
                    zip_path = shutil.make_archive(str(target.with_suffix('')), 'zip', tmp)
                target.unlink()
                target = Path(zip_path)
            manifest.append(f'{digest(target)}  {target.name}\n')
        (dest / (arch + '.sha256')).write_bytes(''.join(manifest).encode('ascii'))
