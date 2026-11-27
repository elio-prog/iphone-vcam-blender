# SPDX-License-Identifier: GPL-3.0-or-later
"""Single overwritable slot: the newest value wins, nothing ever queues up."""

import threading


class LatestSlot:
    def __init__(self):
        self._lock = threading.Lock()
        self._value = None
        self._full = False
        self.overwritten = 0  # values replaced before anyone took them

    def put(self, value):
        with self._lock:
            if self._full:
                self.overwritten += 1
            self._value, self._full = value, True

    def take(self):
        """Return the newest value and empty the slot (None if empty)."""
        with self._lock:
            value, self._value, self._full = self._value, None, False
            return value

    def peek(self):
        with self._lock:
            return self._value
