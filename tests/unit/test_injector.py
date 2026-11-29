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

import time
import unittest
from unittest import mock

import evdev
from evdev.ecodes import (
    ABS_HAT0X,
    ABS_VOLUME,
    ABS_X,
    BTN_A,
    BTN_LEFT,
    EV_ABS,
    EV_KEY,
    EV_REL,
    KEY_A,
    KEY_LEFTCTRL,
    KEY_P,
    REL_HWHEEL,
    REL_WHEEL,
    REL_X,
    REL_Y,
)

from inputremapper.configs.input_config import InputCombination, InputConfig
from inputremapper.configs.keyboard_layout import (
    DISABLE_CODE,
    DISABLE_NAME,
    keyboard_layout,
)
from inputremapper.configs.preset import Preset
from inputremapper.configs.validation_errors import OutputSymbolUnknownError
from inputremapper.groups import DeviceType, classify, groups
from inputremapper.injection.context import Context
from inputremapper.injection.global_uinputs import GlobalUInputs, UInput
from inputremapper.injection.injector import (
    Injector,
    InjectorState,
    get_forward_name,
    get_forward_phys,
    get_udev_name,
    is_in_capabilities,
)
from inputremapper.injection.macros.parse import Parser
from inputremapper.injection.mapping_handlers.mapping_parser import MappingParser
from inputremapper.injection.numlock import is_numlock_on
from inputremapper.input_event import InputEvent
from tests.lib.constants import EVENT_READ_TIMEOUT
from tests.lib.fixtures import Fixture, fixtures, keyboard_keys
from tests.lib.mapping_from_combination import mapping_from_combination
from tests.lib.patches import uinputs
from tests.lib.pipes import (
    push_events,
    read_write_history_pipe,
    uinput_write_history_pipe,
)
from tests.lib.test_setup import test_setup
from tests.lib.tuples_to_combination import tuples_to_combination


def wait_for_uinput_write():
    start = time.time()
    if not uinput_write_history_pipe[0].poll(timeout=10):
        raise AssertionError("No event written within 10 seconds")
    return float(time.time() - start)


