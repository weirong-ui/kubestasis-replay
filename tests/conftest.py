import pytest

from replay.ingest import load_cases


@pytest.fixture
def cases():
    return {v["id"]: v for v in load_cases()}
