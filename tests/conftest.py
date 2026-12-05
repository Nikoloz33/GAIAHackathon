import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_demo_clock():
    """Tests pin/shift the shared demo clock; never let that leak into the next test."""
    yield
    from common import clock
    clock.reset()
