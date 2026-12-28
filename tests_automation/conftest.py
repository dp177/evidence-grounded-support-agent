import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pgserver  # noqa: E402

from automation.db import apply_schema, connect  # noqa: E402


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    data = tmp_path_factory.mktemp("pgdata")
    srv = pgserver.get_server(data)
    yield srv


@pytest.fixture(scope="session")
def dsn(server):
    return server.get_uri()


@pytest.fixture()
def conn(dsn):
    c = connect(dsn)
    apply_schema(c)
    from automation.db import truncate_all
    truncate_all(c)
    yield c
    c.close()
