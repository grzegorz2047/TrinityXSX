from unittest import TestCase
from unittest.mock import Mock, call

from ps5_bench_start import Busy, start


class Startup(TestCase):
    def setUp(self):
        self.queue = Mock(return_value=True)
        self.action = Mock()
        self.idle = dict(menu=False, pending=[], job=True)
        self.menu = dict(self.idle, menu=True, ring=1)
        self.info = Mock(return_value=self.idle)

    def simulate(self, *answers):
        self.action.side_effect = answers
        return start(self.queue, self.info, self.action, sleep=lambda s: None)

    def test_idle_console(self):
        self.assertEqual(self.simulate("READY", "ACCEPTED"), "ACCEPTED")
        self.assertEqual(self.action.call_args_list, [call("idle"), call("start")])

    def test_running_library(self):
        self.info.side_effect = [self.menu, self.menu, self.idle]
        self.assertEqual(self.simulate("RUNNING", "REOPEN", "RUNNING", "READY", "ACCEPTED"), "ACCEPTED")
        self.assertEqual(self.action.call_args_list, list(map(call, ("idle", "menu", "idle", "idle", "start"))))

    def test_playing(self):
        for state in ("RUNNING", "UNCONFIRMED", "BUSY"):
            with self.assertRaises(Busy):
                self.simulate(state)
        self.assertEqual(self.action.call_args_list, [call("idle")]*3)

    def test_no_retry_after_unknown(self):
        self.assertEqual(self.simulate("READY", "UNCONFIRMED"), "UNCONFIRMED")
        self.assertEqual(self.action.call_count, 2)

    def test_changed(self):
        self.info.side_effect = [self.menu, dict(self.menu, ring=2)]
        with self.assertRaises(Busy):
            self.simulate("RUNNING")
        self.action.assert_called_once_with("idle")

    def test_active(self):
        self.info.return_value = dict(self.menu, pending=["active_launch.txt"])
        with self.assertRaises(Busy):
            self.simulate("RUNNING")
        self.action.assert_called_once_with("idle")

    def test_ticket_taken(self):
        self.queue.side_effect = [True, False]
        self.info.return_value = self.menu
        self.assertEqual(self.simulate("RUNNING"), "taken")
        self.action.assert_called_once_with("idle")
