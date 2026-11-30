import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import release


class VersionTests(unittest.TestCase):
    def make_project(self, root, version='0.1.4-rc.18'):
        (root / 'native_port').mkdir()
        (root / '__version__.py').write_text(f"__version__ = '{version}'\n", encoding='utf8')
        (root / 'native_port/__init__.py').write_text(
            'from __version__ import __version__\n', encoding='utf8')
        (root / 'pyproject.toml').write_text(
            '[project]\nname = "aster-native"\ndynamic = ["version"]\n'
            '[tool.setuptools.dynamic]\nversion = {attr = "__version__.__version__"}\n',
            encoding='utf8')
        (root / 'uv.lock').write_text(
            'version = 1\n\n[[package]]\nname = "aster-native"\nsource = { editable = "." }\n',
            encoding='utf8')
        (root / 'README.md').write_text(release.release_block(version) + '\n', encoding='utf8')

    def test_cli_reports_the_same_version_as_the_source(self):
        result = subprocess.run([sys.executable, '-m', 'native_port', '--version'],
                                cwd=release.ROOT, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), release.source_version())

    def test_wine_build_can_use_host_git_evidence(self):
        commit = 'a' * 40
        with patch.dict('os.environ', {'ASTER_RELEASE_SOURCE_COMMIT': commit,
                                      'ASTER_RELEASE_SOURCE_TREE_CLEAN': '1'}, clear=True):
            self.assertEqual(release.source_git_state(), (commit, True))
        with patch.dict('os.environ', {'ASTER_RELEASE_SOURCE_COMMIT': commit,
                                      'ASTER_RELEASE_SOURCE_TREE_CLEAN': 'yes'}, clear=True):
            with self.assertRaises(release.ReleaseError):
                release.source_git_state()

    def test_pep440_is_derived_from_the_only_version(self):
        self.assertEqual(release.pep440('0.1.4-rc.18'), '0.1.4rc18')
        self.assertEqual(release.pep440('1.2.3-alpha.4'), '1.2.3a4')
        self.assertEqual(release.pep440('1.2.3-beta.5'), '1.2.3b5')
        self.assertEqual(release.pep440('1.2.3'), '1.2.3')

    def test_rc_and_patch_bumps_do_not_depend_on_manual_arithmetic(self):
        self.assertEqual(release.next_version('0.1.4-rc.18', 'rc'), '0.1.4-rc.19')
        self.assertEqual(release.next_version('0.1.4', 'rc'), '0.1.4-rc.1')
        self.assertEqual(release.next_version('0.1.4-rc.18', 'stable'), '0.1.4')
        self.assertEqual(release.next_version('0.1.4-rc.18', 'patch'), '0.1.5')
        self.assertEqual(release.next_version('0.1.4-rc.18', 'minor'), '0.2.0')

    def test_set_version_synchronizes_source_readme_and_tag(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make_project(root)
            result = release.set_version('0.1.4-rc.19', root)
            self.assertEqual(result['tag'], 'v0.1.4-rc.19')
            self.assertEqual(release.source_version(root), '0.1.4-rc.19')
            self.assertTrue((root / '__version__.py').read_bytes().endswith(b'\n'))
            self.assertIn('v0.1.4-rc.19', (root / 'README.md').read_text(encoding='utf8'))
            self.assertEqual(release.check_version(root, 'v0.1.4-rc.19'), result)

    def test_failed_update_rolls_back_the_source_and_readme(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make_project(root)
            source = root / '__version__.py'
            original = source.read_bytes()
            (root / 'README.md').write_text('sem marcadores\n', encoding='utf8')
            with self.assertRaises(release.ReleaseError):
                release.set_version('0.1.4-rc.19', root)
            self.assertEqual(source.read_bytes(), original)

    def test_check_rejects_a_second_version_in_the_lockfile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make_project(root)
            path = root / 'uv.lock'
            path.write_text(path.read_text(encoding='utf8').replace(
                'name = "aster-native"\n', 'name = "aster-native"\nversion = "0.1.4rc10"\n'),
                encoding='utf8')
            with self.assertRaisesRegex(release.ReleaseError, 'segunda versão'):
                release.check_version(root)

    def test_check_rejects_a_mismatched_tag(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.make_project(root)
            with self.assertRaisesRegex(release.ReleaseError, 'não corresponde'):
                release.check_version(root, 'v0.1.4-rc.17')

    def test_version_syntax_is_canonical_and_safe(self):
        for invalid in ('v0.1.4-rc.18', '0.1.4rc18', '../0.1.4', '0.1.4-rc.18;echo'):
            with self.subTest(invalid=invalid), self.assertRaises(release.ReleaseError):
                release.parse_version(invalid)


class AssetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.version = '0.1.4-rc.18'
        for index, name in enumerate(release.CORE_ASSETS):
            (self.directory / name).write_bytes(b'launcher-' + bytes([index]))

    def evidence(self):
        for name in release.CORE_ASSETS:
            path = self.directory / name
            data = {'schema': 1, 'asset': name, 'version': self.version,
                    'sha256': release.file_hash(path), 'verification': '--version'}
            (self.directory / (name + '.verification.json')).write_text(
                json.dumps(data), encoding='utf8')

    def test_checksums_and_execution_evidence_cover_both_platforms(self):
        self.evidence()
        sums = release.write_checksums(self.directory, self.version)
        notes = release.notes_with_checksums('Mudanças desta versão', sums.read_text(encoding='utf8'))
        self.assertIn('## SHA-256 dos assets verificados', notes)
        self.assertIn(release.file_hash(self.directory / release.CORE_ASSETS[0]), notes)
        verified = release.verify_assets(self.directory, self.version)
        self.assertEqual(set(verified['assets']), set(release.CORE_ASSETS))
        self.assertEqual(len((self.directory / 'SHA256SUMS').read_text().splitlines()), 2)

    def test_replacing_a_binary_after_verification_is_rejected(self):
        self.evidence()
        release.write_checksums(self.directory, self.version)
        (self.directory / release.CORE_ASSETS[0]).write_bytes(b'stale binary')
        with self.assertRaisesRegex(release.ReleaseError, 'SHA-256 divergente'):
            release.verify_assets(self.directory, self.version)

    def test_evidence_from_another_version_is_rejected(self):
        self.evidence()
        release.write_checksums(self.directory, self.version)
        path = self.directory / (release.CORE_ASSETS[0] + '.verification.json')
        data = json.loads(path.read_text(encoding='utf8'))
        data['version'] = '0.1.4-rc.17'
        path.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaisesRegex(release.ReleaseError, 'Evidência não corresponde'):
            release.verify_assets(self.directory, self.version)

    def test_missing_execution_evidence_cannot_be_published(self):
        release.write_checksums(self.directory, self.version)
        with self.assertRaisesRegex(release.ReleaseError, 'Evidência de execução'):
            release.verify_assets(self.directory, self.version)

    def test_publish_requires_binaries_from_the_current_clean_commit(self):
        self.evidence()
        release.write_checksums(self.directory, self.version)
        with self.assertRaisesRegex(release.ReleaseError, 'commit atual'):
            release.verify_assets(self.directory, self.version, source_commit='abc123')
        for name in release.CORE_ASSETS:
            path = self.directory / (name + '.verification.json')
            data = json.loads(path.read_text(encoding='utf8'))
            data.update(source_commit='abc123', source_tree_clean=True)
            path.write_text(json.dumps(data), encoding='utf8')
        verified = release.verify_assets(self.directory, self.version, source_commit='abc123',
                                         require_clean_source=True)
        self.assertEqual(verified['version'], self.version)
        path = self.directory / (release.CORE_ASSETS[0] + '.verification.json')
        data = json.loads(path.read_text(encoding='utf8'))
        data['source_tree_clean'] = False
        path.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaisesRegex(release.ReleaseError, 'não commitadas'):
            release.verify_assets(self.directory, self.version, source_commit='abc123',
                                  require_clean_source=True)

    def test_recomplauncher_archives_must_use_the_current_version(self):
        self.evidence()
        current = self.directory / f'LanternRecomp-v{self.version}-Linux-x64.zip'
        current.write_bytes(b'current')
        (self.directory / 'LanternRecomp-v0.1.4-rc.17-Linux-x64.zip').write_bytes(b'stale')
        release.write_checksums(self.directory, self.version)
        verified = release.verify_assets(self.directory, self.version)
        self.assertIn(current.name, verified['assets'])
        self.assertNotIn('LanternRecomp-v0.1.4-rc.17-Linux-x64.zip', verified['assets'])


if __name__ == '__main__':
    unittest.main()
