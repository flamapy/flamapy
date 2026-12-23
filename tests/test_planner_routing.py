"""The query planner routes backend-selectable operations by default (since 3.0).

It takes the lowest estimated time, which on small Boolean models is SAT for the queries and BDD
for counting; typed models go to a backend that supports them; a pinned backend always wins, and is
refused when it cannot represent the model (unless approximate results are allowed).
"""
import pytest

from flamapy.core.exceptions import FlamaException, NoCompatibleBackendError
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel


# flamapy-sharpsat is an optional extra (pip install "flamapy[sharpsat]"), not part of the
# default install: skip the test that needs it when it is not installed, with the same reason
# as in test_optimization_and_sampling.py. The CI installs it, so it runs there.
try:
    import flamapy.metamodels.sharpsat_metamodel  # noqa: F401
    _SHARPSAT_AVAILABLE = True
except ImportError:
    _SHARPSAT_AVAILABLE = False

# The exact counters: which one is cheapest on a small model depends on the installed plugins
# (flamapy-sdd and flamapy-dnnf are optional) and on the BDD engine.
COUNTERS = {'bdd', 'sdd', 'dnnf', 'pysat'}

requires_sharpsat = pytest.mark.skipif(
    not _SHARPSAT_AVAILABLE, reason="flamapy-sharpsat is not installed"
)

VALID_MODEL = './resources/models/simple/valid_model.uvl'
TYPED_MODEL = './resources/models/simple/typed_attributes.uvl'


def test_small_boolean_models_use_sat_for_queries_and_a_compiler_for_counting():
    fm = FLAMAFeatureModel(VALID_MODEL)
    assert fm.satisfiable().value is True
    assert fm.last_result.backend == 'pysat'
    assert fm.last_result.planner.startswith('auto:')
    assert fm.configurations_number().value == 816
    assert fm.last_result.backend in COUNTERS


def test_the_default_install_counts_with_bdd(monkeypatch):
    # Without the optional plugins and with pure-Python dd or CUDD, BDD is the cheapest counter.
    from flamapy.core.planner import plan
    from flamapy.core.plugins import Plugins
    from flamapy.metamodels import bdd_metamodel

    fm = FLAMAFeatureModel(VALID_MODEL)
    default = Plugins([plugin for plugin in fm.discover_metamodel.plugins
                       if plugin.manifest.extension in ('fm', 'pysat', 'bdd', 'z3')])
    for engine in ('python', 'cudd'):
        monkeypatch.setattr(bdd_metamodel, 'MANIFEST', bdd_metamodel.build_manifest(engine, engine))
        chosen = plan('configurations_number', source_extension='fm',
                      model_level=fm._language_level(), n_features=20, plugins=default,
                      m2m_edges=[('fm', 'pysat'), ('fm', 'bdd'), ('fm', 'z3')])
        assert chosen.target_extension == 'bdd'


def test_auto_is_an_alias_for_the_default():
    default = FLAMAFeatureModel(VALID_MODEL).configurations_number()
    auto = FLAMAFeatureModel(VALID_MODEL, backend='auto').configurations_number()
    per_call = FLAMAFeatureModel(VALID_MODEL).configurations_number(backend='auto')
    assert default.backend == auto.backend == per_call.backend
    # (the rationale itself changes once the first call has cached the compiled model)
    assert all(r.planner.startswith(f'auto: {r.backend}') for r in (default, auto, per_call))


def test_typed_models_are_routed_to_z3():
    fm = FLAMAFeatureModel(TYPED_MODEL)
    assert fm.satisfiable().value is True
    assert fm.last_result.backend == 'z3'
    assert 'z3' in fm.last_result.planner


def test_explicit_backend_beats_the_planner_and_is_recorded():
    fm = FLAMAFeatureModel(VALID_MODEL, backend='auto')
    assert fm.satisfiable(backend='bdd').value is True
    assert fm.last_result.backend == 'bdd'
    assert fm.last_result.planner == 'explicit'


def test_env_var_pins_a_backend_or_asks_for_the_planner(monkeypatch):
    monkeypatch.setenv('FLAMAPY_BACKEND', 'bdd')
    assert FLAMAFeatureModel(VALID_MODEL).satisfiable().backend == 'bdd'
    monkeypatch.setenv('FLAMAPY_BACKEND', 'auto')
    assert FLAMAFeatureModel(VALID_MODEL).satisfiable().planner.startswith('auto:')


