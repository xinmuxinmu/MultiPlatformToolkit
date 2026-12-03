"""File operations resilient to brief Windows sharing locks."""
from __future__ import annotations

import os
import time


def replace_file(source, destination) -> None:
    """Replace atomically, retrying briefly when Windows has the file open.

    Never delete the destination to work around a sharing lock: a failed save
    must leave the previous account data available. Other errors propagate.
    """
    delays = (0.025, 0.05, 0.1, 0.2)
    for attempt in range(len(delays) + 1):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in {5, 32, 33} or attempt == len(delays):
                raise
            time.sleep(delays[attempt])
