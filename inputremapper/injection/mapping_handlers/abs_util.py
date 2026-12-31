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

from collections.abc import Container

import evdev
from evdev.ecodes import (
    ABS_BRAKE,
    ABS_GAS,
    ABS_RX,
    ABS_RY,
    ABS_RZ,
    ABS_X,
    ABS_Y,
    ABS_Z,
    EV_ABS,
)

from inputremapper.groups import DeviceType, classify
from inputremapper.input_event import InputEvent


def _is_analog_trigger(code: int, abs_codes: Container[int]) -> bool:
    """Whether the axis is an analog trigger, which rests at its minimum value.

    There are two common gamepad layouts:
    - triggers on ABS_Z and ABS_RZ, right joystick on ABS_RX and ABS_RY
    - triggers on ABS_BRAKE and ABS_GAS, right joystick on ABS_Z and ABS_RZ
    """
    if code in (ABS_GAS, ABS_BRAKE):
        return True

    if code in (ABS_Z, ABS_RZ):
        # If the triggers are somewhere else, then this is the right joystick.
        return not (ABS_GAS in abs_codes and ABS_BRAKE in abs_codes)

    return False


def is_joystick_axis(code: int, source: evdev.InputDevice) -> bool:
    """Whether the axis belongs to a joystick, which rests in the middle."""
    if classify(source) != DeviceType.GAMEPAD:
        # Graphics tablets and touchpads use ABS_X and ABS_Y for positions.
        return False

    if code in (ABS_X, ABS_Y, ABS_RX, ABS_RY):
        return True

    abs_codes = source.capabilities(absinfo=False)[EV_ABS]
    return code in (ABS_Z, ABS_RZ) and not _is_analog_trigger(code, abs_codes)


# TODO: potentially cache this function { cache_key_from_args: previous_result }
def calculate_trigger_point(
    event: InputEvent,
    analog_threshold: int,
    source: evdev.InputDevice,
) -> tuple[float, float]:
    """Calculate the trigger_offset and resting-point of the axis.

    The threshold would be the trigger_offset from the resting-point/middle in both directions.
    If an EV_ABS events value suprasses the threshold, it should be considered pressed.

    The resting point might be the middle value for a joystick: 0, *128*, 256 or
    -128, *0*, 128. Or it might be the minimum value of the shoulder triggers: *0* 256.
    """
    absinfo = dict(source.capabilities(absinfo=True)[EV_ABS])  # type: ignore
    abs_min = absinfo[event.code].min
    abs_max = absinfo[event.code].max

    assert analog_threshold
    if abs_min == -1 and abs_max == 1:
        # this is a hat switch
        # return +-1
        return (
            analog_threshold // abs(analog_threshold),
            0,
        )

    if _is_analog_trigger(event.code, absinfo):
        trigger_offset = abs_max * analog_threshold / 100
        # For the L/R triggers, there is only one direction, and the resting
        # position is the same as the min_abs.
        middle = abs_min
        return trigger_offset, middle

    half_range = (abs_max - abs_min) / 2
    middle = half_range + abs_min
    trigger_offset = half_range * analog_threshold / 100
    # Examples for threshold of +50:
    # -128 to 128. half_range is 128. middle is 0. trigger_offset is 64 (and above)
    # 0 to 128. half_range is 64. middle is 64. trigger_offset is 96 (and above)

    return trigger_offset, middle
