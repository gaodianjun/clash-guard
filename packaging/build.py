"""Build only explicitly listed public files; never archive the checkout itself."""
import argparse
import hashlib
import os
import plistlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packaging'
FILES = '''LICENSE README.md config.example.json install.py apply-clash-optimization.rb
clash_guard_api.py clash_guard_compat.py clash_guard_profile.py clash-guard-worker.py
node-identity.py probe-all-nodes.py probe-nodes-rolling.py prune-dead-nodes.py
refresh-country-groups.py safe-clash-country-update.py verify-enhancement-script.py
templates/profile-enhancement.template.js'''.split()
EXTRA = {'windows': ['clash-guard-ctl.ps1', 'clash-guard-watch-win.py', 'templates/clash-guard-watch.xml.example', 'templates/clash-guard-task.xml.example'],
         'macos': ['clash-guard-ctl.sh', 'build-registrar-app.sh',
                   'templates/com.clashguard.agent.plist.example']}


def run(*args, cwd=None):
    subprocess.run(list(map(str, args)), cwd=cwd, check=True)


from offline_runtime import bundle


def build(platform, out, cache=None):
    with tempfile.TemporaryDirectory(prefix='clash-guard-build-') as tmp:
        work = Path(tmp)
        image = work / 'volume'
        app = image / '双击安装 Clash Guard.app'
        resources = app / 'Contents/Resources'
        payload = (resources if platform == 'macos' else image) / 'payload'
        for name in FILES + EXTRA[platform]:
            dst = payload / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, dst)
        if platform == 'windows':
            shutil.copy2(PKG / 'bootstrap.ps1', payload)
            shutil.copy2(PKG / 'windows.nsi', image)
            run(sys.executable, '-B', ROOT / 'audit-secrets.py', '--root', payload)
            bundle(platform, payload, cache)
            run(os.environ.get('MAKENSIS', 'makensis'), 'windows.nsi', cwd=image)
            artifact = image / 'ClashGuard-Windows.exe'
        else:
            if sys.platform != 'darwin':
                raise SystemExit('Build macOS media on a Mac with Xcode Command Line Tools.')
            setup = resources / 'Install.command'
            shutil.copy2(PKG / 'Install.command', setup)
            setup.chmod(0o755)
            run(sys.executable, '-B', ROOT / 'audit-secrets.py', '--root', image)
            bundle(platform, payload, cache)
            (payload / 'bin').mkdir()
            bins = []
            for arch in ('arm64', 'x86_64'):
                target = work / arch
                run('xcrun', 'swiftc', '-target', arch + '-apple-macosx13.0', '-O',
                    ROOT / 'clash-guard-registrar.swift', '-o', target)
                bins.append(target)
            registrar = payload / 'bin/registrar'
            run('lipo', '-create', *bins, '-output', registrar)
            run('codesign', '--force', '--sign', '-', registrar)
            archs = subprocess.check_output(['lipo', '-archs', str(registrar)], text=True).split()
            if set(archs) != {'arm64', 'x86_64'}:
                raise RuntimeError('Missing architecture: ' + str(archs))
            exe = app / 'Contents/MacOS/Setup'
            exe.parent.mkdir()
            for target in bins:
                run('xcrun', 'swiftc', '-target', target.name + '-apple-macosx13.0', '-O', PKG / 'Setup.swift', '-o', target)
            run('lipo', '-create', *bins, '-output', exe)
            (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({
                'CFBundleIdentifier': 'com.clashguard.installer', 'CFBundleName': '双击安装 Clash Guard',
                'CFBundleExecutable': 'Setup', 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
                'CFBundleShortVersionString': '1.2.0', 'LSMinimumSystemVersion': '13.0',
                'NSHighResolutionCapable': True}))
            run('codesign', '--force', '--sign', '-', app)
            run('codesign', '--verify', '--deep', '--strict', app)
            artifact = work / 'ClashGuard-macOS.dmg'
            run('hdiutil', 'create', '-quiet', '-fs', 'HFS+', '-format', 'UDZO',
                '-volname', 'Clash Guard Setup', '-srcfolder', image, artifact)
            run('hdiutil', 'verify', '-quiet', artifact)
        out.mkdir(parents=True, exist_ok=True)
        dest = out / artifact.name
        shutil.copy2(artifact, dest)
        print(hashlib.sha256(dest.read_bytes()).hexdigest(), ' ', dest.name, sep='')
        return dest


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('platform', choices=EXTRA)
    parser.add_argument('--out', type=Path, default=ROOT / 'dist')
    parser.add_argument('--runtime-cache', type=Path, help='Use only pre-downloaded, SHA-256 pinned archives from this directory')
    args = parser.parse_args()
    build(args.platform, args.out.resolve(), args.runtime_cache)
