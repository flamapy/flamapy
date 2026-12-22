"""Whatever a user passes to an operation, the error is a FlamaException that says what is
wrong, not a TypeError from inside a solver."""
import subprocess

import pytest

from flamapy.core.exceptions import (
    ElementNotFound,
    FlamaException,
    InputFileNotFound,
    InvalidInput,
    OperationNotFound,
)
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

VALID_MODEL = "./resources/models/simple/valid_model.uvl"


@pytest.fixture(name='fm', scope='module')
def _fm():
    return FLAMAFeatureModel(VALID_MODEL)


@pytest.mark.parametrize('operation,kwargs', [
    ('sampling', {'size': 'many'}),
    ('sampling', {'size': None}),
    ('sampling', {'size': 'many', 'backend': 'sat'}),
    ('configurations_with_n_features', {'n': '3'}),
    ('attribute_optimization', {'objectives': 3}),
    ('attribute_optimization', {'objectives': None}),
    ('coverage', {'configurations': 3}),
    ('coverage', {'configurations': [], 't': 0}),
    ('sample_reduction', {'configurations': None}),
    ('covering_array', {'t': 0}),
    ('t_wise_sampling', {'t': -1}),
    ('explain_dead_feature', {'feature_name': 3}),
    ('feature_bounds', {'variable_name': None}),
    ('generate_random_attribute', {'name': 3}),
    ('commonality', {'configuration_path': 3}),
])
def test_a_wrong_input_raises_invalid_input(fm, operation, kwargs):
    with pytest.raises(InvalidInput):
        getattr(fm, operation)(**kwargs)


def test_a_wrong_input_of_a_job_or_a_producer(fm):
    with pytest.raises(InvalidInput):
        fm.run_async('sampling', size='many')
    with pytest.raises(InvalidInput):
        FLAMAFeatureModel.generate_random_feature_model(num_features='ten')


@pytest.mark.parametrize('operation', ['conflict', 'diagnosis'])
def test_an_unknown_feature_in_a_configuration(fm, operation):
    with pytest.raises(ElementNotFound, match="'Nope' is not in the model"):
        getattr(fm, operation)({'Nope': True})


def test_missing_files(fm):
    with pytest.raises(InputFileNotFound):
        FLAMAFeatureModel('nope.uvl')
    with pytest.raises(FlamaException):
        fm.commonality('nope.csvconf')


def test_a_model_with_one_feature_has_no_branches(tmp_path):
    path = tmp_path / 'one.uvl'
    path.write_text('features\n    R\n', encoding='utf-8')
    assert FLAMAFeatureModel(str(path)).average_branching_factor().value == 0


def test_the_cli_fails_when_the_file_is_missing():
    done = subprocess.run(['flamapy', 'satisfiable', 'nope.uvl'],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 1
    assert done.stdout == ''
    assert "There is no file 'nope.uvl'" in done.stderr


def test_a_backend_without_the_operation_names_the_ones_that_have_it(fm):
    with pytest.raises(OperationNotFound, match="'bdd' plugin does not have .* pysat"):
        fm.atomic_sets(backend='bdd')
