import gzip
import os
import tempfile
from pathlib import Path

import pytest

# Must be set before app.db is imported: the engine is built at import time.
_tmp = tempfile.mkdtemp(prefix="penny-test-")
os.environ["DATA_DIR"] = _tmp
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["NOTIFY_URLS"] = ""
os.environ["DOMAIN_SPACING_S"] = "0"

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_html(name: str) -> str:
    return gzip.open(FIXTURES / f"{name}.html.gz", "rt").read()


@pytest.fixture(scope="session", autouse=True)
def _schema():
    from app.db import migrate

    migrate()
