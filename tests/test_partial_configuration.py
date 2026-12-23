"""partial_configuration_path of configurations, configurations_number and sampling."""
import subprocess
import sys

import pytest

from flamapy.core.exceptions import FlamaException, InvalidInput, NoCompatibleBackendError
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel
from flamapy.metamodels.configuration_metamodel.models import Configuration
from flamapy.metamodels.pysat_metamodel.operations import PySATConfigurationsNumber

BACKENDS = [None, 'sat', 'bdd', 'z3']
ALL = [['A', 'B', 'C', 'Root'], ['A', 'B', 'Root'], ['B', 'C', 'Root'], ['C', 'Root']]


@pytest.fixture
def path(tmp_path):
    model = tmp_path / 'model.uvl'
    model.write_text('features\n    Root\n        optional\n            A\n            B\n'
                     '            C\nconstraints\n    (A & B) | (!A & C)\n', encoding='utf-8')
    return str(model)


@pytest.fixture
def partial_file(tmp_path):
    file = tmp_path / 'partial.csvconf'
    file.write_text('A,False\n', encoding='utf-8')
    return str(file)


def _names(configurations):
    """Backends give configurations or dictionaries, with or without the features left out."""
    elements = [getattr(c, 'elements', c) for c in configurations]
    return sorted(sorted(name for name, value in e.items() if value) for e in elements)


def _full(elements):
    configuration = Configuration(elements)
    configuration.set_full(True)
    return configuration


@pytest.mark.parametrize('backend', BACKENDS)
@pytest.mark.parametrize('partial, expected', [
    (None, ALL), ({}, ALL), ({'A': True}, ALL[:2]), ({'A': False}, ALL[2:]),
    (Configuration({'A': False, 'B': False}), ALL[3:]), ({'A': True, 'B': False}, []),
    (_full({'Root': True, 'C': True}), ALL[3:]), (_full({'Root': True, 'A': True}), [])])
def test_the_three_operations(path, backend, partial, expected):
    fm = FLAMAFeatureModel(path)
    given = {'backend': backend, 'partial_configuration_path': partial}
    assert _names(fm.configurations(**given).value) == expected
    assert fm.configurations_number(**given).value == len(expected)
    assert _names(fm.iter_configurations(**given)) == expected
    if backend != 'z3':  # it has no sampling
        sample = _names(fm.sampling(20, **given).value)
        assert all(configuration in expected for configuration in sample)
        assert bool(sample) == bool(expected)


@pytest.mark.parametrize('backend', BACKENDS)
def test_a_file(path, partial_file, backend):
    fm = FLAMAFeatureModel(path)
    result = fm.configurations_number(backend, partial_configuration_path=partial_file)
    assert result.value == 2


def test_with_limits_and_async(path, partial_file):
    fm = FLAMAFeatureModel(path)
    given = {'partial_configuration_path': partial_file}
    assert fm.configurations_number(**given, timeout=60).value == 2
    assert fm.run_async('configurations_number', **given).result(timeout=60) == 2


def test_the_backend_is_still_the_first_argument(path):
    assert FLAMAFeatureModel(path).configurations_number('sat').backend == 'pysat'


def test_errors(path):
    fm = FLAMAFeatureModel(path)
    for call in (fm.configurations, fm.configurations_number, fm.iter_configurations):
        with pytest.raises(FlamaException, match='not in the model: Z'):
            result = call(partial_configuration_path={'Z': True})
            next(result)  # iter_configurations fails when it is read
        with pytest.raises(InvalidInput):
            call(partial_configuration_path=3)


def test_a_backend_that_does_not_take_it(path, monkeypatch):
    monkeypatch.delattr(PySATConfigurationsNumber, 'set_partial_configuration')
    fm = FLAMAFeatureModel(path)
    with pytest.raises(NoCompatibleBackendError, match="'sat' backend does not take the input"):
        fm.configurations_number('sat', partial_configuration_path={'A': True})
    assert fm.configurations_number('sat').value == 4
    # the planner does not choose it, even when its model is already built
    chosen = fm.configurations_number(partial_configuration_path={'A': True})
    assert (chosen.value, chosen.backend != 'pysat') == (2, True)


@pytest.mark.parametrize('options', [[], ['--backend', 'sat'], ['--backend', 'bdd']])
def test_cli(path, partial_file, options):
    done = subprocess.run(
        [sys.executable, '-c', 'from flamapy.commands import flamapy_cli; flamapy_cli()',
         'configurations', path, '--partial_configuration_path', partial_file, *options],
        capture_output=True, text=True, check=True)
    assert 'C' in done.stdout
    assert "A" not in done.stdout.replace("'A': False", '')
