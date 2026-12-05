import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Tests run in a frozen SYNTHETIC world (fixed product ids, poisoned listings, seed), independent of the
# real catalog snapshots the demo uses. Set before any settings are read.
os.environ["CATALOG_DIR"] = str(ROOT / "tests" / "fixtures" / "catalogs")
os.environ["SEED_FILE"] = str(ROOT / "tests" / "fixtures" / "orgs.yaml")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_demo_clock():
    """Tests pin/shift the shared demo clock; never let that leak into the next test."""
    yield
    from common import clock
    clock.reset()
