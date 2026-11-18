"""Git 提交检查暂存语法及已登记的前台快检。"""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from shiftboss import config, merge
from shiftboss.hooks import pre_commit


class PreCommitFastChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        subprocess.run(['git', 'init', '-q', '-b', 'main', str(self.root)], check=True)
        self.addCleanup(config.load.cache_clear)

    def stage(self, name, source='fixture\n'):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding='utf-8')
        subprocess.run(['git', '-C', str(self.root), 'add', '--', name], check=True)
        return path

    def hook(self):
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.chdir(self.root))
        stack.enter_context(patch.dict(os.environ, {}, clear=True))
        stack.enter_context(patch.object(merge, 'REPO', self.root))
        return stack

    def test_module_source_runs_syntax_and_registered_foreground_only(self):
        self.stage('src/one.ts', 'export const value = 1;\n')
        items = [{'name': 'quick', 'run': ['quick'], 'when': ['src/']},
                 {'name': 'full', 'run': ['MUST-NOT-RUN'], 'when': ['src/'], 'background': True}]
        with (self.hook(), patch.object(config, 'js_module_prefixes', return_value=['src/']),
              patch.object(config, 'fast_commands', return_value=items),
              patch.object(merge, 'check_js_modules') as syntax,
              patch.object(merge, 'run_until_idle', return_value=(0, '')) as run):
            self.assertEqual(pre_commit.main(), 0)
        run.assert_called_once_with(['quick'])
        syntax.assert_called_once_with(['src/one.ts'], staged_sources={'src/one.ts': b'export const value = 1;\n'})

    def test_nonzero_check_rejects_commit_and_preserves_error(self):
        path = self.stage('src/one.py', 'def incomplete(\n')
        path.write_text('pass\n')
        captured = io.StringIO()
        with self.hook(), contextlib.redirect_stderr(captured):
            self.assertEqual(pre_commit.main(), 1)
        self.assertIn('src/one.py', captured.getvalue())

    def test_valid_staged_javascript_ignores_invalid_worktree_text(self):
        path = self.stage('src/one.mjs', 'export const value = 1;\n')
        path.write_text('export const value = ;\n')
        with (self.hook(), patch.object(config, 'js_module_prefixes', return_value=['src/']),
              patch.object(config, 'js_parser', return_value=None)):
            self.assertEqual(pre_commit.main(), 0)

    def test_report_only_commit_does_not_run_source_compiler(self):
        self.stage('shiftboss/plans/alpha/delivery.md')
        items = [{'name': 'compiler', 'run': ['MUST-NOT-RUN'], 'when': ['src/']}]
        with (self.hook(), patch.object(config, 'fast_commands', return_value=items),
              patch.object(merge, 'run_until_idle') as run):
            self.assertEqual(pre_commit.main(), 0)
        run.assert_not_called()

    def test_unstaged_source_does_not_change_commit_trigger(self):
        (self.root / 'unstaged.ts').write_text('fixture')
        with self.hook(), patch.object(merge, 'run_fast_commands') as run:
            self.assertEqual(pre_commit.main(), 0)
        run.assert_not_called()

    def test_workflow_merge_already_checks_and_does_not_compile_twice(self):
        self.stage('src/one.py', 'def incomplete(\n')
        with (self.hook(), patch.dict(os.environ, {'MM_WORKFLOW_MERGE': '1'}),
              patch.object(pre_commit, 'staged_checks') as run):
            self.assertEqual(pre_commit.main(), 0)
        run.assert_not_called()

    def test_merge_lock_still_rejects_before_checks(self):
        self.stage('src/one.ts')
        (self.root / '.git/shiftboss-merge-in-flight').write_text('in-flight')
        with (self.hook(), contextlib.redirect_stderr(io.StringIO()),
              patch.object(pre_commit, 'staged_checks') as run):
            self.assertEqual(pre_commit.main(), 1)
        run.assert_not_called()

    def test_check_setup_errors_are_not_fail_open(self):
        self.stage('src/one.ts')
        with (self.hook(), contextlib.redirect_stderr(io.StringIO()),
              patch.object(config, 'js_module_prefixes', side_effect=ValueError('invalid configuration'))):
            self.assertEqual(pre_commit.main(), 1)


if __name__ == '__main__':
    unittest.main()
