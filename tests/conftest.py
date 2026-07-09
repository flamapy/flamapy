import pytest


@pytest.fixture(autouse=True)
def _isolated_artifact_cache(tmp_path, monkeypatch):
    # The artifact cache is on by default since 3.0; keep tests hermetic (never touch
    # the user's ~/.flamapy/cache, never share artifacts between tests).
    monkeypatch.setenv('FLAMAPY_CACHE_DIR', str(tmp_path / 'flamapy-cache'))
