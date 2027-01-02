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
FILES = 'LICENSE README.md config.example.json templates/profile-enhancement.template.js'.split()
EXTRA = {'windows': ['clash-guard-ctl.ps1', 'clash-guard-watch-win.ps1', 'templates/clash-guard-watch.xml.example', 'templates/clash-guard-task.xml.example'],
         'macos': ['clash-guard-ctl.sh', 'build-registrar-app.sh',
                   'templates/com.clashguard.agent.plist.example']}


def run(*args, cwd=None):
    subprocess.run(list(map(str, args)), cwd=cwd, check=True)


def core(platform, payload, work):
    import json
    d = payload / 'bin'; d.mkdir()
    native = ROOT / 'native'
    binaries = []
    for arch in (['amd64'] if platform == 'windows' else ['amd64', 'arm64']):
        target = (d / 'guard-core.exe') if platform == 'windows' else (work / ('core-' + arch))
        flags = '-s -w -H=windowsgui' if platform == 'windows' else '-s -w'
        subprocess.run(['go', 'build', '-mod=readonly', '-trimpath', '-ldflags=' + flags, '-o', str(target), '.'], cwd=native, check=True,
                       env={**os.environ, 'GOOS': 'windows' if platform == 'windows' else 'darwin', 'GOARCH': arch, 'CGO_ENABLED': '0'})
        binaries.append(target)
    if platform == 'macos':
        run('lipo', '-create', *binaries, '-output', d / 'guard-core')
        run('codesign', '--force', '--sign', '-', d / 'guard-core')
    legal = payload / 'licenses'; legal.mkdir()
    modules = subprocess.check_output(['go','list','-deps','-f','{{with .Module}}{{if not .Main}}{{.Path}}|{{.Dir}}{{end}}{{end}}','.'], cwd=native, text=True, env={**os.environ, 'GOOS': 'windows' if platform == 'windows' else 'darwin', 'GOARCH':'amd64','CGO_ENABLED':'0'})
    for line in sorted(set(modules.splitlines())):
        if not line.strip(): continue
        name, directory = line.split('|', 1)
        if not directory: continue
        for entry in Path(directory).iterdir():
            if entry.is_file() and entry.name.upper().startswith(('LICENSE','COPYING','NOTICE')):
                shutil.copy2(entry, legal / (name.replace('/', '_') + '-' + entry.name))
    goroot = subprocess.check_output(['go','env','GOROOT'], text=True).strip()
    go_license = next(p for p in (Path(goroot)/'LICENSE',Path(goroot).parent/'LICENSE') if p.is_file())
    shutil.copy2(go_license, legal / 'Go-LICENSE')


def build(platform, out):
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
            core(platform, payload, work)
            run(os.environ.get('MAKENSIS', 'makensis'), 'windows.nsi', cwd=image)
            artifact = image / 'ClashGuard-Windows.exe'
        else:
            if sys.platform != 'darwin':
                raise SystemExit('Build macOS media on a Mac with Xcode Command Line Tools.')
            setup = resources / 'Install.command'
            shutil.copy2(PKG / 'Install.command', setup)
            setup.chmod(0o755)
            run(sys.executable, '-B', ROOT / 'audit-secrets.py', '--root', image)
            core(platform, payload, work)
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
            worker = payload / 'bin/guard-worker'
            for target in bins:
                run('xcrun', 'swiftc', '-target', target.name + '-apple-macosx13.0', '-O', PKG / 'GuardWorker.swift', '-o', target)
            run('lipo', '-create', *bins, '-output', worker)
            run('codesign', '--force', '--sign', '-', worker)
            # Independent executable and core: uninstall works with the DMG ejected.
            un = payload / '卸载 Clash Guard.app/Contents'
            (un / 'MacOS').mkdir(parents=True); (un / 'Resources').mkdir()
            for target in bins:
                run('xcrun','swiftc','-target',target.name+'-apple-macosx13.0','-O',PKG/'Uninstall.swift','-o',target)
            run('lipo','-create',*bins,'-output',un/'MacOS/Uninstall')
            shutil.copy2(payload/'bin/guard-core',un/'Resources/guard-core')
            (un/'Info.plist').write_bytes(plistlib.dumps({'CFBundleIdentifier':'com.clashguard.uninstaller','CFBundleName':'卸载 Clash Guard','CFBundleExecutable':'Uninstall','CFBundlePackageType':'APPL','CFBundleVersion':'1','CFBundleShortVersionString':'2.1.0','LSMinimumSystemVersion':'13.0'}))
            run('codesign','--force','--sign','-',un.parent)
            exe = app / 'Contents/MacOS/Setup'
            exe.parent.mkdir()
            for target in bins:
                run('xcrun', 'swiftc', '-target', target.name + '-apple-macosx13.0', '-O', PKG / 'Setup.swift', '-o', target)
            run('lipo', '-create', *bins, '-output', exe)
            (app / 'Contents/Info.plist').write_bytes(plistlib.dumps({
                'CFBundleIdentifier': 'com.clashguard.installer', 'CFBundleName': '双击安装 Clash Guard',
                'CFBundleExecutable': 'Setup', 'CFBundlePackageType': 'APPL', 'CFBundleVersion': '1',
                'CFBundleShortVersionString': '2.1.0', 'LSMinimumSystemVersion': '13.0',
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
    args = parser.parse_args()
    build(args.platform, args.out.resolve())
