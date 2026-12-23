"""Install and test every combination of flamapy packages.

The combinations are the configurations of flamapy_packages.uvl, computed by flamapy. Each one is
installed in a new environment, asking only for the packages that the others do not bring, so an
installation that is not the configuration means that the model or the dependencies declared by a
package are wrong. Then it runs check_installation.py and the tests of the installed packages, and
at the end it compares the answers of all the combinations.

It needs uv, flamapy, and the repositories of the packages in one folder (--sources):

    python run_combinations.py --sources ../../..                # everything
    python run_combinations.py --sources ../../.. --shard 1/8    # a part, for the CI
    python run_combinations.py --sources ../../.. --only 'flamapy-bdd'  # one of them
    python run_combinations.py --list                            # only show them
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

HERE = Path(__file__).resolve().parent
MODEL = HERE / 'flamapy_packages.uvl'

# The repository of each package. flamapy-cudd has none here: it has its own releases and comes
# from PyPI unless --wheels has it.
REPOSITORIES = {
    'flamapy-fw': 'flamapy_fw',
    'flamapy-fm': 'fm_metamodel',
    'flamapy-sat': 'pysat_metamodel',
    'flamapy-bdd': 'bdd_metamodel',
    'flamapy-z3': 'z3_metamodel',
    'flamapy-sdd': 'sdd_metamodel',
    'flamapy-sharpsat': 'sharpsat_metamodel',
    'flamapy-dnnf': 'dnnf_metamodel',
    'flamapy': 'flamapy',
    'flamapy-rest': 'flamapy_rest',
}
# The other packages that the tests of a package import, as in its `test` extra.
TESTS_NEED = {'flamapy-fm': {'flamapy-sat', 'flamapy-bdd'}, 'flamapy-bdd': {'flamapy-sat'}}

Combination = frozenset[str]


def combinations() -> tuple[list[Combination], dict[Combination, list[str]]]:
    """The configurations, and the packages to ask for in each one: those that no other brings."""
    model = FLAMAFeatureModel(str(MODEL))
    found = [frozenset(c.get_selected_elements()) - {'Installation'}
             for c in model.configurations().value]
    if len(set(found)) != model.configurations_number().value:
        sys.exit('The configurations and their number do not agree.')
    found.sort(key=lambda c: (len(c), sorted(c)))
    brings = {package: frozenset.intersection(*(c for c in found if package in c)) - {package}
              for package in frozenset.union(*found)}
    return found, {c: sorted(p for p in c if not any(p in brings[q] for q in c))
                   for c in found}


def requirements(asked: list[str], combination: Combination) -> list[str]:
    """What to ask pip for: flamapy-cudd is an extra of the BDD plugin, and d4 is not in PyPI."""
    names = {'flamapy-bdd[fast]' if p == 'flamapy-cudd' else
             'flamapy-dnnf' if p == 'd4' else p for p in asked}
    if 'flamapy-bdd[fast]' in names:
        names.discard('flamapy-bdd')
    return sorted(names)


class Runner:
    def __init__(self, options: argparse.Namespace, folder: Path) -> None:
        self.options = options
        self.folder = folder
        self.wheels = options.wheels or self._build_wheels()
        self.local = threading.local()

    def _repository(self, package: str) -> Path:
        name = REPOSITORIES[package]
        for path in (self.options.sources / name,
                     self.options.sources.parent / 'interfaces' / name):
            if path.is_dir():
                return path
        return sys.exit(f'There is no {name} in {self.options.sources}')

    def _tracked(self, package: str, *paths: str) -> list[str]:
        listed = subprocess.run(['git', 'ls-files', '-z', *paths], check=True,
                                capture_output=True, text=True, cwd=self._repository(package))
        return [name for name in listed.stdout.split('\0') if name]

    def _copy(self, package: str, destination: Path, *paths: str) -> Path:
        """Copy the files that git has, without builds or models left in the folders."""
        for name in self._tracked(package, *paths):
            source, target = self._repository(package) / name, destination / name
            if source.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        return destination

    def _build_wheels(self) -> Path:
        wheels = self.folder / 'wheels'

        def build(package: str) -> None:
            source = self._copy(package, self.folder / 'build' / package)
            run(['uv', 'build', '-q', '--wheel', '-o', str(wheels), str(source)], {}, self.folder)

        with ThreadPoolExecutor(self.options.jobs) as pool:
            list(pool.map(build, REPOSITORIES))
        return wheels

    def _tests_folder(self, package: str) -> Path:
        """The tests outside of the repository, so that they use the installed packages. One copy
        per thread, because some of them write files."""
        if not hasattr(self.local, 'folder'):
            self.local.folder = Path(tempfile.mkdtemp(prefix='tests-', dir=self.folder))
        folder = self.local.folder / package
        if not folder.exists():
            self._copy(package, folder, 'tests', 'resources', 'app.py', 'static')
        return folder

    def test(self, combination: Combination, asked: list[str]) -> dict[str, object]:
        """Install a combination, check it and run its tests."""
        started = time.monotonic()
        environment = Path(tempfile.mkdtemp(prefix='env-', dir=self.folder))
        try:
            result = self._test_in(environment, combination, asked)
        except subprocess.CalledProcessError as error:
            result = {'problems': [f'{" ".join(map(str, error.cmd))[:200]}\n{error.stdout[-3000:]}'],
                      'answers': {}, 'tests': {}}
        finally:
            shutil.rmtree(environment, ignore_errors=True)
        return {**result, 'combination': sorted(combination), 'asked': asked,
                'seconds': round(time.monotonic() - started, 1)}

    def _test_in(self, environment: Path, combination: Combination,
                 asked: list[str]) -> dict[str, object]:
        run(['uv', 'venv', '-q', '--python', self.options.python, str(environment)], {},
            self.folder)
        binaries = environment / ('Scripts' if os.name == 'nt' else 'bin')
        python = str(binaries / 'python')
        install = ['uv', 'pip', 'install', '-q', '--python', python, '--prerelease', 'allow',
                   '--find-links', str(self.wheels)]
        run([*install, *requirements(asked, combination)], {}, self.folder)
        run(['uv', 'pip', 'check', '-q', '--python', python], {}, self.folder)

        variables = {'PYTHONDONTWRITEBYTECODE': '1', 'FLAMAPY_D4_PATH': '',
                     'PATH': f'{binaries}{os.pathsep}{os.environ["PATH"]}'}
        if 'd4' in combination:
            variables |= {'FLAMAPY_D4_PATH': str(self.options.d4), 'FLAMAPY_REQUIRE_D4': '1'}
        checked = run([python, str(HERE / 'check_installation.py'), *sorted(combination - {'d4'})],
                      variables, environment, stderr=False)
        result = json.loads(checked.splitlines()[-1])
        result['tests'] = {}
        if not self.options.no_tests:
            run([*install, 'pytest', 'pytest-mock'], {}, self.folder)
            for package in REPOSITORIES:
                if package in combination and TESTS_NEED.get(package, set()) <= combination:
                    done = subprocess.run(
                        [python, '-m', 'pytest', '-q', '--tb=short', '--disable-warnings',
                         '-p', 'no:cacheprovider', 'tests'],
                        check=False, cwd=self._tests_folder(package), stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
                        env={**os.environ, **variables})
                    result['tests'][package] = done.stdout.strip().splitlines()[-1]
                    if done.returncode:
                        result['problems'].append(f'tests of {package}:\n{done.stdout[-3000:]}')
        return result


def run(command: list[str], variables: dict[str, str], folder: Path, stderr: bool = True) -> str:
    try:
        return subprocess.run(
            command, check=True, cwd=folder, env={**os.environ, **variables}, text=True,
            encoding='utf-8', errors='replace', stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if stderr else subprocess.PIPE).stdout
    except subprocess.CalledProcessError as error:
        error.stdout = f'{error.stdout or ""}{error.stderr or ""}'
        raise


def compare(results: list[dict]) -> list[str]:
    """An operation must answer the same whatever else is installed. Named by its generic name, it
    can also find no backend, and that is the only error it may give."""
    problems = []
    seen: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for result in results:
        name = ' + '.join(result['asked'])
        for key, value in result['answers'].items():
            generic = key.count('/') == 1
            if generic and value.get('error') == 'NoCompatibleBackendError':
                continue
            # Without d4, flamapy-dnnf says so.
            if 'd4' not in result['combination'] and 'd4 compiler was not found' in value.get(
                    'message', ''):
                if generic:
                    problems.append(f'{key}: the planner chose dnnf without d4, in {name}')
                continue
            if generic and 'error' in value:
                problems.append(f'{key}: {value["error"]}: {value["message"]}, in {name}')
            seen[key][json.dumps(value, sort_keys=True)].append(name)
    for key, answers in seen.items():
        if len(answers) > 1:
            shown = '; '.join(f'{a[:300]} in {len(names)} combinations, such as {names[0]}'
                              for a, names in answers.items())
            problems.append(f'{key} depends on what is installed: {shown}')
    return problems


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description='Test every combination of flamapy packages.')
    parser.add_argument('--sources', type=Path, help='the folder with the repositories')
    parser.add_argument('--wheels', type=Path, help='a folder with the wheels, not to build them')
    parser.add_argument('--d4', type=Path, default=os.environ.get('FLAMAPY_D4_PATH') or None,
                        help='the d4 program; without it, its combinations are left out')
    parser.add_argument('--python', default=f'{sys.version_info.major}.{sys.version_info.minor}')
    parser.add_argument('--jobs', type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument('--shard', default='1/1', help='i/n: only the i-th of n parts')
    parser.add_argument('--only', action='append', metavar='COMBINATION',
                        help="only this one, as --list shows it: 'd4 + flamapy-bdd'")
    parser.add_argument('--no-tests', action='store_true', help='without the packages\' tests')
    parser.add_argument('--results', type=Path, help='write the results in this folder')
    parser.add_argument('--compare', type=Path, help='only compare the results in this folder')
    parser.add_argument('--list', action='store_true', help='only show the combinations')
    options = parser.parse_args()
    if not (options.sources or options.list or options.compare):
        parser.error('--sources is needed')
    for name in ('sources', 'wheels', 'd4'):
        if getattr(options, name):
            setattr(options, name, getattr(options, name).resolve())
    return options


def main() -> int:
    options = arguments()
    found, asked = combinations()
    if options.compare:
        results = [json.loads(line) for file in sorted(options.compare.rglob('*.jsonl'))
                   for line in file.read_text(encoding='utf-8').splitlines()]
        missing = set(found) - {frozenset(r['combination']) for r in results}
        problems = compare(results) + [f'not tested: {sorted(c)}' for c in missing]
        print(*problems, f'{len(results)} combinations compared, {len(problems)} problems',
              sep='\n')
        return bool(problems)
    if not options.d4 and not options.list:
        print('No d4 (--d4 or FLAMAPY_D4_PATH): the combinations with it are left out.')
        found = [c for c in found if 'd4' not in c]
    if options.only:
        found = [c for c in found if ' + '.join(asked[c]) in options.only]
        if len(found) != len(set(options.only)):
            sys.exit('--list shows the names of the combinations; those with d4 need --d4.')
    part, parts = map(int, options.shard.split('/'))
    # The large combinations are at the end, so that each part takes some of every size.
    found = found[part - 1::parts]
    if options.list:
        print(*(' + '.join(asked[c]) for c in found), f'{len(found)} combinations', sep='\n')
        return 0

    results = []
    with tempfile.TemporaryDirectory(prefix='flamapy-', ignore_cleanup_errors=True) as folder:
        runner = Runner(options, Path(folder).resolve())
        with ThreadPoolExecutor(options.jobs) as pool:
            # The largest first: they take longer.
            for result in pool.map(lambda c: runner.test(c, asked[c]), reversed(found)):
                results.append(result)
                state = 'FAILED' if result['problems'] else 'ok'
                print(f'[{len(results)}/{len(found)}] {state} {" + ".join(result["asked"])} '
                      f'({result["seconds"]} s)', *result['problems'], sep='\n  ', flush=True)
    if options.results:
        options.results.mkdir(parents=True, exist_ok=True)
        (options.results / f'results-{part}-{parts}.jsonl').write_text(
            ''.join(json.dumps(r) + '\n' for r in results), encoding='utf-8')
    failed = sum(bool(r['problems']) for r in results)
    problems = compare(results)
    print(*problems, f'{len(results)} combinations, {failed} failed, '
          f'{len(problems)} differences between them', sep='\n')
    return bool(failed or problems)


if __name__ == '__main__':
    sys.exit(main())
