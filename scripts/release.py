#!/usr/bin/env python3
"""Versiona, constrói, verifica e publica uma release sem divergências."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = 'Akimitsu76/Lantern-Recomp'
VERSION_START = '<!-- VERSAO_ATUAL:INICIO -->'
VERSION_END = '<!-- VERSAO_ATUAL:FIM -->'
CORE_ASSETS = ('AsterNative-linux-x86_64.AppImage', 'AsterNative-windows-x64.exe')
VERSION_RE = re.compile(
    r'^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)'
    r'(?:-(?P<kind>alpha|beta|rc)\.(?P<number>0|[1-9]\d*))?$')


class ReleaseError(RuntimeError):
    pass


def parse_version(value: str) -> re.Match[str]:
    match = VERSION_RE.fullmatch(value)
    if not match:
        raise ReleaseError(
            f'Versão inválida: {value!r}. Use 1.2.3, 1.2.3-alpha.1, '
            '1.2.3-beta.1 ou 1.2.3-rc.1.')
    return match


def pep440(value: str) -> str:
    match = parse_version(value)
    base = '.'.join(match.group(name) for name in ('major', 'minor', 'patch'))
    suffixes = {'alpha': 'a', 'beta': 'b', 'rc': 'rc'}
    return base + (suffixes[match.group('kind')] + match.group('number') if match.group('kind') else '')


def next_version(current: str, part: str) -> str:
    match = parse_version(current)
    numbers = {name: int(match.group(name)) for name in ('major', 'minor', 'patch')}
    kind, number = match.group('kind'), match.group('number')
    if part == 'rc':
        if kind == 'rc':
            return f'{numbers["major"]}.{numbers["minor"]}.{numbers["patch"]}-rc.{int(number) + 1}'
        return f'{numbers["major"]}.{numbers["minor"]}.{numbers["patch"]}-rc.1'
    if part == 'stable':
        if not kind:
            raise ReleaseError('A versão atual já é estável.')
        return '.'.join(str(numbers[name]) for name in ('major', 'minor', 'patch'))
    if part == 'patch':
        numbers['patch'] += 1
    elif part == 'minor':
        numbers['minor'] += 1
        numbers['patch'] = 0
    elif part == 'major':
        numbers['major'] += 1
        numbers['minor'] = numbers['patch'] = 0
    else:
        raise ReleaseError(f'Incremento desconhecido: {part}')
    return '.'.join(str(numbers[name]) for name in ('major', 'minor', 'patch'))


def source_version(root: Path = ROOT) -> str:
    path = root / '__version__.py'
    try:
        tree = ast.parse(path.read_text(encoding='utf8'), filename=str(path))
    except (OSError, SyntaxError) as exc:
        raise ReleaseError(f'Não foi possível ler {path}: {exc}') from exc
    assignments = [node for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == '__version__'
                           for target in node.targets)]
    if len(assignments) != 1:
        raise ReleaseError('__version__.py deve conter exatamente uma atribuição __version__.')
    try:
        value = ast.literal_eval(assignments[0].value)
    except (TypeError, ValueError) as exc:
        raise ReleaseError('__version__ deve ser uma string literal.') from exc
    if not isinstance(value, str):
        raise ReleaseError('__version__ deve ser uma string literal.')
    parse_version(value)
    return value


def release_block(version: str) -> str:
    parse_version(version)
    tag = 'v' + version
    kind = 'Pré-release' if '-' in version else 'Release'
    base = f'https://github.com/{REPOSITORY}/releases'
    return (f'{VERSION_START}\n'
            f'| Versão | Tipo | Baixar |\n'
            f'|--------|------|--------|\n'
            f'| **{tag}** | {kind} | [AppImage Linux]({base}/download/{tag}/AsterNative-linux-x86_64.AppImage) · '
            f'[EXE Windows]({base}/download/{tag}/AsterNative-windows-x64.exe) |\n'
            f'{VERSION_END}')


def update_readme(root: Path, version: str) -> None:
    path = root / 'README.md'
    text = path.read_text(encoding='utf8')
    pattern = re.compile(re.escape(VERSION_START) + '.*?' + re.escape(VERSION_END), re.DOTALL)
    updated, count = pattern.subn(lambda _: release_block(version), text)
    if count != 1:
        raise ReleaseError('README.md deve conter um único bloco VERSAO_ATUAL.')
    path.write_text(updated, encoding='utf8')


def check_version(root: Path = ROOT, tag: str | None = None) -> dict:
    version = source_version(root)
    errors = []
    with (root / 'pyproject.toml').open('rb') as stream:
        project = tomllib.load(stream)
    dynamic = project.get('project', {}).get('dynamic', [])
    attribute = project.get('tool', {}).get('setuptools', {}).get('dynamic', {}).get('version', {}).get('attr')
    if 'version' not in dynamic or attribute != '__version__.__version__':
        errors.append('pyproject.toml não obtém a versão de __version__.__version__.')
    init = (root / 'native_port/__init__.py').read_text(encoding='utf8')
    if 'from __version__ import __version__' not in init:
        errors.append('native_port/__init__.py não importa a fonte única de versão.')
    with (root / 'uv.lock').open('rb') as stream:
        lock = tomllib.load(stream)
    packages = [package for package in lock.get('package', [])
                if package.get('name') == 'aster-native' and package.get('source') == {'editable': '.'}]
    if len(packages) != 1 or 'version' in packages[0]:
        actual = packages[0].get('version') if len(packages) == 1 else 'ausente/ambíguo'
        errors.append(f'uv.lock ainda fixa uma segunda versão ({actual!r}); execute uv lock.')
    readme = (root / 'README.md').read_text(encoding='utf8')
    if release_block(version) not in readme:
        errors.append('O bloco VERSAO_ATUAL do README.md não corresponde à fonte única.')
    if tag is not None and tag != 'v' + version:
        errors.append(f'A tag {tag!r} não corresponde a v{version}.')
    if errors:
        raise ReleaseError('\n'.join(errors))
    return {'version': version, 'pep440': pep440(version), 'tag': 'v' + version}


def set_version(version: str, root: Path = ROOT) -> dict:
    parse_version(version)
    paths = [root / '__version__.py', root / 'README.md']
    previous = {path: path.read_bytes() for path in paths}
    try:
        path = paths[0]
        text = path.read_text(encoding='utf8')
        updated, count = re.subn(r"(?m)^__version__[ \t]*=[ \t]*(['\"])[^'\"]+\1[ \t]*$",
                                 f"__version__ = '{version}'", text)
        if count != 1:
            raise ReleaseError('Não foi possível atualizar __version__.py de forma única.')
        path.write_text(updated, encoding='utf8')
        update_readme(root, version)
        return check_version(root)
    except Exception:
        for path, content in previous.items():
            path.write_bytes(content)
        raise


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def release_assets(directory: Path, version: str) -> list[str]:
    names = list(CORE_ASSETS)
    names += [f'LanternRecomp-v{version}-{system}.zip' for system in ('Linux-x64', 'Windows-x64')
              if (directory / f'LanternRecomp-v{version}-{system}.zip').is_file()]
    if (directory / 'LEIA-ME-ATUALIZACAO.md').is_file():
        names.append('LEIA-ME-ATUALIZACAO.md')
    missing = [name for name in CORE_ASSETS if not (directory / name).is_file()]
    if missing:
        raise ReleaseError('Assets obrigatórios ausentes: ' + ', '.join(missing))
    return sorted(names)


def write_checksums(directory: Path, version: str) -> Path:
    names = release_assets(directory, version)
    output = directory / 'SHA256SUMS'
    output.write_text(''.join(f'{file_hash(directory / name)}  {name}\n' for name in names), encoding='utf8')
    return output


def notes_with_checksums(body: str, checksums: str) -> str:
    """Anexa os hashes verificados sem depender de valores copiados nas notas."""
    return body.rstrip() + '\n\n## SHA-256 dos assets verificados\n\n```text\n' + checksums + '```\n'


def verify_assets(directory: Path, version: str, source_commit: str | None = None,
                  require_clean_source: bool = False) -> dict:
    names = release_assets(directory, version)
    sums_path = directory / 'SHA256SUMS'
    if not sums_path.is_file():
        raise ReleaseError('SHA256SUMS ausente; execute o subcomando checksums após reunir os builds.')
    expected = {}
    for line in sums_path.read_text(encoding='utf8').splitlines():
        match = re.fullmatch(r'([0-9a-f]{64})  ([^/\\]+)', line)
        if not match or match[2] in expected:
            raise ReleaseError('SHA256SUMS contém linha inválida, caminho ou nome duplicado.')
        expected[match[2]] = match[1]
    if set(expected) != set(names):
        raise ReleaseError('SHA256SUMS não cobre exatamente os assets da versão atual.')
    for name in names:
        if file_hash(directory / name) != expected[name]:
            raise ReleaseError(f'SHA-256 divergente: {name}')
    for name in CORE_ASSETS:
        evidence_path = directory / (name + '.verification.json')
        try:
            evidence = json.loads(evidence_path.read_text(encoding='utf8'))
        except (OSError, ValueError) as exc:
            raise ReleaseError(f'Evidência de execução --version ausente/inválida: {evidence_path.name}') from exc
        if (not isinstance(evidence, dict) or evidence.get('schema') != 1
                or evidence.get('version') != version or evidence.get('asset') != name
                or evidence.get('sha256') != expected[name]):
            raise ReleaseError(f'Evidência não corresponde ao binário atual: {evidence_path.name}')
        if source_commit is not None and evidence.get('source_commit') != source_commit:
            raise ReleaseError(f'O binário não foi construído do commit atual: {evidence_path.name}')
        if require_clean_source and evidence.get('source_tree_clean') is not True:
            raise ReleaseError(f'O binário foi construído com alterações não commitadas: {evidence_path.name}')
    return {'version': version, 'assets': {name: expected[name] for name in names}}


def source_git_state() -> tuple[str, bool]:
    """Read host-provided evidence when Windows Python under Wine has no Git."""
    commit = os.environ.get('ASTER_RELEASE_SOURCE_COMMIT')
    clean = os.environ.get('ASTER_RELEASE_SOURCE_TREE_CLEAN')
    if commit is not None or clean is not None:
        if (not commit or not re.fullmatch(r'[0-9a-f]{40}', commit)
                or clean not in {'0', '1'}):
            raise ReleaseError('Evidência Git do host inválida: informe commit de 40 hex e TREE_CLEAN=0|1.')
        return commit, clean == '1'
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    dirty = subprocess.run(['git', 'status', '--porcelain'], cwd=ROOT, text=True,
                           stdout=subprocess.PIPE, check=True).stdout.strip()
    return commit, not dirty


def current_asset() -> str:
    if os.name == 'nt':
        return CORE_ASSETS[1]
    if sys.platform == 'linux':
        return CORE_ASSETS[0]
    raise ReleaseError('Build automatizado disponível somente no Linux e Windows.')


def build(output: Path, package_args: list[str]) -> dict:
    checked = check_version()
    version = checked['version']
    if package_args and package_args[0] == '--':
        package_args = package_args[1:]
    forbidden = {'--output', '--single-file'} & set(package_args)
    if forbidden:
        raise ReleaseError('Argumentos controlados pelo release.py: ' + ', '.join(sorted(forbidden)))
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(ROOT / 'scripts/package_launcher.py'),
               '--single-file', '--output', str(output), *package_args]
    subprocess.run(command, cwd=ROOT, check=True)
    artifact = output / current_asset()
    if not artifact.is_file():
        raise ReleaseError(f'Build não produziu {artifact}.')
    command = [str(artifact), '--version']
    if os.name != 'nt':
        command.insert(1, '--appimage-extract-and-run')
    with tempfile.TemporaryDirectory(prefix='aster-release-smoke-') as temporary:
        env = os.environ.copy()
        env['ASTER_DATA_HOME'] = temporary
        result = subprocess.run(command, cwd=output, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if result.returncode or result.stdout.strip() != version:
        raise ReleaseError(
            f'O binário não confirmou a versão {version}. Código={result.returncode}; '
            f'stdout={result.stdout.strip()!r}; stderr={result.stderr.strip()!r}')
    digest = file_hash(artifact)
    source_commit, source_tree_clean = source_git_state()
    evidence = {'schema': 1, 'asset': artifact.name, 'version': version,
                'sha256': digest, 'platform': current_asset(),
                'source_commit': source_commit, 'source_tree_clean': source_tree_clean,
                'verified_at': datetime.now(timezone.utc).isoformat(),
                'verification': '--version'}
    evidence_path = output / (artifact.name + '.verification.json')
    evidence_path.write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf8')
    if all((output / name).is_file() for name in CORE_ASSETS):
        write_checksums(output, version)
    return {'version': version, 'asset': str(artifact), 'sha256': digest,
            'embedded_version_verified': True}


def publish(directory: Path, notes: Path, title: str | None) -> dict:
    checked = check_version()
    version = checked['version']
    if not notes.is_file():
        raise ReleaseError(f'Arquivo de notas ausente: {notes}')
    if subprocess.run(['git', 'status', '--porcelain'], cwd=ROOT,
                      text=True, stdout=subprocess.PIPE, check=True).stdout.strip():
        raise ReleaseError('Faça commit de todas as mudanças antes de publicar; a árvore não está limpa.')
    if not shutil.which('gh'):
        raise ReleaseError('GitHub CLI (gh) não encontrado.')
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    verified = verify_assets(directory, version, source_commit=commit, require_clean_source=True)
    tag = 'v' + version
    names = list(verified['assets'])
    command = ['gh', 'release', 'create', tag, '--repo', REPOSITORY, '--target', commit,
               '--title', title or f'AsterNative {version}', '--notes-file', str(notes.resolve())]
    if '-' in version:
        command.append('--prerelease')
    command += [str((directory / name).resolve()) for name in ['SHA256SUMS', *names]]
    with tempfile.TemporaryDirectory(prefix='aster-release-notes-') as temporary:
        generated_notes = Path(temporary) / 'notes.md'
        generated_notes.write_text(notes_with_checksums(
            notes.read_text(encoding='utf8'), (directory / 'SHA256SUMS').read_text(encoding='utf8')),
            encoding='utf8')
        command[command.index('--notes-file') + 1] = str(generated_notes)
        subprocess.run(command, cwd=ROOT, check=True)
    raw = subprocess.check_output(['gh', 'release', 'view', tag, '--repo', REPOSITORY,
                                   '--json', 'assets'], cwd=ROOT, text=True)
    remote = {asset['name']: asset for asset in json.loads(raw)['assets']}
    if set(remote) != {'SHA256SUMS', *names}:
        raise ReleaseError('A release publicada não contém exatamente os assets locais verificados.')
    local_digests = dict(verified['assets'])
    local_digests['SHA256SUMS'] = file_hash(directory / 'SHA256SUMS')
    for name, expected in local_digests.items():
        if (remote[name].get('state', 'uploaded') != 'uploaded'
                or remote[name].get('digest') != 'sha256:' + expected):
            raise ReleaseError(f'O digest remoto diverge do asset local: {name}')
    return {'tag': tag, 'commit': commit, 'assets': names, 'remote_assets_verified': True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('show', help='Mostrar a versão canônica, PEP 440 e tag')
    setter = sub.add_parser('set', help='Definir a versão e sincronizar o README')
    setter.add_argument('version')
    bump = sub.add_parser('bump', help='Incrementar a versão e sincronizar o README')
    bump.add_argument('part', choices=('major', 'minor', 'patch', 'rc', 'stable'))
    check = sub.add_parser('check', help='Verificar código, metadados, README e tag')
    check.add_argument('--tag')
    builder = sub.add_parser('build', help='Construir e executar --version no binário da plataforma')
    builder.add_argument('--output', type=Path, required=True)
    builder.add_argument('package_args', nargs=argparse.REMAINDER,
                         help='Argumentos de package_launcher.py após --')
    checksums = sub.add_parser('checksums', help='Gerar SHA256SUMS para os assets reunidos')
    checksums.add_argument('--directory', type=Path, required=True)
    verify = sub.add_parser('verify', help='Verificar hashes e evidências dos dois binários')
    verify.add_argument('--directory', type=Path, required=True)
    verify.add_argument('--tag', help='Tag pretendida, no formato v1.2.3-rc.1')
    publish_parser = sub.add_parser('publish', help='Criar a release e conferir os assets remotos')
    publish_parser.add_argument('--directory', type=Path, required=True)
    publish_parser.add_argument('--notes', type=Path, required=True)
    publish_parser.add_argument('--title')
    args = parser.parse_args(argv)
    try:
        if args.command == 'show':
            result = check_version()
        elif args.command == 'set':
            result = set_version(args.version)
        elif args.command == 'bump':
            result = set_version(next_version(source_version(), args.part))
        elif args.command == 'check':
            result = check_version(tag=args.tag)
        elif args.command == 'build':
            result = build(args.output, args.package_args)
        elif args.command == 'checksums':
            version = check_version()['version']
            result = {'SHA256SUMS': str(write_checksums(args.directory.resolve(), version))}
        elif args.command == 'verify':
            result = verify_assets(args.directory.resolve(), check_version(tag=args.tag)['version'])
        else:
            result = publish(args.directory.resolve(), args.notes, args.title)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (ReleaseError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f'ERRO: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
