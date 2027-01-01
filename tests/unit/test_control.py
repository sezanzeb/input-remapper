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

"""Testing the input-remapper-control command"""

import collections
import os
import time
import unittest
from unittest.mock import MagicMock, patch
import subprocess
import sys

from inputremapper.bin.input_remapper_control import InputRemapperControlBin
from inputremapper.configs.global_config import GlobalConfig
from inputremapper.configs.migrations import Migrations
from inputremapper.configs.paths import PathUtils
from inputremapper.configs.preset import Preset
from inputremapper.daemon import Daemon
from inputremapper.groups import groups
from inputremapper.injection.global_uinputs import FrontendUInput, GlobalUInputs
from inputremapper.injection.injector import InjectorState
from inputremapper.injection.mapping_handlers.mapping_parser import MappingParser
from inputremapper.user import UserUtils
from tests.lib.logger import logger
from tests.lib.test_setup import test_setup
from tests.lib.tmp import tmp

options = collections.namedtuple(
    "options",
    [
        "command",
        "preset",
        "device",
        "list_devices",
        "key_names",
        "debug",
        "version",
    ],
)


def remove_timeout_from_calls(method: str):
    # Remove the timeout argument, which is used by dasbus but not actually
    # passed to the Daemon class methods. Since we create the Daemon object directly
    # for this test it would raise an exception otherwise, for example:
    # TypeError: Daemon.autoload_single() got an unexpected keyword argument 'timeout'
    def decorator(func):
        def wrapped(*args, **kwargs):
            original_method = getattr(Daemon, method)
            with patch.object(
                Daemon,
                method,
                lambda *args, timeout=0, **kwargs: original_method(*args, **kwargs),
            ):
                return func(*args, **kwargs)

        return wrapped

    return decorator


