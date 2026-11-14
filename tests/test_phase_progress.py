import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from shiftboss import phase, phase_progress


class AutomaticPhaseProgress(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.document = self.root / 'PHASE.md'
        self.document.write_text('# Tighten types\n重心：Keep coding\n进度：old count\n更新时间：old time\n')
        self.settings = self.root / 'phase-progress.json'

    def configure(self, code, title='Tighten types'):
        self.settings.write_text(json.dumps({'phase': title, 'command': [sys.executable, '-c', code]}))

    def test_no_command_runs_without_opt_in_or_for_a_different_phase(self):
        with patch.object(phase_progress.subprocess, 'run') as run:
            current = phase.read(self.root)
            self.assertEqual(phase_progress.refresh(current), current)
            self.configure('raise RuntimeError()', title='Next phase')
            self.assertEqual(phase_progress.refresh(current), current)
            self.document.write_text('')
            self.assertEqual(phase_progress.refresh(phase.read(self.root)).status, 'cleared')
            run.assert_not_called()

    def test_command_refreshes_brief_fields_without_rewriting_parent_document(self):
        original = self.document.read_text()
        self.configure('import json; print(json.dumps({"progress":"current count", "updatedAt":"observed now"}))')
        updated = phase_progress.refresh(phase.read(self.root))
        lines = phase.summary(updated)
        self.assertIn('- 进度｜current count', lines)
        self.assertIn('- 更新于｜observed now', lines)
        self.assertIn('- 重心｜Keep coding', lines)
        self.assertEqual(self.document.read_text(), original)

    def test_failed_or_invalid_counter_never_presents_stale_counts_as_current(self):
        for code in ['raise SystemExit(2)', 'print("not json")',
                     'print(\'{"progress": "fake\\nfield", "updatedAt": "now"}\')']:
            with self.subTest(code=code):
                self.configure(code)
                result = '\n'.join(phase.summary(phase_progress.refresh(phase.read(self.root))))
                self.assertIn('自动统计暂不可用', result)
                self.assertNotIn('old count', result)
                self.assertIn('统计未完成', result)

    def test_multiline_result_cannot_inject_other_brief_fields(self):
        self.configure('import json; print(json.dumps({"progress":"count\\n重心：changed", "updatedAt":"now"}))')
        lines = phase.summary(phase_progress.refresh(phase.read(self.root)))
        self.assertIn('- 重心｜Keep coding', lines)
        self.assertIn('自动统计暂不可用', '\n'.join(lines))


if __name__ == '__main__':
    unittest.main()
