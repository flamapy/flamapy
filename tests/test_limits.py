"""timeout= and memory_limit_mb=: the operation runs in a process that can be stopped."""
import os
import pickle
import subprocess
import threading
import time

import pytest

from flamapy.core import isolation
from flamapy.core.exceptions import (
    BackendBusy,
    FlamaException,
    InvalidInput,
    MemoryLimitExceeded,
    OperationTimeout,
)
from flamapy.interfaces.python import flamapy_feature_model as facade
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

VALID_MODEL = './resources/models/simple/valid_model.uvl'


@pytest.fixture(name='huge')
def _huge(tmp_path):
    """2**40 configurations: listing them does not end."""
    path = tmp_path / 'huge.uvl'
    features = '\n'.join(f'            F{i}' for i in range(40))
    path.write_text(f'features\n    Root\n        optional\n{features}\n')
    return FLAMAFeatureModel(str(path))


def test_the_result_is_the_same_with_a_limit():
    fm = FLAMAFeatureModel(VALID_MODEL)
    for operation, inputs in [('configurations_number', {}), ('core_features', {}),
                              ('commonality', {'configuration_path': {'Cart': True}}),
                              ('variability', {}), ('satisfiable', {'backend': 'sat'})]:
        free = getattr(fm, operation)(**inputs)
        limited = getattr(fm, operation)(**inputs, timeout=60)
        assert limited.value == free.value
        assert (limited.plugin, limited.exact) == (free.plugin, free.exact)
        assert fm.last_result is limited


def test_the_backend_is_free_after_a_timeout(huge):
    start = time.monotonic()
    with pytest.raises(OperationTimeout, match="'configurations' did not finish"):
        huge.configurations(backend='bdd', timeout=0.5)
    assert huge.last_result is None
    assert huge.configurations_number(backend='bdd').value == 2 ** 40
    assert time.monotonic() - start < 10


@pytest.mark.skipif(os.name != 'posix', reason='it is measured with ps or /proc')
def test_the_memory_limit(huge):
    with pytest.raises(MemoryLimitExceeded):
        huge.configurations(backend='bdd', timeout=60, memory_limit_mb=20)


def test_a_limit_must_be_a_positive_number(huge):
    with pytest.raises(InvalidInput):
        huge.satisfiable(timeout=0)


def test_the_warnings_and_the_caveats_come_back(tmp_path):
    path = tmp_path / 'arithmetic.uvl'
    path.write_text('features\n    A\n        mandatory\n            B {Fun 8}\n'
                    'constraints\n    B.Fun < 7\n')
    fm = FLAMAFeatureModel(str(path))
    with pytest.warns(UserWarning, match='the result is not exact') as record:
        result = fm.satisfiable(backend='sat', allow_partial_model=True, timeout=60)
    assert record[0].filename == __file__
    assert result.exact is False and 'partial model' in result.caveats[0]


def test_the_errors_come_back():
    fm = FLAMAFeatureModel(VALID_MODEL)
    with pytest.raises(FlamaException, match='Nope'):
        fm.commonality({'Nope': True}, timeout=60)


def test_a_job_with_a_limit_is_stopped(huge):
    job = huge.run_async('configurations', backend='bdd', timeout=0.5)
    with pytest.raises(OperationTimeout, match='within 0.5 seconds'):
        job.result(timeout=30)
    job = huge.run_async('configurations', backend='bdd', timeout=600)
    with pytest.raises(OperationTimeout):
        job.result(timeout=0.5)  # kills the process
    assert huge.configurations_number(backend='bdd').value == 2 ** 40


def test_a_backend_held_by_an_abandoned_job_fails_at_once(huge, monkeypatch):
    started, finish = threading.Event(), threading.Event()
    original = facade.run_and_wrap

    def stuck(*args, **kwargs):  # an operation inside solver code
        started.set()
        finish.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(facade, 'run_and_wrap', stuck)
    job = huge.run_async('configurations_number', backend='bdd')
    assert started.wait(30)
    monkeypatch.setattr(facade, 'run_and_wrap', original)
    with pytest.raises(OperationTimeout):
        job.result(timeout=0.1)
    start = time.monotonic()
    with pytest.raises(BackendBusy, match='bdd backend is still in use'):
        huge.configurations_number(backend='bdd')
    assert time.monotonic() - start < 5
    assert huge.satisfiable(backend='sat').value is True  # the others are free
    # A call with a limit does not share the lock, nor the solver model in use.
    assert huge.configurations_number(backend='bdd', timeout=60).value == 2 ** 40
    finish.set()
    deadline = time.monotonic() + 10
    while facade._ABANDONED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert huge.configurations_number(backend='bdd').value == 2 ** 40


def test_a_facade_can_be_sent_to_another_process():
    fm = FLAMAFeatureModel(VALID_MODEL)
    fm.configurations_number(backend='bdd')
    assert pickle.loads(pickle.dumps(fm)).configurations_number().value == 816


def test_a_platform_without_fork(monkeypatch):
    monkeypatch.setattr(isolation, '_start_method', lambda: 'spawn')
    fm = FLAMAFeatureModel(VALID_MODEL)
    fm.configurations_number(backend='bdd')  # its model cannot be sent
    assert fm.configurations_number(backend='bdd', timeout=60).value == 816
    with pytest.raises(FlamaException, match='Nope'):
        fm.commonality({'Nope': True}, timeout=60)


@pytest.mark.skipif(os.name != 'posix', reason='it is measured with ps or /proc')
def test_the_cli_takes_a_memory_limit():
    done = subprocess.run(
        ['flamapy', 'satisfiable', VALID_MODEL, '--memory_limit_mb', '4000', '-v'],
        capture_output=True, text=True, check=False)
    assert done.returncode == 0 and done.stdout.strip() == 'True'
    assert 'provenance' in done.stderr
