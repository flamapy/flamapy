"""The three questions about a result: is the model clear (allow_malformed_model), does the backend
support all of it (allow_partial_model), and is the algorithm exact. ``caveats`` says which failed."""
import json
import subprocess
import sys

import pytest

from flamapy.core.exceptions import FlamaException, MalformedModelError
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

TREE = 'features\n    R\n        optional\n            A {c 1, d 5}\n            B {c 2, d 1}\n'
REPEATED = TREE + '            A\n'
ARITHMETIC = TREE + 'constraints\n    A.c > 0\n'


def _write(tmp_path, text, name='m.uvl'):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def test_an_exact_result_has_no_caveats(tmp_path):
    result = FLAMAFeatureModel(_write(tmp_path, TREE)).satisfiable()
    assert result.exact is True and result.caveats == ()


def test_an_approximate_algorithm_is_a_caveat(tmp_path):
    result = FLAMAFeatureModel(_write(tmp_path, TREE)).sampling(2, backend='sat')
    assert result.exact is False and result.caveats == ('approximate algorithm',)
    assert result.to_dict()['caveats'] == ['approximate algorithm']


def test_all_the_caveats_of_a_result_are_listed(tmp_path):
    path = _write(tmp_path, ARITHMETIC.replace('constraints', '            A\nconstraints'))
    with pytest.warns(UserWarning):
        fm = FLAMAFeatureModel(path, allow_malformed_model=True, allow_partial_model=True)
        result = fm.sampling(1, backend='sat')
    assert result.exact is False
    assert [caveat.split(':')[0] for caveat in result.caveats] == [
        'approximate algorithm', 'malformed model', 'partial model']


def test_a_void_model_is_not_malformed(tmp_path):
    result = FLAMAFeatureModel(_write(tmp_path, TREE + 'constraints\n    !R\n')).satisfiable()
    assert result.value is False and result.exact is True


def test_the_environment_allows_malformed_models(tmp_path, monkeypatch):
    path = _write(tmp_path, REPEATED)
    monkeypatch.setenv('FLAMAPY_ALLOW_MALFORMED_MODEL', '1')
    with pytest.warns(UserWarning, match='Malformed model'):
        FLAMAFeatureModel(path)
    with pytest.raises(MalformedModelError):
        FLAMAFeatureModel(path, allow_malformed_model=False)


def test_models_of_other_formats_are_checked_too(tmp_path):
    feature = {'name': 'R', 'abstract': 'False', 'relations': []}
    child = {'type': 'OPTIONAL', 'children': [dict(feature)]}
    text = json.dumps({'features': {**feature, 'relations': [child]}, 'constraints': []})
    path = _write(tmp_path, text, 'm.json')
    with pytest.raises(MalformedModelError, match="feature 'R' is declared twice"):
        FLAMAFeatureModel(path)


def test_the_old_name_of_allow_partial_model_works_with_a_warning(tmp_path):
    path = _write(tmp_path, ARITHMETIC)
    with pytest.warns(DeprecationWarning, match='allow_partial_model') as record:
        fm = FLAMAFeatureModel(path, allow_approximate=True)
    assert record[0].filename == __file__ and fm.allow_partial_model is True
    with pytest.warns(DeprecationWarning) as record:
        result = FLAMAFeatureModel(path).satisfiable(backend='sat', allow_approximate=True)
    assert record[0].filename == __file__
    assert result.caveats == ("partial model: the 'sat' backend ignored 1 constraint(s)",)
    with pytest.raises(FlamaException, match='old name'):
        fm.satisfiable(allow_approximate=True, allow_partial_model=True)


def test_the_planner_sends_several_objectives_to_a_backend_that_takes_them(tmp_path):
    fm = FLAMAFeatureModel(_write(tmp_path, TREE))
    assert fm.attribute_optimization({'c': 'Maximize'}).backend == 'pysat'
    result = fm.attribute_optimization({'c': 'Maximize', 'd': 'Minimize'})
    assert result.backend == 'z3' and result.value


def test_the_planner_sends_attributes_as_conditions_to_z3(tmp_path):
    text = TREE.replace('d 5', 'fast false') + 'constraints\n    B => A.fast\n    B\n'
    result = FLAMAFeatureModel(_write(tmp_path, text)).satisfiable()
    assert result.backend == 'z3'


@pytest.mark.parametrize('backend', ['sat', 'bdd', 'z3', None])
@pytest.mark.parametrize('configuration, message', [
    ({'Aa': True}, "not in the model: Aa .did you mean 'A'"),
    ({'A': 'maybe'}, "'maybe': expected true or false")])
def test_a_wrong_configuration_is_an_error_on_every_backend(
        tmp_path, backend, configuration, message):
    fm = FLAMAFeatureModel(_write(tmp_path, TREE))
    with pytest.raises(FlamaException, match=message):
        fm.satisfiable_configuration(configuration, backend=backend)


@pytest.mark.parametrize('command', [['satisfiable'], ['plan', 'satisfiable']])
def test_cli_rejects_a_malformed_model_unless_allowed(tmp_path, command):
    path = _write(tmp_path, REPEATED)

    def run(*options):
        return subprocess.run(
            [sys.executable, '-c', 'from flamapy.commands import flamapy_cli; flamapy_cli()',
             *command, path, *options],
            capture_output=True, text=True, check=False, cwd=tmp_path)

    refused = run()
    assert refused.returncode == 1
    assert "Error: Malformed model: feature 'A' is declared twice" in refused.stderr
    assert 'Traceback' not in refused.stderr
    assert run('--allow_malformed_model').returncode == 0
