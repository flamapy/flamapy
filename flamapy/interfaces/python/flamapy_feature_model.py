"""Descriptor-driven facade over the flamapy analysis operations.

The public operation methods are not written by hand. At import time :func:`_install_operations`
reads the :class:`OperationDescriptor`s discovered from the installed plugins
(:meth:`DiscoverMetamodels.available_operations`) and synthesises one method per operation, each
with a real signature and ``__doc__`` so the CLI and REST layers can keep introspecting the class.
Dropping a new operation into a plugin therefore extends the Python facade, the CLI and the REST API
for free. Backend resolution is dynamic (by fm-to-backend transformation extension), so there is no
per-operation or per-backend code here. Static typing is provided by a generated ``.pyi`` stub.

Since 3.0 every operation method returns an :class:`OperationResult` envelope (the payload is in
``.value``, or ``.unwrap()``) and a failing operation raises its :class:`FlamaException`. Calls
to a backend-selectable operation that name no backend are routed by the query planner.
"""
import contextlib
import inspect
import os
import threading
import time
from enum import Enum
from typing import Any, Collection, Dict, Iterator, Optional, Union

import dataclasses
import warnings

from flamapy.core.discover import DiscoverMetamodels
from flamapy.core.exceptions import (
    BackendBusy,
    FlamaException,
    NoCompatibleBackendError,
    OperationTimeout,
    PluginNotFound,
)
from flamapy.core.execution import Interruptible, Job, default_engine, run_and_wrap
from flamapy.core.isolation import Failures, IsolatedCall, first_result, shares_memory
from flamapy.core.models import VariabilityModel
from flamapy.core.models.language_level import LanguageLevel
from flamapy.core.operations import (
    OperationDescriptor,
    OperationResult,
    StreamingOperation,
)
from flamapy.core.operations.descriptor import PARTIAL_CONFIGURATION
from flamapy.core.planner import Plan
from flamapy.metamodels.configuration_metamodel.models import Configuration
from flamapy.metamodels.fm_metamodel.models import (
    FeatureModel,
    describe_malformations,
    find_malformations,
    malformed_model_error,
)
from flamapy.metamodels.fm_metamodel.transformations.constraint_support import (
    non_boolean_constraints,
)

class Backend(str, Enum):
    """Analysis backend identifier.

    Retained so the REST layer can offer a backend dropdown; the facade itself no longer switches on
    it — it resolves the backend dynamically to a transformation extension.
    """

    SAT = "sat"
    BDD = "bdd"
    Z3 = "z3"
    # Optional backends, installed via the flamapy extras of the same name
    # (e.g. pip install "flamapy[sharpsat]", or "flamapy[all-solvers]" for all three).
    SHARPSAT = "sharpsat"
    SDD = "sdd"
    DNNF = "dnnf"
    # The query planner picks the backend per operation, from the plugins' capability
    # manifests (language level, scale, cost). The default since flamapy 3.0; naming it
    # (or FLAMAPY_BACKEND=auto) asks for the default explicitly.
    AUTO = "auto"


# Facade backend name -> fm-to-backend transformation extension (the only non-identity mapping).
_BACKEND_ALIAS = {"sat": "pysat"}

# The solver libraries are not thread-safe: Z3 shares one global context, and dd parses
# every BDD expression with one module-level parser, so two threads building or querying the
# same kind of backend model corrupt each other (wrong results, or a crash of the whole
# interpreter). One process-wide lock per backend serialises that work; jobs on different
# backends still run concurrently.
_BACKEND_LOCKS: Dict[str, threading.RLock] = {}
_BACKEND_LOCKS_GUARD = threading.Lock()


def _backend_lock(extension: str) -> threading.RLock:
    with _BACKEND_LOCKS_GUARD:
        return _BACKEND_LOCKS.setdefault(extension, threading.RLock())


# The backends whose lock is held by a job that nobody waits for any more, by extension.
_ABANDONED: Dict[str, threading.Event] = {}
# An abandoned job that can be interrupted ends within this time; the others may take hours.
_ABANDONED_GRACE_SECONDS = 1.0
_LOCK_POLL_SECONDS = 0.05


@contextlib.contextmanager
def _using_backend(extension: str,
                   interrupt_event: Optional[threading.Event] = None) -> Iterator[None]:
    """Hold the lock of a backend, for a job that ``interrupt_event`` cancels if it has one.

    Waits for the calls that are using the backend, but not for an abandoned job: that raises
    BackendBusy."""
    lock = _backend_lock(extension)
    waited = 0.0
    while not lock.acquire(timeout=_LOCK_POLL_SECONDS):
        holder = _ABANDONED.get(extension)
        waited = waited + _LOCK_POLL_SECONDS if holder is not None and holder.is_set() else 0.0
        if waited > _ABANDONED_GRACE_SECONDS:
            raise BackendBusy(
                f"The {extension} backend is still in use by a job that was cancelled or timed "
                "out, and it cannot be interrupted. Use another backend, or give the jobs a "
                "timeout= so that they run in a process that can be stopped.")
    outer = _ABANDONED.get(extension)
    try:
        if interrupt_event is not None:
            _ABANDONED[extension] = interrupt_event
        yield
    finally:
        if outer is not None:
            _ABANDONED[extension] = outer
        else:
            _ABANDONED.pop(extension, None)
        lock.release()


