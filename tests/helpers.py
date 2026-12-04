"""Shared test helpers."""

import importlib
from unittest import mock

# The modules ShepherdCoordinator is made of. A name a test replaces is replaced in all of them.
COORDINATOR_PARTS = [
    importlib.import_module(f"shepherd.{name}")
    for name in ("coordinator", "constants", "sync_groups", "sync_history", "inbound", "dialog_flow", "turns")
]


class patch_coordinator:
    """Like mock.patch.object on the coordinator, for every module that uses the name."""

    def __init__(self, name: str, value):
        targets = [m for m in COORDINATOR_PARTS if hasattr(m, name)]
        if not targets:
            raise AttributeError(f"no coordinator module has {name!r}")
        self._patchers = [mock.patch.object(m, name, value) for m in targets]

    def start(self):
        for p in self._patchers:
            p.start()
        return self

    def stop(self):
        for p in reversed(self._patchers):
            p.stop()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
