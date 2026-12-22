import argparse
import os
import shutil
import sys
import textwrap
from functools import wraps
import inspect
from pathlib import Path
from shutil import copytree
from typing import Any, List, Tuple, Optional, Union, get_args, get_origin
from types import FunctionType

from flamapy.core.exceptions import FlamaException
from flamapy.interfaces.python.flamapy_feature_model import FLAMAFeatureModel

# List to store registered commands and their arguments
MANUAL_COMMANDS: List[Tuple[str, str, FunctionType, Tuple[Any, ...]]] = []

# Section headings for the no-args listing, keyed by the operations' default backend
# (None => the operation runs directly on the feature model tree). Backends not listed
# here (future plugins) get their own section headed by the backend name.
BACKEND_SECTIONS: List[Tuple[Optional[str], str]] = [
    (None, "Feature model operations (no solver required)"),
    ("sat", "SAT-based operations (pysat metamodel)"),
    ("bdd", "BDD-based operations (bdd metamodel)"),
    ("z3", "SMT-based operations (z3 metamodel)"),
    ("pysat_diagnosis", "Diagnosis operations (pysat_diagnosis metamodel)"),
]


def _summary(doc: str) -> str:
    """One-line summary of a docstring: whitespace collapsed, first sentence only."""
    collapsed = " ".join(doc.split())
    if not collapsed:
        return "(no description)"
    end = collapsed.find(". ")
    return collapsed[: end + 1] if end != -1 else collapsed


def command(name, description, *args):  # type: ignore
    def decorator(func):  # type: ignore
        MANUAL_COMMANDS.append((name, description, func, args))

        @wraps(func)
        def wrapper(*func_args, **func_kwargs):  # type: ignore
            return func(*func_args, **func_kwargs)

        return wrapper

    return decorator


def extract_commands(
    cls: type,
) -> List[Tuple[str, str, FunctionType, List[inspect.Parameter], Any]]:
    commands = []
    for name, method in inspect.getmembers(cls, predicate=inspect.isfunction):
        if name.startswith("_"):
            continue
        if getattr(method, "_facade_kind", "operation") != "operation":
            # producers/transformers return models: Python API and REST (as UVL), not the CLI
            continue
        docstring: Optional[str] = method.__doc__
        signature = inspect.signature(method)
        # Exclude 'self' from parameters
        parameters = list(signature.parameters.values())[1:]  # Skip 'self'
        descriptor = getattr(method, "_facade_descriptor", None)
        commands.append((name, docstring or "", method, parameters, descriptor))
    return commands


@command(
    "plan",
    "Shows which backend the query planner would pick for an operation on a model. "
    "The planner routes the operations by default; pass --backend <name> to pin a solver.",
    ("operation", str, "Facade operation name, e.g. configurations_number"),
    ("model_path", str, "Path to the feature model file"),
)
def plan_command(args):  # type: ignore
    fm = FLAMAFeatureModel(args.model_path, allow_malformed_model=args.allow_malformed_model)
    try:
        chosen = fm.plan(args.operation)
    except FlamaException as error:
        print(f"No compatible backend: {error}")
        return None
    data = chosen.to_dict(fm.fm_model.get_extension())
    print(f"operation:            {args.operation}")
    print(f"chosen backend:       {data['plugin']} (extension '{data['backend']}')")
    print(f"transformation chain: {' -> '.join(data['transformation_chain'])}")
    print(f"estimated cost:       {data['estimated_cost_ms']} ms (heuristic)")
    print(f"rationale:            {data['rationale']}")
    if data['alternatives']:
        print(f"alternatives:         {', '.join(data['alternatives'])}")
    return None


@command(
    "cache",
    "Inspects or clears the compilation-artifact cache (on by default: compiled backends "
    "such as BDDs persist across runs; set FLAMAPY_NO_CACHE=1 to opt out).",
    ("action", str, "'info' or 'clear'"),
)
def cache_command(args):  # type: ignore
    from flamapy.core import cache as artifact_cache  # noqa: PLC0415

    if args.action == "info":
        stats = artifact_cache.info()
        print(f"enabled:   {stats['enabled']} (set FLAMAPY_NO_CACHE=1 to opt out)")
        print(f"directory: {stats['directory']}")
        print(f"artifacts: {stats['artifacts']} ({stats['size_mb']} MB)")
    elif args.action == "clear":
        removed = artifact_cache.clear()
        print(f"removed {removed} artifact(s)")
    else:
        print(f"Unknown cache action '{args.action}'; use 'info' or 'clear'.")