def _forget_locks() -> None:
    """In a forked child: the threads that held the locks are not in it."""
    global _BACKEND_LOCKS_GUARD  # noqa: PLW0603  pylint: disable=global-statement
    _BACKEND_LOCKS_GUARD = threading.Lock()
    _BACKEND_LOCKS.clear()
    _ABANDONED.clear()


if hasattr(os, 'register_at_fork'):
    os.register_at_fork(after_in_child=_forget_locks)

# The keyword arguments that every operation takes and that are not about the analysis.
LIMIT_PARAMETERS = ('timeout', 'memory_limit_mb')

_TRUE_VALUES = ('1', 'true', 'yes', 'on')


def _env_flag(name: str) -> bool:
    return os.environ.get(name, '').strip().lower() in _TRUE_VALUES


def _partial_option(allow_partial_model: Optional[bool],
                    allow_approximate: Optional[bool]) -> Optional[bool]:
    """``allow_partial_model``, or its name in 2.9 with a deprecation warning."""
    if allow_approximate is None:
        return allow_partial_model
    if allow_partial_model is not None:
        raise FlamaException(
            'allow_approximate is the old name of allow_partial_model: pass only the new one.')
    warnings.warn(
        'allow_approximate is deprecated: it was renamed to allow_partial_model, because it is '
        'not about approximate algorithms.', DeprecationWarning, stacklevel=_caller_stacklevel())
    return allow_approximate


def _caller_stacklevel() -> int:
    """The ``warnings.warn`` stacklevel, for its caller, of the first frame outside this module:
    the user's call, whichever facade entry point (operation method, iter_configurations) it
    went through."""
    frame = inspect.currentframe()
    frame = frame.f_back if frame is not None else None  # the function calling warnings.warn
    level = 1
    while frame is not None and frame.f_globals.get('__name__') == __name__:
        frame = frame.f_back
        level += 1
    return level


@dataclasses.dataclass(frozen=True)
class _Route:
    """How one call's backend was chosen. It travels with the call (never stored on the
    facade), so concurrent ``run_async`` jobs on one facade cannot see each other's."""
    # The backend name as requested or fixed; None for an fm-level operation.
    name: Optional[str] = None
    # True when the query planner chooses (no backend named, or backend='auto').
    auto: bool = False
    # None (fixed backend), 'explicit', or 'auto: <planner rationale>'.
    planner: Optional[str] = None
    # Set when a fixed-backend operation's backend ignores part of the model (its manifest
    # does not support the model's language level): the warning to emit; the result is
    # then not exact, for the reason in ``caveat``.
    level_gap: Optional[str] = None
    caveat: Optional[str] = None
    # Set when an explicitly requested backend does not support the model's language level:
    # the reason the call raises NoCompatibleBackendError when it is prepared.
    refusal: Optional[str] = None
    # The plugins that the planner must not choose any more, with what happened to each.
    failed: Failures = ()
    # Of a run_async job: set when nobody waits for it any more.
    interrupt_event: Optional[threading.Event] = None


def _stamp(envelope: OperationResult[Any], route: _Route, model: VariabilityModel,
           caveats: tuple[str, ...]) -> OperationResult[Any]:
    """Record on a result envelope how its backend was chosen and why it may not be exact."""
    if route.planner is not None:
        envelope = dataclasses.replace(envelope, planner=route.planner)
    envelope = envelope.with_caveats(
        *caveats, *([route.caveat] if route.caveat is not None else []))
    if getattr(model, '_flamapy_cache_hit', False):
        envelope = dataclasses.replace(envelope, cache_hit=True)
    return envelope


def _warn_level_gap(route: _Route) -> None:
    if route.level_gap is not None:
        warnings.warn(route.level_gap, UserWarning, stacklevel=_caller_stacklevel())


def _check_inputs(descriptor: OperationDescriptor, call_kwargs: Dict[str, Any]) -> None:
    """Raise InvalidInput here, naming the input, and not inside the solver."""
    for input_spec in descriptor.inputs:
        if input_spec.required or input_spec.name in call_kwargs:
            input_spec.check(call_kwargs.get(input_spec.name))


def _run_in_child(facade: 'FLAMAFeatureModel', backend_models: Dict[str, VariabilityModel],
                  operation: str, call_kwargs: Dict[str, Any],
                  failed: Failures) -> OperationResult[Any]:
    """What the process of a call with limits runs."""
    facade._backend_models = backend_models  # pylint: disable=protected-access
    descriptor = getattr(type(facade), operation)._facade_descriptor
    return facade._run_here(descriptor, call_kwargs, failed)  # pylint: disable=protected-access


