"""When the backend that the planner chose fails, the next exact one runs, and the result says so."""
import os
import signal
import time

import pytest

from flamapy.core import isolation
from flamapy.core.exceptions import (
    FlamaException,
    NoCompatibleBackendError,
    OperationCrashed,
    OperationTimeout,
)
from flamapy.interfaces.python import flamapy_feature_model as facade
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

VALID_MODEL = './resources/models/simple/valid_model.uvl'

# These tests break a backend by patching it here, and only a forked process sees the patch.
patched_child = pytest.mark.skipif(
    not isolation.shares_memory(), reason='the process of the limits does not see the patches')
LIMITS = [{}, pytest.param({'timeout': 60}, marks=patched_child)]


@pytest.fixture(name='fm')
def _fm():
    return FLAMAFeatureModel(VALID_MODEL)


def _break_building(monkeypatch, *extensions, error=FlamaException):
    original = FLAMAFeatureModel._transformed

    def transformed(self, source, extension, *args):
        if extension in extensions:
            raise error(f'{extension} is too large')
        return original(self, source, extension, *args)
    monkeypatch.setattr(FLAMAFeatureModel, '_transformed', transformed)


def _break_running(monkeypatch, extension, what):
    original = facade.run_and_wrap

    def run(operation, model, **kwargs):
        if model.get_extension() == extension:
            what()
        return original(operation, model, **kwargs)
    monkeypatch.setattr(facade, 'run_and_wrap', run)


@pytest.mark.parametrize('limits', LIMITS)
@pytest.mark.parametrize('error', [FlamaException, MemoryError])
def test_the_next_backend_when_the_model_cannot_be_built(fm, monkeypatch, limits, error):
    planned = fm.plan('configurations_number')
    _break_building(monkeypatch, planned.target_extension, error=error)
    result = fm.configurations_number(**limits)
    assert result.value == 816 and result.exact
    assert result.plugin == planned.alternatives[0]
    assert (f'chosen after {planned.plugin_name}: its model could not be built' in result.planner)
    assert f'{planned.target_extension} is too large' in result.planner


def test_the_first_error_when_no_backend_works(fm, monkeypatch):
    planned = fm.plan('configurations_number')
    _break_building(monkeypatch, 'bdd', 'sharpsat', 'sdd', 'dnnf', 'pysat', 'z3')
    with pytest.raises(FlamaException, match=f'{planned.target_extension} is too large'):
        fm.configurations_number()


@pytest.mark.parametrize('limits', LIMITS)
def test_a_named_backend_has_no_replacement(fm, monkeypatch, limits):
    _break_building(monkeypatch, 'bdd')
    with pytest.raises(FlamaException, match='bdd is too large'):
        fm.configurations_number(backend='bdd', **limits)


@patched_child
def test_the_next_backend_when_the_solver_crashes(fm, monkeypatch):
    planned = fm.plan('configurations_number')
    _break_running(monkeypatch, planned.target_extension,
                   lambda: os.kill(os.getpid(), signal.SIGKILL))
    result = fm.configurations_number(timeout=60)
    assert result.value == 816 and result.plugin == planned.alternatives[0]
    assert 'SIGKILL' in result.planner
    with pytest.raises(OperationCrashed):
        fm.configurations_number(timeout=60, backend=planned.target_extension)


@patched_child
def test_the_next_backend_when_half_of_the_time_has_passed(fm, monkeypatch):
    planned = fm.plan('configurations_number')
    _break_running(monkeypatch, planned.target_extension, lambda: time.sleep(60))
    result = fm.configurations_number(timeout=2)
    assert result.value == 816 and result.plugin == planned.alternatives[0]
    assert f'chosen after {planned.plugin_name}: no result after 1.0 s' in result.planner
    with pytest.raises(OperationTimeout):
        fm.configurations_number(timeout=0.5, backend=planned.target_extension)


def test_a_model_no_backend_supports_is_still_refused(tmp_path):
    path = tmp_path / 'arithmetic.uvl'
    path.write_text('features\n    A {n 1}\nconstraints\n    A.n < 7\n')
    fm = FLAMAFeatureModel(str(path))
    for limits in ({}, {'timeout': 60}):
        with pytest.raises(NoCompatibleBackendError, match='No installed backend'):
            fm.sampling(2, **limits)