def test_fixed_backend_operations_are_not_planned():
    # explain_void_model is not backend-selectable; the planner must not interfere.
    fm = FLAMAFeatureModel(VALID_MODEL, backend='auto')
    assert fm.explain_void_model().value == []
    assert fm.last_result.backend == 'pysat_diagnosis'
    assert fm.last_result.planner is None


def test_plan_helper_reports_choice_and_alternatives():
    fm = FLAMAFeatureModel(VALID_MODEL)
    chosen = fm._plan_operation('configurations_number')
    assert chosen.target_extension in COUNTERS
    assert chosen.transformation_chain == (('fm', chosen.target_extension),)
    assert 'estimated' in chosen.rationale
    assert COUNTERS & set(chosen.alternatives)

# --- routing on the declared language levels, exactness and the models already built --------

GROUP_CARDINALITY_MODEL = './resources/models/simple/group_cardinalities.uvl'
STRING_MODEL = './resources/models/simple/string_constraints.uvl'


def _language_level(fm):
    return str(fm._language_level())


def test_group_cardinalities_are_routed_like_boolean_models():
    fm = FLAMAFeatureModel(GROUP_CARDINALITY_MODEL)
    assert 'GROUP_CARDINALITY' in _language_level(fm)
    assert fm.satisfiable().value is True and fm.last_result.backend == 'pysat'
    assert fm.configurations_number().value == 16 and fm.last_result.backend in COUNTERS
    # The BDD that the count may have built is free now: with CUDD it can be the cheapest.
    assert fm.dead_features().value == [] and fm.last_result.backend in ('pysat', 'bdd')


def test_typed_models_with_strings_go_to_z3_and_never_to_the_structural_core():
    fm = FLAMAFeatureModel(STRING_MODEL)
    assert 'STRING_CONSTRAINTS' in _language_level(fm)
    assert fm.satisfiable().value is True and fm.last_result.backend == 'z3'
    core = fm.core_features().value
    assert fm.last_result.backend == 'z3'
    assert 'INFORMATION_TYPE' in core  # implied by a constraint: the structural core misses it


def test_the_planner_never_chooses_an_approximate_implementation(monkeypatch):
    monkeypatch.setenv('FLAMAPY_ALLOW_PARTIAL_MODEL', '1')
    typed = FLAMAFeatureModel(TYPED_MODEL)
    result = typed.core_features(allow_partial_model=True)
    assert result.backend == 'z3' and result.exact is True
    assert 'fm' not in FLAMAFeatureModel(VALID_MODEL).plan('core_features').alternatives


def test_an_approximate_implementation_runs_when_its_backend_is_named():
    result = FLAMAFeatureModel(VALID_MODEL).core_features(backend='fm')
    assert result.backend == 'fm' and result.exact is False


@requires_sharpsat
def test_approximate_counting_is_not_planned():
    chosen = FLAMAFeatureModel(VALID_MODEL).plan('configurations_number')
    assert 'sharpsat' not in (chosen.plugin_name, *chosen.alternatives)
    assert FLAMAFeatureModel(VALID_MODEL).configurations_number(backend='sharpsat').exact is False


def test_models_already_built_cost_nothing_to_the_planner():
    fm = FLAMAFeatureModel(VALID_MODEL)
    before = fm._plan_operation('configurations_number')
    fm.configurations_number()  # builds the backend model
    after = fm._plan_operation('configurations_number')
    assert f'{before.target_extension} model already built' in after.rationale
    assert after.estimated_cost < before.estimated_cost


def test_only_an_artifact_that_would_be_loaded_is_free_for_the_planner(monkeypatch):
    monkeypatch.delenv('FLAMAPY_NO_CACHE', raising=False)
    monkeypatch.setenv('FLAMAPY_BDD_BUILDER', 'python')
    FLAMAFeatureModel(VALID_MODEL).configurations_number(backend='bdd')
    assert 'cached artifact' in FLAMAFeatureModel(VALID_MODEL).plan('commonality').rationale
    monkeypatch.setenv('FLAMAPY_BDD_CLAUSE_ORDER', 'model')  # another option, another artifact
    assert 'cached artifact' not in FLAMAFeatureModel(VALID_MODEL).plan('commonality').rationale


