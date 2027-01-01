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

import os
import stat
import unittest
import shutil
import glob
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch, call
from tests.lib.tmp import tmp

from inputremapper.daemon_controller import (
    DaemonController,
    PERMISSION_DENIED,
    SYSTEM_BUS,
)
from inputremapper.logind import LogindUtils

from tests.lib.test_setup import test_setup


def walk_paths(root: str) -> list[str]:
    pattern = os.path.join(glob.escape(root), "**")
    return [root, *glob.glob(pattern, include_hidden=True, recursive=True)]


@test_setup
class TestDaemonControllerPermissionsBase(unittest.TestCase):
    def setUp(self) -> None:
        self.daemon = unittest.mock.MagicMock()
        self.session_monitor = unittest.mock.MagicMock()

        def set_config_dir(config_dir):
            # Important to really test what is happening when a second call is made.
            # Like in test_allows_a_second_call_to_set_config_dir
            self.daemon.config_dir = config_dir

        self.daemon.set_config_dir.side_effect = set_config_dir

        self.set_up_current_config()
        self.set_up_new_config()

        self.daemon.config_dir = self.current_config_dir
        self.daemon_controller = DaemonController(self.daemon, self.session_monitor)
        # TODO test that self.session_monitor.reset() has been called on set_config_dir
        self.call_info = {"sender": ":1.42"}

    def set_up_current_config(self):
        # Create current config directory structure
        self.current_config_dir = os.path.join(tmp, "current")
        os.makedirs(
            os.path.join(self.current_config_dir, "presets", "foo"),
            exist_ok=True,
        )

    def set_up_new_config(self):
        # Create a preset file in the new dir for permission checks
        self.new_config_dir = os.path.join(tmp, "new")
        os.makedirs(
            os.path.join(self.new_config_dir, "presets", "foo"),
            exist_ok=True,
        )
        self.new_preset_path = os.path.join(self.new_config_dir, "something.json")
        with open(self.new_preset_path, "w") as f:
            pass

    @contextmanager
    def mock_caller_uid(self, uid: int):
        with patch.object(SYSTEM_BUS, "_proxy") as mock:
            mock.GetConnectionUnixUser.return_value = uid
            yield mock.GetConnectionUnixUser

    @contextmanager
    def mock_logged_in_users(self, logged_in_uids: list[int]):
        def run(command, *args, **kwargs):
            binary, argument, uid = command
            # Need to adjust mock of more subprocess.run calls are made
            assert binary == "loginctl"
            assert argument == "user-status"
            result = unittest.mock.MagicMock()
            result.returncode = 0 if int(uid) in logged_in_uids else 1
            return result

        with patch.object(subprocess, "run", side_effect=run):
            yield

    @contextmanager
    def mock_logind_installed(self, value: bool):
        with patch.object(LogindUtils, "is_installed", return_value=value):
            yield

    @contextmanager
    def mock_active_session_uid(self, value: int):
        with patch.object(
            self.session_monitor,
            "get_uid_of_active_session",
            return_value=value,
        ):
            yield

    def mock_stat(
        self,
        owners: dict[str, int] | None = None,
        modes: dict[str, int] | None = None,
    ):
        """Set the path, and all its subdirectores and files, to the specified
        owner and permissions."""

        def stat(path: str):
            assert path is not None

            # owned by root by default
            st_uid = 0
            # -rw-rw-r-- by default
            st_mode = 0o664

            # Entries further down in the dicts overwrite previous entries

            if owners is not None:
                for a in owners:
                    if a in path:
                        st_uid = owners[a]

            if modes is not None:
                for a in modes:
                    if a in path:
                        st_mode = modes[a]

            return SimpleNamespace(
                st_uid=st_uid,
                st_mode=st_mode,
            )

        return patch("inputremapper.daemon.os.stat", side_effect=stat)


