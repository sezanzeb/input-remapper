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


"""If the session changes, suspend the injection."""

from dasbus.connection import SystemMessageBus

from inputremapper.daemon import Daemon
from inputremapper.logging.logger import logger


class SessionMonitor:
    bus = SystemMessageBus()
    service = "org.freedesktop.login1"
    seat_path = "/org/freedesktop/login1/seat/seat0"
    seat_interface = "org.freedesktop.login1.Seat"
    properties_interface = "org.freedesktop.DBus.Properties"
    seat = None

    # state
    initial_session_id = -1
    current_session_id = -1
    suspension_state = False

    def __init__(self, daemon: Daemon) -> None:
        self.daemon = daemon

    def initialize(self) -> None:
        self.seat = self.bus.get_proxy(
            self.service,
            self.seat_path,
            self.seat_interface,
        )
        properties = self.bus.get_proxy(
            self.service,
            self.seat_path,
            self.properties_interface,
        )

        # Connect before reading the initial value
        properties.PropertiesChanged.connect(self._on_properties_changed)

        self.reset()

    def reset(self) -> None:
        self.initial_session_id = self.seat.ActiveSession[0]
        self.suspension_state = self.daemon.is_suspended()

    # TODO don't allow to resume until session changed back

    def is_session_original(self) -> bool:
        return self.current_session_id == self.initial_session_id

    def _handle_session_change(self, active_session) -> None:
        # TODO verify types
        print("### active_session", active_session)
        self.current_session_id = active_session[0]

        if self.initial_session_id != self.current_session_id:
            # Do not affect the session of another user
            logger.info(
                "Session changed from %s to %s, suspending",
                self.initial_session_id,
                self.current_session_id,
            )
            self.suspension_state = self.daemon.is_suspended()
            self.daemon.set_suspended(True)
        else:
            # restore
            logger.info(
                "Session restored from %s to %s, was suspended: %s",
                self.initial_session_id,
                self.current_session_id,
                self.suspension_state,
            )
            self.daemon.set_suspended(self.suspension_state)

    def _on_properties_changed(self, interface, changed: dict, _) -> None:
        # TODO verify types
        print("### interface", interface)
        print("### changed", changed)
        if interface == self.seat_interface and "ActiveSession" in changed:
            self._handle_session_change(changed["ActiveSession"])
