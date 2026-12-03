"""Every test run is offline.

TTW_OFFLINE=1 is set before anything is collected. Tests answer from in-memory route
tables and fake engines, which the switch leaves alone; code that reaches for the real
network by mistake raises ttw_core.offline.Offline in the test instead of reaching a
site. Loopback stays allowed for the opt-in live browser test.
"""

import os


def pytest_configure(config):
    os.environ["TTW_OFFLINE"] = "1"