class TestDaemonControllerPermissions(TestDaemonControllerPermissionsBase):
    def test_set_config_dir_allows_caller_who_owns_both_configs(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1001,
                }
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_called_once_with(self.new_config_dir)
        self.daemon.stop_all.assert_not_called()

    def test_allows_a_second_call_to_set_config_dir(self) -> None:
        # To refresh a config
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1001,
                }
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.assertEqual(self.daemon.set_config_dir.call_count, 2)
        self.assertEqual(
            self.daemon.set_config_dir.call_args_list[0],
            call(self.new_config_dir),
        )
        self.assertEqual(
            self.daemon.set_config_dir.call_args_list[1],
            call(self.new_config_dir),
        )
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_caller_not_owning_current_config_1(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1002,
                }
            ),
            self.mock_caller_uid(1002),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logged_in_users([1001, 1002]),
            self.mock_logind_installed(True),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_handles_missing_files(self) -> None:
        with (
            self.mock_caller_uid(1001),
            self.assertRaisesRegex(PermissionError, "does not exist"),
            self.mock_logged_in_users([1001]),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                "missing-file",
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_caller_not_owning_current_config_2(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1002,
                }
            ),
            self.mock_caller_uid(1002),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_caller_not_owning_new_config(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1002,
                }
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001, 1002]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_caller_not_owning_any_file(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1001,
                    self.new_preset_path: 1002,
                }
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001, 1002]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_allows_caller_if_no_config_set(self) -> None:
        self.daemon.config_dir = None
        with (
            self.mock_stat({self.new_config_dir: 1000}),
            self.mock_caller_uid(1000),
            self.mock_logged_in_users([1000]),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_called_once()
        self.daemon.stop_all.assert_called()

    def test_set_config_dir_works_on_non_systemd_systems(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1000,
                    self.new_config_dir: 1000,
                }
            ),
            self.mock_caller_uid(1000),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_called_once()
        # same user, so not stopped
        self.daemon.stop_all.assert_not_called()

    def test_denies_caller_if_no_config_set_and_not_logged_in(self) -> None:
        self.daemon.config_dir = None
        with (
            self.mock_stat({self.new_config_dir: 1000}),
            self.mock_caller_uid(1000),
            self.mock_logged_in_users([]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(True),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_insecure_parent_directories(self) -> None:
        # only the parent directory
        # They may not be writable by others
        self.daemon.config_dir = None
        with (
            self.mock_stat(
                {self.new_config_dir: 1001},
                {self.new_config_dir: 0o664 | stat.S_IWOTH},
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_denies_insecure_configs(self) -> None:
        # They may not be writable by others
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1001,
                },
                {
                    # only a specific preset json
                    self.new_preset_path: 0o664
                    | stat.S_IWOTH,
                },
            ),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()
        self.daemon.stop_all.assert_not_called()

    def test_set_config_dir_allows_root(self) -> None:
        with (
            # despite the current and new config being owned by different users
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1002,
                }
            ),
            self.mock_logged_in_users([1001, 1002]),
            self.mock_caller_uid(0),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_called_once_with(self.new_config_dir)
        self.daemon.stop_all.assert_called_once()

    def test_set_config_dir_allows_other_users_after_logout(self) -> None:
        with (
            self.mock_stat(
                {
                    self.current_config_dir: 1001,
                    self.new_config_dir: 1002,
                }
            ),
            self.mock_caller_uid(1002),
            self.mock_logged_in_users([1002]),
            self.mock_logind_installed(True),
            self.mock_active_session_uid(1002),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_called_once()
        self.daemon.stop_all.assert_called_once()

    def test_start_injecting_denies_non_owner(self) -> None:
        with (
            self.mock_stat({self.current_config_dir: 1001}),
            self.mock_caller_uid(1002),
            self.mock_logged_in_users([1002]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.start_injecting(
                "group-key",
                "preset-name",
                call_info=self.call_info,
            )

        self.daemon.start_injecting.assert_not_called()

    def test_autoload_single_denies_non_owner(self) -> None:
        with (
            self.mock_stat({self.current_config_dir: 1001}),
            self.mock_caller_uid(1002),
            self.mock_logged_in_users([1001, 1002]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.autoload_single(
                "group-key",
                call_info=self.call_info,
            )

        self.daemon.autoload_single.assert_not_called()

    def test_autoload_denies_non_owner(self) -> None:
        with (
            self.mock_stat({self.current_config_dir: 1001}),
            self.mock_caller_uid(1002),
            self.mock_logged_in_users([1001, 1002]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.autoload(call_info=self.call_info)

        self.daemon.autoload.assert_not_called()

    def test_start_injecting_allows_owner_and_returns_daemon_result(self) -> None:
        self.daemon.start_injecting.return_value = True

        with (
            self.mock_stat({self.current_config_dir: 1001}),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.mock_logind_installed(False),
        ):
            result = self.daemon_controller.start_injecting(
                "group-key",
                "preset-name",
                call_info=self.call_info,
            )

        self.assertTrue(result)
        self.daemon.start_injecting.assert_called_once_with(
            "group-key",
            "preset-name",
        )

    def test_stopping_always_works(self) -> None:
        with (
            self.mock_stat({self.current_config_dir: 1001}),
            self.mock_caller_uid(1002),
            self.mock_logged_in_users([]),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.stop_all()
            self.daemon_controller.stop_injecting("group-key")
            self.daemon_controller.quit()

        self.daemon.start_injecting.assert_not_called()


class TestSymlinks(TestDaemonControllerPermissionsBase):
    def setUp(self) -> None:
        super().setUp()

        # A directory, to which a symlink leads
        # "Source"
        self.directory_outside_config = "/tmp/input-remapper-test-symlink-source"

        # This is in the users config directory. cd into this to end up at the source
        # "Destination"
        self.symlink_in_config_dir = self.new_config_dir + "/symlink-destination"

    def tearDown(self) -> None:
        shutil.rmtree(self.directory_outside_config)

        if os.path.islink(self.symlink_in_config_dir):
            os.unlink(self.symlink_in_config_dir)

    def test_set_config_dir_rejects_symlinks_subdir(self) -> None:
        self.daemon.config_dir = None

        os.makedirs(self.directory_outside_config, exist_ok=True)
        os.symlink(self.directory_outside_config, self.symlink_in_config_dir)

        with (
            self.mock_stat({self.new_config_dir: 1001}),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.new_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()

    def test_set_config_dir_rejects_symlinks_root(self) -> None:
        self.daemon.config_dir = None

        os.makedirs(self.directory_outside_config, exist_ok=True)
        os.symlink(self.directory_outside_config, self.symlink_in_config_dir)

        with (
            self.mock_stat({self.symlink_in_config_dir: 1001}),
            self.mock_caller_uid(1001),
            self.mock_logged_in_users([1001]),
            self.assertRaisesRegex(PermissionError, PERMISSION_DENIED),
            self.mock_logind_installed(False),
        ):
            self.daemon_controller.set_config_dir(
                self.symlink_in_config_dir,
                call_info=self.call_info,
            )

        self.daemon.set_config_dir.assert_not_called()


if __name__ == "__main__":
    unittest.main()
