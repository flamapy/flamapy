"""The generic operation names of the framework API give the answers of the facade.

``use_operation_from_file('CoreFeatures', ...)`` used to run the first plugin with an operation of
that name: the approximate one of the feature model, or one that ignores part of the model.
"""
import itertools
import random
import warnings

import pytest

from flamapy.core.discover import DiscoverMetamodels
from flamapy.core.exceptions import NoCompatibleBackendError
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

N_MODELS = 60

ARITHMETIC = """features
    R
        optional
            A {c 5}
            B {c 3}
constraints
    A.c + B.c < 6
    A & B
"""
FEATURE_CARDINALITY = """features
    R
        optional
            Disk cardinality [0..2]
                optional
                    SSD
"""
IMPLIED_CORE = """features
    R
        optional
            A
constraints
    A
"""


@pytest.fixture(name='write')
def _write(tmp_path):
    def write(text, name='model.uvl'):
        path = tmp_path / name
        path.write_text(text, encoding='utf-8')
        return str(path)
    return write


def _normalise(value):
    if isinstance(value, (list, set, frozenset, tuple)):
        return frozenset(_normalise(item) for item in value)
    return getattr(value, 'name', value)


def _random_model(rng):
    """The UVL text of a small model and its configurations, found by brute force."""
    names = [f'F{i}' for i in range(6)]
    kind = rng.choice(['mandatory', 'optional'])
    group = rng.choice(['or', 'alternative'])
    pairs = [(rng.choice(['implies', 'excludes', 'or']), *rng.sample(names, 2)) for _ in range(3)]
    text = {'implies': '{} => {}', 'excludes': '{} => !{}', 'or': '{} | {}'}
    check = {'implies': lambda a, b: not a or b, 'excludes': lambda a, b: not (a and b),
             'or': lambda a, b: a or b}
    lines = ['features', '    R', f'        {kind}', *(f'            {n}' for n in names[:3]),
             f'        {group}', *(f'            {n}' for n in names[3:]), 'constraints',
             *(f'    {text[op].format(a, b)}' for op, a, b in pairs)]
    products = []
    for bits in itertools.product([False, True], repeat=6):
        chosen = dict(zip(names, bits))
        selected = sum(bits[3:])
        if ((kind == 'mandatory' and not all(bits[:3])) or selected == 0
                or (group == 'alternative' and selected != 1)
                or not all(check[op](chosen[a], chosen[b]) for op, a, b in pairs)):
            continue
        products.append(frozenset({'R'} | {name for name, on in chosen.items() if on}))
    return '\n'.join(lines) + '\n', names, products


def test_generic_names_agree_with_the_facade_and_brute_force(write):
    rng = random.Random(2026)
    discover = DiscoverMetamodels()
    for _ in range(N_MODELS):
        text, names, products = _random_model(rng)
        path = write(text)
        facade = FLAMAFeatureModel(path)
        everything = frozenset(['R', *names])
        expected = {
            'Satisfiable': bool(products),
            'ConfigurationsNumber': len(products),
            'CoreFeatures': (frozenset.intersection(*products) if products else frozenset()),
            'DeadFeatures': everything - frozenset().union(*products),
        }
        if products:
            columns = {}
            for name in everything:
                columns.setdefault(tuple(name in p for p in products), set()).add(name)
            expected['AtomicSets'] = frozenset(frozenset(c) for c in columns.values())
        methods = {'Satisfiable': facade.satisfiable, 'CoreFeatures': facade.core_features,
                   'ConfigurationsNumber': facade.configurations_number,
                   'DeadFeatures': facade.dead_features, 'AtomicSets': facade.atomic_sets}
        for name, answer in expected.items():
            assert _normalise(discover.use_operation_from_file(name, path)) == answer, (name, text)
            assert _normalise(methods[name]().value) == answer, (name, text)


def test_a_generic_name_uses_a_backend_that_supports_the_model(write):
    path = write(ARITHMETIC)
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        assert DiscoverMetamodels().use_operation_from_file('Satisfiable', path) is False


def test_a_generic_name_is_refused_when_no_backend_supports_the_model(write):
    with pytest.raises(NoCompatibleBackendError, match='name it: .*PySATConfigurationsNumber'):
        DiscoverMetamodels().use_operation_from_file(
            'ConfigurationsNumber', write(FEATURE_CARDINALITY))


@pytest.mark.parametrize('operation', [
    'PySATConfigurationsNumber', 'BDDConfigurationsNumber', 'Z3ConfigurationsNumber'])
def test_naming_an_implementation_warns_about_feature_cardinalities(write, operation):
    with pytest.warns(UserWarning, match=r'ignores the cardinality of 1 feature.*Disk'):
        assert DiscoverMetamodels().use_operation_from_file(
            operation, write(FEATURE_CARDINALITY)) == 3


def test_a_class_name_runs_that_implementation(write):
    path = write(IMPLIED_CORE)
    discover = DiscoverMetamodels()
    assert _normalise(discover.use_operation_from_file('FMCoreFeatures', path)) == {'R'}
    assert _normalise(discover.use_operation_from_file('CoreFeatures', path)) == {'R', 'A'}


@pytest.mark.parametrize('operation', [
    'ConfigurationsNumber', 'PySATConfigurationsNumber', 'BDDConfigurationsNumber'])
def test_imported_models_are_part_of_the_model(write, operation):
    write('features\n    M\n        optional\n            X\n            Y\n'
          'constraints\n    X => Y\n', 'sub.uvl')
    path = write('imports\n    sub as s\nfeatures\n    R\n        optional\n'
                 '            A\n            s.M\n')
    # A is free; without M there is nothing else to choose, with it 3 choices of X and Y.
    assert DiscoverMetamodels().use_operation_from_file(operation, path) == 2 * (1 + 3)


def test_a_generic_name_on_a_solver_model_stays_exact(write):
    discover = DiscoverMetamodels()
    feature_model = discover.use_transformation_t2m(write(IMPLIED_CORE), 'fm')
    sat_model = discover.use_transformation_m2m(feature_model, 'pysat')
    assert _normalise(discover.use_operation_from_vm('CoreFeatures', sat_model)) == {'R', 'A'}
