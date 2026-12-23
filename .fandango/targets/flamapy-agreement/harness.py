"""Ask the SAT, BDD and Z3 backends the same questions about one UVL file: exit 0 if they give the
same answers, else say which ones differ and exit 1."""

import logging
import sys
import warnings
from pathlib import Path

warnings.simplefilter("ignore")  # pysat's SyntaxWarnings are not about the file
logging.disable(logging.CRITICAL)  # what is wrong is said once, below

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # for expected.py

from expected import only_misses_imports  # noqa: E402
from flamapy.core.exceptions import MalformedModelError  # noqa: E402
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel  # noqa: E402

BACKENDS = ("sat", "bdd", "z3")
OPERATIONS = ("satisfiable", "core_features", "dead_features")


def answer(model: FLAMAFeatureModel, operation: str, backend: str) -> object:
    value = getattr(model, operation)(backend=backend).value
    return sorted(value) if isinstance(value, list) else value


def disagreement(path: str) -> str | None:
    model = FLAMAFeatureModel(path)
    for operation in OPERATIONS:
        answers = {backend: answer(model, operation, backend) for backend in BACKENDS}
        if any(value != answers["sat"] for value in answers.values()):
            print(answers)
            # The operation alone, so that the same problem in several models is one finding.
            return f"The backends disagree on {operation}"
    return None


# In a function, so that the model is freed before Python ends: dd complains otherwise.
try:
    problem = disagreement(sys.argv[1])
except MalformedModelError as exc:
    problem = None if only_misses_imports(sys.argv[1]) else f"MalformedModelError: {exc}"
except RecursionError:
    problem = "RecursionError: nesting too deep"
except Exception as exc:  # whatever flamapy raises is a rejection
    problem = f"{type(exc).__name__}: {' '.join(str(exc).split())}"
if problem is not None:
    print(problem, file=sys.stderr)
    sys.exit(1)
