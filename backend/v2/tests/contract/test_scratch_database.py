"""A test database must not survive its test run, however the run ends."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from typing import Any

import pytest
from pymongo import MongoClient

from backend.v2.tests.contract.scratch_database import (
    real_mongo_url,
    scratch_database,
    skip_without_mongod,
)

_CHILD = """
import os, sys, time
from pymongo import MongoClient
from backend.v2.tests.contract.scratch_database import real_mongo_url, scratch_database

with scratch_database(real_mongo_url(), "reaper_probe") as name:
    MongoClient(real_mongo_url())[name]["rows"].insert_one({})
    print(name, flush=True)
    if sys.argv[1] == "exit":
        os._exit(1)  # what pytest-timeout's thread method does
    time.sleep(60)
"""


@pytest.fixture
def client() -> Any:
    skip_without_mongod(real_mongo_url())
    with MongoClient(real_mongo_url()) as mongo:
        yield mongo


@pytest.mark.parametrize("ending", ["exit", "kill"])
def test_dropped_when_the_process_dies_without_teardown(client: Any, ending: str) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, ending],
        stdout=subprocess.PIPE,
        text=True,
        env=_child_env(),
    )
    assert child.stdout is not None
    name = child.stdout.readline().strip()
    assert name.startswith("zz_reaper_probe_")
    if ending == "kill":
        child.send_signal(signal.SIGKILL)
    child.wait()

    deadline = time.monotonic() + 30
    while name in client.list_database_names():
        assert time.monotonic() < deadline, f"{name} was left behind"
        time.sleep(0.2)


def test_dropped_when_setup_raises(client: Any) -> None:
    with (
        pytest.raises(ValueError, match="setup failed"),
        scratch_database(real_mongo_url(), "reaper_probe") as name,
    ):
        client[name]["rows"].insert_one({})
        raise ValueError("setup failed")
    assert name not in client.list_database_names()


def _child_env() -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
