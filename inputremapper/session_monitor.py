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

import subprocess
from typing import TypedDict

from dasbus.connection import SystemMessageBus
from gi.repository import GLib

from inputremapper.daemon import Daemon
from inputremapper.logging.logger import logger
from inputremapper.logind import LogindUtils


class Changed(TypedDict):
    ActiveSession: GLib.Variant


class SessionMonitor:
    """Part of the daemon controller, also helps to secure the dbus.

    Suspends input-remapper when the session changes. Resumes it when it changes back.
    """

    bus = SystemMessageBus()
    service = "org.freedesktop.login1"
    seat_path = "/org/freedesktop/login1/seat/seat0"
    seat_interface = "org.freedesktop.login1.Seat"
    properties_interface = "org.freedesktop.DBus.Properties"
    seat = None

    # state
    initial_session_uid: str | None = None
    active_session_uid: str | None = None
    was_suspended = False

    def __init__(self, daemon: Daemon) -> None:
        self.daemon = daemon

    def initialize(self) -> None:
        if not LogindUtils.is_installed():
            return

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

        self.active_session_uid = self._get_up_to_date_active_session_uid()

    def reset(self) -> None:
        # Do this when a new (or initial) user takes over input-remapper
        if not LogindUtils.is_installed():
            return

        new_session_uid = self._get_up_to_date_active_session_uid()

        logger.info(
            "Resetting initial session from %s to %s",
            self.initial_session_uid,
            new_session_uid,
        )

        self.initial_session_uid = new_session_uid
        self.active_session_uid = new_session_uid
        # The controller resets suspension to False already
        self.was_suspended = self.daemon.is_suspended()

    def get_uid_of_active_session(self) -> int | None:
        if not LogindUtils.is_installed():
            return None

        return self.active_session_uid

    def _get_uid_from_session_id(self, session_id: str) -> int | None:
        if not LogindUtils.is_installed():
            return None

        try:
            result = subprocess.check_output(
                [
                    "loginctl",
                    "show-session",
                    str(session_id),
                    "--property=User",
                    "--value",
                ],
                stderr=subprocess.DEVNULL,
            ).decode()
            uid = int(result)
            logger.debug(
                "Session %s belongs to user %s",
                session_id,
                uid,
            )
            return uid
        except subprocess.CalledProcessError as e:
            # session-id does not exist
            logger.error(
                "Does the session %s not exist? %s",
                session_id,
                str(e),
            )
            return None

    def _set_current_session_uid(self, new_session_uid: int | None) -> None:
        is_user_change = new_session_uid != self.active_session_uid
        is_return_to_initial_user = new_session_uid == self.initial_session_uid
        was_initial_session = self.initial_session_uid == self.active_session_uid
        previous_session_uid = self.active_session_uid
        self.active_session_uid = new_session_uid

        if not is_user_change:
            logger.debug("Handler called, but session user didn't change")
            return

        if self.initial_session_uid is None:
            logger.debug("Handler called, but no initial session user is set")
            return

        if not is_return_to_initial_user and not was_initial_session:
            # It is already suspended. Don't overwrite the was_suspended state,
            # which would be always True then.
            logger.info(
                "Session user changed from %s to %s",
                previous_session_uid,
                new_session_uid,
            )
            return

        if not is_return_to_initial_user:
            # Do not affect the session of another user
            logger.info(
                "Session user changed from %s to %s, suspending",
                previous_session_uid,
                new_session_uid,
            )
            self.was_suspended = self.daemon.is_suspended()
            self.daemon.set_suspended(True)
            return

        if is_return_to_initial_user:
            # restore
            logger.info(
                "Session user restored from %s to %s, was suspended: %s",
                previous_session_uid,
                new_session_uid,
                self.was_suspended,
            )
            self.daemon.set_suspended(self.was_suspended)
            return

    def _on_properties_changed(self, interface: str, changed: Changed, _) -> None:
        # Event based
        if interface == self.seat_interface and "ActiveSession" in changed:
            # the active session might be ""
            session_id = str(changed["ActiveSession"][0])
            uid = None
            if session_id != "":
                uid = self._get_uid_from_session_id(session_id)

            self._set_current_session_uid(uid)

    def _get_up_to_date_active_session_uid(self) -> str | None:
        # Polling. Make a dbus request
        assert self.seat is not None

        active_session = str(self.seat.ActiveSession[0])

        if active_session == "":
            return None

        return self._get_uid_from_session_id(active_session)
