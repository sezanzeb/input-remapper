# input-remapper - GUI for device specific keyboard mappings
# Copyright (C) 2027 sezanzeb <kbh6fpwuk@mozmail.com>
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

import shutil

from inputremapper.logging import logger


class LogindUtils:
    _logind_installed = None

    @classmethod
    def is_installed(cls):
        if cls._logind_installed is not None:
            return cls._logind_installed

        cls._logind_installed = shutil.which("loginctl") is not None
        if not cls._logind_installed:
            logger.warning("Logind is not installed. Logind helps with security")

        return cls._logind_installed