@command(
    "generate_plugin",
    "Generates a new plugin skeleton to implement your custom operations. "
    "Run it from the path of the flamapy src directory.",
    ("name", str, "The plugin's name"),
    ("extension", str, "The extension to be registered with the flamapy ecosystem"),
    ("path", str, "The path to generate it"),
)
def generate_plugin(args):  # type: ignore
    name = args.name
    ext = args.extension
    dst = args.path
    src = "skel_metamodel/"

    # Check DST exist
    if not os.path.isdir(dst):
        print(f"Folder {dst} not exist")
        sys.exit()

    # Check DST is empty
    if len(os.listdir(dst)) != 0:
        print(f"Folder {dst} is not empty")
        sys.exit()

    # Check DST has permissions to WRITE
    if not os.access(dst, os.W_OK):
        print(f"Folder {dst} has not write permissions")
        sys.exit()

    # Generating structure
    print("Generating structure ...")

    copy_files = copytree(src, dst, dirs_exist_ok=True)

    for copy_file in Path(copy_files).glob("**/*"):
        if copy_file.is_dir():
            continue
        with open(copy_file, "r", encoding="utf-8") as file:
            lines = file.readlines()
        with open(copy_file, "w", encoding="utf-8") as filewrite:
            for line in lines:
                out_line = (line.replace("__NAME_LOWER__", name)
                            .replace("__NAME__", name.capitalize())
                            .replace("__EXT__", ext))
                filewrite.write(out_line)

    os.rename(
        os.path.join(dst, "flamapy/metamodels/__NAME__"),
        os.path.join(dst, f"flamapy/metamodels/{name}"),
    )
    print("Plugin generated!")


def resolve_annotation_type(annotation: Any) -> type:
    """Map a parameter annotation to a concrete type usable as an argparse 'type'.

    Unwraps Optional[X]/Union[X, None] to X; falls back to str for anything
    that is not a plain class (argparse requires a callable).
    """
    if annotation is inspect.Parameter.empty:
        return str
    if get_origin(annotation) is Union:
        args = [arg for arg in get_args(annotation) if arg is not type(None)]
        annotation = args[0] if args else str
    return annotation if isinstance(annotation, type) else str


def _add_malformed_option(subparser):  # type: ignore
    subparser.add_argument(
        "--allow_malformed_model", action="store_true", default=None,
        help="Analyse a model that is unclear (e.g. it repeats a feature) instead of rejecting it")


def setup_dynamic_commands(subparsers, dynamic_commands):  # type: ignore
    for name, docstring, method, parameters, _ in dynamic_commands:
        subparser = subparsers.add_parser(name, help=_summary(docstring), description=docstring)
        subparser.add_argument("model_path", type=str, help="Path to the feature model file")
        for param in parameters:
            arg_name = param.name
            if arg_name not in ["model_path"]:  # Avoid duplicates
                arg_type = resolve_annotation_type(param.annotation)
                if param.default == param.empty:  # Positional argument
                    subparser.add_argument(arg_name, type=arg_type, help=arg_type.__name__)
                elif arg_type is bool:  # Boolean flag (type=bool would parse 'False' as True)
                    # The 2.9 name of the option still works.
                    old_names = (["--allow_approximate"]
                                 if arg_name == "allow_partial_model" else [])
                    subparser.add_argument(
                        f"--{arg_name}", *old_names,
                        action=argparse.BooleanOptionalAction,
                        default=param.default,
                        help="Optional bool",
                    )
                else:  # Optional argument
                    subparser.add_argument(
                        f"--{arg_name}",
                        type=arg_type,
                        default=param.default,
                        help=f"Optional {arg_type.__name__}",
                    )
        _add_malformed_option(subparser)
        subparser.add_argument(
            "-v", "--verbose", action="store_true",
            help="Also print the result's provenance (plugin, backend, exact, wall time)")
        subparser.add_argument(
            "--timeout", type=float, default=None, metavar="SECONDS",
            help="Abort if the operation exceeds this wall-clock time (exit code 124)")
        subparser.set_defaults(func=method, method_name=name, parameters=parameters)


def setup_manual_commands(subparsers, manual_commands):  # type: ignore
    for name, description, func, args in manual_commands:
        subparser = subparsers.add_parser(name, help=_summary(description), description=description)
        for arg in args:
            arg_name, arg_type, arg_help = arg
            subparser.add_argument(arg_name, type=arg_type, help=arg_help)
        if any(arg[0] == "model_path" for arg in args):
            _add_malformed_option(subparser)
        subparser.set_defaults(func=func)


def _run_with_timeout(cls_instance, method_name, command_args, timeout):  # type: ignore
    """Run the operation asynchronously and enforce the wall-clock deadline (exit 124)."""
    from flamapy.core.exceptions import OperationTimeout  # noqa: PLC0415

    try:
        job = cls_instance.run_async(method_name, **command_args)
        result = job.result(timeout=timeout)
    except OperationTimeout as error:
        print(f"Timeout: {error}", file=sys.stderr)
        sys.exit(124)
    except FlamaException as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
    cls_instance.last_result = job.envelope()
    return result


