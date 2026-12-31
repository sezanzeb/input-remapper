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


"""Starts injecting keycodes based on the configuration.

https://github.com/dasbus-project/dasbus/tree/master/examples/03_helloworld
"""

import os
import signal
import stat
import subprocess
import sys
import time
from typing import Protocol, TypedDict

import gi
from dasbus.connection import SystemMessageBus
from dasbus.error import DBusError
from dasbus.identifier import DBusServiceIdentifier
from dasbus.loop import EventLoop
from dasbus.server.interface import accepts_additional_arguments, dbus_signal
from dasbus.signal import Signal
from gi.repository import GLib

from inputremapper.configs.paths import PathUtils
from inputremapper.daemon import Daemon
from inputremapper.injection.injector import InjectorState
from inputremapper.logging.logger import logger
from inputremapper.session_monitor import SessionMonitor
from inputremapper.user import UserUtils

gi.require_version("GLib", "2.0")


SYSTEM_BUS = SystemMessageBus()

DAEMON = DBusServiceIdentifier(
    namespace=("inputremapper", "Control"),
    message_bus=SYSTEM_BUS,
)

# timeout in milliseconds
BUS_TIMEOUT = 10000


PERMISSION_DENIED = "Permission denied"


class CallInfo(TypedDict):
    sender: str


class DaemonProxy(Protocol):  # pragma: no cover
    """The interface provided over the dbus."""

    def stop_injecting(self, group_key: str) -> None: ...

    def get_state(self, group_key: str) -> InjectorState: ...

    def start_injecting(self, group_key: str, preset: str) -> bool: ...

    def get_active_preset(self, group_key: str) -> str: ...

    def stop_all(self) -> None: ...

    def set_suspended(self, suspended: bool) -> None: ...

    def is_suspended(self) -> bool: ...

    suspended_changed: Signal

    groups_changed: Signal

    state_changed: Signal

    def set_config_dir(self, config_dir: str) -> None: ...

    def get_groups(self) -> str: ...

    def autoload(self) -> None: ...

    def autoload_single(self, group_key: str) -> None: ...

    def hello(self, out: str) -> str: ...

    def quit(self) -> None: ...


