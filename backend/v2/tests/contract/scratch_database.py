"""Throwaway databases on a real ``mongod`` that never outlive the test run.

Teardown alone is not enough: pytest-timeout's ``thread`` method ends the
process with ``os._exit`` and a killed run gets no teardown either. Each
database is therefore dropped by a small child process that waits for its stdin
to close, which happens however the test process ends.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError

_REAPER = """
import json, sys, time
from pymongo import MongoClient

url, name = json.loads(sys.stdin.readline())
clean = sys.stdin.readline() == "clean\\n"
client = MongoClient(url, serverSelectionTimeoutMS=30_000)
client.drop_database(name)
# A killed run can leave one command in flight that recreates the database.
while not clean:
    time.sleep(1)
    if name not in client.list_database_names():
        break
    client.drop_database(name)
"""


def real_mongo_url() -> str:
    return (
        os.environ.get("V2_MONGO_URL") or os.environ.get("MONGO_URL") or "mongodb://127.0.0.1:27017"
    )


def skip_without_mongod(url: str) -> None:
    # A loaded mongod (xdist workers replaying migrations) can miss a 1.5s ping.
    client: MongoClient[Any] = MongoClient(url, serverSelectionTimeoutMS=10_000)
    try:
        client.admin.command("ping")
    except PyMongoError as exc:
        pytest.skip(f"no reachable mongod at {url}: {exc}")
    finally:
        client.close()


@contextmanager
def scratch_database(url: str, kind: str) -> Iterator[str]:
    """Yield a unique database name, dropped when the block or the process ends."""
    name = f"zz_{kind}_{uuid.uuid4().hex[:12]}"
    # Own session, so Ctrl-C or a killed process group does not take it down too.
    reaper = subprocess.Popen(
        [sys.executable, "-c", _REAPER], stdin=subprocess.PIPE, text=True, start_new_session=True
    )
    assert reaper.stdin is not None
    # Through stdin, not argv: the URL may hold credentials.
    reaper.stdin.write(json.dumps([url, name]) + "\n")
    reaper.stdin.flush()
    try:
        yield name
    finally:
        reaper.stdin.write("clean\n")
        reaper.stdin.close()
        if reaper.wait() != 0:
            raise RuntimeError(f"could not drop scratch database {name}")
