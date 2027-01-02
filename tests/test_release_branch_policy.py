"""Verify the shared narrow promotion policy without changing any protection."""
from copy import deepcopy
import importlib.util
import json
import subprocess
import tempfile
from pathlib import Path
import unittest

from git_fixture_env import isolate_git_fixture

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / '.github/actions/release-branch-policy/verify.py'
SPEC = importlib.util.spec_from_file_location('release_branch_policy', ACTION)
POLICY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(POLICY)
ALLOW = json.loads((ROOT / '.github/actions/release-source/ci-only-paths.json').read_text())
REPO = 'carmanspb/k2-unlocked'
BASE, HEAD, MERGE = ('a' * 40, 'b' * 40, 'c' * 40)
WRAPPER = '.github/workflows/scribbler-klipper.yml'
GATE = '.github/workflows/develop-promotion.yml'


class ReleaseBranchPolicyTests(unittest.TestCase):
    def setUp(self):
        repo = {'full_name': REPO}
        self.pull = {'number': 7, 'state': 'open',
                     'base': {'ref': 'main', 'sha': BASE, 'repo': repo},
                     'head': {'ref': 'repo/ci-only-release-tooling', 'sha': HEAD, 'repo': repo},
                     'changed_files': 2}
        self.responses = {'pulls/7': deepcopy(self.pull), 'pulls/7/files?per_page=100&page=1':
                          [{'filename': WRAPPER}, {'filename': GATE}],
                          f'compare/{BASE}...{HEAD}': {'status': 'ahead'},
                          f'commits/{MERGE}': {'parents': [{'sha': BASE}, {'sha': HEAD}],
                                              'commit': {'tree': {'sha': 'tree'}}},
                          f'commits/{HEAD}': {'commit': {'tree': {'sha': 'tree'}}}}

    def request(self, repo, endpoint):
        self.assertEqual(repo, REPO)
        return deepcopy(self.responses[endpoint])

    def verify(self):
        return POLICY.verify({'pull_request': self.pull}, REPO, ALLOW, self.request, MERGE)

    def test_ci_only_exception_is_umbrella_and_platform_only(self):
        self.assertEqual(set(ALLOW), {'carmanspb/k2-unlocked', POLICY.PLATFORM})
        native = 'carmanspb/k2-unlocked-config'
        event = deepcopy(self.pull)
        event['base']['repo']['full_name'] = native
        event['head']['repo']['full_name'] = native
        with self.assertRaises(ValueError):
            POLICY.verify({'pull_request': event}, native, ALLOW, lambda *_: self.fail('no API needed'), MERGE)

    def test_testing_distribution_control_paths_are_explicit(self):
        paths = [
            '.github/workflows/pages.yml',
            '.github/workflows/prepare-selected-release.yml',
            'docs/release-orchestration/setup/release-setup.md',
            'docs/release-orchestration/workflow-options.md',
            'packaging/apk_feed.py',
            'packaging/finalize_release.py',
            'packaging/firmware_pages.py',
            'packaging/propose_release_candidate.py',
            'packaging/tests/test_apk_feed.py',
            'packaging/tests/test_finalize_release.py',
            'packaging/tests/test_propose_release_candidate.py',
        ]
        self.pull['changed_files'] = len(paths)
        self.responses['pulls/7']['changed_files'] = len(paths)
        self.responses['pulls/7/files?per_page=100&page=1'] = [{'filename': path} for path in paths]
        self.assertTrue(self.verify()[0])
        for rejected in ('.github/workflows/prepare-unrelated-release.yml',
                         'config/release-candidate.json', 'config/apk-feeds.json',
                         'packaging/stage_trial_rootfs.py', 'packaging/runtime/k2-logs',
                         'installer/setup.py', 'site/build.py'):
            self.assertNotIn(rejected, ALLOW[REPO])
            self.responses['pulls/7/files?per_page=100&page=1'][-1] = {'filename': rejected}
            with self.assertRaisesRegex(ValueError, 'outside'):
                self.verify()

    def test_develop_accepts_normal_feature_and_fork_prs(self):
        self.pull['base']['ref'] = 'develop'
        self.pull['head']['ref'] = 'feature/change'
        self.pull['head']['repo'] = {'full_name': 'contributor/fork'}
        self.assertEqual(self.verify(), (False, 'Ordinary develop review'))

    def test_main_normal_develop_promotion_is_not_ci_exception(self):
        self.pull['head']['ref'] = 'develop'
        self.assertEqual(self.verify(), (False, 'Ordinary develop-to-main promotion'))

    def test_other_branches_and_forks_cannot_promote(self):
        for head in ('feature/change', 'main', 'master'):
            self.pull['head']['ref'] = head
            with self.assertRaisesRegex(ValueError, 'Main requires develop'):
                self.verify()
        self.pull['head']['ref'] = 'repo/ci-only-release-tooling'
        self.pull['head']['repo'] = {'full_name': 'contributor/fork'}
        with self.assertRaisesRegex(ValueError, 'same repository'):
            self.verify()

    def test_exact_ci_only_paths_and_merge_tree(self):
        self.assertTrue(self.verify()[0])
        for field in ('tree', 'parents'):
            merge = self.responses[f'commits/{MERGE}']
            original = deepcopy(merge)
            if field == 'parents':
                merge['parents'][1]['sha'] = 'd' * 40
            else:
                merge['commit']['tree']['sha'] = 'unreviewed tree'
            with self.assertRaisesRegex(ValueError, 'exact reviewed head tree and parents'):
                self.verify()
            self.responses[f'commits/{MERGE}'] = original

    def test_unapproved_renames_and_runtime_paths_fail(self):
        for row in ({'filename': 'printer/config.cfg'}, {'filename': WRAPPER, 'previous_filename': 'printer/config.cfg'},
                    {'filename': '.github/workflows/unrelated.yml'}, {'filename': 'keys/signing.pem'},
                    {'filename': 'models/model.bin'}, {'filename': 'kernel/firmware.bin'}):
            self.responses['pulls/7/files?per_page=100&page=1'] = [row, {'filename': GATE}]
            with self.assertRaisesRegex(ValueError, 'outside'):
                self.verify()

    def test_incomplete_or_stale_review_and_non_ancestor_base_fail(self):
        files = self.responses['pulls/7/files?per_page=100&page=1']
        original = deepcopy(files)
        files.pop()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            self.verify()
        self.responses['pulls/7/files?per_page=100&page=1'] = original
        self.responses[f'compare/{BASE}...{HEAD}']['status'] = 'diverged'
        with self.assertRaisesRegex(ValueError, 'descend from current main'):
            self.verify()
        self.responses[f'compare/{BASE}...{HEAD}']['status'] = 'ahead'
        self.responses['pulls/7']['head']['sha'] = 'd' * 40
        with self.assertRaisesRegex(ValueError, 'moved'):
            self.verify()

    def test_requires_open_pr_and_refuses_large_unverifiable_file_count(self):
        self.responses['pulls/7']['state'] = 'closed'
        with self.assertRaisesRegex(ValueError, 'open PR'):
            self.verify()
        self.responses['pulls/7']['state'] = 'open'
        self.responses['pulls/7']['changed_files'] = 3000
        with self.assertRaisesRegex(ValueError, 'complete'):
            self.verify()


