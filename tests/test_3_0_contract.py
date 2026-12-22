"""The 3.0 facade contract: operations return OperationResult envelopes and raise on errors,
pinned backends follow the facade's precedence rules (per call > model > environment) for every
selectable operation, and the manifests agree with the operation classes."""
import importlib
import warnings

import pytest

from flamapy.core.discover import DiscoverMetamodels
from flamapy.core.exceptions import FlamaException
from flamapy.core.operations import OperationResult
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

VALID_MODEL = "./resources/models/simple/valid_model.uvl"
CONFIG = {"eCommerce": True, "Server": True}


def test_operations_return_the_envelope_they_record():
    model = FLAMAFeatureModel(VALID_MODEL)
    result = model.configurations_number()
    assert isinstance(result, OperationResult)
    assert result.value == result.unwrap() == 816
    assert model.last_result is result
    assert result.operation == "configurations_number" and result.model_hash


@pytest.mark.parametrize("pinned, extension", [("bdd", "bdd"), ("sat", "pysat")])
def test_the_pinned_backend_applies_to_every_selectable_operation(pinned, extension, monkeypatch):
    # atomic_sets and commonality followed only a per-call backend in 2.x.
    assert FLAMAFeatureModel(VALID_MODEL, pinned).commonality(CONFIG).backend == extension
    monkeypatch.setenv("FLAMAPY_BACKEND", pinned)
    assert FLAMAFeatureModel(VALID_MODEL).commonality(CONFIG).backend == extension
    if pinned == "sat":
        assert FLAMAFeatureModel(VALID_MODEL).atomic_sets().backend == "pysat"


def test_per_call_backend_overrides_the_pinned_one(monkeypatch):
    monkeypatch.setenv("FLAMAPY_BACKEND", "sat")
    model = FLAMAFeatureModel(VALID_MODEL, "bdd")
    assert model.commonality(CONFIG).backend == "bdd"
    assert model.commonality(CONFIG, backend="sat").backend == "pysat"


def test_unpinned_calls_are_routed_by_the_planner():
    result = FLAMAFeatureModel(VALID_MODEL).satisfiable()
    assert result.planner.startswith("auto: ")


def test_errors_raise():
    with pytest.raises(FlamaException):
        FLAMAFeatureModel(VALID_MODEL).satisfiable(backend="no_such_backend")


def test_raise_errors_false_is_ignored_with_a_warning(monkeypatch):
    with pytest.warns(DeprecationWarning, match="raise_errors=False is ignored"):
        lenient = FLAMAFeatureModel(VALID_MODEL, raise_errors=False)
    with pytest.raises(FlamaException):
        lenient.satisfiable(backend="no_such_backend")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        FLAMAFeatureModel(VALID_MODEL, raise_errors=True)  # still accepted, silently


def test_explicit_false_overrides_the_environment(monkeypatch):
    monkeypatch.setenv("FLAMAPY_ALLOW_PARTIAL_MODEL", "1")
    assert FLAMAFeatureModel(VALID_MODEL)._partial_allowed(None) is True
    assert FLAMAFeatureModel(VALID_MODEL, allow_partial_model=False)._partial_allowed(None) is False


def test_flags_are_keyword_only():
    with pytest.raises(TypeError):
        FLAMAFeatureModel(VALID_MODEL, None, True)  # type: ignore[misc]


def test_producers_return_the_envelope_and_raise():
    result = FLAMAFeatureModel.generate_random_feature_model(language_level="boolean")
    assert isinstance(result, OperationResult) and result.value is not None
    with pytest.raises(FlamaException, match="language level"):
        FLAMAFeatureModel.generate_random_feature_model(language_level="nonsense")


def test_selectable_docstrings_explain_allow_partial_model():
    assert "allow_partial_model" in FLAMAFeatureModel.core_features.__doc__
    assert "allow_partial_model" not in (FLAMAFeatureModel.leaf_features.__doc__ or "")


def test_manifest_exactness_matches_the_operation_classes():
    """The planner reads exactness from the manifests, the result envelope from the classes."""
    mismatches = []
    for plugin in DiscoverMetamodels().plugins:
        for operation in plugin.operations:
            descriptor = getattr(operation, "facade", None)
            if descriptor is None:
                continue
            declared = plugin.manifest.capability(descriptor.name).exact
            if getattr(operation, "exact", True) != declared:
                mismatches.append(f"{operation.__name__}: class {getattr(operation, 'exact', True)},"
                                  f" manifest {declared}")
    assert not mismatches


def test_metrics_skip_a_metamodel_whose_manifest_refuses_the_model(monkeypatch):
    import dataclasses  # noqa: PLC0415
    bdd = importlib.import_module("flamapy.metamodels.bdd_metamodel")
    monkeypatch.setattr(bdd, "MANIFEST", dataclasses.replace(bdd.MANIFEST, max_features=3))
    discover = DiscoverMetamodels()
    feature_model = discover.use_transformation_t2m(VALID_MODEL, "fm")
    sat_model = discover.use_transformation_m2m(feature_model, "pysat")
    metrics = discover.get_operation(sat_model, "PySATMetrics")
    metrics.execute(sat_model)
    assert "bdd" in metrics.get_skipped()
    assert "limit of 3" in metrics.get_skipped()["bdd"]