@test_setup
class TestInjector(unittest.IsolatedAsyncioTestCase):
    new_gamepad_path = "/dev/input/event100"

    @classmethod
    def setUpClass(cls):
        cls.injector = None
        cls.grab = evdev.InputDevice.grab

    def setUp(self):
        self.failed = 0
        self.make_it_fail = 2
        self.global_uinputs = GlobalUInputs(UInput)
        self.global_uinputs.prepare_all()
        self.mapping_parser = MappingParser(self.global_uinputs)

        def grab_fail_twice(_):
            if self.failed < self.make_it_fail:
                self.failed += 1
                raise OSError()

        evdev.InputDevice.grab = grab_fail_twice

    def tearDown(self):
        if self.injector is not None and self.injector.is_alive():
            self.injector.stop_injecting()
            time.sleep(0.2)
            self.assertIn(
                self.injector.get_state(),
                (InjectorState.STOPPED, InjectorState.ERROR, InjectorState.NO_GRAB),
            )
            self.injector = None
        evdev.InputDevice.grab = self.grab

    def initialize_injector(self, group, preset: Preset):
        self.injector = Injector(group, preset, self.mapping_parser)
        self.injector._devices = self.injector.group.get_devices()
        self.injector._update_preset()

    def test_grab(self):
        # path is from the fixtures
        path = "/dev/input/event10"
        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=10)]),
                "keyboard",
                "a",
            )
        )

        self.injector = Injector(
            groups.find(key="Foo Device 2"),
            preset,
            self.mapping_parser,
        )
        # this test needs to pass around all other constraints of
        # _grab_device
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)
        device = self.injector._grab_device(evdev.InputDevice(path))
        gamepad = classify(device) == DeviceType.GAMEPAD
        self.assertFalse(gamepad)
        self.assertEqual(self.failed, 2)
        # success on the third try
        self.assertEqual(device.name, fixtures.get_fixture(path).name)

    def test_fail_grab(self):
        self.make_it_fail = 999
        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=10)]),
                "keyboard",
                "a",
            )
        )

        self.injector = Injector(
            groups.find(key="Foo Device 2"),
            preset,
            self.mapping_parser,
        )
        path = "/dev/input/event10"
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)
        device = self.injector._grab_device(evdev.InputDevice(path))
        self.assertIsNone(device)
        self.assertGreaterEqual(self.failed, 1)

        self.assertEqual(self.injector.get_state(), InjectorState.UNKNOWN)
        self.injector.start()
        self.assertEqual(self.injector.get_state(), InjectorState.STARTING)
        # since none can be grabbed, the process will terminate. But that
        # actually takes quite some time.
        time.sleep(self.injector.regrab_timeout * 12)
        self.assertFalse(self.injector.is_alive())
        self.assertEqual(self.injector.get_state(), InjectorState.NO_GRAB)

    def test_grab_device_1(self):
        device_hash = fixtures.gamepad.get_device_hash()

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_ABS,
                            code=ABS_HAT0X,
                            analog_threshold=1,
                            origin_hash=device_hash,
                        )
                    ]
                ),
                "keyboard",
                "a",
            ),
        )
        self.initialize_injector(groups.find(name="gamepad"), preset)
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)
        self.injector.group.paths = [
            "/dev/input/event10",
            "/dev/input/event30",
            "/dev/input/event1234",
        ]

        grabbed = self.injector._grab_devices()
        self.assertEqual(len(grabbed), 1)
        self.assertEqual(grabbed[device_hash].path, "/dev/input/event30")

    def test_forward_gamepad_events(self):
        device_hash = fixtures.gamepad.get_device_hash()

        # forward abs joystick events
        preset = Preset()
        preset.add(
            mapping_from_combination(
                input_combination=InputCombination(
                    [InputConfig(type=EV_KEY, code=BTN_A, origin_hash=device_hash)]
                ),
                target_uinput="keyboard",
                output_symbol="a",
            ),
        )

        self.initialize_injector(groups.find(name="gamepad"), preset)
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)

        path = "/dev/input/event30"
        devices = self.injector._grab_devices()
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[device_hash].path, path)
        gamepad = classify(devices[device_hash]) == DeviceType.GAMEPAD
        self.assertTrue(gamepad)

    def test_skip_unused_device(self):
        # skips a device because its capabilities are not used in the preset
        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=10)]),
                "keyboard",
                "a",
            )
        )
        self.initialize_injector(groups.find(key="Foo Device 2"), preset)
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)

        # grabs only one device even though the group has 4 devices
        devices = self.injector._grab_devices()
        self.assertEqual(len(devices), 1)
        self.assertEqual(self.failed, 2)

    def test_skip_unknown_device(self):
        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=1234)]),
                "keyboard",
                "a",
            )
        )

        # skips a device because its capabilities are not used in the preset
        self.initialize_injector(groups.find(key="Foo Device 2"), preset)
        self.injector.context = Context(preset, {}, {}, self.mapping_parser)
        devices = self.injector._grab_devices()

        # skips the device alltogether, so no grab attempts fail
        self.assertEqual(self.failed, 0)
        self.assertEqual(devices, {})

    def test_get_udev_name(self):
        self.injector = Injector(
            groups.find(key="Foo Device 2"),
            Preset(),
            self.mapping_parser,
        )
        suffix = "mapped"
        prefix = "input-remapper"
        expected = f"{prefix} {'a' * (80 - len(suffix) - len(prefix) - 2)} {suffix}"
        self.assertEqual(len(expected), 80)
        self.assertEqual(get_udev_name("a" * 100, suffix), expected)

        self.injector.device = "abcd"
        self.assertEqual(
            get_udev_name("abcd", "forwarded"),
            "input-remapper abcd forwarded",
        )

    def test_get_forward_phys(self):
        path = "/dev/input/event11"
        device = evdev.InputDevice(path)
        self.assertEqual(
            get_forward_phys(device),
            "input-remapper/usb-0000:03:00.0-1/input2/input2",
        )

    def test_get_forward_name(self):
        self.assertEqual(get_forward_name("a" * 100), "a" * 80)
        self.assertEqual(get_forward_name("abcd"), "abcd")

    @mock.patch("evdev.InputDevice.ungrab")
    def test_capabilities_and_uinput_presence(self, ungrab_patch):
        preset = Preset()
        m1 = mapping_from_combination(
            InputCombination(
                [
                    InputConfig(
                        type=EV_KEY,
                        code=KEY_A,
                        origin_hash=fixtures.foo_device_2_keyboard.get_device_hash(),
                    )
                ]
            ),
            "keyboard",
            "c",
        )
        m2 = mapping_from_combination(
            InputCombination(
                [
                    InputConfig(
                        type=EV_REL,
                        code=REL_HWHEEL,
                        analog_threshold=1,
                        origin_hash=fixtures.foo_device_2_mouse.get_device_hash(),
                    )
                ]
            ),
            "keyboard",
            "key(b)",
        )
        preset.add(m1)
        preset.add(m2)
        self.injector = Injector(
            groups.find(key="Foo Device 2"),
            preset,
            self.mapping_parser,
        )
        self.injector.stop_injecting()
        self.injector.run()

        self.assertEqual(
            self.injector.preset.get_mapping(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=KEY_A,
                            origin_hash=fixtures.foo_device_2_keyboard.get_device_hash(),
                        )
                    ]
                )
            ),
            m1,
        )
        self.assertEqual(
            self.injector.preset.get_mapping(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_REL,
                            code=REL_HWHEEL,
                            analog_threshold=1,
                            origin_hash=fixtures.foo_device_2_mouse.get_device_hash(),
                        )
                    ]
                )
            ),
            m2,
        )

        # reading and preventing original events from reaching the
        # display server
        forwarded_foo = uinputs.get("Foo Device foo")
        forwarded = uinputs.get("Foo Device")
        self.assertIsNotNone(forwarded_foo)
        self.assertIsNotNone(forwarded)

        # copies capabilities for all other forwarded devices
        self.assertIn(EV_REL, forwarded_foo.capabilities())
        self.assertIn(EV_KEY, forwarded.capabilities())
        self.assertEqual(sorted(forwarded.capabilities()[EV_KEY]), keyboard_keys)
        self.assertEqual(
            forwarded_foo.phys, "input-remapper/usb-0000:03:00.0-1/input2/input2"
        )
        self.assertEqual(
            forwarded.phys, "input-remapper/usb-0000:03:00.0-1/input2/input3"
        )

        self.assertEqual(ungrab_patch.call_count, 2)

    def test_injector(self):
        numlock_before = is_numlock_on()

        # stuff the preset outputs
        keyboard_layout.clear()
        code_a = 100
        code_q = 101
        code_w = 102
        keyboard_layout._set("a", code_a)
        keyboard_layout._set("key_q", code_q)
        keyboard_layout._set("w", code_w)

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=8,
                            origin_hash=fixtures.foo_device_2_keyboard.get_device_hash(),
                        ),
                        InputConfig(
                            type=EV_KEY,
                            code=9,
                            origin_hash=fixtures.foo_device_2_keyboard.get_device_hash(),
                        ),
                    ]
                ),
                "keyboard",
                "k(KEY_Q).k(w)",
            )
        )
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_ABS,
                            code=ABS_HAT0X,
                            analog_threshold=-1,
                            origin_hash=fixtures.foo_device_2_gamepad.get_device_hash(),
                        )
                    ]
                ),
                "keyboard",
                "a",
            )
        )
        # one mapping that is unknown in the keyboard_layout on purpose
        input_b = 10
        with self.assertRaises(OutputSymbolUnknownError):
            preset.add(
                mapping_from_combination(
                    InputCombination(
                        [
                            InputConfig(
                                type=EV_KEY,
                                code=input_b,
                                origin_hash=fixtures.foo_device_2_keyboard.get_device_hash(),
                            )
                        ]
                    ),
                    "keyboard",
                    "b",
                )
            )

        self.injector = Injector(
            groups.find(key="Foo Device 2"),
            preset,
            self.mapping_parser,
        )
        self.assertEqual(self.injector.get_state(), InjectorState.UNKNOWN)
        self.injector.start()
        self.assertEqual(self.injector.get_state(), InjectorState.STARTING)

        uinput_write_history_pipe[0].poll(timeout=1)
        self.assertEqual(self.injector.get_state(), InjectorState.RUNNING)
        time.sleep(EVENT_READ_TIMEOUT * 10)

        push_events(
            fixtures.foo_device_2_keyboard,
            [
                # should execute a macro...
                InputEvent.key(8, 1),  # forwarded
                InputEvent.key(9, 1),  # triggers macro, not forwarding
                # macro runs now and injects a few more keys
                InputEvent.key(8, 0),  # releases macro (needs to be forwarded as well)
                InputEvent.key(9, 0),  # not forwarded, just like the down-event
            ],
        )

        time.sleep(0.1)  # give a chance that everything arrives in order
        push_events(
            fixtures.foo_device_2_gamepad,
            [
                # gamepad stuff. trigger a combination
                InputEvent.abs(ABS_HAT0X, -1),
                InputEvent.abs(ABS_HAT0X, 0),
            ],
        )

        time.sleep(0.1)
        push_events(
            fixtures.foo_device_2_keyboard,
            [
                # just pass those over without modifying
                InputEvent.key(10, 1),
                InputEvent.key(10, 0),
                InputEvent(0, 0, 3124, 3564, 6542),
            ],
            force=True,
        )

        # the injector needs time to process this
        time.sleep(0.1)

        # sending anything arbitrary does not stop the process
        # (is_alive checked later after some time)
        self.injector._msg_pipe[1].send(1234)

        # convert the write history to some easier to manage list
        history = read_write_history_pipe()

        # 1 event before the combination was triggered
        # 4 events for the macro
        # 1 event for releasing the previous key-down event
        # 2 for mapped keys
        # 3 for forwarded events
        self.assertEqual(len(history), 11)

        # the first bit is ordered properly
        self.assertEqual(history[0], (EV_KEY, 8, 1))  # forwarded
        del history[0]

        # since the macro takes a little bit of time to execute, its
        # keystrokes are all over the place.
        # just check if they are there and if so, remove them from the list.
        # the macro itself
        self.assertIn((EV_KEY, code_q, 1), history)
        self.assertIn((EV_KEY, code_q, 0), history)
        self.assertIn((EV_KEY, code_w, 1), history)
        self.assertIn((EV_KEY, code_w, 0), history)
        index_q_1 = history.index((EV_KEY, code_q, 1))
        index_q_0 = history.index((EV_KEY, code_q, 0))
        index_w_1 = history.index((EV_KEY, code_w, 1))
        index_w_0 = history.index((EV_KEY, code_w, 0))
        self.assertGreater(index_q_0, index_q_1)
        self.assertGreater(index_w_1, index_q_0)
        self.assertGreater(index_w_0, index_w_1)
        del history[index_w_0]
        del history[index_w_1]
        del history[index_q_0]
        del history[index_q_1]

        # The rest should be in order now.
        # First the released combination key which did not release the macro.
        # The combination key which released the macro won't appear here, because
        # it also didn't have a key-down event and therefore doesn't need to be
        # released itself.
        self.assertEqual(history[0], (EV_KEY, 8, 0))
        # value should be 1, even if the input event was -1.
        # Injected keycodes should always be either 0 or 1
        self.assertEqual(history[1], (EV_KEY, code_a, 1))
        self.assertEqual(history[2], (EV_KEY, code_a, 0))
        self.assertEqual(history[3], (EV_KEY, input_b, 1))
        self.assertEqual(history[4], (EV_KEY, input_b, 0))
        self.assertEqual(history[5], (3124, 3564, 6542))

        time.sleep(0.1)
        self.assertTrue(self.injector.is_alive())

        numlock_after = is_numlock_on()
        self.assertEqual(numlock_before, numlock_after)
        self.assertEqual(self.injector.get_state(), InjectorState.RUNNING)

    def test_is_in_capabilities(self):
        key = InputCombination(tuples_to_combination((1, 2, 1)))
        capabilities = {1: [9, 2, 5]}
        self.assertTrue(is_in_capabilities(key, capabilities))

        key = InputCombination(tuples_to_combination((1, 2, 1), (1, 3, 1)))
        capabilities = {1: [9, 2, 5]}
        # only one of the codes of the combination is required.
        # The goal is to make combinations= across those sub-devices possible,
        # that make up one hardware device
        self.assertTrue(is_in_capabilities(key, capabilities))

        key = InputCombination(tuples_to_combination((1, 2, 1), (1, 5, 1)))
        capabilities = {1: [9, 2, 5]}
        self.assertTrue(is_in_capabilities(key, capabilities))

    def _add_nkro_keyboard_fixtures(self, primary_keys=None):
        info = evdev.device.DeviceInfo(3, 0x1234, 0x5678, 1)
        primary = Fixture(
            capabilities={EV_KEY: list(primary_keys or keyboard_keys)},
            phys="usb-0000:03:00.0-9/input0",
            info=info,
            name="NKRO Keyboard",
            path="/dev/input/event110",
        )
        overflow = Fixture(
            capabilities={
                EV_KEY: list(keyboard_keys) + [BTN_LEFT],
                EV_REL: [REL_X, REL_Y, REL_WHEEL],
            },
            phys="usb-0000:03:00.0-9/input1",
            info=info,
            name="NKRO Keyboard",
            path="/dev/input/event111",
        )
        fixtures.add_fixture(primary)
        fixtures.add_fixture(overflow)
        groups.refresh()
        return primary, overflow

    def test_grab_nkro_sibling_interfaces(self):
        primary, overflow = self._add_nkro_keyboard_fixtures()
        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=KEY_A,
                            origin_hash=primary.get_device_hash(),
                        )
                    ]
                ),
                "keyboard",
                "b",
            )
        )
        self.initialize_injector(groups.find(key="NKRO Keyboard"), preset)
        devices = self.injector._grab_devices()
        self.assertIn(primary.get_device_hash(), devices)
        self.assertIn(overflow.get_device_hash(), devices)
        self.assertEqual(len(devices), 2)

    def test_grab_skips_sibling_mouse_buttons(self):
        primary, overflow = self._add_nkro_keyboard_fixtures(
            primary_keys=list(keyboard_keys) + [BTN_LEFT]
        )

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=BTN_LEFT,
                            origin_hash=overflow.get_device_hash(),
                        )
                    ]
                ),
                "keyboard",
                "b",
            )
        )
        self.initialize_injector(groups.find(key="NKRO Keyboard"), preset)
        devices = self.injector._grab_devices()
        self.assertIn(overflow.get_device_hash(), devices)
        self.assertNotIn(primary.get_device_hash(), devices)
        self.assertEqual(len(devices), 1)

    def test_nkro_overflow_event_remapping(self):
        primary, overflow = self._add_nkro_keyboard_fixtures()
        keyboard_layout.clear()
        code_j = 105
        keyboard_layout._set("j", code_j)

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=KEY_A,
                            origin_hash=primary.get_device_hash(),
                        )
                    ]
                ),
                "keyboard",
                "j",
            )
        )

        self.injector = Injector(
            groups.find(key="NKRO Keyboard"),
            preset,
            self.mapping_parser,
        )
        self.injector.start()
        uinput_write_history_pipe[0].poll(timeout=1)
        self.assertEqual(self.injector.get_state(), InjectorState.RUNNING)
        time.sleep(EVENT_READ_TIMEOUT * 10)

        # Simulate overflow key press/release on the secondary interface (event111)
        # and an unmapped key (code 10) on the secondary interface.
        push_events(
            overflow,
            [
                InputEvent.key(KEY_A, 1),
                InputEvent.key(KEY_A, 0),
                InputEvent.key(10, 1),
                InputEvent.key(10, 0),
            ],
        )

        wait_for_uinput_write()
        time.sleep(EVENT_READ_TIMEOUT)

        history = read_write_history_pipe()
        self.assertIn((EV_KEY, code_j, 1), history)
        self.assertIn((EV_KEY, code_j, 0), history)
        # Raw KEY_A must not leak through; unmapped key 10 must be forwarded
        self.assertNotIn((EV_KEY, KEY_A, 1), history)
        self.assertIn((EV_KEY, 10, 1), history)
        self.assertIn((EV_KEY, 10, 0), history)

        self.injector.stop_injecting()
        time.sleep(0.2)

    def test_nkro_inter_interface_combination(self):
        primary, overflow = self._add_nkro_keyboard_fixtures()
        keyboard_layout.clear()
        code_j = 105
        keyboard_layout._set("j", code_j)

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [
                        InputConfig(
                            type=EV_KEY,
                            code=KEY_LEFTCTRL,
                            origin_hash=primary.get_device_hash(),
                        ),
                        InputConfig(
                            type=EV_KEY,
                            code=KEY_P,
                            origin_hash=primary.get_device_hash(),
                        ),
                    ]
                ),
                "keyboard",
                "j",
            )
        )

        self.injector = Injector(
            groups.find(key="NKRO Keyboard"),
            preset,
            self.mapping_parser,
        )
        self.injector.start()
        uinput_write_history_pipe[0].poll(timeout=1)
        self.assertEqual(self.injector.get_state(), InjectorState.RUNNING)
        time.sleep(EVENT_READ_TIMEOUT * 10)

        # Ctrl on primary interface, P on overflow interface
        push_events(primary, [InputEvent.key(KEY_LEFTCTRL, 1)])
        time.sleep(EVENT_READ_TIMEOUT)
        push_events(
            overflow,
            [
                InputEvent.key(KEY_P, 1),
                InputEvent.key(KEY_P, 0),
            ],
        )
        time.sleep(EVENT_READ_TIMEOUT)
        push_events(primary, [InputEvent.key(KEY_LEFTCTRL, 0)])

        wait_for_uinput_write()
        time.sleep(EVENT_READ_TIMEOUT * 5)

        history = read_write_history_pipe()
        # Ctrl was forwarded down then released synthetically, j was injected
        self.assertIn((EV_KEY, KEY_LEFTCTRL, 1), history)
        self.assertIn((EV_KEY, KEY_LEFTCTRL, 0), history)
        self.assertIn((EV_KEY, code_j, 1), history)
        self.assertIn((EV_KEY, code_j, 0), history)
        self.assertNotIn((EV_KEY, KEY_P, 1), history)

        self.injector.stop_injecting()
        time.sleep(0.2)