class ActualGitHistoryTests(unittest.TestCase):
    def test_real_ci_only_merge_preserves_reviewed_tree_and_rejects_runtime_change(self):
        isolate_git_fixture(self)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()
            git('init', '-q', '-b', 'main')
            git('config', 'user.name', 'policy test')
            git('config', 'user.email', 'policy@example.test')
            (root / 'printer.cfg').write_text('original runtime')
            (root / WRAPPER).parent.mkdir(parents=True)
            (root / WRAPPER).write_text('original CI')
            git('add', '.')
            git('commit', '-qm', 'original runtime')
            base = git('rev-parse', 'HEAD')
            git('switch', '-qc', 'repo/ci-only-release-tooling')
            (root / WRAPPER).write_text('reviewed CI')
            git('add', WRAPPER)
            git('commit', '-qm', 'reviewed CI change')
            head = git('rev-parse', 'HEAD')
            git('switch', '-q', 'main')
            git('merge', '--no-ff', '-qm', 'test merge', head)
            merge = git('rev-parse', 'HEAD')
            repo = {'full_name': REPO}
            files = [{'filename': path} for path in git('diff', '--name-only', base, head).splitlines()]
            pull = {'number': 7, 'state': 'open', 'changed_files': len(files),
                    'base': {'ref': 'main', 'sha': base, 'repo': repo},
                    'head': {'ref': 'repo/ci-only-release-tooling', 'sha': head, 'repo': repo}}
            def commit(revision):
                parents = git('show', '-s', '--format=%P', revision).split()
                return {'parents': [{'sha': parent} for parent in parents],
                        'commit': {'tree': {'sha': git('rev-parse', revision + '^{tree}')}}}
            def request(repository, endpoint):
                self.assertEqual(repository, REPO)
                if endpoint == 'pulls/7':
                    return pull
                if endpoint.startswith('pulls/7/files'):
                    return files
                if endpoint == f'compare/{base}...{head}':
                    return {'status': 'ahead'}
                if endpoint.startswith('commits/'):
                    return commit(endpoint.split('/')[1])
                raise AssertionError(endpoint)
            self.assertTrue(POLICY.verify({'pull_request': pull}, REPO, ALLOW, request, merge)[0])
            self.assertEqual((root / 'printer.cfg').read_text(), 'original runtime')
            files.append({'filename': 'printer.cfg'})
            pull['changed_files'] += 1
            with self.assertRaisesRegex(ValueError, 'outside'):
                POLICY.verify({'pull_request': pull}, REPO, ALLOW, request, merge)


