"""
Unit test suite for Shepherd.
"""

from shepherd.clients.herdr import HerdrClient


async def _no_herdr(self, *args, **kwargs):
    return 1, "", "herdr is not available in tests"


# Tests never reach the real Herdr: a test that needs its CLI mocks `_run_cli` itself.
# The real one stays available to the tests of the CLI runner.
HerdrClient.real_run_cli = HerdrClient._run_cli
HerdrClient._run_cli = _no_herdr