def test_plan_is_public_and_only_for_selectable_operations():
    fm = FLAMAFeatureModel(VALID_MODEL)
    chosen = fm.plan('configurations_number')
    assert chosen.target_extension in COUNTERS
    with pytest.raises(FlamaException):
        fm.plan('explain_void_model')  # fixed backend: nothing to plan


# --- pinned backends below the model's language level (issue #3) -------------------------------

# B is mandatory with Fun = 8, so the arithmetic constraint makes the model unsatisfiable; the
# SAT/BDD encodings drop it.
ARITHMETIC_UNSATISFIABLE_MODEL = (
    'features\n'
    '    A\n'
    '        mandatory\n'
    '            B {Fun 8}\n'
    'constraints\n'
    '    B.Fun < 7\n'
)


@pytest.fixture
def arithmetic_model(tmp_path):
    path = tmp_path / 'arithmetic_unsatisfiable.uvl'
    path.write_text(ARITHMETIC_UNSATISFIABLE_MODEL)
    return str(path)


@pytest.mark.parametrize('backend', ['sat', 'bdd'])
def test_a_pinned_backend_below_the_model_level_is_refused(arithmetic_model, backend):
    fm = FLAMAFeatureModel(arithmetic_model)
    with pytest.raises(NoCompatibleBackendError, match="backend='z3'"):
        fm.satisfiable(backend=backend)
    assert fm.last_result is None


@pytest.mark.parametrize('backend', ['sat', 'bdd'])
def test_allow_partial_model_accepts_it_with_a_warning(arithmetic_model, backend):
    fm = FLAMAFeatureModel(arithmetic_model)
    with pytest.warns(UserWarning, match="constraints beyond the backend's level are ignored"):
        result = fm.satisfiable(backend=backend, allow_partial_model=True)
    assert result.value is True and result.exact is False


@pytest.mark.parametrize('backend', [None, 'z3', 'auto'])
def test_backends_supporting_the_model_level_do_not_warn(arithmetic_model, backend, recwarn):
    fm = FLAMAFeatureModel(arithmetic_model)
    assert fm.satisfiable(backend=backend).value is False
    assert fm.last_result.exact is True and fm.last_result.backend == 'z3'
    assert not [w for w in recwarn if issubclass(w.category, UserWarning)]


@pytest.mark.parametrize('backend', ['sat', 'bdd'])
def test_boolean_model_does_not_warn(backend, recwarn):
    fm = FLAMAFeatureModel(VALID_MODEL)
    assert fm.satisfiable(backend=backend).value is True
    assert fm.last_result.exact is True
    assert not [w for w in recwarn if issubclass(w.category, UserWarning)]


def test_inexact_flag_does_not_leak_into_the_next_call(arithmetic_model):
    fm = FLAMAFeatureModel(arithmetic_model)
    with pytest.warns(UserWarning):
        fm.satisfiable(backend='sat', allow_partial_model=True)
    assert fm.last_result.exact is False
    assert fm.satisfiable(backend='z3').value is False
    assert fm.last_result.exact is True
    assert fm.leaf_features().value == ['B']  # fm-level: never checked against a backend level
    assert fm.last_result.exact is True


def test_the_refusal_only_recommends_a_backend_that_supports_the_model(tmp_path):
    # Feature cardinalities are beyond every backend, z3 included: no backend to recommend.
    path = tmp_path / "feature_cardinality.uvl"
    path.write_text("features\n    Root\n        optional\n            A cardinality [1..3]\n")
    fm = FLAMAFeatureModel(str(path))
    for backend in ('sat', 'z3'):
        with pytest.raises(NoCompatibleBackendError) as refusal:
            fm.satisfiable(backend=backend)
        assert 'Use backend=' not in str(refusal.value)
        with pytest.warns(UserWarning, match='the result is not exact') as record:
            fm.satisfiable(backend=backend, allow_partial_model=True)
        assert 'Use backend=' not in str(record[0].message)
        assert fm.last_result.exact is False
    with pytest.raises(NoCompatibleBackendError):
        fm.satisfiable()  # and the planner finds no plugin for it
