#!/usr/bin/env python3
# input-remapper - GUI for device specific keyboard mappings
# Copyright (C) 2026 sezanzeb <4t1pzast9@mozmail.com>
#
# This file is part of input-remapper.
#
# input-remapper is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# input-remapper is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with input-remapper.  If not, see <https://www.gnu.org/licenses/>.

import subprocess
import unittest
from unittest.mock import MagicMock, call, patch

from inputremapper.logind import LogindUtils
from inputremapper.session_monitor import SessionMonitor

from tests.lib.test_setup import test_setup


@test_setup
class TestSessionMonitor(unittest.TestCase):
    def setUp(self) -> None:
        self.daemon = MagicMock()
        self.monitor = SessionMonitor(self.daemon)
        self.monitor.initial_session_id = None
        self.monitor.active_session_id = None
        self.monitor.was_suspended = False

    def set_active_session(self, session_id: str) -> None:
        self.monitor.seat.ActiveSession = (session_id, "/session/path")

    def test_initialize_connects_before_reading_active_session(self) -> None:
        self.monitor.bus = MagicMock()
        seat = MagicMock()
        seat.ActiveSession = ("3", "/session/3")
        properties = MagicMock()
        self.monitor.bus.get_proxy.side_effect = [seat, properties]

        with patch.object(LogindUtils, "is_installed", return_value=True):
            self.monitor.initialize()

        self.assertEqual(self.monitor.active_session_id, "3")
        properties.PropertiesChanged.connect.assert_called_once_with(
            self.monitor._on_properties_changed
        )
        self.assertEqual(self.monitor.bus.get_proxy.call_count, 2)

    def test_initialize_skips_logind_when_not_installed(self) -> None:
        self.monitor.bus = MagicMock()

        with patch.object(LogindUtils, "is_installed", return_value=False):
            self.monitor.initialize()

        self.monitor.bus.get_proxy.assert_not_called()
        self.assertIsNone(self.monitor.active_session_id)

    def test_reset_records_active_session_and_existing_suspend_state(self) -> None:
        self.monitor.seat = MagicMock()
        self.set_active_session("7")
        self.daemon.is_suspended.return_value = True

        with patch.object(LogindUtils, "is_installed", return_value=True):
            self.monitor.reset()

        self.assertEqual(self.monitor.initial_session_id, "7")
        self.assertEqual(self.monitor.active_session_id, "7")
        self.assertTrue(self.monitor.was_suspended)

    def test_reset_is_noop_without_logind(self) -> None:
        self.monitor.seat = MagicMock()
        self.monitor.initial_session_id = "3"
        self.monitor.active_session_id = "4"

        with patch.object(LogindUtils, "is_installed", return_value=False):
            self.monitor.reset()

        self.assertEqual(self.monitor.initial_session_id, "3")
        self.assertEqual(self.monitor.active_session_id, "4")
        self.daemon.is_suspended.assert_not_called()

    def test_switching_sessions_suspends_and_restores_prior_state(self) -> None:
        suspended = [False]
        self.daemon.is_suspended.side_effect = lambda: suspended[0]
        self.daemon.set_suspended.side_effect = lambda value: suspended.__setitem__(
            0, value
        )
        self.monitor.initial_session_id = "3"
        self.monitor.active_session_id = "3"

        self.monitor._set_current_session("4")

        self.assertTrue(suspended[0])
        self.assertFalse(self.monitor.was_suspended)
        self.daemon.set_suspended.assert_called_once_with(True)

        self.monitor._set_current_session("5")
        self.assertFalse(self.monitor.was_suspended)
        self.daemon.set_suspended.assert_called_once_with(True)

        self.monitor._set_current_session("3")
        self.assertFalse(suspended[0])
        self.assertEqual(
            self.daemon.set_suspended.call_args_list,
            [call(True), call(False)],
        )

    def test_switching_sessions_preserves_preexisting_suspension(self) -> None:
        suspended = [True]
        self.daemon.is_suspended.side_effect = lambda: suspended[0]
        self.daemon.set_suspended.side_effect = lambda value: suspended.__setitem__(
            0, value
        )
        self.monitor.initial_session_id = "3"
        self.monitor.active_session_id = "3"

        self.monitor._set_current_session("4")
        self.assertTrue(suspended[0])

        self.monitor._set_current_session("3")

        self.assertTrue(suspended[0])
        self.assertEqual(
            self.daemon.set_suspended.call_args_list,
            [call(True), call(True)],
        )

    def test_properties_changed_ignores_unrelated_changes(self) -> None:
        self.monitor.initial_session_id = "3"
        self.monitor.active_session_id = "3"

        self.monitor._on_properties_changed(
            "org.freedesktop.login1.Session",
            {"ActiveSession": ("4", "/session/4")},
            [],
        )
        self.monitor._on_properties_changed(
            self.monitor.seat_interface,
            {"OtherProperty": "value"},
            [],
        )

        self.daemon.set_suspended.assert_not_called()
        self.assertEqual(self.monitor.active_session_id, "3")

    def test_empty_active_session_is_tracked_as_none(self) -> None:
        self.monitor.initial_session_id = "3"
        self.monitor.active_session_id = "3"
        self.daemon.is_suspended.return_value = False

        self.monitor._on_properties_changed(
            self.monitor.seat_interface,
            {"ActiveSession": ("", "/")},
            [],
        )

        self.assertIsNone(self.monitor.active_session_id)
        self.daemon.set_suspended.assert_called_once_with(True)

    def test_get_uid_of_active_session_parses_loginctl_output(self) -> None:
        self.monitor.active_session_id = "3"

        with (
            patch.object(LogindUtils, "is_installed", return_value=True),
            patch(
                "inputremapper.session_monitor.subprocess.check_output",
                return_value=b"1000\n",
            ) as check_output,
        ):
            uid = self.monitor.get_uid_of_active_session()

        self.assertEqual(uid, 1000)
        check_output.assert_called_once_with(
            [
                "loginctl",
                "show-session",
                "3",
                "--property=User",
                "--value",
            ],
            stderr=subprocess.DEVNULL,
        )

    def test_get_uid_returns_none_without_active_session_or_logind(self) -> None:
        with patch.object(LogindUtils, "is_installed", return_value=False):
            self.assertIsNone(self.monitor.get_uid_of_active_session())

        with (
            patch.object(LogindUtils, "is_installed", return_value=True),
            patch(
                "inputremapper.session_monitor.subprocess.check_output"
            ) as check_output,
        ):
            self.assertIsNone(self.monitor.get_uid_of_active_session())

        check_output.assert_not_called()

    def test_get_uid_returns_none_when_session_lookup_fails(self) -> None:
        self.monitor.active_session_id = "missing"

        with (
            patch.object(LogindUtils, "is_installed", return_value=True),
            patch(
                "inputremapper.session_monitor.subprocess.check_output",
                side_effect=subprocess.CalledProcessError(1, "loginctl"),
            ),
        ):
            self.assertIsNone(self.monitor.get_uid_of_active_session())


if __name__ == "__main__":
    unittest.main()
