"""Compare the backends, the planner and the writers on small random models.

Every model must give the same answers with every backend that supports it, and the same number
of configurations after writing and reading it again. The models are the same in every run,
except in the CI, which tries more of them (FLAMAPY_RANDOM_MODELS) and new ones each time
(FLAMAPY_RANDOM_SEED, the number of the run). A failure shows the model.
"""
import os
import random
import warnings
from collections import Counter
from pathlib import Path

import pytest

from flamapy.core.exceptions import FlamaException
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel
from flamapy.metamodels.fm_metamodel.transformations import (
    FeatureIDEReader,
    FeatureIDEWriter,
    GlencoeReader,
    GlencoeWriter,
    JSONReader,
    JSONWriter,
    UVLReader,
    UVLWriter,
)

MODELS = int(os.environ.get('FLAMAPY_RANDOM_MODELS', '50'))
SEED = int(os.environ.get('FLAMAPY_RANDOM_SEED', '0'))
FEATURES = ['A', '"b c"', 'C', 'D', 'E']
# The formats that only have Boolean constraints; UVL is compared on every model.
BOOLEAN_FORMATS = [(JSONWriter, JSONReader, 'copy.json'),
                   (GlencoeWriter, GlencoeReader, 'copy.gfm.json'),
                   (FeatureIDEWriter, FeatureIDEReader, 'copy.xml')]
OPERATIONS = ['satisfiable', 'core_features', 'dead_features', 'false_optional_features']


def _boolean(rng: random.Random, depth: int = 0) -> str:
    if depth > 2 or rng.random() < 0.35:  # noqa: PLR2004
        return rng.choice(FEATURES)
    operator = rng.choice(['&', '|', '=>', '<=>', '!'])
    if operator == '!':
        return f'!({_boolean(rng, depth + 1)})'
    return f'({_boolean(rng, depth + 1)} {operator} {_boolean(rng, depth + 1)})'


def _arithmetic(rng: random.Random) -> str:
    feature, other, number = rng.choice(FEATURES), rng.choice(FEATURES), rng.randint(0, 4)
    return rng.choice([
        f'sum(p) {rng.choice(["<", ">", "=="])} {number}',
        f'sum(p, {feature}) >= {number}',
        f'avg(p) > {number // 2}',
        f'{feature}.p + 1 > {number}',
        f'{feature} => {other}.p >= {number}',
        f'({_boolean(rng, 1)}) => {feature}.q',
    ])


def _model(rng: random.Random, arithmetic: bool) -> str:
    names = rng.sample(FEATURES, len(FEATURES))
    attributes = [f'{{p {rng.randint(0, 3)}, q {rng.choice(["true", "false"])}}}' for _ in names]
    declared = [f'{name} {values}' for name, values in zip(names, attributes)]
    group = rng.choice(['optional', 'or', 'alternative', '[1..3]'])
    constraints = [_arithmetic(rng) if arithmetic and rng.random() < 0.7 else _boolean(rng)  # noqa: PLR2004
                   for _ in range(rng.randint(1, 3))]
    # The last feature goes next to the group of the root or, so that the formats that do not
    # accept that (Glencoe) are compared too, inside it.
    last = rng.choice([['        optional', f'            {declared[4]}'],
                       ['                        optional', f'                            {declared[4]}']])
    return '\n'.join([
        'features', '    R', f'        {group}',
        *(f'            {text}' for text in declared[:3]),
        f'                {rng.choice(["mandatory", "optional"])}',
        f'                    {declared[3]}',
        *last,
        'constraints', *(f'    {text}' for text in constraints)]) + '\n'


def _answers(path: Path, backend: str) -> dict[str, object]:
    fm = FLAMAFeatureModel(str(path))
    answers: dict[str, object] = {}
    for name in OPERATIONS:
        value = getattr(fm, name)(backend=backend).value
        answers[name] = sorted(value) if isinstance(value, list) else value
    if backend != 'sat':  # SAT would have to enumerate them
        answers['configurations_number'] = fm.configurations_number(backend=backend).value
    return answers


@pytest.mark.parametrize('arithmetic, backends', [
    (False, ['bdd', 'sat', 'auto']), (True, ['auto'])], ids=['boolean', 'arithmetic'])
def test_the_answers_agree(tmp_path, arithmetic: bool, backends: list[str]) -> None:
    path, copy = tmp_path / 'model.uvl', tmp_path / 'copy.uvl'
    satisfiable = 0
    formats = [(UVLWriter, UVLReader, 'copy_of_uvl.uvl')] + ([] if arithmetic else BOOLEAN_FORMATS)
    compared: Counter[str] = Counter()
    for number in range(MODELS):
        text = _model(random.Random(f'{SEED}-{arithmetic}-{number}'), arithmetic)
        path.write_text(text)
        with warnings.catch_warnings():
            warnings.simplefilter('error', UserWarning)  # an answer that is not exact
            expected = _answers(path, 'z3')
            for backend in backends:
                answers = _answers(path, backend)
                assert answers == {name: expected[name] for name in answers}, f'{backend}\n{text}'
            for writer, reader, name in formats:
                written = str(tmp_path / name)
                try:
                    writer(written, UVLReader(str(path)).transform()).transform()
                except FlamaException:  # the format cannot represent this model
                    continue
                UVLWriter(str(copy), reader(written).transform()).transform()
                assert _answers(copy, 'z3') == expected, f'after {writer.__name__}\n{text}'
                compared[writer.__name__] += 1
        satisfiable += bool(expected['satisfiable'])
    assert MODELS // 4 < satisfiable < MODELS  # the models are neither trivial nor all void
    assert all(compared[writer.__name__] > MODELS // 5 for writer, _, _ in formats), compared
