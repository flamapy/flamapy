"""Check the flamapy packages installed in this environment, whatever they are.

run_combinations.py runs it in the environment of each combination, with the names of the packages
that must be there. It prints a JSON object with the problems found and with the answer of every
operation on a few models, which must not depend on the other packages that are installed.
"""
import importlib
import json
import logging
import os
import pkgutil
import re
import sys
import tempfile
from importlib import metadata
from pathlib import Path

# The plugins that each package registers.
PLUGINS = {
    'flamapy-fw': {'configuration', 'configuration_sample'},
    'flamapy-fm': {'fm'},
    'flamapy-sat': {'pysat', 'pysat_diagnosis'},
    'flamapy-bdd': {'bdd'},
    'flamapy-z3': {'z3'},
    'flamapy-sdd': {'sdd'},
    'flamapy-sharpsat': {'sharpsat'},
    'flamapy-dnnf': {'dnnf'},
}

MODELS = {
    'boolean': '''features
    Phone
        mandatory
            Calls
            Screen
                alternative
                    Basic
                    Colour
        optional
            GPS
            Media
                or
                    Camera
                    MP3
constraints
    Camera => Colour
    GPS => !Basic
''',
    'void': '''features
    Root
        mandatory
            A
            B
constraints
    A => !B
''',
    'cardinality': '''features
    Root
        [2..3]
            A
            B
            C
            D
constraints
    A => B
''',
    'attributes': '''features
    Shop {Price 1}
        optional
            Cart {Price 10}
            Search {Price 5}
constraints
    Cart => Search
    sum(Price) < 12
''',
}
CONFIGURATION = {'boolean': ('Phone', 'Camera'), 'void': ('A',), 'cardinality': ('Root', 'A'),
                 'attributes': ('Shop', 'Search')}

# Their answers are random, or an estimate.
NOT_COMPARABLE = {'sampling', 'generate_random_feature_model', 'generate_random_attribute',
                  'estimated_number_of_configurations'}


def distribution_name(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name).lower()


def installed_packages() -> set[str]:
    return {name for name in (distribution_name(d.metadata['Name'])
                              for d in metadata.distributions())
            if name == 'flamapy' or name.startswith('flamapy-')}


def import_everything(problems: list[str]) -> None:
    def failed(name: str) -> None:
        problems.append(f'{name} cannot be imported: {sys.exc_info()[1]!r}')

    flamapy = importlib.import_module('flamapy')
    for module in pkgutil.walk_packages(flamapy.__path__, 'flamapy.', onerror=failed):
        try:
            importlib.import_module(module.name)
        except Exception:
            failed(module.name)


def plain(answer: object) -> object:
    """The answer as JSON, equal for two backends that say the same: configurations and features
    by their names, the collections sorted and the numbers rounded."""
    if hasattr(answer, 'get_selected_elements'):
        return sorted(str(getattr(e, 'name', e)) for e in answer.get_selected_elements())
    if isinstance(answer, dict):
        return {str(getattr(k, 'name', k)): plain(v) for k, v in answer.items()}
    if isinstance(answer, (list, tuple, set, frozenset)):
        return sorted((plain(value) for value in answer), key=json.dumps)
    if isinstance(answer, bool) or answer is None:
        return answer
    if isinstance(answer, (int, float)):
        return round(answer, 6)
    return str(getattr(answer, 'name', answer))


def run_operations(problems: list[str]) -> dict[str, object]:
    """The answers, by 'model/operation' for the implementation that the planner chooses and by
    'model/operation/implementation' for each one."""
    import inspect

    from flamapy.core.discover import DiscoverMetamodels
    from flamapy.core.exceptions import FlamaException

    framework = DiscoverMetamodels()
    answers: dict[str, object] = {}

    def run(key: str, name: str, model: str, configuration: str | None) -> None:
        try:
            answers[key] = {'answer': plain(framework.use_operation_from_file(
                name, model, configuration_file=configuration))}
        except FlamaException as error:
            answers[key] = {'error': type(error).__name__, 'message': str(error)[:300]}
        except Exception as error:
            problems.append(f'{key}: {type(error).__name__}: {str(error)[:300]}')

    with tempfile.TemporaryDirectory() as folder:
        for model, text in MODELS.items():
            path = Path(folder, f'{model}.uvl')
            path.write_text(text, encoding='utf-8')
            configuration = Path(folder, f'{model}.csvconf')
            configuration.write_text(
                ''.join(f'{name},True\n' for name in CONFIGURATION[model]), encoding='utf-8')
            for operation in framework.get_operations():
                facade = getattr(operation, 'facade', None)
                if inspect.isabstract(operation) or facade is None or facade.kind != 'operation' \
                        or facade.name in NOT_COMPARABLE:
                    continue
                required = {i.name for i in facade.inputs if i.required}
                if required - {'configuration_path'}:
                    continue
                given = str(configuration) if required else None
                run(f'{model}/{facade.name}/{operation.__name__}', operation.__name__,
                    str(path), given)
                if facade.selectable_backend and f'{model}/{facade.name}' not in answers:
                    run(f'{model}/{facade.name}', facade.operation, str(path), given)
    return answers


def main() -> None:
    expected = set(sys.argv[1:])
    problems: list[str] = []
    logs: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            logs.append(self.format(record))

    logging.getLogger().addHandler(Collect(logging.ERROR))

    installed = installed_packages()
    if installed != expected:
        problems.append(f'installed but not expected: {sorted(installed - expected)}; '
                        f'expected but not installed: {sorted(expected - installed)}')
    import_everything(problems)

    from flamapy.core.discover import DiscoverMetamodels
    plugins = set(DiscoverMetamodels().get_plugins())
    expected_plugins = set().union(*(PLUGINS.get(name, set()) for name in expected))
    if plugins != expected_plugins:
        problems.append(f'plugins {sorted(plugins)} instead of {sorted(expected_plugins)}')

    answers = run_operations(problems) if 'fm' in plugins else {}
    problems.extend(f'logged an error: {line[:300]}' for line in logs)
    print(json.dumps({'problems': problems, 'answers': answers}))


if __name__ == '__main__':
    os.environ['FLAMAPY_NO_CACHE'] = '1'
    main()
