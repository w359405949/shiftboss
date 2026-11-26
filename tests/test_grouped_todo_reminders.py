"""Grouped reminders retain per-task followup without hiding newly delivered branches."""
from contextlib import ExitStack, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import patch

from shiftboss import brief, todo


class GroupedReminders(unittest.TestCase):
    def test_add_persists_one_normalized_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('shiftboss.config.control_dir', return_value=root):
                ident = todo.add(root, 'Exact remaining inputs', 'after:8h', ' alpha, beta,alpha ')
                self.assertEqual(len(todo.load(root)), 1)
                self.assertEqual(todo.load(root)[0]['line'], 'alpha,beta')
                todo.done(root, ident)
                self.assertEqual(todo.load(root), [])

    def test_evidence_wait_preserves_reminder_and_clearing_restores_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch('shiftboss.config.control_dir', return_value=root):
                ident = todo.add(root, 'Read the original receipt', 'publish:abc123', 'alpha')
                todo.set_waits(root, {ident: ('工具闸', '等普通编译的实际退出')})
                with patch.object(todo, 'condition', return_value=(True, '')):
                    self.assertIn('｜阻塞·工具闸｜等普通编译的实际退出｜', todo.summary_lines(root, root)[0])
                    self.assertEqual([item['id'] for item in todo.ripe(root, root)], [ident])
                    todo.set_waits(root, {ident: None})
                    self.assertIn('｜就绪｜', todo.summary_lines(root, root)[0])
                    self.assertEqual(todo.ripe(root, root), [])
                with patch.object(todo, 'condition', return_value=(False, '等发布越过 abc123')):
                    todo.set_waits(root, {ident: ('工具闸', '等普通编译的实际退出')})
                    self.assertIn('｜阻塞·发布｜等发布越过 abc123；等普通编译的实际退出｜', todo.summary_lines(root, root)[0])

    def summary(self, dependency_key=None, progress_actions=(), extra_statuses=(), reminders=None,
                delivery_status='停下', ledger=None):
        root = Path('/repo')
        books = {name: SimpleNamespace(name=name, meta=lambda: {}, delivery_text=lambda: '执行状态：停下')
                 for name in ['alpha', 'beta']}
        statuses = [('alpha', '待派', '/copy-a', '停着', '可核对（停下）', ''),
                    ('beta', '待派', '/copy-b', '停着', '已合并', '')]
        statuses += extra_statuses
        if reminders is None:
            reminders = [{'id': 'T1', 'line': 'alpha,beta', 'when': f'at:{int(time.time()) + 3600}',
                          'text': 'Wait for the original result'}]
        output = StringIO()
        with ExitStack() as stack:
            def mock(target, **kwargs):
                return stack.enter_context(patch(target, **kwargs))
            mock('shiftboss.brief.project_root', return_value=root)
            mock('shiftboss.brief.inbox.origin_git_dir', return_value=Path('/remote'))
            mock('shiftboss.brief.inbox.status_rows', return_value=(statuses, ledger or {}, [], []))
            mock('shiftboss.taskbook.Taskbook.find', side_effect=lambda repo, name: books.get(name))
            mock('shiftboss.taskbook.unmet_dependencies', side_effect=lambda repo, book, key:
                 ['real prerequisite'] if key == dependency_key and book.name == 'alpha' else [])
            mock('shiftboss.taskbook.execution_status', return_value=delivery_status)
            mock('shiftboss.todo.load', return_value=reminders)
            mock('shiftboss.brief.decisions.pending', return_value=[])
            mock('shiftboss.brief.branch_merged', return_value=True)
            def delivery_summary(repo, git_dir, *, actions):
                actions.extend(progress_actions)
                return []
            mock('shiftboss.delivery_progress.summary', side_effect=delivery_summary)
            mock('shiftboss.dispatch.read_quota', return_value=20)
            mock('shiftboss.automerge.awaiting', return_value={})
            mock('shiftboss.automerge.unreviewed', return_value=[])
            mock('shiftboss.idle_audit.pending', return_value=None)
            for name in ['phase_lines', 'mistake_lines', 'verify_lines', 'stale_lanes',
                         'draining_lanes', 'ratchet_lines', 'bell_lines', 'recovery_lines',
                         'machine_lines', 'docs_drift']:
                mock('shiftboss.brief.' + name, return_value=[])
            mock('shiftboss.brief.switch', return_value='开')
            mock('shiftboss.brief.mark_lanes', side_effect=lambda lines, repo: lines)
            for name in ['page_lines', 'periodic_lines', 'slowest_lines']:
                mock('shiftboss.patrol.' + name, return_value=[])
            with redirect_stdout(output):
                self.assertEqual(brief.main(), 0)
        return output.getvalue()

    def test_pending_group_reminder_keeps_review_and_dispatch_independent(self):
        text = self.summary()
        self.assertIn('【待核对】1', text)
        self.assertIn('- alpha｜停下', text)
        self.assertIn('【排队】1（就绪 1｜阻塞 0）', text)
        self.assertIn('- 就绪｜beta｜停下｜待续派', text)
        self.assertIn('- T1｜阻塞·时间｜', text)
        actions = next(line for line in text.splitlines() if line.startswith('【该你处理】'))
        self.assertIn('待核对 1', actions)
        self.assertIn('可派 1', actions)

    def test_pending_group_reminder_keeps_closing_independent(self):
        text = self.summary(delivery_status='完成')
        self.assertIn('【待收尾】1', text)
        self.assertIn('- beta｜完成｜待收尾', text)
        self.assertIn('- T1｜阻塞·时间｜', text)

    def test_real_taskbook_dependency_still_blocks_delivery_review(self):
        text = self.summary(dependency_key='合入前置')
        self.assertIn('【待核对】0', text)
        self.assertIn('real prerequisite', text)
        self.assertIn('分支待核', text)

    def test_dispatch_prerequisite_does_not_hide_delivered_work(self):
        self.assertIn('【待核对】1', self.summary(dependency_key='派发前置'))

    def test_ready_blocks_and_triggered_reminders_have_independent_counts(self):
        text = self.summary(extra_statuses=[
            ('active', '在办', '/copy-c', '在干活（已 1 分）', '未推分支', ''),
            ('paused', '待议', '—', '停着', '未推分支', ''),
            ('interrupted', '在办', '/copy-d', '执行中断', '未推分支', ''),
        ], reminders=[
            {'id': 'T1', 'when': 'at:1', 'text': 'Check for verification output',
             'waiting': {'source': '工具闸', 'reason': '等常驻编译退出'}},
            {'id': 'T2', 'text': 'Follow up'},
            {'id': 'T3', 'when': f'at:{int(time.time()) + 3600}', 'text': 'Revisit ｜已触发｜ wording'},
        ])
        self.assertIn('【在跑】1/20', text)
        self.assertIn('【排队】3（就绪 1｜阻塞 2）', text)
        self.assertIn('- 就绪｜beta｜停下｜待续派', text)
        self.assertIn('- 阻塞｜paused｜待议', text)
        self.assertIn('- 阻塞｜interrupted｜执行中断', text)
        self.assertIn('【派活方待办：开】3（就绪 1｜阻塞 2）', text)
        self.assertIn('等工具闸 1｜等时间 1', text)
        self.assertIn('- T1｜阻塞·工具闸｜等常驻编译退出｜Check for verification output', text)
        actions = next(line for line in text.splitlines() if line.startswith('【该你处理】'))
        self.assertIn('可派 1；待办 T2', actions)
        self.assertNotIn('T1', actions)
        self.assertNotIn('T3', actions)

    def test_report_streak_warning_is_in_the_action_header(self):
        text = self.summary(progress_actions=['连续仅报告合入 6 次'])
        actions = next(line for line in text.splitlines() if line.startswith('【该你处理】'))
        self.assertIn('连续仅报告合入 6 次', actions)

    def test_parked_terminal_is_listed_separately_from_running_sessions(self):
        identity = {'pid': 120, 'created': 123.0}
        ledger = {
            'alpha': {'copy': '/copy-a', 'processes': [identity]},
            'beta': {'copy': '/copy-b', 'processes': [identity]},
            'closed': {'copy': '/copy-c', 'processes': [identity], 'closed': True},
            'gone': {'copy': '/copy-d', 'processes': [identity]},
        }
        processes = {'/copy-a': [identity], '/copy-b': [{**identity, 'created': 234.0}], '/copy-d': []}
        with patch('shiftboss.dispatch.process_identities', side_effect=processes.__getitem__):
            text = self.summary(ledger=ledger, extra_statuses=[
                ('closed', '待议', '/copy-c', '停着', '未推分支', ''),
                ('gone', '待议', '/copy-d', '停着', '未推分支', ''),
            ])
        self.assertIn('【在跑】0/20 会话：无\n【待输入终端】1｜copy-a\n', text)
        self.assertIn('【待核对】1', text)


if __name__ == '__main__':
    unittest.main()
