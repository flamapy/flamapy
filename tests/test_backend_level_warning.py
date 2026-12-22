"""Pinning a backend that cannot represent the model's language level (e.g. 'sat'/'bdd' on a
model with arithmetic constraints) would silently drop those constraints. Since 3.0 the call
raises NoCompatibleBackendError instead of reporting a confidently-wrong result; with
allow_partial_model=True it analyses the part of the model the backend supports, warns, and marks
the result inexact (the 2.9 behaviour). A model the backend *can* handle must not warn.
Regression test for flamapy/flamapy#3.
"""
import warnings

import pytest

from flamapy.core.exceptions import NoCompatibleBackendError
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

# B is mandatory with Fun=8, so `B.Fun < 7` is constant-false: the model is UNSAT. The sat/bdd
# backends only support BOOLEAN+GROUP_CARDINALITY, so they drop the arithmetic constraint.
ARITHMETIC_MODEL = (
    "features\n"
    "    A\n"
    "        mandatory\n"
    "            B {Fun 8}\n"
    "constraints\n"
    "    B.Fun < 7\n"
)
BOOLEAN_MODEL = (
    "features\n"
    "    A\n"
    "        mandatory\n"
    "            B\n"
)


def _model(tmp_path, text: str) -> FLAMAFeatureModel:
    path = tmp_path / "model.uvl"
    path.write_text(text)
    return FLAMAFeatureModel(str(path))


def _warning_messages(call) -> list[str]:
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always")
        call()
    return [str(w.message) for w in recorded]


def test_sat_on_arithmetic_model_raises(tmp_path) -> None:
    fm = _model(tmp_path, ARITHMETIC_MODEL)
    with pytest.raises(NoCompatibleBackendError, match="backend='z3'"):
        fm.satisfiable(backend="sat")


def test_bdd_on_arithmetic_model_raises(tmp_path) -> None:
    fm = _model(tmp_path, ARITHMETIC_MODEL)
    with pytest.raises(NoCompatibleBackendError, match="allow_partial_model=True"):
        fm.configurations_number(backend="bdd")


@pytest.mark.parametrize("backend", ["sat", "bdd"])
def test_allow_partial_model_analyses_the_boolean_part_and_warns(tmp_path, backend) -> None:
    fm = _model(tmp_path, ARITHMETIC_MODEL)
    with pytest.warns(UserWarning, match="not exact"):
        result = fm.satisfiable(backend=backend, allow_partial_model=True)
    # The dropped arithmetic constraint makes the Boolean part satisfiable.
    assert result.value is True and result.exact is False


def test_the_planner_picks_a_backend_that_supports_the_model(tmp_path) -> None:
    fm = _model(tmp_path, ARITHMETIC_MODEL)
    messages = _warning_messages(lambda: fm.satisfiable())
    result = fm.last_result
    assert result.value is False and result.exact is True and result.backend == "z3"
    assert not any("not exact" in m for m in messages)


def test_sat_on_boolean_model_does_not_warn(tmp_path) -> None:
    fm = _model(tmp_path, BOOLEAN_MODEL)
    messages = _warning_messages(lambda: fm.satisfiable(backend="sat").value)
    assert not any("not exact" in m for m in messages)