class DaemonController:
    """Starts injecting keycodes based on the configuration.

    Can be talked to either over dbus or by instantiating it.

    The Daemon may not have any knowledge about the logged in user, so it
    can't read any config files. It has to be told what to do and will
    continue to do so afterwards, but it can't decide to start injecting
    on its own.
    """

    # https://dbus.freedesktop.org/doc/dbus-specification.html#type-system
    __dbus_xml__ = f"""
        <node>
            <interface name='{DAEMON.interface_name}'>
                <method name='stop_injecting'>
                    <arg type='s' name='group_key' direction='in'/>
                </method>
                <method name='get_state'>
                    <arg type='s' name='group_key' direction='in'/>
                    <arg type='s' name='response' direction='out'/>
                </method>
                <method name='start_injecting'>
                    <arg type='s' name='group_key' direction='in'/>
                    <arg type='s' name='preset' direction='in'/>
                    <arg type='b' name='response' direction='out'/>
                </method>
                <method name='stop_all'>
                </method>
                <method name='set_suspended'>
                    <arg type='b' name='suspended' direction='in'/>
                </method>
                <method name='is_suspended'>
                    <arg type='b' name='response' direction='out'/>
                </method>
                <signal name='suspended_changed'>
                    <arg type='b' name='suspended'/>
                </signal>
                <signal name='groups_changed'>
                    <arg type='s' name='groups'/>
                </signal>
                <signal name='state_changed'>
                    <arg type='s' name='group_key'/>
                </signal>
                <method name='get_active_preset'>
                    <arg type='s' name='group_key' direction='in'/>
                    <arg type='s' name='response' direction='out'/>
                </method>
                <method name='set_config_dir'>
                    <arg type='s' name='config_dir' direction='in'/>
                </method>
                <method name='get_groups'>
                    <arg type='s' name='response' direction='out'/>
                </method>
                <method name='autoload'>
                </method>
                <method name='autoload_single'>
                    <arg type='s' name='group_key' direction='in'/>
                </method>
                <method name='hello'>
                    <arg type='s' name='out' direction='in'/>
                    <arg type='s' name='response' direction='out'/>
                </method>
                <method name='quit'>
                </method>
            </interface>
        </node>
    """

    suspended_changed = dbus_signal()

    groups_changed = dbus_signal()

    state_changed = dbus_signal()

    def __init__(
        self,
        daemon: Daemon,
        session_monitor: SessionMonitor,
    ) -> None:
        self.daemon = daemon
        self.daemon.set_dbus_signals(
            self.suspended_changed,
            self.groups_changed,
            self.state_changed,
        )
        self.session_monitor = session_monitor

    @classmethod
    def connect(cls, fallback: bool = True) -> DaemonProxy | None:
        """Get a proxy to start and stop injecting keystrokes.

        Parameters
        ----------
        fallback
            If true, starts the daemon via pkexec if it cannot connect.
        """
        try:
            proxy = DAEMON.get_proxy()
            # Calling proxy.Introspect to check if the proxy is running
            # https://dbus.freedesktop.org/doc/dbus-tutorial.html#introspection
            proxy.Introspect(timeout=BUS_TIMEOUT)
            logger.info("Connected to the service")
        except (DBusError, GLib.Error) as error:
            # GLib.Error is raised by dasbus/Gio when the system bus is not
            # available at all, for example when udev runs the autoload command
            # during coldplug before dbus.socket exists.
            message = "Service not running, or system bus not available? %s"
            if not fallback:
                logger.error(message, error)
                return None

            # The retries below only log at debug level, so make the reason for
            # the fallback visible at the default log level.
            logger.warning(message, error)
            logger.info("Starting the service")
            # Blocks until pkexec is done asking for the password.
            # Runs via input-remapper-control so that auth_admin_keep works
            # for all pkexec calls of the gui
            debug = " -d" if logger.is_debug() else ""
            cmd = f"pkexec input-remapper-control --command start-daemon {debug}"

            # using pkexec will also cause the service to continue running in
            # the background after the gui has been closed, which will keep
            # the injections ongoing

            logger.debug("Running `%s`", cmd)
            os.system(cmd)
            time.sleep(0.2)

            # try a few times if the service was just started
            for attempt in range(3):
                try:
                    proxy = DAEMON.get_proxy()
                    proxy.Introspect(timeout=BUS_TIMEOUT)
                    break
                except (DBusError, GLib.Error) as error:
                    logger.debug("Attempt %d to reach the service failed:", attempt + 1)
                    logger.debug('"%s"', error)
                time.sleep(0.2)
            else:
                logger.error("Failed to connect to the service")
                sys.exit(8)

        if UserUtils.user != "root":
            config_path = PathUtils.get_config_path()
            logger.debug('Telling service about "%s"', config_path)
            try:
                proxy.set_config_dir(config_path, timeout=2000)
            except DBusError as e:
                if PERMISSION_DENIED in str(e):
                    logger.error("Failed to set config: %s", str(e))
                    # The commands users can call don't all require a config dir or
                    # special permissions. Stopping input-remapper to regain control
                    # is always allowed.
                else:
                    raise

        return proxy

    def publish(self, timeout: float = 2.0) -> None:
        """Make the dbus interface available."""
        SYSTEM_BUS.publish_object(DAEMON.object_path, self)

        deadline = time.monotonic() + timeout
        while True:
            try:
                SYSTEM_BUS.register_service(DAEMON.service_name)
                return
            except ConnectionError as error:
                if time.monotonic() >= deadline:
                    SYSTEM_BUS.unpublish_object(DAEMON.object_path)
                    logger.error("Is the service already running? (%s)", str(error))
                    sys.exit(9)
                time.sleep(0.05)

    def _disconnect_bus(self) -> None:
        try:
            SYSTEM_BUS.disconnect()
        except (DBusError, GLib.Error):
            pass

    def run(self) -> None:
        """Start the daemons loop. Blocks until the daemon stops."""
        self.session_monitor.initialize()

        loop = EventLoop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, loop.quit)
        logger.debug("Running daemon")
        try:
            loop.run()
        finally:
            self._disconnect_bus()

    def stop_injecting(self, group_key: str) -> None:
        # Any user is allowed to stop it, if a previous user has a preset still running.
        self.daemon.stop_injecting(group_key)

    @accepts_additional_arguments
    def get_state(self, group_key: str, *, call_info: CallInfo) -> InjectorState:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        return self.daemon.get_state(group_key)

    @accepts_additional_arguments
    def start_injecting(
        self, group_key: str, preset_name: str, *, call_info: CallInfo
    ) -> bool:
        self._assert_path_ownership(self.daemon.config_dir, call_info)

        # If the current config owner has a shell open, but a different session with
        # a different user is currently active, reject the config owner and protect
        # the active session.
        # If input-remapper-service has been idle, and then someone claims it and
        # starts doing stuff, while another session is active, it would not be
        # suspended. Therefore, add this check
        self._assert_current_session_belongs_to_caller(call_info)

        return self.daemon.start_injecting(group_key, preset_name)

    def stop_all(self) -> None:
        """Stop all injections."""
        # Any user is allowed to stop it, if a previous user has a preset still running.
        self.daemon.stop_all()

    @accepts_additional_arguments
    def set_suspended(self, suspended: bool, *, call_info: CallInfo) -> None:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        # Apart from the reasoning in start_injecting, definitely do not allow users to
        # resume input-remapper, while some other session is active.
        self._assert_current_session_belongs_to_caller(call_info)
        self.daemon.set_suspended(suspended)

    @accepts_additional_arguments
    def is_suspended(self, *, call_info: CallInfo) -> bool:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        return self.daemon.is_suspended()

    @accepts_additional_arguments
    def get_active_preset(self, group_key: str, *, call_info: CallInfo) -> str:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        return self.daemon.get_active_preset(group_key)

    @accepts_additional_arguments
    def set_config_dir(self, config_dir: str, *, call_info: CallInfo) -> None:
        """All future operations will use this config dir.

        Existing injections (possibly of the previous user) will be kept alive, call
        stop_all to stop them.

        Parameters
        ----------
        config_dir
            This path contains config.json, xmodmap.json and the presets directory
        """
        previous_config_dir = self.daemon.config_dir
        if config_dir == previous_config_dir:
            logger.debug('Redundant request to set the config to "%s"', config_dir)
            return

        # Check the caller is a user, and logged in
        self._assert_is_logged_in_user(call_info)

        # Don't allow someone to screw up another users session
        self._assert_current_session_belongs_to_caller(call_info)

        # Check the caller owns the config. Don't allow any arbitrary user to make
        # input-remapper read the contents of other users files
        self._assert_path_ownership(config_dir, call_info)

        # Check if the config is secure
        self._assert_config_dir_secure(config_dir, call_info)

        # Protect active users
        # Require permission to unload the previous config. This breaks autoload for
        # the second user who logs in, though. If this permission is not checked, all
        # the other permission checks that rely on the ownership of the config file
        # could easily be circumvented.
        if self._is_config_owner_logged_in(previous_config_dir):
            logger.error("Current config owner is logged in")
            # If the owner of the current config_dir is still logged in, only the owner
            # may change the config_dir.
            # If they are logged out, this condition allows the next user who logs in
            # to automatically load their own presets without premission problems.
            self._assert_path_ownership(previous_config_dir, call_info)

        # All permission checks passed
        self.daemon.set_config_dir(config_dir)

        if previous_config_dir is None or os.stat(
            previous_config_dir
        ).st_uid != self._get_caller_uid(call_info):
            # user changed
            self.daemon.stop_all()
            self.daemon.set_suspended(False)
            self.session_monitor.reset(call_info)

    def get_groups(self) -> str:
        return self.daemon.get_groups()

    @accepts_additional_arguments
    def autoload(self, *, call_info: CallInfo) -> None:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        self._assert_current_session_belongs_to_caller(call_info)
        self.daemon.autoload()

    @accepts_additional_arguments
    def autoload_single(self, group_key: str, *, call_info: CallInfo) -> None:
        self._assert_path_ownership(self.daemon.config_dir, call_info)
        self._assert_current_session_belongs_to_caller(call_info)
        self.daemon.autoload_single(group_key)

    def hello(self, out: str) -> str:
        # Command for smoke testing, no permissions required
        return self.daemon.hello(out)

    def quit(self) -> None:
        # Any user is allowed to stop it, if a previous user has a preset still running.
        # Since the service requires elevated privileges to work, this is not a security
        # risk. A new input-remapper-service can be told about an arbitrary malicious
        # config_dir, but it wouldn't be able to do anything without being in the
        # input group or without being started using root privileges.
        self.daemon.quit()

    def _assert_path_ownership(self, path: str | None, call_info) -> None:
        """Check that the requesting user owns the path."""
        # I always pass call_info as argument instead of any uids, even if it causes
        # it to redundantly resolve the same user multiple times, to avoid mixing up
        # file-owner uids and caller uids.

        if path == None:
            # No config dir set, first come first serve
            return

        try:
            config_owner_uid = os.stat(path).st_uid
        except FileNotFoundError:
            logger.debug('Config file "%s" not found', path)
            return

        try:
            self._assert_permission(config_owner_uid, call_info)
        except PermissionError:
            logger.error('Permission denied for "%s"', path)
            raise

    def _assert_permission(self, resource_owner_uid: int, call_info: CallInfo) -> None:
        """Check the requesting user against an arbitrary uid."""
        caller_uid = self._get_caller_uid(call_info)

        if caller_uid == 0:
            # Root can do anything
            return

        if caller_uid != resource_owner_uid:
            logger.error("Permission denied: %d != %d", caller_uid, resource_owner_uid)
            raise PermissionError(PERMISSION_DENIED)

    def _assert_config_dir_secure(self, directory: str, call_info: CallInfo) -> None:
        """Make sure the complete directory and its files are not publicly writable."""
        # To avoid a malicious user overwriting macros
        if not os.path.exists(directory):
            # Can't test the security of a directory that doesn't exist. Someone could
            # create a directory there with malicious macros.
            logger.error('Permission denied: "%s" does not exist', directory)
            raise PermissionError(f"{PERMISSION_DENIED}, {directory} does not exist")

        for root, dirnames, filenames in os.walk(directory):
            self._assert_path_is_not_a_symlink(root)
            self._assert_path_secure(root)
            self._assert_path_ownership(root, call_info)

            for name in filenames + dirnames:
                path = os.path.join(root, name)
                self._assert_path_is_not_a_symlink(path)
                self._assert_path_secure(path)
                self._assert_path_ownership(path, call_info)

    def _assert_path_secure(self, path: str) -> None:
        """Make sure this path can only be written to by the owner, group or root."""
        mode = os.stat(path).st_mode
        writable_by_anyone = bool(mode & stat.S_IWOTH)
        if writable_by_anyone:
            logger.error('Permission denied: "%s" is writable by others', path)
            raise PermissionError(
                f"{PERMISSION_DENIED}, {path} should not be writable by others"
            )

    def _assert_path_is_not_a_symlink(self, path: str) -> None:
        if os.path.islink(path):
            logger.error('Permission denied: "%s" is a symlink', path)
            raise PermissionError(f'{PERMISSION_DENIED}: "{path}" is a symlink')

    def _get_caller_uid(self, call_info: CallInfo) -> int:
        sender = call_info["sender"]
        return SYSTEM_BUS.proxy.GetConnectionUnixUser(sender)

    def _assert_is_logged_in_user(self, call_info: CallInfo) -> None:
        uid = self._get_caller_uid(call_info)
        try:
            if not self._is_logged_in_user(uid):
                logger.error(
                    "Permission denied: communication attempt by non-user %s",
                    str(uid),
                )
                raise PermissionError(PERMISSION_DENIED)
        except FileNotFoundError:
            logger.error("Could not check if user %d is logged in", uid)

    def _is_config_owner_logged_in(self, path: str | None) -> bool:
        """Check if the user who owns the config is still logged in."""
        if path is None:
            return False

        try:
            uid = os.stat(path).st_uid
        except FileNotFoundError:
            logger.error('Config "%s" not found', path)
            return False

        try:
            return self._is_logged_in_user(uid)
        except FileNotFoundError:
            logger.error("Could not check if user %d is logged in", uid)
            # Assume the current config owner is still doing stuff, and prevent someone
            # from loading a different one
            return True

    def _is_logged_in_user(self, uid: int) -> bool:
        """This raises FileNotFoundError on non-logind systems!

        This should fail for system users (like "syslog") and for users who are not
        logged in.
        """
        if uid == 0:
            # root always
            return True

        result = subprocess.run(
            ["loginctl", "user-status", str(uid)],
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            check=False,
        )
        return result.returncode == 0

    def _assert_current_session_belongs_to_caller(self, call_info: CallInfo) -> None:
        session_uid = self.session_monitor.get_uid_of_current_session()
        if session_uid is None:
            # Cannot verify, don't break
            return

        self._assert_permission(session_uid, call_info)
