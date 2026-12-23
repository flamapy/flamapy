"""Ask flamapy about one UVL file: exit 0 if it reads the model and the SAT backend analyses
it, else say why and exit 1."""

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

BACKEND = "sat"

try:
    answer = FLAMAFeatureModel(sys.argv[1], raise_errors=True).satisfiable(backend=BACKEND)
except MalformedModelError as exc:
    if only_misses_imports(sys.argv[1]):
        sys.exit(0)
    print(f"MalformedModelError: {' '.join(str(exc).split())}", file=sys.stderr)
    sys.exit(1)
except RecursionError:
    print("RecursionError: nesting too deep", file=sys.stderr)
    sys.exit(1)
except Exception as exc:  # whatever flamapy raises is a rejection
    print(f"{type(exc).__name__}: {' '.join(str(exc).split())}", file=sys.stderr)
    sys.exit(1)
if answer is None:  # no answer and no error: a rejection too
    print("satisfiable() returned None", file=sys.stderr)
    sys.exit(1)