class FLAMAFeatureModel:
    """A feature model together with the analysis operations discovered from the installed plugins.

    Operation methods are generated from their OperationDescriptors (see the module docstring); call
    them as normal methods, e.g. ``FLAMAFeatureModel(path).satisfiable()``.
    """

    def __init__(self, model_path: str, backend: Optional[str] = None, *,  # noqa: PLR0913
                 allow_partial_model: Optional[bool] = None,
                 allow_malformed_model: Optional[bool] = None,
                 raise_errors: Optional[bool] = None,
                 allow_approximate: Optional[bool] = None) -> None:
        """``model_path`` is the filesystem path to the model (UVL, FaMaXML or FeatureIDE).

        ``backend`` optionally pins a workspace-wide backend ("sat", "bdd" or "z3", plus
        "sharpsat"/"sdd"/"dnnf" when the corresponding optional flamapy extra is installed)
        for every operation that supports more than one. When left as ``None`` (and
        ``FLAMAPY_BACKEND`` is unset) the query planner chooses the backend per operation,
        the one with the lowest estimated time on the model. A per-call ``backend=`` overrides both.

        The planner only picks exact implementations; the approximate ones (e.g. sharpsat's
        ApproxMC counting, or the structural core features that ignore cross-tree
        constraints) run when their backend is named. ``allow_partial_model`` lets a pinned
        backend that does not support the model's language level (e.g. ``'sat'`` on a model
        with arithmetic constraints) analyse the part of the model it supports, with a
        warning and a result marked inexact; by default that call raises
        ``NoCompatibleBackendError``. ``None`` falls back to ``FLAMAPY_ALLOW_PARTIAL_MODEL=1``;
        a per-call ``allow_partial_model=`` overrides both. ``allow_approximate`` is its
        deprecated name.

        A malformed model raises ``MalformedModelError``: one that does not say which model its
        author meant, because it repeats a feature, or an attribute in a feature, uses in a
        constraint something that is not declared, or imports a model that is not there. (A
        model without products is well formed: that is what ``satisfiable`` tells.)
        ``allow_malformed_model`` reads it anyway, with a warning, and its results are marked
        inexact, with the problems in ``caveats``. ``None`` falls back to
        ``FLAMAPY_ALLOW_MALFORMED_MODEL=1``.

        ``raise_errors`` is accepted for compatibility with 2.9 and has no effect: since 3.0
        a failing operation always raises its ``FlamaException``. ``raise_errors=False``
        warns that it is ignored.

        The flags are keyword-only.
        """
        self.model_path = model_path
        self.discover_metamodel = DiscoverMetamodels()
        if allow_malformed_model is None:
            allow_malformed_model = _env_flag('FLAMAPY_ALLOW_MALFORMED_MODEL')
        self.fm_model = self._read(model_path, allow_malformed_model)
        if self.fm_model.malformations:
            warnings.warn(
                f"Malformed model: {describe_malformations(self.fm_model.malformations)}. The "
                "analysis results on it may not be exact.", UserWarning, stacklevel=2)
        if raise_errors is False:
            warnings.warn(
                "raise_errors=False is ignored: since flamapy 3.0 a failing operation always "
                "raises its FlamaException. The parameter will be removed.",
                DeprecationWarning, stacklevel=2)
        self.backend = Backend(backend) if backend is not None else None
        self.allow_partial_model = _partial_option(allow_partial_model, allow_approximate)
        self._backend_models: Dict[str, VariabilityModel] = {}
        # The envelope the last executed operation returned (value, plugin, backend, exact,
        # wall time, model hash, planner).
        self.last_result: Optional[OperationResult] = None
        self._model_language_level: Optional[LanguageLevel] = None

    def _read(self, model_path: str, allow_malformed_model: bool) -> FeatureModel:
        model = self.discover_metamodel.use_transformation_t2m(
            model_path, "fm", allow_malformed_model=allow_malformed_model).resolve_imports()
        # The UVL reader checks the model itself, and knows the lines of the problems.
        problems = model.malformations
        if problems is None:
            problems = model.malformations = find_malformations(model)
        if problems and not allow_malformed_model:
            raise malformed_model_error(problems)
        return model

    def _as_configuration(
        self, configuration: Union[str, Dict[str, Any], Configuration]
    ) -> Configuration:
        """Resolve a configuration argument into a Configuration model.

        Accepts a path to a configuration file (read via the configuration transformation), a
        ``{feature: value}`` mapping, or an already-built Configuration.
        """
        if isinstance(configuration, Configuration):
            return configuration
        if isinstance(configuration, dict):
            return Configuration(configuration)
        return self.discover_metamodel.use_transformation_t2m(configuration, "configuration")

    def _with_all_decisions(self, configuration: Configuration) -> Configuration:
        """A full configuration, with False for the features of the model that it leaves out.
        Any other one, as it is."""
        if not configuration.is_full:
            return configuration
        elements = dict.fromkeys(
            (feature.name for feature in self.fm_model.get_features()), False)
        return Configuration({**elements, **configuration.elements})

    def _route(self, descriptor: OperationDescriptor, backend_arg: Optional[str],
               allow_partial_model: Optional[bool] = None) -> _Route:
        """Decide which backend a call runs on, without building anything.

        A backend-selectable operation runs on the backend pinned by the per-call
        ``backend=`` > the workspace backend > the ``FLAMAPY_BACKEND`` environment
        variable; with none of them (or ``'auto'``) the query planner chooses. An explicit
        backend that does not support the model's language level is refused, unless
        approximate results are allowed: it then analyses the part of the model it supports,
        with a warning, and the result is marked inexact. Any other operation runs on its
        fixed backend, or on the feature model when it has none.
        """
        if not descriptor.selectable_backend:
            fixed = descriptor.default_backend
            if fixed is None:
                return _Route()
            gap = self._level_gap(fixed, selectable=False)
            return _Route(name=fixed, level_gap=gap,
                          caveat=self._partial_caveat(fixed) if gap is not None else None)
        explicit = backend_arg or self.backend or os.environ.get('FLAMAPY_BACKEND')
        name = explicit.value if isinstance(explicit, Backend) else explicit
        if not name or name == Backend.AUTO.value:
            return _Route(name=Backend.AUTO.value, auto=True)
        gap = self._level_gap(name, selectable=True)
        if gap is not None and self._partial_allowed(allow_partial_model):
            return _Route(name=name, planner='explicit',
                          level_gap=self._level_gap(name, selectable=False),
                          caveat=self._partial_caveat(name))
        return _Route(name=name, planner='explicit', refusal=gap)

    def _partial_caveat(self, name: str) -> str:
        """The caveat of a result of a backend that does not support the whole model."""
        ignored = len(non_boolean_constraints(self.fm_model))
        if not ignored:
            return f"partial model: the '{name}' backend does not support all of it"
        return f"partial model: the '{name}' backend ignored {ignored} constraint(s)"

    def _malformed_caveats(self) -> tuple[str, ...]:
        problems = self.fm_model.malformations
        return (f'malformed model: {describe_malformations(problems)}',) if problems else ()

    def _level_gap(self, name: str, selectable: bool) -> Optional[str]:
        """Why ``name`` cannot reason over the whole model (its manifest does not support
        the model's language level, e.g. sat/bdd ignore arithmetic constraints), or None.

        For an explicitly requested backend the call raises NoCompatibleBackendError with
        this reason, as the planner does when no installed plugin supports the model (unless
        approximate results are allowed). For a fixed-backend operation it is a warning, and
        the result is marked inexact.
        """
        extension = _BACKEND_ALIAS.get(name, name)
        try:
            manifest = self.discover_metamodel.plugins.get_plugin_by_extension(extension).manifest
        except PluginNotFound:
            return None  # an unknown backend fails later, when its model is built
        model_level = self._language_level()
        if manifest.supports(model_level):
            return None
        if not selectable:
            return (f"The '{name}' backend supports ({manifest.supported_level}), but this "
                    f"model is ({model_level}): constraints beyond the backend's level are "
                    "ignored, so the result is not exact.")
        advice = " Leave the backend unset to let the query planner choose one that does"
        if self._z3_supports(model_level) and name != Backend.Z3.value:
            advice = " Use backend='z3', or leave the backend unset to let the planner choose"
        return (f"The '{name}' backend supports ({manifest.supported_level}), but this model "
                f"is ({model_level}): it would ignore the constraints beyond its level.{advice}"
                ", or pass allow_partial_model=True to analyse the part of the model it "
                "supports.")

    def _z3_supports(self, model_level: LanguageLevel) -> bool:
        try:
            plugin = self.discover_metamodel.plugins.get_plugin_by_extension(Backend.Z3.value)
        except PluginNotFound:
            return False
        return plugin.manifest.supports(model_level)

    def _model_for(
        self, descriptor: OperationDescriptor, route: _Route, inputs: Dict[str, Any],
    ) -> tuple[VariabilityModel, _Route]:
        """Build the route's target model, lazily transforming (and caching) fm->backend.

        A backend name is mapped to a transformation extension (only ``sat -> pysat``
        differs) and cached per extension. Returns the route too: for ``'auto'`` it now
        carries the planner's rationale.
        """
        if route.name is None:
            return self.fm_model, route
        if route.refusal is not None:
            raise NoCompatibleBackendError(route.refusal)
        if route.auto:
            return self._model_via_planner(descriptor, route, inputs)
        return self._backend_model(
            _BACKEND_ALIAS.get(route.name, route.name), route.interrupt_event), route

    def _backend_model(self, extension: str,
                       interrupt_event: Optional[threading.Event] = None) -> VariabilityModel:
        if extension == self.fm_model.get_extension():
            return self.fm_model
        return self._transformed(self.fm_model, extension, interrupt_event)

    def _transformed(self, source: VariabilityModel, extension: str,
                     interrupt_event: Optional[threading.Event] = None) -> VariabilityModel:
        """The cached ``extension`` model, built from ``source`` once even under concurrency."""
        with _using_backend(extension, interrupt_event):
            if extension not in self._backend_models:
                self._backend_models[extension] = (
                    self.discover_metamodel.use_transformation_m2m(source, extension))
            return self._backend_models[extension]

    def _language_level(self) -> LanguageLevel:
        if self._model_language_level is None:
            self._model_language_level = self.fm_model.language_level()
        return self._model_language_level

    def _partial_allowed(self, per_call: Optional[bool]) -> bool:
        """Per-call flag > the model's setting > the FLAMAPY_ALLOW_PARTIAL_MODEL variable."""
        if per_call is not None:
            return per_call
        if self.allow_partial_model is not None:
            return self.allow_partial_model
        return (_env_flag('FLAMAPY_ALLOW_PARTIAL_MODEL')
                or _env_flag('FLAMAPY_ALLOW_APPROXIMATE'))  # its deprecated name

    def _plan_operation(self, operation_name: str,
                        inputs: Optional[Dict[str, Any]] = None,
                        exclude: Collection[str] = ()) -> Plan:
        """Ask the query planner which backend should run ``operation_name`` on this model
        with these inputs.

        The backend models this facade has already built count as free for the planner.
        """
        return self.discover_metamodel.plan_operation(
            operation_name, self.fm_model,
            model_level=self._language_level(),
            available_models=set(self._backend_models),
            inputs=inputs,
            exclude=exclude,
        )

    def plan(self, operation: str) -> Plan:
        """Which backend the query planner would run ``operation`` on this model, and why.

        Returns the planner's :class:`~flamapy.core.planner.Plan` (plugin, target extension,
        transformation chain, rationale, estimated cost in ms, alternatives) without running
        anything. Raises :class:`~flamapy.core.exceptions.NoCompatibleBackendError` when no
        installed plugin can run the operation on this model, and ``FlamaException`` when
        ``operation`` is not a backend-selectable facade operation. Approximate
        implementations are never planned: name their backend in the call to use them.
        """
        method = getattr(type(self), operation, None)
        descriptor = getattr(method, '_facade_descriptor', None)
        if descriptor is None or not descriptor.selectable_backend:
            raise FlamaException(f"'{operation}' is not a backend-selectable facade operation.")
        return self._plan_operation(operation)

    def _model_via_planner(self, descriptor: OperationDescriptor, route: _Route,
                           inputs: Dict[str, Any]) -> tuple[VariabilityModel, _Route]:
        """The model of the backend the planner chooses or, when it cannot be built (e.g. its
        encoding is too large), of the next one."""
        failed = dict(route.failed)
        first_error: Optional[BaseException] = None
        while True:
            try:
                chosen = self._plan_operation(descriptor.name, inputs, tuple(failed))
            except NoCompatibleBackendError:
                if first_error is not None:
                    raise first_error  # pylint: disable=raise-missing-from
                raise
            model: VariabilityModel = self.fm_model
            try:
                for _, destination in chosen.transformation_chain:
                    model = self._transformed(model, destination, route.interrupt_event)
            except (FlamaException, MemoryError, RecursionError) as error:
                first_error = first_error or error
                failed[chosen.plugin_name] = (
                    f'its model could not be built ({type(error).__name__}: {error})')
                continue
            planner = '; '.join([
                f'auto: {chosen.rationale}',
                *(f'chosen after {name}: {reason}' for name, reason in failed.items())])
            return model, dataclasses.replace(
                route, planner=planner, failed=tuple(failed.items()))

    def _prepare_operation(
        self, descriptor: OperationDescriptor, backend_arg: Optional[str],
        call_kwargs: Dict[str, Any], allow_partial_model: Optional[bool] = None,
        route: Optional[_Route] = None,
    ) -> tuple[Any, VariabilityModel, _Route]:
        """Resolve the target model and a fully input-wired operation instance.

        ``route`` is passed by a caller that already decided it (and warned) on the user's
        thread; otherwise it is decided, and its warning emitted, here.
        """
        if route is None:
            route = self._route(descriptor, backend_arg, allow_partial_model)
            _warn_level_gap(route)
        model, route = self._model_for(descriptor, route, call_kwargs)
        operation = self.discover_metamodel.get_operation(model, descriptor.operation)
        if descriptor.input_adapter is not None:
            descriptor.input_adapter(operation, self, call_kwargs)
        else:
            for input_spec in descriptor.inputs:
                value = call_kwargs.get(input_spec.name)
                if value is None:
                    continue
                if input_spec.kind == 'configuration':
                    value = self._as_configuration(value)
                if input_spec.name == PARTIAL_CONFIGURATION.name:
                    value = self._with_all_decisions(value)
                if input_spec.setter is not None:
                    if not hasattr(operation, input_spec.setter):
                        raise NoCompatibleBackendError(
                            f"'{descriptor.name}' with the '{route.name}' backend does not take "
                            f"the input '{input_spec.name}'. Leave the backend unset to let the "
                            "query planner choose one that does.")
                    getattr(operation, input_spec.setter)(value)
        return operation, model, route

    def _run_operation(
        self, descriptor: OperationDescriptor, call_kwargs: Dict[str, Any]
    ) -> Any:
        """Resolve model + operation, wire inputs, execute, and return the result envelope.

        Since 3.0 the :class:`OperationResult` envelope is the return value (``.value`` holds
        the payload), and a :class:`FlamaException` raised while preparing or running the
        operation propagates to the caller.
        """
        self.last_result = None
        _check_inputs(descriptor, call_kwargs)
        limits = {name: call_kwargs.pop(name, None) for name in LIMIT_PARAMETERS}
        if any(limit is not None for limit in limits.values()):
            envelope = self._run_isolated(descriptor, call_kwargs, limits)
        else:
            envelope = self._run_here(descriptor, call_kwargs)
        self.last_result = envelope
        return envelope

    def _run_isolated(self, descriptor: OperationDescriptor, call_kwargs: Dict[str, Any],
                      limits: Dict[str, Any], cancel_event: Optional[threading.Event] = None,
                      warn: bool = True) -> OperationResult[Any]:
        """Run the operation, with the choice and the construction of its backend model, in a
        process that is stopped at the limits.

        The child starts with the backend models of this object, except those that another
        thread is using now; those it builds are lost with it.

        When the planner chooses the backend and its process fails, the next one is tried. If
        half of the time has passed without an answer, the next one starts too, and the first
        that ends gives the result."""
        timeout = limits['timeout']
        start = time.monotonic()

        def attempt(failed: Failures) -> IsolatedCall:
            left = dict(limits)
            if timeout is not None and failed:
                left['timeout'] = max(timeout - (time.monotonic() - start), _LOCK_POLL_SECONDS)
            return self._start_isolated(descriptor, call_kwargs, left, failed)

        # Two processes at a time would use twice the memory that the caller allows.
        second_after = (timeout / 2 if timeout is not None and limits['memory_limit_mb'] is None
                        else None)
        call, envelope = first_result(self._planned_plugins(descriptor, call_kwargs), attempt,
                                      second_after=second_after, cancel_event=cancel_event)
        if warn:
            for message, category in call.warnings:
                warnings.warn(message, category, stacklevel=_caller_stacklevel())
        result: OperationResult[Any] = envelope
        return result

    def _planned_plugins(self, descriptor: OperationDescriptor,
                         call_kwargs: Dict[str, Any]) -> tuple[str, ...]:
        """The plugins that can run the call, best first, when the planner chooses. Otherwise,
        or if there is none, one name that stands for the only attempt."""
        if self._route(descriptor, call_kwargs.get('backend')).auto:
            try:
                chosen = self._plan_operation(descriptor.name, call_kwargs)
                return (chosen.plugin_name, *chosen.alternatives)
            except NoCompatibleBackendError:
                pass  # raised again in the child, as without limits
        return ('the backend',)

    def _start_isolated(self, descriptor: OperationDescriptor, call_kwargs: Dict[str, Any],
                        limits: Dict[str, Any], failed: Failures) -> IsolatedCall:
        held = [lock for lock in map(_backend_lock, list(self._backend_models))
                if lock.acquire(blocking=False)]
        free = {extension: model for extension, model in list(self._backend_models.items())
                if _backend_lock(extension) in held and shares_memory()}
        try:
            return IsolatedCall(_run_in_child, self, free, descriptor.name, call_kwargs, failed,
                                label=f"'{descriptor.name}'", **limits)
        finally:
            for lock in held:
                lock.release()

    def __getstate__(self) -> Dict[str, Any]:
        """Without what cannot leave the process: the plugins and the solver models."""
        return {**self.__dict__, 'discover_metamodel': None, '_backend_models': {},
                'last_result': None}

    def __setstate__(self, state: Dict[str, Any]) -> None:
        self.__dict__.update(state)
        self.discover_metamodel = DiscoverMetamodels()

    def _run_here(
        self, descriptor: OperationDescriptor, call_kwargs: Dict[str, Any], failed: Failures = (),
    ) -> OperationResult[Any]:
        backend_arg = call_kwargs.pop('backend', None)
        allow_partial_model = _partial_option(
            call_kwargs.pop('allow_partial_model', None),
            call_kwargs.pop('allow_approximate', None))
        route = dataclasses.replace(
            self._route(descriptor, backend_arg, allow_partial_model), failed=failed)
        _warn_level_gap(route)
        operation, model, route = self._prepare_operation(
            descriptor, backend_arg, call_kwargs, allow_partial_model, route)
        # The hash is always the source feature model's (memoized there), whichever
        # backend model the operation actually runs on.
        with _using_backend(model.get_extension()):
            envelope = run_and_wrap(
                operation, model,
                operation_name=descriptor.name, plugin=self._plugin_name_for(model),
                model_hash=self.fm_model.canonical_hash())
        if descriptor.result_adapter is not None:
            envelope = dataclasses.replace(
                envelope, value=descriptor.result_adapter(envelope.value))
        return _stamp(envelope, route, model, self._malformed_caveats())

    def _plugin_name_for(self, model: VariabilityModel) -> Optional[str]:
        try:
            return self.discover_metamodel.plugins.get_plugin_by_variability_model(model).name
        except PluginNotFound:
            return None

    def run_async(self, operation: str, **kwargs: Any) -> Job:
        """Run a facade operation asynchronously; returns a :class:`Job` immediately.

        ``operation`` is the facade name (e.g. ``'configurations_number'``); ``kwargs``
        are the same arguments the synchronous method takes (including ``backend=``).
        ``job.result(timeout=...)`` waits for the value, raising ``OperationTimeout`` on
        expiry (after requesting cooperative cancellation); errors are raised, as by the
        synchronous methods.

        Everything after choosing the backend runs inside the job — including the
        fm->backend transformation (e.g. BDD compilation, often the expensive step on large
        models) — so the timeout covers it and preparation errors (unknown backend,
        invalid inputs, a backend that does not support the model) are raised by
        ``job.result()``. The envelope (``job.envelope()``) is the one the synchronous method
        returns; the warning about a fixed backend that ignores part of the model is emitted
        here, by the call itself.

        A job runs in a thread, so one that is inside solver code goes on after it is
        cancelled, and until it ends the other calls to its backend raise ``BackendBusy``. With
        ``timeout=`` or ``memory_limit_mb=`` here it runs in a process, which is stopped at the
        limit and also by ``job.cancel()`` and an expired ``job.result(timeout=...)``.
        """
        method = getattr(type(self), operation, None)
        descriptor = getattr(method, '_facade_descriptor', None)
        if descriptor is None or getattr(method, '_facade_kind', None) != 'operation':
            raise FlamaException(f"'{operation}' is not a facade analysis operation.")
        call_kwargs = dict(kwargs)
        _check_inputs(descriptor, call_kwargs)
        backend_arg = call_kwargs.pop('backend', None)
        allow_partial_model = _partial_option(
            call_kwargs.pop('allow_partial_model', None),
            call_kwargs.pop('allow_approximate', None))
        # Decided (and warned about) on the caller's thread: the route belongs to this job
        # alone, and a warning raised from the worker would point into the thread pool.
        limits = {name: call_kwargs.pop(name, None) for name in LIMIT_PARAMETERS}
        route = self._route(descriptor, backend_arg, allow_partial_model)
        _warn_level_gap(route)

        if any(limit is not None for limit in limits.values()):
            limited = {**call_kwargs, 'backend': backend_arg,
                       'allow_partial_model': allow_partial_model}
            return default_engine().submit_call(lambda interrupt_event: self._run_isolated(
                descriptor, limited, limits, interrupt_event, warn=False))

        def task(interrupt_event: threading.Event) -> OperationResult[Any]:
            prepared, model, job_route = self._prepare_operation(
                descriptor, backend_arg, call_kwargs, allow_partial_model,
                dataclasses.replace(route, interrupt_event=interrupt_event))
            if interrupt_event.is_set():
                # The deadline expired (or cancel() was called) during preparation: the
                # caller has already given up, so don't start the operation at all.
                raise OperationTimeout(
                    f"'{descriptor.name}' was cancelled before execution started.")
            if isinstance(prepared, Interruptible):
                prepared.set_interrupt_event(interrupt_event)
            with _using_backend(model.get_extension(), interrupt_event):
                if interrupt_event.is_set():  # gave up while waiting for the backend
                    raise OperationTimeout(
                        f"'{descriptor.name}' was cancelled before execution started.")
                envelope = run_and_wrap(
                    prepared, model,
                    operation_name=descriptor.name, plugin=self._plugin_name_for(model),
                    model_hash=self.fm_model.canonical_hash())
            return _stamp(envelope, job_route, model, self._malformed_caveats())

        return default_engine().submit_call(task, result_adapter=descriptor.result_adapter)

    def iter_configurations(
        self, backend: Optional[str] = None, *,
        partial_configuration_path: Union[str, Dict[str, Any], Configuration, None] = None,
    ) -> Iterator[Configuration]:
        """Iterate the valid configurations, yielding each as the solver produces it.

        Unlike :meth:`configurations` (routed by the planner, which keeps it on bdd), the
        backend defaults to ``sat`` — the streaming-capable implementation. Non-streaming
        backends fall back to full enumeration first. Errors are raised.

        ``partial_configuration_path`` is that of :meth:`configurations`.
        """
        descriptor = type(self).configurations._facade_descriptor  # type: ignore[attr-defined]
        inputs = {PARTIAL_CONFIGURATION.name: partial_configuration_path}
        _check_inputs(descriptor, inputs)
        operation, model, _ = self._prepare_operation(descriptor, backend or 'sat', inputs)
        if isinstance(operation, StreamingOperation):
            return operation.iter_execute(model)
        with _using_backend(model.get_extension()):
            operation.execute(model)
        return iter(operation.get_result())