@test_setup
class TestModifyCapabilities(unittest.TestCase):
    def setUp(self):
        self.global_uinputs = GlobalUInputs(UInput)
        self.global_uinputs.prepare_all()
        self.mapping_parser = MappingParser(self.global_uinputs)

        class FakeDevice:
            def __init__(self):
                self._capabilities = {
                    evdev.ecodes.EV_SYN: [1, 2, 3],
                    evdev.ecodes.EV_FF: [1, 2, 3],
                    EV_ABS: [
                        (
                            1,
                            evdev.AbsInfo(
                                value=None,
                                min=None,
                                max=1234,
                                fuzz=None,
                                flat=None,
                                resolution=None,
                            ),
                        ),
                        (
                            2,
                            evdev.AbsInfo(
                                value=None,
                                min=50,
                                max=2345,
                                fuzz=None,
                                flat=None,
                                resolution=None,
                            ),
                        ),
                        3,
                    ],
                }

            def capabilities(self, absinfo=False):
                assert absinfo is True
                return self._capabilities

        preset = Preset()
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=80)]),
                "keyboard",
                "a",
            )
        )
        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=81)]),
                "keyboard",
                DISABLE_NAME,
            ),
        )

        macro_code = "r(2, m(sHiFt_l, r(2, k(1).k(2))))"
        macro = Parser.parse(macro_code, preset)

        preset.add(
            mapping_from_combination(
                InputCombination([InputConfig(type=EV_KEY, code=60)]),
                "keyboard",
                macro_code,
            ),
        )

        # going to be ignored, because EV_REL cannot be mapped, that's
        # mouse movements.
        preset.add(
            mapping_from_combination(
                InputCombination(
                    [InputConfig(type=EV_REL, code=1234, analog_threshold=3)]
                ),
                "keyboard",
                "b",
            ),
        )

        self.a = keyboard_layout.get("a")
        self.shift_l = keyboard_layout.get("ShIfT_L")
        self.one = keyboard_layout.get(1)
        self.two = keyboard_layout.get("2")
        self.left = keyboard_layout.get("BtN_lEfT")
        self.fake_device = FakeDevice()
        self.preset = preset
        self.macro = macro

    def check_keys(self, capabilities):
        """No matter the configuration, EV_KEY will be mapped to EV_KEY."""
        self.assertIn(EV_KEY, capabilities)
        keys = capabilities[EV_KEY]
        self.assertIn(self.a, keys)
        self.assertIn(self.one, keys)
        self.assertIn(self.two, keys)
        self.assertIn(self.shift_l, keys)
        self.assertNotIn(DISABLE_CODE, keys)

    def test_copy_capabilities(self):
        # I don't know what ABS_VOLUME is, for now I would like to just always
        # remove it until somebody complains, since its presence broke stuff
        self.injector = Injector(mock.Mock(), self.preset, self.mapping_parser)
        self.fake_device._capabilities = {
            EV_ABS: [ABS_VOLUME, (ABS_X, evdev.AbsInfo(0, 0, 500, 0, 0, 0))],
            EV_KEY: [1, 2, 3],
            EV_REL: [11, 12, 13],
            evdev.ecodes.EV_SYN: [1],
            evdev.ecodes.EV_FF: [2],
        }

        capabilities = self.injector._copy_capabilities(self.fake_device)
        self.assertNotIn(ABS_VOLUME, capabilities[EV_ABS])
        self.assertNotIn(evdev.ecodes.EV_SYN, capabilities)
        self.assertNotIn(evdev.ecodes.EV_FF, capabilities)
        self.assertListEqual(capabilities[EV_KEY], [1, 2, 3])
        self.assertListEqual(capabilities[EV_REL], [11, 12, 13])
        self.assertEqual(capabilities[EV_ABS][0][1].max, 500)


if __name__ == "__main__":
    unittest.main()
