#!/usr/bin/env python3
"""Build a signed update from this branch without building an image.

  build-branch-update.py --base steamos-arm-sm8550-1.5.sau --version 1.5.1 \
      --sign-key update-signing.pem --output steamos-arm-sm8550-1.5.1.sau

--base is the official 1.5 update package, or only the start of it: its signed
manifest lists every file of the release, with owner and mode. This takes that
list, puts the branch's files in place of the released ones and packs a delta
that carries only files from this repository.

A file of the repository is found on the device by its released content and
name, so nothing is guessed: a changed file that can't be placed stops the
build. What has to be compiled (gamescope, kernel) stays as released, and so
does what only works together with it (HELD).
"""
import argparse
import hashlib
import importlib.util
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location('konkr_update', ROOT / 'external-and-mods/konkr-update/konkr-update.py')
U = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(U)

BASE_VERSION = '1.5'
BASE_COMMIT = '93cdeab9d79d6fb1b0df08f86df8b9dcf08715e9'
SOC = 'sm8550'
PUBLIC_KEY = 'steamos-overlay/usr/share/steamos-arm/update/signing.pub'

# Not on the device at all.
ELSEWHERE = ('docs/', 'tests/', 'hotfixes/', 'scripts/', '.github/', 'android-installer/',
             'README.md', '.gitignore', 'BRANCH_VERSION')
# Compiled: only a full image build can ship a change to these.
COMPILED = ('external-and-mods/gamescope/', 'external-and-mods/kernel')
# Needs the gamescope of this branch (GAMESCOPE_MAX_REFRESH, limit_to_refresh):
# with the released one the screen would stay at 120 Hz while Steam offers 60.
HELD = ('steamos-overlay/usr/lib/steamos/gamescope-session',
        'steamos-overlay/usr/lib/steamos/panel-modes',
        'external-and-mods/Decky/sm8650/konkr-control/main.py',
        'external-and-mods/Decky/sm8650/konkr-control/dist/index.js')
# New files have no released copy to go by: where the image build puts them.
ADDED = {
    'steamos-overlay/etc/inputplumber/capability_maps.d/ayn_thor_mcu.yaml': (
        'root/etc/inputplumber/capability_maps.d/ayn_thor_mcu.yaml',
        'root/usr/share/inputplumber/capability_maps/ayn_thor_mcu.yaml'),
    'steamos-overlay/usr/lib/systemd/system/NetworkManager-wait-online.service.d/99-steamos-arm-timeout.conf': (
        'root/usr/lib/systemd/system/NetworkManager-wait-online.service.d/99-steamos-arm-timeout.conf',),
}


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True).stdout


def tree(repo, commit):
    """{path: git object} of the regular files that can be on the device."""
    out = {}
    for line in git(repo, 'ls-tree', '-r', '-z', commit).decode().split('\0'):
        if line:
            meta, path = line.split('\t', 1)
            mode, _kind, obj = meta.split()
            if mode.startswith('100') and not path.startswith(ELSEWHERE + COMPILED):
                out[path] = obj
    return out


def contents(repo, objects):
    """{git object: bytes}"""
    objects = sorted(set(objects))
    data = subprocess.run(['git', '-C', str(repo), 'cat-file', '--batch'], check=True, capture_output=True,
                          input='\n'.join(objects).encode() + b'\n').stdout
    out, pos = {}, 0
    for obj in objects:
        end = data.index(b'\n', pos)
        size = int(data[pos:end].split()[2])
        out[obj] = data[end + 1:end + 1 + size]
        pos = end + size + 2
    return out


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def name_of(path):
    return path.rsplit('/', 1)[-1]


def read_base(package, public_key):
    """The manifest of the official package, once its signature verifies. The
    two members come first, so the start of the package is enough."""
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        U.extract_members(package, temp, ('manifest.json', 'manifest.sig'))
        (temp / 'key.pub').write_bytes(public_key)
        U.verify_signature(temp / 'manifest.json', temp / 'manifest.sig', temp / 'key.pub')
        return json.loads((temp / 'manifest.json').read_text())


