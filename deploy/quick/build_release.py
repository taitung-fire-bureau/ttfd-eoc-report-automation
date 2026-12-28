"""Export a clean Git baseline plus explicitly named deployment files, never workspace data."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGES = {'_document.js', 'login.js', 'api/health.js', 'api/auth/login.js', 'api/auth/logout.js',
         'api/auth/me.js', 'api/board/events.js', 'api/board/seqs.js', 'api/board/download.js',
         'api/emic-a3a-import.js', 'api/report-layout-preview.js', 'api/report-draft-docx.js',
         'api/report-open-cases.js'}
DEPLOY_FILES = ['Dockerfile', 'requirements.txt', 'requirements.lock.txt', 'server.cjs', 'bootstrap.cjs', 'compose.yaml',
                'install-release.sh', 'nginx.conf', 'acceptance.py', 'backup.sh', 'manage-account.cjs', 'verify-host.sh']

_TAG_RE = re.compile(r'^v\d+\.\d+\.\d+$')
_SHA_RE = re.compile(r'^[0-9a-fA-F]{7,40}$')
_REF_ALLOWED = 'HEADv0123456789abcdefABCDEF.'


def _rebuild_ref(value):
    rebuilt = []
    for ch in value:
        for allowed in _REF_ALLOWED:
            if ch == allowed:
                rebuilt.append(allowed)
                break
        else:
            raise ValueError('ref contains an invalid character.')
    return ''.join(rebuilt)


def validate_ref(ref: str) -> str:
    """Allow only the release baseline names accepted by the packaging workflow."""
    value = str(ref).strip()
    if value == 'HEAD' or _TAG_RE.fullmatch(value) or _SHA_RE.fullmatch(value):
        return _rebuild_ref(value)
    raise ValueError('ref must be HEAD, a vX.Y.Z tag, or a 7-40 digit hexadecimal SHA.')

def permitted(name):
    p = Path(name)
    if any(part in {'data', 'node_modules', '.next', '__tests__', 'tests', 'public'} for part in p.parts):
        return False
    if p.name.startswith('.env') or p.suffix.lower() in {'.pem', '.key', '.sqlite', '.db', '.tsv', '.csv'}:
        return False
    if name.startswith('backend/'):
        return p.suffix in {'.py', '.json', '.yaml', '.yml'}
    if name.startswith('dashboard/pages/'):
        return name.removeprefix('dashboard/pages/') in PAGES
    if name.startswith('dashboard/'):
        return p.suffix in {'.js', '.mjs', '.cjs', '.json', '.css'} and not p.name.startswith('jest')
    return name == 'docx_template/範本A_自動編號.docx'

def build(destination: Path):
    destination = destination.resolve()
    # Release output contains no credentials; require a new, task-local directory.
    if ROOT not in destination.parents or destination.exists():
        raise ValueError('Use a new directory inside this project.')
    sha = subprocess.check_output(
        ['git', 'rev-parse', '--verify', '--end-of-options', 'HEAD^{commit}'],
        cwd=ROOT, text=True,
    ).strip()
    archive = subprocess.check_output(
        ['git', 'archive', 'HEAD', '--', 'backend', 'dashboard', 'docx_template'], cwd=ROOT,
    )
    contents = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for member in source:
            if member.isfile() and permitted(member.name):
                contents[member.name] = source.extractfile(member).read()
    # A dedicated homepage and reduced pages tree leave unavailable APIs out of the build.
    contents['dashboard/pages/index.js'] = (ROOT / 'deploy/quick/home.js').read_bytes()
    contents['dashboard/pages/_app.js'] = (ROOT / 'deploy/quick/app.js').read_bytes()
    contents['dashboard/next.config.js'] = b"module.exports = { poweredByHeader: false, productionBrowserSourceMaps: false };\n"
    # Never inherit the QA auto-start npm script or any .env from the development checkout.
    for name in ['package.json', 'package-lock.json']:
        contents['dashboard/' + name] = (ROOT / 'deploy/quick/node' / name).read_bytes()
    # Production CWA connections must verify TLS; preserve every source/fallback mapping.
    settings = contents['backend/config/settings.py'].decode('utf-8')
    if 'CWA_SSL_VERIFY = False' not in settings:
        raise ValueError('CWA TLS baseline changed; review before packaging.')
    contents['backend/config/settings.py'] = settings.replace('CWA_SSL_VERIFY = False', 'CWA_SSL_VERIFY = True').encode()
    for name in DEPLOY_FILES:
        contents['deploy/quick/' + name] = (ROOT / 'deploy/quick' / name).read_bytes()
    manifest = {
        'schema_version': 1, 'baseline_git_sha': sha, 'scope': 'quick-report-only',
        'source_mappings_changed': False,
        'transformations': ['allowlisted Next pages', 'dedicated homepage and account reset',
                            'no QA startup', 'CWA TLS verification enabled', 'no production sourcemaps'],
        'files': {name: hashlib.sha256(raw).hexdigest() for name, raw in sorted(contents.items())},
    }
    identity = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:16]
    manifest['release_id'] = f'quick-{sha[:7]}-{identity}'
    contents['release-manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    for name, raw in contents.items():
        output = destination / name
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(raw)
    tar_path = destination.with_suffix('.tar.gz')
    if tar_path.exists():
        raise ValueError('Archive already exists.')
    with tarfile.open(tar_path, 'w:gz') as out:
        for name in sorted(contents):
            out.add(destination / name, arcname=name, recursive=False)
    return {'release_id': manifest['release_id'], 'baseline_git_sha': sha, 'file_count': len(contents),
            'directory': str(destination), 'archive': str(tar_path),
            'archive_sha256': hashlib.sha256(tar_path.read_bytes()).hexdigest()}

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.destination), ensure_ascii=False, indent=2))
