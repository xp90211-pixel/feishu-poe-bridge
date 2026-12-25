"""Export an audited source snapshot and extension archives, without Git history.

Only explicit source roots and text formats are admitted. Runtime directories,
historical documentation, agent configuration and local evidence never enter the
export. This command does not install, register, start or publish anything.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import zipfile

VERSION = '1.0.26-rc.7'
SOURCE_ROOTS = {'bridge', 'config', 'examples', 'extension', 'scripts', 'tests', 'tools', 'release'}
ROOT_FILES = {'LICENSE', '.env.example', '.gitattributes', '.gitignore', 'package.json', 'package-lock.json',
              'pyproject.toml', 'requirements-feishu.txt', 'requirements-feishu-win-py312.lock.txt',
              'requirements-pdf.txt'}
TEXT_SUFFIXES = {'.py', '.mjs', '.js', '.json', '.html', '.css', '.ps1', '.txt', '.md'}
DOCS = ('README.md', 'INSTALL.md', 'SECURITY.md', 'RELEASE_NOTES.md')
FORBIDDEN_PARTS = {'.git', '.local', '.venv', '.env', '.codex', '.agents', '.codex-remote-attachments',
                   '__pycache__', 'node_modules', 'outputs', 'dist', 'build'}
SENSITIVE = (
    re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{24,})'),
    re.compile(r'\b(?:om_x|cli_)[a-f0-9]{16,}\b'),
)


def allowed(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or any(p in FORBIDDEN_PARTS for p in path.parts):
        return False
    return name in ROOT_FILES or (len(path.parts) > 1 and path.parts[0] in SOURCE_ROOTS
                                  and path.suffix in TEXT_SUFFIXES)


def source_names(root):
    if (root / '.git').exists():
        raw = subprocess.check_output(['git', '-C', str(root), 'ls-files', '-z'])
        names = raw.decode('utf-8').rstrip('\0').split('\0')
    else:
        names = [p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()]
    return sorted(name for name in names if allowed(name))


def audit(root, names):
    for name in names:
        path = root / name
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError('RELEASE_SOURCE_LINK_REJECTED: ' + name)
        text = path.read_text(encoding='utf-8-sig')
        if '\0' in text or any(pattern.search(text) for pattern in SENSITIVE):
            raise ValueError('RELEASE_CONTENT_REVIEW_REQUIRED: ' + name)


def archive(directory, target, prefix):
    with zipfile.ZipFile(target, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for path in sorted(directory.rglob('*')):
            if not path.is_file():
                continue
            name = path.relative_to(directory).as_posix()
            if any(part in FORBIDDEN_PARTS for part in PurePosixPath(name).parts):
                raise ValueError('RELEASE_ARCHIVE_PATH_REJECTED: ' + name)
            info = zipfile.ZipInfo(prefix + '/' + name, (2026, 9, 22, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            output.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def extension_files(directory, manifest):
    """Production closure, including the explicitly injected page bundle.

    Keep development modules in the source/test export, never in install ZIPs.
    Unknown references fail the export instead of producing a broken package.
    """
    directory=Path(directory).resolve()
    pending=[manifest['background']['service_worker'],manifest['action']['default_popup'],
             'daily-page-bundle.js']
    names=set()
    while pending:
        name=pending.pop()
        if name in names:continue
        path=directory/name
        if (PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts
                or path.is_symlink() or not path.resolve().is_relative_to(directory) or not path.is_file()):
            raise ValueError('RELEASE_EXTENSION_DEPENDENCY_INVALID: '+name)
        names.add(name)
        text=path.read_text(encoding='utf-8')
        if path.suffix in ('.mjs','.js'):
            refs=re.findall(r'''^\s*(?:import|export)\s+(?:[^;]*?\s+from\s*)?["']([^"']+)["']''',text,re.M)
        elif path.suffix=='.html':
            refs=re.findall(r'''(?:src|href)=["']([^"']+)["']''',text)
        else:refs=[]
        for ref in refs:
            if '://' in ref or ref.startswith('/') or '..' in PurePosixPath(ref).parts:
                raise ValueError('RELEASE_EXTENSION_DEPENDENCY_INVALID: '+ref)
            pending.append((PurePosixPath(name).parent/ref).as_posix())
    return sorted(names)


def copy_extension(source, target, manifest):
    target.mkdir()
    shutil.copyfile(source.parent / 'LICENSE', target / 'LICENSE')
    for name in extension_files(source,manifest):
        destination=target/name;destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source/name,destination)
    (target/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')


def export(root, output, commit):
    root, output = Path(root).resolve(), Path(output).resolve()
    if output.exists() or not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('RELEASE_OUTPUT_EXISTS_OR_COMMIT_INVALID')
    names = source_names(root)
    if 'LICENSE' not in names:
        raise ValueError('RELEASE_LICENSE_MISSING')
    audit(root, names)
    source = output / 'source'
    source.mkdir(parents=True)
    for name in names:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
    for name in DOCS:
        shutil.copyfile(source / 'release' / name, source / name)
    # Rebuild only inside the export. The running installation remains untouched.
    subprocess.run([sys.executable, '-B', str(source / 'scripts/build-attachment-page.py')],
                   cwd=source, check=True, stdout=subprocess.DEVNULL)
    subprocess.run([sys.executable, '-B', str(source / 'scripts/build-attachment-page.py'), '--check'],
                   cwd=source, check=True)
    regular = json.loads((source / 'extension/manifest.json').read_text(encoding='utf-8'))
    if regular['version'] != '1.0.24':
        raise ValueError('RELEASE_REGULAR_VERSION_CHANGED')
    dedicated = output / 'headless-extension'
    manifest = {**regular, 'version': '1.0.26', 'version_name': '1.0.26 专用无头候选',
                'name': 'Feishu Poe Bridge — 专用无头候选',
                'description': '专用Chrome日常执行组件；全新无头安装向导尚未提供，使用前请阅读安装说明。',
                'permissions': sorted(set(regular['permissions']) | {'tabs'}),
                'background': {'service_worker': 'daily-headless-worker.mjs', 'type': 'module'},
                'action': {'default_popup': 'daily-headless-popup.html', 'default_title': '专用Chrome候选'}}
    manifest.pop('key', None)
    ordinary=output/'regular-extension'
    copy_extension(source/'extension',ordinary,regular)
    copy_extension(source/'extension',dedicated,manifest)
    info = {'release': VERSION, 'source_commit': commit, 'history_included': False,
            'regular_extension': '1.0.24', 'headless_extension': '1.0.26',
            'headless_first_install_supported': False, 'license_added': True, 'license': 'MIT'}
    (source / 'release/BUILD_INFO.json').write_text(json.dumps(info, indent=2)+'\n', encoding='utf-8', newline='\n')
    # Recheck generated material too, before any final archives are created.
    audit(source, [p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file()])
    audit(dedicated, [p.relative_to(dedicated).as_posix() for p in dedicated.rglob('*') if p.is_file()])
    artifacts = output / 'artifacts'
    artifacts.mkdir()
    archive(source, artifacts / ('feishu-poe-bridge-'+VERSION+'-source.zip'), 'feishu-poe-bridge-'+VERSION)
    archive(ordinary, artifacts / 'feishu-poe-bridge-extension-1.0.24.zip', 'extension')
    archive(dedicated, artifacts / 'feishu-poe-bridge-headless-extension-1.0.26.zip', 'extension')
    return {**info, 'source_directory': str(source), 'artifacts': str(artifacts),
            'source_files': sum(p.is_file() for p in source.rglob('*'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New empty destination outside source roots')
    parser.add_argument('--source-commit', required=True, help='Full reviewed source commit; no history is copied')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    if args.output.resolve() == root or (args.output.resolve().is_relative_to(root)
            and args.output.resolve().relative_to(root).parts[0] in SOURCE_ROOTS):
        parser.error('Output must be outside the admitted source directories.')
    print(json.dumps(export(root, args.output, args.source_commit), ensure_ascii=False))


if __name__ == '__main__':
    main()