# One discovery instance, reused to install the operations and to run producers (which have no
# per-facade instance to hold their own).
_DISCOVERY = DiscoverMetamodels()


def _run_producer(
    descriptor: OperationDescriptor, call_kwargs: Dict[str, Any]
) -> OperationResult[Any]:
    """Run a 'producer' operation — one that *creates* a model instead of analysing one.

    Producers take no input model, so the operation is instantiated directly and executed with
    no model. Same contract as :meth:`FLAMAFeatureModel._run_operation`: the envelope is
    returned and errors raise.
    """
    operation_class = next(
        (op for op in _DISCOVERY.get_operations() if op.__name__ == descriptor.operation), None)
    if operation_class is None:
        raise FlamaException(f"Operation '{descriptor.operation}' was not discovered")
    _check_inputs(descriptor, call_kwargs)
    operation = operation_class()
    for input_spec in descriptor.inputs:
        value = call_kwargs.get(input_spec.name)
        if value is not None and input_spec.setter is not None:
            getattr(operation, input_spec.setter)(value)
    envelope = run_and_wrap(operation, None, operation_name=descriptor.name)
    if descriptor.result_adapter is not None:
        envelope = dataclasses.replace(
            envelope, value=descriptor.result_adapter(envelope.value))
    return envelope


_SELECTABLE_NOTE = (
    '\n\n``backend`` pins the plugin that runs the operation; left unset (or ``"auto"``) the '
    'query planner chooses among the exact implementations. With ``allow_partial_model``, a pinned '
    "backend that does not support the model's language level analyses the part it supports "
    'instead of raising.')