def plan(inventory, old, new, data):
    """The new inventory, the contents to ship and the changed paths. old and
    new are tree()s; data has the contents of both."""
    inventory = json.loads(json.dumps(inventory))
    placed = {}                                     # (released sha256, name) -> paths on the device
    for key, e in inventory.items():
        if 'f' in e:
            placed.setdefault((e['f'][4], name_of(key)), []).append(key)
    twins = {}                                      # the same -> paths in the repository
    for path, obj in old.items():
        twins.setdefault((sha256(data[obj]), name_of(path)), []).append(path)

    def where(path):
        ident = (sha256(data[old[path]]), name_of(path))
        keys = placed.get(ident, [])
        if keys and any(new.get(t) != new.get(path) for t in twins[ident]):
            # another file with the same content and name became something
            # else: only the place with this one's own path is certain
            keys = [k for k in keys if '-overlay/' in path and k.endswith('/' + path.split('-overlay/', 1)[1])]
        return keys

    blobs, changed, lost = {}, [], []
    for path in sorted(old):
        keys = where(path)
        if path in new or path in HELD:
            body = data[old[path] if path in HELD else new[path]]
            if new.get(path) != old[path] and not keys:
                lost.append(path)
            for key in keys:
                sha = sha256(body)
                # Unchanged ones ship as well: they are small, and the update then
                # also installs over a copy that was edited on the device.
                blobs[sha] = body
                if inventory[key]['f'][4] != sha:
                    inventory[key]['f'][3:5] = [len(body), sha]
                    changed.append(key)
        else:
            if not keys:
                lost.append(path)
            for key in keys:
                del inventory[key]
                changed.append(key)
    for path in sorted(set(new) - set(old)):
        body = data[new[path]]
        if path not in ADDED:
            lost.append(path)
        for key in ADDED.get(path, ()):
            blobs[sha256(body)] = body
            inventory[key] = {'f': [0o644, 0, 0, len(body), sha256(body), {}]}
            changed.append(key)
            for parent in list(Path(key).parents)[:-1]:
                if str(parent) not in ('root', '.'):
                    inventory.setdefault(str(parent), {'d': [0o755, 0, 0]})
    if lost:
        raise SystemExit("can't tell where these files go on the device:\n  " + '\n  '.join(lost)
                         + '\nAdd them to ADDED, HELD or ELSEWHERE in ' + name_of(__file__))
    return inventory, blobs, sorted(changed)


def build(repo, base, version, sign_key, output, commit='HEAD', base_commit=BASE_COMMIT, base_version=BASE_VERSION):
    manifest = read_base(base, git(repo, 'show', f'{base_commit}:{PUBLIC_KEY}'))
    if manifest.get('format') != U.FORMAT2 or 'AYN Thor' not in manifest.get('devices', []):
        raise SystemExit('the base is not an update for the AYN Thor')
    if manifest['version'].removesuffix('.0') != base_version.removesuffix('.0'):
        raise SystemExit(f'the base is {manifest["version"]}, not {base_version}')
    old, new = tree(repo, base_commit), tree(repo, commit)
    data = contents(repo, [*old.values(), *new.values()])
    inventory, blobs, changed = plan(manifest['inventory'], old, new, data)
    output = Path(output).resolve()
    with tempfile.TemporaryDirectory(prefix='sau-', dir=output.parent) as temp:
        stage = Path(temp)
        for sha, body in blobs.items():
            dst = stage / 'blobs' / sha[:2] / sha
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(body)
        (stage / 'manifest.json').write_text(json.dumps({
            'format': U.FORMAT2, 'architecture': 'aarch64', 'version': version,
            'devices': manifest['devices'], 'kind': 'delta', 'from': [manifest['version']],
            'blobs': sorted(blobs), 'inventory': inventory}, separators=(',', ':'), sort_keys=True))
        U.sign_manifest(stage / 'manifest.json', sign_key, stage / 'manifest.sig')
        with tarfile.open(output, 'w:gz') as tf:
            for member in ('manifest.json', 'manifest.sig', 'blobs'):
                tf.add(stage / member, member, filter=lambda m: m.replace(uid=0, gid=0, uname='', gname='', deep=False))
    output.with_name(output.name + '.sha256').write_text(f'{U.digest(output)}  {output.name}\n')
    return changed, len(blobs)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', required=True)
    ap.add_argument('--version', required=True)
    ap.add_argument('--sign-key', required=True, help='Ed25519 private key (PEM)')
    ap.add_argument('--output', required=True)
    a = ap.parse_args()
    changed, count = build(ROOT, a.base, a.version, a.sign_key, a.output)
    print(f'{a.output}: {a.version}, {Path(a.output).stat().st_size / 1e6:.1f} MB, '
          f'{count} files carried, {len(changed)} changed since {BASE_VERSION}:')
    print('\n'.join('  /' + key.split('/', 1)[1] for key in changed))
    print('Held back, they need the compiled parts of this branch:')
    print('\n'.join('  ' + path for path in HELD))


if __name__ == '__main__':
    main()