def _print_provenance(envelope) -> None:  # type: ignore
    print("--- provenance ---", file=sys.stderr)
    print(f"operation: {envelope.operation}  plugin: {envelope.plugin}  "
          f"backend: {envelope.backend}", file=sys.stderr)
    print(f"exact: {envelope.exact}  wall_time: {envelope.wall_time:.6f}s  "
          f"cache_hit: {envelope.cache_hit}", file=sys.stderr)
    for caveat in envelope.caveats:
        print(f"caveat: {caveat}", file=sys.stderr)
    if envelope.planner is not None:
        print(f"planner: {envelope.planner}", file=sys.stderr)
    print(f"model_hash: {envelope.model_hash}", file=sys.stderr)


def _execute_dynamic(args: argparse.Namespace) -> None:
    cls_instance = FLAMAFeatureModel(
        args.model_path, allow_malformed_model=args.allow_malformed_model)
    method_parameters = [param.name for param in args.parameters]
    command_args = {k: v for k, v in vars(args).items() if k in method_parameters}
    descriptor = getattr(
        getattr(type(cls_instance), args.method_name), "_facade_descriptor", None)
    timeout = getattr(args, "timeout", None)
    if timeout is not None:
        result = _run_with_timeout(cls_instance, args.method_name, command_args, timeout)
    elif (getattr(descriptor, "streaming", False)
            and args.method_name == "configurations"
            and command_args.get("backend") == "sat"):
        # Explicitly-chosen streaming backend: print each configuration as the
        # solver produces it (the default bdd output is unchanged).
        for configuration in cls_instance.iter_configurations(backend="sat"):
            print(configuration)
        result = None
    else:
        method = getattr(cls_instance, args.method_name)
        # Facade methods return the OperationResult envelope; the CLI prints the value.
        result = method(**command_args).value
    if result is not None:
        print(result)
    if getattr(args, "verbose", False) and cls_instance.last_result is not None:
        _print_provenance(cls_instance.last_result)


def execute_command(args: argparse.Namespace) -> None:
    try:
        if hasattr(args, "method_name"):
            _execute_dynamic(args)
        else:
            func = args.func
            result = func(args)
            if result is not None:
                print(result)
    except FlamaException as flama_error:
        # Reading a model and operations raise instead of returning None (since 3.0).
        print(f"Error: {flama_error}", file=sys.stderr)
        sys.exit(1)
    except FileNotFoundError as fnf_error:
        print(f"File not found error: {fnf_error}")
    except TypeError as type_error:
        print(f"Type error: {type_error}")
    except ValueError as value_error:
        print(f"Value error: {value_error}")
    except KeyError as key_error:
        print(f"Key error: {key_error}")
    except AttributeError as attr_error:
        print(f"Attribute error: {attr_error}")


def _print_section(title: str, rows: List[Tuple[str, str]], column: int, width: int) -> None:
    print(f"{title}:")
    for label, summary in sorted(rows):
        lead = f"  {label:<{column}}  "
        wrapped = textwrap.wrap(summary, width=max(width - len(lead), 20)) or [""]
        print(lead + wrapped[0])
        for line in wrapped[1:]:
            print(" " * len(lead) + line)


def print_command_overview(dynamic_commands) -> None:  # type: ignore
    width = min(shutil.get_terminal_size().columns, 100)
    rows_by_backend: dict[Optional[str], List[Tuple[str, str]]] = {}
    for name, docstring, _, _, descriptor in dynamic_commands:
        backend = getattr(descriptor, "default_backend", None)
        label = name + (" *" if getattr(descriptor, "selectable_backend", False) else "")
        rows_by_backend.setdefault(backend, []).append((label, _summary(docstring)))
    manual_rows = [(name, _summary(description)) for name, description, _, _ in MANUAL_COMMANDS]

    all_rows = [row for rows in rows_by_backend.values() for row in rows] + manual_rows
    column = max((len(label) for label, _ in all_rows), default=0)

    sections = list(BACKEND_SECTIONS)
    known = {backend for backend, _ in sections}
    sections += [(backend, f"Operations on the {backend} backend")
                 for backend in sorted(rows_by_backend.keys() - known, key=str)]
    first = True
    for backend, title in sections:
        rows = rows_by_backend.get(backend)
        if not rows:
            continue
        if not first:
            print()
        _print_section(title, rows, column, width)
        first = False
    print()
    _print_section("Framework developers operations", manual_rows, column, width)
    print()
    print("Operations marked with * are routed by the query planner; --backend pins a solver.")
    print("Run 'flamapy <command> --help' for details, or 'flamapy --help' for the full list.")


def flamapy_cli() -> None:
    parser = argparse.ArgumentParser(description="FLAMA Feature Model CLI")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND", title="commands")

    dynamic_commands = extract_commands(FLAMAFeatureModel)
    setup_dynamic_commands(subparsers, dynamic_commands)
    setup_manual_commands(subparsers, MANUAL_COMMANDS)

    args = parser.parse_args()

    if args.command:
        execute_command(args)
    else:
        print_command_overview(dynamic_commands)
