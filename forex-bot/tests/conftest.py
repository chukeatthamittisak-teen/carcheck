import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def cfg():
    return tomllib.loads((ROOT / "config.toml").read_text("utf-8"))