@test_setup
class TestControl(unittest.TestCase):
    def setUp(self):
        self.global_config = GlobalConfig()
        self.global_uinputs = GlobalUInputs(FrontendUInput)
        self.migrations = Migrations(self.global_uinputs)
        self.mapping_parser = MappingParser(self.global_uinputs)
        self.input_remapper_control = InputRemapperControlBin(
            self.global_config, self.migrations
        )

        self.daemon = Daemon(
            self.global_config,
            self.global_uinputs,
            self.mapping_parser,
        )

        self.daemon.set_dbus_signals(MagicMock(), MagicMock(), MagicMock())

    @remove_timeout_from_calls("autoload")
    @remove_timeout_from_calls("autoload_single")
    def test_autoload(self):
        device_keys = ["Foo Device 2", "Bar Device"]
        groups_ = [groups.find(key=key) for key in device_keys]
        presets = ["bar0", "bar", "bar2"]
        paths = [
            PathUtils.get_preset_path(groups_[0].name, presets[0]),
            PathUtils.get_preset_path(groups_[1].name, presets[1]),
            PathUtils.get_preset_path(groups_[1].name, presets[2]),
        ]

        Preset(paths[0]).save()
        Preset(paths[1]).save()
        Preset(paths[2]).save()

        daemon = self.daemon

        self.input_remapper_control.set_daemon(daemon)

        start_history = []
        stop_counter = 0

        # using an actual injector is not within the scope of this test
        class Injector:
            def stop_injecting(self, *args, **kwargs):
                nonlocal stop_counter
                stop_counter += 1

        def start_injecting(device: str, preset: str):
            logger.info(f'\033[90mstart_injecting "{device}" "{preset}"\033[0m')
            start_history.append((device, preset))
            daemon.injectors[device] = Injector()

        patch.object(daemon, "start_injecting", start_injecting).start()

        self.global_config.set_autoload_preset(groups_[0].key, presets[0])
        self.global_config.set_autoload_preset(groups_[1].key, presets[1])

        daemon.set_config_dir(PathUtils.config_path())

        logger.info("Communicate")
        self.input_remapper_control.communicate(
            command="autoload",
            preset=None,
            device=None,
        )

        self.assertEqual(len(start_history), 2)
        self.assertEqual(start_history[0], (groups_[0].key, presets[0]))
        self.assertEqual(start_history[1], (groups_[1].key, presets[1]))
        self.assertIn(groups_[0].key, daemon.injectors)
        self.assertIn(groups_[1].key, daemon.injectors)
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[1])
        )

        # calling autoload again doesn't load redundantly
        self.input_remapper_control.communicate(
            command="autoload",
            preset=None,
            device=None,
        )
        self.assertEqual(len(start_history), 2)
        self.assertEqual(stop_counter, 0)
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[1])
        )

        # unless the injection in question ist stopped
        self.input_remapper_control.communicate(
            command="stop",
            preset=None,
            device=groups_[0].key,
        )
        self.assertEqual(stop_counter, 1)
        self.assertTrue(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[1])
        )
        self.input_remapper_control.communicate(
            command="autoload",
            preset=None,
            device=None,
        )
        self.assertEqual(len(start_history), 3)
        self.assertEqual(start_history[2], (groups_[0].key, presets[0]))
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[1])
        )

        # if a device name is passed, will only start injecting for that one
        self.input_remapper_control.communicate(
            command="stop-all",
            preset=None,
            device=None,
        )
        self.assertTrue(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertTrue(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[1])
        )
        self.assertEqual(stop_counter, 3)
        self.global_config.set_autoload_preset(groups_[1].key, presets[2])
        self.input_remapper_control.communicate(
            command="autoload",
            preset=None,
            device=groups_[1].key,
        )
        self.assertEqual(len(start_history), 4)
        self.assertEqual(start_history[3], (groups_[1].key, presets[2]))
        self.assertTrue(
            daemon.autoload_history.may_autoload(groups_[0].key, presets[0])
        )
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[2])
        )

        # autoloading for the same device again redundantly will not autoload
        # again
        self.input_remapper_control.communicate(
            command="autoload",
            preset=None,
            device=groups_[1].key,
        )
        self.assertEqual(len(start_history), 4)
        self.assertEqual(stop_counter, 3)
        self.assertFalse(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[2])
        )

        # any other arbitrary preset may be autoloaded
        self.assertTrue(daemon.autoload_history.may_autoload(groups_[1].key, "quuuux"))

        # after 15 seconds it may be autoloaded again
        daemon.autoload_history._autoload_history[groups_[1].key] = (
            time.time() - 16,
            presets[2],
        )
        self.assertTrue(
            daemon.autoload_history.may_autoload(groups_[1].key, presets[2])
        )

    def test_skip_autoload_during_boot(self):
        def run(command, *args, **kwargs):
            result = MagicMock()
            if "systemd-analyze" in command:
                result.stdout.decode.return_value = ""

            if "who" in command:
                result.stdout.decode.return_value = ""

            return result

        with (
            patch.object(InputRemapperControlBin, "communicate") as communicate_patch,
            patch.object(subprocess, "run", side_effect=run),
            patch.object(UserUtils, "user", "root"),
        ):
            InputRemapperControlBin.main(
                options(
                    command="autoload",
                    preset=None,
                    device=None,
                    list_devices=False,
                    key_names=False,
                    debug=False,
                    version=False,
                )
            )

            communicate_patch.assert_not_called()

    def test_start_stop(self):
        group = groups.find(key="Foo Device 2")
        preset = "preset9"

        daemon = self.daemon

        self.input_remapper_control.set_daemon(daemon)

        start_history = []
        stop_history = []
        stop_all_history = []
        daemon.start_injecting = lambda *args: start_history.append(args)
        daemon.stop_injecting = lambda *args: stop_history.append(args)
        daemon.stop_all = lambda *args: stop_all_history.append(args)

        self.input_remapper_control.communicate(
            command="start",
            preset=preset,
            device=group.paths[0],
        )
        self.assertEqual(len(start_history), 1)
        self.assertEqual(start_history[0], (group.key, preset))

        self.input_remapper_control.communicate(
            command="stop",
            preset=None,
            device=group.paths[1],
        )
        self.assertEqual(len(stop_history), 1)
        # provided any of the groups paths as --device argument, figures out
        # the correct group.key to use here
        self.assertEqual(stop_history[0], (group.key,))

        self.input_remapper_control.communicate(
            command="stop-all",
            preset=None,
            device=None,
        )
        self.assertEqual(len(stop_all_history), 1)
        self.assertEqual(stop_all_history[0], ())

    def test_get_state(self):
        group = groups.find(key="Foo Device 2")
        assert group is not None

        daemon = self.daemon

        self.input_remapper_control.set_daemon(daemon)

        # Nothing was started for this device yet
        with patch("builtins.print") as print_mock:
            self.input_remapper_control.communicate(
                command="get-state",
                preset=None,
                device=group.key,
            )
        print_mock.assert_called_once_with("UNKNOWN")

        # The dbus proxy returns plain strings instead of InjectorState objects
        for state in (InjectorState.RUNNING, "RUNNING"):
            with self.subTest(state=state):
                with patch.object(daemon, "get_state", return_value=state) as get_state:
                    with patch("builtins.print") as print_mock:
                        self.input_remapper_control.communicate(
                            command="get-state",
                            preset=None,
                            device=group.paths[0],
                        )
                get_state.assert_called_once_with(group.key)
                print_mock.assert_called_once_with("RUNNING")

    def test_get_active_preset(self):
        group = groups.find(key="Foo Device 2")
        assert group is not None

        daemon = Daemon(self.global_config, self.global_uinputs, self.mapping_parser)
        self.input_remapper_control.set_daemon(daemon)

        # Nothing was started for this device yet
        with patch("builtins.print") as print_mock:
            self.input_remapper_control.communicate(
                command="get-active-preset",
                preset=None,
                device=group.key,
            )
        print_mock.assert_called_once_with("")

        with patch.object(
            daemon, "get_active_preset", return_value="preset9"
        ) as get_active_preset:
            with patch("builtins.print") as print_mock:
                self.input_remapper_control.communicate(
                    command="get-active-preset",
                    preset=None,
                    device=group.paths[0],
                )
        get_active_preset.assert_called_once_with(group.key)
        print_mock.assert_called_once_with("preset9")

    @patch.object(Daemon, "quit")
    def test_quit(self, quit_mock: MagicMock) -> None:
        daemon = self.daemon

        self.input_remapper_control.set_daemon(daemon)

        self.input_remapper_control.communicate(
            command="quit",
            preset=None,
            device=None,
        )

        quit_mock.assert_called_once()

    @patch.object(Daemon, "quit")
    @patch.object(sys, "exit", side_effect=SystemExit)
    def test_quit_no_daemon(
        self,
        exit_mock: MagicMock,
        quit_mock: MagicMock,
    ) -> None:
        with self.assertRaisesRegex(SystemExit, ""):
            InputRemapperControlBin.main(
                options(
                    command="quit",
                    preset=None,
                    device=None,
                    list_devices=False,
                    key_names=False,
                    debug=False,
                    version=False,
                )
            )

        quit_mock.assert_not_called()
        exit_mock.assert_called_once_with(5)

    @patch.object(Daemon, "quit")
    @patch.object(sys, "exit", side_effect=SystemExit)
    def test_uses_systemd_exit_status(
        self,
        exit_mock: MagicMock,
        quit_mock: MagicMock,
    ) -> None:
        os.environ["EXIT_STATUS"] = "123"

        with self.assertRaisesRegex(SystemExit, ""):
            InputRemapperControlBin.main(
                options(
                    command="quit",
                    preset=None,
                    device=None,
                    list_devices=False,
                    key_names=False,
                    debug=False,
                    version=False,
                )
            )

        quit_mock.assert_not_called()
        exit_mock.assert_called_once_with(123)

    def test_internals_reader(self):
        with patch.object(os, "system") as os_system_patch:
            self.input_remapper_control.internals("start-reader-service", False)
            os_system_patch.assert_called_once()
            self.assertIn(
                "input-remapper-reader-service", os_system_patch.call_args.args[0]
            )
            self.assertNotIn("-d", os_system_patch.call_args.args[0])

    def test_internals_daemon(self):
        with patch.object(os, "system") as os_system_patch:
            self.input_remapper_control.internals("start-daemon", True)
            os_system_patch.assert_called_once()
            self.assertIn("input-remapper-service", os_system_patch.call_args.args[0])
            self.assertIn("-d", os_system_patch.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
