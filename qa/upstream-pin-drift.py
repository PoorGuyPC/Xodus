#!/usr/bin/env python3
"""Report drift between Xodus overlay package pins and the live pearOS repo.

The ISO build installs whatever the pearOS mirror serves today, while the
identity overlay audits exact package versions and archive hashes. When pearOS
rebuilds a package the overlay correctly refuses it. This report names every
drifted pin and, with --download, fetches the current archives so a reviewer
can re-run the package contracts before moving a pin. It never edits locks.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import urllib.request

REPO = Path(__file__).resolve().parents[1]
MIRROR = 'https://mirror.pearos.xyz/main/x86_64/'
DATABASE = 'pearos.db'
# The mirror refuses Python's default client name; say who is asking.
USER_AGENT = 'Xodus-QA/1 (+https://github.com/chewtoo22-rgb/Xodus)'


def load(relative):
    return json.loads((REPO / relative).read_text())


def pins():
    """Yield (lock file, package, pinned version, pinned sha256 or None)."""
    settings = load('overlay/identity/settings/source.lock.json')
    release = load('overlay/identity/settings/release-source.lock.json')
    dock = load('overlay/identity/dock/source.lock.json')
    toolkit = load('overlay/identity/toolkit/source.lock.json')
    control = load('overlay/identity/control-center/source.lock.json')
    calamares = load('overlay/identity/installer/calamares-source-checksums.json')
    yield ('settings/source.lock.json', settings['settings_package'], settings['settings_version'], None)
    yield ('settings/source.lock.json', settings['overview_package'], settings['overview_version'], None)
    yield ('settings/release-source.lock.json', release['package'], release['version'], release['package_sha256'])
    yield ('dock/source.lock.json', dock['package'], dock['version'], dock['package_sha256'])
    yield ('toolkit/source.lock.json', toolkit['package'], toolkit['version'], toolkit['archive_sha256'])
    switcher = toolkit['switcher']
    yield ('toolkit/source.lock.json#switcher', switcher['package'], switcher['version'], switcher['archive_sha256'])
    package = control['package']
    yield ('control-center/source.lock.json', package['name'], package['version'], package['sha256'])
    yield ('installer/calamares-source-checksums.json', calamares['package'], calamares['version'], None)


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def open_database(raw):
    if raw[:4] == b'\x28\xb5\x2f\xfd':
        raw = subprocess.run(['zstd', '-dc'], input=raw, capture_output=True, check=True).stdout
    return tarfile.open(fileobj=io.BytesIO(raw))


def repository():
    """Map package name to (version, filename, sha256) from the repo database."""
    found = {}
    with open_database(fetch(MIRROR + DATABASE)) as archive:
        for member in archive.getmembers():
            if not member.isfile() or not member.name.endswith('/desc'):
                continue
            fields, key = {}, None
            for line in archive.extractfile(member).read().decode().splitlines():
                if line.startswith('%') and line.endswith('%'):
                    key = line.strip('%')
                    fields[key] = []
                elif line and key:
                    fields[key].append(line)
            name = fields.get('NAME', [''])[0]
            if name:
                found[name] = (fields['VERSION'][0], fields['FILENAME'][0], fields.get('SHA256SUM', [''])[0])
    return found


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', type=Path, help='directory for current archives of drifted packages')
    parser.add_argument('--report', type=Path, help='write the JSON report here')
    args = parser.parse_args()
    live = repository()
    rows = []
    for lock, name, version, sha in pins():
        current = live.get(name)
        row = {'lock': lock, 'package': name, 'pinned_version': version, 'pinned_sha256': sha,
               'current_version': current[0] if current else None,
               'current_filename': current[1] if current else None,
               'current_repo_sha256': current[2] if current else None}
        row['drifted'] = current is None or current[0] != version or (sha is not None and current[2] not in ('', sha))
        if row['drifted'] and current and args.download:
            args.download.mkdir(parents=True, exist_ok=True)
            data = fetch(MIRROR + current[1])
            if current[2] and digest(data) != current[2]:
                raise SystemExit('downloaded archive does not match repo database: ' + current[1])
            target = args.download / current[1]
            if target.is_symlink():
                raise SystemExit('unsafe download path: ' + str(target))
            target.write_bytes(data)
            row['downloaded_sha256'] = digest(data)
        rows.append(row)
        state = 'DRIFT' if row['drifted'] else 'ok'
        print(f"{state:5} {name:24} pinned {version:20} live {row['current_version']} sha256={row['current_repo_sha256']}")
    if args.report:
        args.report.write_text(json.dumps(rows, indent=2) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