if __name__ == '__main__':
    unittest.main()


class PlatformSelectivePromotionTests(unittest.TestCase):
    def setUp(self):
        self.source = 'd' * 40
        self.develop = 'e' * 40
        self.repo = POLICY.PLATFORM
        self.path = 'compatibility-check/installer/install.py'
        repository = {'full_name': self.repo}
        self.pull = {'number': 7, 'state': 'open', 'changed_files': 1,
                     'base': {'ref': 'main', 'sha': BASE, 'repo': repository},
                     'head': {'ref': 'repo/ci-only-compatibility-checker', 'sha': HEAD, 'repo': repository}}
        commit = {'commit': {'message': 'Promote launcher\n\nPromotion-Source: ' + self.source,
                            'tree': {'sha': 'headtree'}}}
        blob = {'path': self.path, 'type': 'blob', 'sha': 'same-blob', 'mode': '100755'}
        self.responses = {
            'pulls/7': deepcopy(self.pull), 'pulls/7/files?per_page=100&page=1': [{'filename': self.path}],
            f'compare/{BASE}...{HEAD}': {'status': 'ahead'},
            f'commits/{MERGE}': {'parents': [{'sha': BASE}, {'sha': HEAD}], 'commit': {'tree': {'sha': 'headtree'}}},
            f'commits/{HEAD}': commit,
            'git/ref/heads/develop': {'object': {'sha': self.develop}},
            f'compare/{self.source}...{self.develop}': {'status': 'ahead'},
            f'commits/{self.source}': {'commit': {'tree': {'sha': 'developtree'}}},
            f'commits/{self.source}/status': {'statuses': [{'context': 'platform/develop-build-verified',
                'state': 'success', 'target_url': f'https://github.com/{self.repo}/actions/runs/123'}]},
            'actions/runs/123': {'head_sha': self.source, 'head_branch': 'develop',
                'path': '.github/workflows/develop-build.yml', 'event': 'push', 'conclusion': 'success'},
            'git/trees/developtree?recursive=1': {'tree': [deepcopy(blob)], 'truncated': False},
            'git/trees/headtree?recursive=1': {'tree': [deepcopy(blob)], 'truncated': False},
        }

    def request(self, repo, endpoint):
        self.assertEqual(repo, self.repo)
        return deepcopy(self.responses[endpoint])

    def verify(self):
        return POLICY.verify({'pull_request': self.pull}, self.repo, ALLOW, self.request, MERGE)

    def test_exact_reviewed_source(self):
        self.assertEqual(set(ALLOW[self.repo]), {
            '.github/actions/platform-tests/action.yml',
            '.github/workflows/main-promotion.yml',
            'compatibility-check/installer/install.py',
            'compatibility-check/installer/confirmed-hardware.json',
            'compatibility-check/tests/test_kernel_test_setup.py',
        })
        self.assertTrue(self.verify()[0])
        for path in ('kernel/VERSION', 'shared/baseline.py', 'platform/update/update.py'):
            self.responses['pulls/7/files?per_page=100&page=1'][0]['filename'] = path
            with self.assertRaisesRegex(ValueError, 'outside'):
                self.verify()

    def test_reject_modified_source_or_unverified_build(self):
        altered = self.responses['git/trees/headtree?recursive=1']['tree'][0]
        altered['sha'] = 'different'
        with self.assertRaisesRegex(ValueError, 'exactly match'):
            self.verify()
        altered['sha'] = 'same-blob'
        altered['mode'] = '100644'
        with self.assertRaisesRegex(ValueError, 'exactly match'):
            self.verify()
        altered['mode'] = '100755'
        self.responses[f'commits/{self.source}/status']['statuses'][0]['state'] = 'pending'
        with self.assertRaisesRegex(ValueError, 'no successful'):
            self.verify()

    def test_reject_dynamic_or_unreviewed_source(self):
        message = self.responses[f'commits/{HEAD}']['commit']
        original = message['message']
        for tag in ('develop', self.source + '\nPromotion-Source: ' + self.source):
            message['message'] = 'Promotion-Source: ' + tag
            with self.assertRaisesRegex(ValueError, 'exact Promotion-Source'):
                self.verify()
        message['message'] = original
        self.responses[f'compare/{self.source}...{self.develop}']['status'] = 'diverged'
        with self.assertRaisesRegex(ValueError, 'not part of reviewed develop'):
            self.verify()

    def test_reject_wrong_run_and_incomplete_tree(self):
        run = self.responses['actions/runs/123']
        run['path'] = '.github/workflows/unrelated.yml'
        with self.assertRaisesRegex(ValueError, 'workflow'):
            self.verify()
        run['path'] = '.github/workflows/develop-build.yml'
        self.responses['git/trees/headtree?recursive=1']['truncated'] = True
        with self.assertRaisesRegex(ValueError, 'complete Platform'):
            self.verify()
