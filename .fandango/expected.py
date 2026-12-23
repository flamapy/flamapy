"""The rejections that are right, and so are not findings."""

import re

from flamapy.metamodels.fm_metamodel.transformations import UVLReader

MISSING_IMPORT = re.compile(r"the imported model '.*' was not found", re.DOTALL)


def only_misses_imports(path: str) -> bool:
    """Whether the only thing wrong with the model is that it imports files that are not there: the
    specs make up the names of the imports, and flamapy is right to reject those models."""
    reader = UVLReader(path, allow_malformed_model=True)
    reader.transform()
    # Not from the message of the error, which leaves out some problems when there are many.
    return bool(reader.malformations) and all(
        MISSING_IMPORT.fullmatch(problem) for problem in reader.malformations)