_LIMITS_NOTE = (
    '\n\nWith ``timeout`` (seconds) or ``memory_limit_mb`` the operation, with the construction '
    'of its backend model, runs in a separate process that is stopped at the limit, which raises '
    '``OperationTimeout`` or ``MemoryLimitExceeded``.')


def _make_operation_method(descriptor: OperationDescriptor) -> Any:
    """Build a real callable from a descriptor.

    Operations become instance methods ``(self, *inputs[, backend])`` dispatching via
    ``_run_operation``; producers become plain functions ``(*inputs)`` (wrapped as a
    ``staticmethod`` by the installer) dispatching via ``_run_producer``.
    """
    producer = descriptor.kind == 'producer'
    parameters = [] if producer else [
        inspect.Parameter('self', inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    keyword_only = []
    for input_spec in descriptor.inputs:
        default = inspect.Parameter.empty if input_spec.required else input_spec.default
        (keyword_only if input_spec.keyword_only else parameters).append(inspect.Parameter(
            input_spec.name, inspect.Parameter.KEYWORD_ONLY if input_spec.keyword_only
            else inspect.Parameter.POSITIONAL_OR_KEYWORD,
            default=default, annotation=input_spec.type))
    if descriptor.selectable_backend:
        parameters.append(inspect.Parameter(
            'backend', inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None,
            annotation=Optional[str]))
    parameters.extend(keyword_only)
    if descriptor.selectable_backend:
        # Only meaningful with a named backend: let it ignore what it does not support.
        parameters.append(inspect.Parameter(
            'allow_partial_model', inspect.Parameter.KEYWORD_ONLY, default=None,
            annotation=Optional[bool]))
    if descriptor.kind == 'operation':
        parameters.extend(
            inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=None,
                              annotation=Optional[float])
            for name in LIMIT_PARAMETERS)
    signature = inspect.Signature(parameters)

    def method(*args: Any, **kwargs: Any) -> Any:
        # The 2.9 name of allow_partial_model works, but is not part of the signature.
        old_name = ({'allow_approximate': kwargs.pop('allow_approximate')}
                    if descriptor.selectable_backend and 'allow_approximate' in kwargs else {})
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        call_kwargs = {**bound.arguments, **old_name}
        if producer:
            return _run_producer(descriptor, call_kwargs)
        instance = call_kwargs.pop('self')
        return instance._run_operation(descriptor, call_kwargs)

    method.__name__ = descriptor.name
    method.__qualname__ = f'{FLAMAFeatureModel.__name__}.{descriptor.name}'
    method.__doc__ = (
        descriptor.doc + (_SELECTABLE_NOTE if descriptor.selectable_backend else '')
        + (_LIMITS_NOTE if descriptor.kind == 'operation' else ''))
    method.__signature__ = signature  # type: ignore[attr-defined]
    # Let the CLI/REST/tests tell analysis ops from producers/transformers without re-discovering.
    setattr(method, '_facade_kind', descriptor.kind)
    setattr(method, '_facade_descriptor', descriptor)
    return method


def _install_operations(cls: type) -> None:
    for name, descriptor in _DISCOVERY.available_operations().items():
        method = _make_operation_method(descriptor)
        setattr(cls, name, staticmethod(method) if descriptor.kind == 'producer' else method)


# Async/streaming API methods, not descriptor-generated operations: the CLI generator and
# the descriptor lock test filter on _facade_kind != 'operation'.
FLAMAFeatureModel.plan._facade_kind = 'api'  # type: ignore[attr-defined]
FLAMAFeatureModel.run_async._facade_kind = 'api'  # type: ignore[attr-defined]
FLAMAFeatureModel.iter_configurations._facade_kind = 'api'  # type: ignore[attr-defined]

_install_operations(FLAMAFeatureModel)
