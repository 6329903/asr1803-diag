import unittest
from unittest import mock

from asr1803_diag import instance
from asr1803_diag.instance import close_previous_instances, other_instances


class OtherInstancesTest(unittest.TestCase):
    def test_splits_other_processes_into_children_and_parents(self):
        # own: 10 (parent) / 99 (child).  Old instance A: 100 -> 101.
        # Old instance B: 200 -> 201.  Unrelated 300 (parent 42) is a single.
        entries = [
            (10, 1),
            (99, 10),
            (100, 1),
            (101, 100),
            (200, 1),
            (201, 200),
            (300, 42),
        ]
        children, parents = other_instances(entries, {10, 99})
        self.assertEqual(children, [101, 201])
        self.assertEqual(parents, [100, 200, 300])

    def test_no_other_instances(self):
        self.assertEqual(other_instances([(10, 1), (99, 10)], {10, 99}), ([], []))


class ClosePreviousInstancesTest(unittest.TestCase):
    def test_noop_outside_windows_or_source_run_or_disabled(self):
        self.assertEqual(close_previous_instances(platform="linux", frozen=True), [])
        self.assertEqual(close_previous_instances(platform="win32", frozen=False), [])
        with mock.patch.dict("os.environ", {instance.ENV_KEEP_OLD: "1"}):
            self.assertEqual(
                close_previous_instances(platform="win32", frozen=True), []
            )

    def test_closes_children_then_lingering_parents(self):
        entries = [
            (10, 1),  # own bootloader parent
            (99, 10),  # own child
            (100, 1),  # old bootloader parent A
            (101, 100),  # old child A
            (200, 1),  # old bootloader parent B
            (201, 200),  # old child B
        ]
        events = []

        def lister(name):
            events.append(("list", name))
            return entries

        def terminator(pid):
            events.append(("terminate", pid))
            return True

        def waiter(pid, timeout_ms):
            events.append(("wait", pid, timeout_ms))
            # Parent A exits by itself, parent B lingers; children exit.
            return pid != 200

        closed = close_previous_instances(
            platform="win32",
            frozen=True,
            exe_name="asr1803-diag.exe",
            own_pids={10, 99},
            lister=lister,
            terminator=terminator,
            waiter=waiter,
        )
        self.assertEqual(closed, [101, 201, 200])
        self.assertEqual(
            events[0], ("list", "asr1803-diag.exe")
        )
        terminated = [e[1] for e in events if e[0] == "terminate"]
        self.assertEqual(terminated[:2], [101, 201])  # children first
        self.assertEqual(terminated[2:], [200])  # only the lingering parent
        waited_pids = [e[1] for e in events if e[0] == "wait"]
        self.assertIn(100, waited_pids)
        self.assertIn(200, waited_pids)

    def test_lister_failure_is_ignored(self):
        def boom(_name):
            raise OSError("snapshot failed")

        self.assertEqual(
            close_previous_instances(
                platform="win32",
                frozen=True,
                exe_name="asr1803-diag.exe",
                own_pids={1},
                lister=boom,
            ),
            [],
        )

    def test_terminate_failure_is_ignored(self):
        entries = [(100, 1), (101, 100)]
        closed = close_previous_instances(
            platform="win32",
            frozen=True,
            exe_name="asr1803-diag.exe",
            own_pids={1},
            lister=lambda _name: entries,
            terminator=lambda _pid: False,
            waiter=lambda _pid, _ms: True,
        )
        self.assertEqual(closed, [])


if __name__ == "__main__":
    unittest.main()
