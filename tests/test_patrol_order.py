"""巡检优先级和发布反复前进时的组内覆盖。"""
from io import StringIO
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from shiftboss.patrol import CPU_THROTTLE_RATIO, Patrol, cpu_throttle_ratio, periodic_lines, periodic_loop, route_order


class PatrolOrder(unittest.TestCase):
    def test_automerge_rechecks_during_a_long_periodic_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            stop = directory / 'periodic-stop'
            check_started = Event()
            first_poll = Event()
            later_poll = Event()

            def run_automerge():
                if first_poll.is_set() and check_started.is_set():
                    later_poll.set()
                first_poll.set()

            def run_periodic():
                try:
                    self.assertTrue(first_poll.wait(3))
                    check_started.set()
                    self.assertTrue(later_poll.wait(3))
                    self.assertTrue((directory / 'periodic.lock').is_file())
                finally:
                    stop.touch()

            worker = SimpleNamespace(repo=directory, directory=directory, workspace=directory / 'patrol',
                                     run_periodic=run_periodic)
            merge_worker = SimpleNamespace(repo=directory, run_automerge=run_automerge)
            with patch('shiftboss.patrol.Patrol', return_value=merge_worker) as create_worker, \
                 patch('shiftboss.patrol.config.automation', return_value=True), \
                 patch('shiftboss.patrol.YIELD_POLL', 0.01):
                periodic_loop(worker)
            create_worker.assert_called_once_with(worker.repo, worker.workspace, 'automerge-schedule.json')
            self.assertFalse((directory / 'periodic.lock').exists())

    def test_periodic_skip_does_not_green_or_clear_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            worker = Patrol.__new__(Patrol)
            worker.repo = worker.remote = worker.directory = directory
            worker.workspace = directory / 'patrol'
            worker.logs = directory / 'logs'
            worker.state = {}
            worker.save = lambda: None
            marker = worker.periodic_workspace / '.git/shiftboss-patrol-owned'
            marker.parent.mkdir(parents=True)
            marker.write_text(str(directory), encoding='utf-8')
            item = {'name': 'memory', 'run': ['check'], 'every_minutes': 0, 'skip_exit_code': 77}
            worker.policy = lambda workspace=None: {'periodic': [item]} if workspace else {}
            commits = iter(['one', 'two', 'three', 'four', 'five', 'six', 'six'])
            worker.checkout_tip = lambda *_: next(commits)

            def read_main_plan(repo, command, path, *, check):
                self.assertEqual((repo, command, path, check), (directory, 'show', 'main:regen.json', False))
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    'verification': {'patrol': {'periodic': [item]}},
                }))

            with patch('shiftboss.patrol.git', side_effect=read_main_plan), \
                 patch('shiftboss.patrol.os.getloadavg', return_value=(0, 0, 0)), \
                 patch('shiftboss.patrol.process_output.writer', side_effect=lambda *_: StringIO()), \
                 patch('shiftboss.patrol.run_until_idle', side_effect=[77, 1, 77, 1, 0, 77, 0]), \
                 patch('shiftboss.patrol.ring') as bell, \
                 patch('shiftboss.patrol.read_state', return_value=worker.state), \
                 patch('shiftboss.patrol.lane_pid', return_value=None):
                worker.run_periodic()
                self.assertIn('｜未执行｜', periodic_lines(directory)[1])
                bell.assert_not_called()
                worker.run_periodic()
                first = worker.state['periodic']['memory']['first']
                worker.run_periodic()
                self.assertIn('｜未执行（前次红）｜', periodic_lines(directory)[1])
                self.assertEqual(worker.state['periodic']['memory']['first'], first)
                worker.run_periodic()
                self.assertEqual(bell.call_count, 1)
                worker.run_periodic()
                self.assertIn('｜绿｜', periodic_lines(directory)[1])
                item.pop('skip_exit_code')
                worker.run_periodic()
                self.assertIn('｜红（首见', periodic_lines(directory)[1])
                self.assertEqual(bell.call_count, 2)
                worker.run_periodic()
                self.assertEqual(worker.state['periodic']['memory']['commit'], 'six')
                self.assertEqual(worker.state['periodic']['memory']['code'], 0)

    def test_priority_groups_keep_oldest_first(self):
        routes = ['normal', 'red-new', 'impact-new', 'red-old', 'impact-old', 'never']
        checked = {'normal': '0', 'red-new': '4', 'impact-new': '3',
                   'red-old': '2', 'impact-old': '1'}
        self.assertEqual(route_order(routes, ['impact-new', 'impact-old', 'absent'],
                                     ['red-new', 'red-old'], checked),
                         ['impact-old', 'impact-new', 'red-old', 'red-new', 'never', 'normal'])

    def test_overlaps_and_missing_routes_do_not_change_catalog(self):
        routes = ['first', 'second', 'third']
        affected = ['second', 'second', 'missing']
        reds = ['second', 'first', 'missing']
        checked = {}
        self.assertEqual(route_order(routes, affected, reds, checked),
                         ['second', 'first', 'third'])
        self.assertEqual(routes, ['first', 'second', 'third'])
        self.assertEqual(affected, ['second', 'second', 'missing'])
        self.assertEqual(reds, ['second', 'first', 'missing'])
        self.assertEqual(checked, {})

    def test_unchecked_ties_keep_declared_order(self):
        self.assertEqual(route_order(['a', 'b', 'c'], ['b', 'a'], [], {}),
                         ['b', 'a', 'c'])

    def test_real_watch_resumes_coverage_after_publication_changes(self):
        routes = ['hot-a', 'hot-b', 'cold-a', 'cold-b']
        checked = {'hot-a': '2026-11-05', 'hot-b': '2026-11-05',
                   'cold-a': '2026-11-01', 'cold-b': '2026-11-02'}
        seen = []
        with tempfile.TemporaryDirectory() as temporary:
            for release in range(2):
                directory = Path(temporary)
                worker = Patrol.__new__(Patrol)
                worker.directory = directory
                worker.remote = directory
                worker.workspace = directory
                worker.pass_release = f'new-{release}'
                worker.state = {'swept_release': f'old-{release}', 'pass': release,
                                'checked': checked, 'red': {'hot-a': {}, 'cold-b': {}}}
                worker.prepare = lambda: None
                worker.save = lambda: None
                worker.checkout_tip = lambda **_: worker.pass_release
                worker.policy = lambda: {'list': ['list'], 'check': ['check']}
                worker.routes = lambda *_, **__: list(routes)
                worker.yield_to_verify = lambda _: None
                batch = []
                worker.check = lambda *args: (0, directory / 'unused.log')

                def record(route, code, log, sha):
                    batch.append(route)
                    seen.append(route)
                    checked[route] = f'2026-11-06T00:00:{len(seen):02d}'
                    if len(batch) == 2:
                        (directory / 'stop').touch()

                worker.record = record
                with patch('shiftboss.patrol.verify.index_of',
                           return_value={'last_consistent': worker.pass_release}), \
                     patch('shiftboss.patrol.shutil.disk_usage',
                           return_value=SimpleNamespace(free=10 * 2**30)):
                    worker.watch()
                self.assertFalse((directory / 'worker.lock').exists())
                self.assertEqual(len(batch), 2)
                if release == 0:
                    self.assertEqual(batch, ['cold-a', 'cold-b'])
        self.assertEqual(seen, ['cold-a', 'cold-b', 'hot-a', 'hot-b'])

    def test_cpu_throttle_ratio_tracks_lowest_baseline_and_detects_slowdown(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch('shiftboss.patrol.cpu_probe_ms', side_effect=[12.0, 10.0, 15.0, 20.0]):
                self.assertIsNone(cpu_throttle_ratio(directory))
                self.assertIsNone(cpu_throttle_ratio(directory))
                self.assertIsNone(cpu_throttle_ratio(directory))
                ratio = cpu_throttle_ratio(directory)
                self.assertIsNotNone(ratio)
                self.assertGreaterEqual(ratio, CPU_THROTTLE_RATIO)
                self.assertAlmostEqual(ratio, 2.0)

    def test_watch_discards_throttled_run_without_recording_and_retries(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            worker = Patrol.__new__(Patrol)
            worker.directory = directory
            worker.remote = directory
            worker.workspace = directory
            worker.pass_release = 'rel-1'
            worker.state = {'swept_release': 'rel-1', 'pass': 0, 'checked': {}, 'red': {}}
            worker.prepare = lambda: None
            worker.save = lambda: None
            worker.checkout_tip = lambda **_: 'rel-1'
            worker.policy = lambda: {'list': ['list'], 'check': ['check']}
            worker.routes = lambda *_, **__: ['/?view=home']
            worker.yield_to_verify = lambda _: None
            calls = []

            def fake_check(_cmd, route, index):
                log = directory / f'run-{len(calls)}.log'
                log.write_text('throttled or ok', encoding='utf-8')
                calls.append(log)
                return (1 if len(calls) == 1 else 0), log

            recorded = []

            def fake_record(route, code, log, sha):
                recorded.append((route, code, log.name))
                (directory / 'stop').touch()

            worker.check = fake_check
            worker.record = fake_record
            # First post-check probe is throttled (2.5x), second post-check probe is normal (None).
            worker.cpu_throttle_ratio = iter([2.5, None]).__next__
            with patch('shiftboss.patrol.verify.index_of', return_value={'last_consistent': 'rel-1'}), \
                 patch('shiftboss.patrol.shutil.disk_usage', return_value=SimpleNamespace(free=10 * 2**30)):
                worker.watch()
            self.assertEqual(len(calls), 2)
            self.assertFalse(calls[0].exists())
            self.assertTrue(calls[1].exists())
            self.assertEqual(recorded, [('/?view=home', 0, 'run-1.log')])

    def test_periodic_discards_mid_run_throttled_sample_without_reporting(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            worker = Patrol.__new__(Patrol)
            worker.repo = worker.remote = worker.directory = directory
            worker.workspace = directory / 'patrol'
            worker.logs = directory / 'logs'
            worker.state = {}
            worker.save = lambda: None
            marker = worker.periodic_workspace / '.git/shiftboss-patrol-owned'
            marker.parent.mkdir(parents=True)
            marker.write_text(str(directory), encoding='utf-8')
            item = {'name': 'memory', 'run': ['check'], 'every_minutes': 0}
            worker.policy = lambda workspace=None: {'periodic': [item]} if workspace else {}
            worker.checkout_tip = lambda *_: 'sha-1'
            # Pre-check normal (None), post-check throttled (3.0x)
            worker.cpu_throttle_ratio = iter([None, 3.0]).__next__

            def read_main_plan(repo, command, path, *, check):
                return SimpleNamespace(returncode=0, stdout=json.dumps({
                    'verification': {'patrol': {'periodic': [item]}},
                }))

            with patch('shiftboss.patrol.git', side_effect=read_main_plan), \
                 patch('shiftboss.patrol.os.getloadavg', return_value=(0, 0, 0)), \
                 patch('shiftboss.patrol.process_output.writer', side_effect=lambda *_: StringIO()), \
                 patch('shiftboss.patrol.run_until_idle', return_value=1), \
                 patch('shiftboss.patrol.ring') as bell:
                worker.run_periodic()
            self.assertEqual(worker.state.get('periodic'), {})
            self.assertIn('CPU 降频', worker.state.get('periodic_yield', ''))
            bell.assert_not_called()


if __name__ == '__main__':
    unittest.main()
