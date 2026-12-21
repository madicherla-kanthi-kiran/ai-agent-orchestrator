"""Parallel DAG scheduler: dependencies, cycle detection, critical path.

Standard library only (``concurrent.futures`` threads). A task becomes
runnable as soon as all of its dependencies have succeeded, so
independent branches run in parallel instead of waiting for a whole
level to finish. Scheduling order is deterministic: whenever several
tasks are ready at once they are submitted in insertion order.

A task callable may take no arguments, or one argument — a dict mapping
each dependency name to its result::

    dag = Dag()
    dag.add_task("fetch", fetch, duration=2.0)
    dag.add_task("clean", clean, dependencies=("fetch",))
    dag.add_task("report", lambda deps: summarise(deps["clean"]),
                 dependencies=("clean",))
    result = dag.run(max_workers=4)
    result.results["report"]

``duration`` is an *estimate* used only for :meth:`Dag.critical_path`;
actual runtimes are measured separately in ``DagResult.durations``.
"""
import inspect
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from enum import Enum

__all__ = [
    "CriticalPath",
    "CycleError",
    "Dag",
    "DagError",
    "DagResult",
    "DagScheduler",
    "DuplicateTaskError",
    "Task",
    "TaskStatus",
    "UnknownDependencyError",
]


class DagError(ValueError):
    """Base class for malformed graphs (a ValueError for easy catching)."""


class DuplicateTaskError(DagError):
    pass


class UnknownDependencyError(DagError):
    def __init__(self, task, dependency):
        self.task = task
        self.dependency = dependency
        super().__init__(
            f"task '{task}' depends on unknown task '{dependency}'")


class CycleError(DagError):
    """The graph has a dependency cycle; ``cycle`` lists it, start repeated."""

    def __init__(self, cycle):
        self.cycle = list(cycle)
        super().__init__("dependency cycle: " + " -> ".join(self.cycle))


class TaskStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # never ran: a dependency failed/was skipped,
    #                      or fail-fast stopped scheduling


@dataclass(frozen=True)
class Task:
    name: str
    fn: object
    dependencies: tuple = ()
    duration: float = 1.0


@dataclass(frozen=True)
class CriticalPath:
    """Longest estimated-duration chain; unpacks as ``path, total``."""

    path: tuple
    total_duration: float

    def __iter__(self):
        yield list(self.path)
        yield self.total_duration


@dataclass
class DagResult:
    results: dict = field(default_factory=dict)    # name -> return value
    errors: dict = field(default_factory=dict)     # name -> exception
    statuses: dict = field(default_factory=dict)   # name -> TaskStatus
    durations: dict = field(default_factory=dict)  # name -> seconds run
    completion_order: list = field(default_factory=list)

    @property
    def success(self):
        return all(s is TaskStatus.SUCCEEDED for s in self.statuses.values())

    def raise_if_failed(self):
        """Re-raise the first failure (in completion order), else return self."""
        for name in self.completion_order:
            if name in self.errors:
                raise self.errors[name]
        return self


class Dag:
    """A set of named tasks with dependencies between them.

    Dependencies may name tasks added later (forward references); the
    graph is validated as a whole by :meth:`validate`, which every
    query and run calls first, so a cyclic or dangling graph never
    partially executes.
    """

    def __init__(self):
        self._tasks = {}  # name -> Task, insertion ordered

    # -- building -----------------------------------------------------------

    def add_task(self, name, fn, dependencies=(), duration=1.0):
        if not isinstance(name, str) or not name:
            raise DagError("task name must be a non-empty string")
        if name in self._tasks:
            raise DuplicateTaskError(f"duplicate task '{name}'")
        if not callable(fn):
            raise DagError(f"task '{name}' is not callable")
        if duration < 0:
            raise DagError("duration must be >= 0")
        deps = tuple(dict.fromkeys(dependencies))  # dedupe, keep order
        if name in deps:
            raise CycleError([name, name])
        self._tasks[name] = Task(name, fn, deps, float(duration))
        return self

    def __len__(self):
        return len(self._tasks)

    def __contains__(self, name):
        return name in self._tasks

    @property
    def names(self):
        return list(self._tasks)

    def task(self, name):
        return self._tasks[name]

    # -- validation / structure ----------------------------------------------

    def validate(self):
        """Raise on unknown dependencies or cycles; return self if sound."""
        for task in self._tasks.values():
            for dep in task.dependencies:
                if dep not in self._tasks:
                    raise UnknownDependencyError(task.name, dep)
        cycle = self._find_cycle()
        if cycle:
            raise CycleError(cycle)
        return self

    def _find_cycle(self):
        """DFS for a back edge; returns the cycle path or None.

        Iterative (deep graphs must not hit the recursion limit) and in
        insertion order, so the reported cycle is deterministic.
        """
        WHITE, GREY, BLACK = 0, 1, 2
        colour = {name: WHITE for name in self._tasks}
        for root in self._tasks:
            if colour[root] != WHITE:
                continue
            # Stack of (name, dependency-iterator); `path` mirrors GREY nodes.
            path = [root]
            colour[root] = GREY
            stack = [(root, iter(self._tasks[root].dependencies))]
            while stack:
                name, deps = stack[-1]
                advanced = False
                for dep in deps:
                    if colour[dep] == GREY:
                        start = path.index(dep)
                        return path[start:] + [dep]
                    if colour[dep] == WHITE:
                        colour[dep] = GREY
                        path.append(dep)
                        stack.append(
                            (dep, iter(self._tasks[dep].dependencies)))
                        advanced = True
                        break
                if not advanced:
                    colour[name] = BLACK
                    stack.pop()
                    path.pop()
        return None

    def topological_order(self):
        """Task names with every dependency before its dependents.

        Kahn's algorithm, ties broken by insertion order.
        """
        self.validate()
        indegree = {name: len(t.dependencies)
                    for name, t in self._tasks.items()}
        dependents = self._dependents()
        position = {name: i for i, name in enumerate(self._tasks)}
        ready = [n for n in self._tasks if indegree[n] == 0]
        order = []
        while ready:
            name = ready.pop(0)
            order.append(name)
            for nxt in dependents[name]:
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    ready.append(nxt)
            # Keep the ready set in insertion order for determinism.
            ready.sort(key=position.__getitem__)
        return order

    def _dependents(self):
        dependents = {name: [] for name in self._tasks}
        for task in self._tasks.values():
            for dep in task.dependencies:
                if dep in dependents:
                    dependents[dep].append(task.name)
        return dependents

    def levels(self):
        """Tasks grouped by longest dependency chain above them.

        Level 0 has no dependencies; every task in level k depends only
        on levels < k, so a level could run fully in parallel. (The
        scheduler itself is finer-grained: it starts a task the moment
        its own dependencies finish.)
        """
        order = self.topological_order()
        depth = {}
        for name in order:
            deps = self._tasks[name].dependencies
            depth[name] = 0 if not deps else 1 + max(depth[d] for d in deps)
        grouped = [[] for _ in range(max(depth.values(), default=-1) + 1)]
        for name in self._tasks:  # insertion order within a level
            grouped[depth[name]].append(name)
        return grouped

    def critical_path(self):
        """Longest chain by estimated ``duration`` -> CriticalPath.

        This is the lower bound on wall-clock time with unlimited
        workers. Ties break toward earlier-inserted tasks.
        """
        order = self.topological_order()
        position = {n: i for i, n in enumerate(self._tasks)}
        best_total = {}   # name -> longest chain ending at name (inclusive)
        best_prev = {}    # name -> previous task on that chain, or None
        for name in order:
            task = self._tasks[name]
            prev, prev_total = None, 0.0
            for dep in sorted(task.dependencies, key=position.__getitem__):
                if best_total[dep] > prev_total:
                    prev, prev_total = dep, best_total[dep]
            best_prev[name] = prev
            best_total[name] = prev_total + task.duration
        if not order:
            return CriticalPath((), 0.0)
        end = max(order, key=lambda n: (best_total[n], -position[n]))
        path = []
        while end is not None:
            path.append(end)
            end = best_prev[end]
        path.reverse()
        return CriticalPath(tuple(path), best_total[path[-1]])

    # -- running --------------------------------------------------------------

    def run(self, max_workers=None, fail_fast=False):
        """Execute with a thread pool; see :class:`DagScheduler`."""
        return DagScheduler(max_workers=max_workers).run(
            self, fail_fast=fail_fast)


def _call_task(fn, dep_results):
    """Call ``fn()`` or ``fn(dep_results)``, whichever its signature takes."""
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return fn(dep_results)
    for param in params:
        if param.kind is inspect.Parameter.VAR_POSITIONAL:
            return fn(dep_results)
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY,
                          inspect.Parameter.POSITIONAL_OR_KEYWORD):
            return fn(dep_results)
    return fn()


class DagScheduler:
    """Runs a :class:`Dag` on a thread pool.

    A task is submitted as soon as all its dependencies have succeeded.
    If a task fails, its dependents (transitively) are SKIPPED, while
    independent branches keep running — unless ``fail_fast=True``, in
    which case no new tasks are submitted after the first failure
    (already-running tasks finish; everything not started is SKIPPED).

    Task exceptions are captured in ``DagResult.errors``, not raised,
    so one branch failing does not lose the other branches' results.
    A malformed graph (cycle, unknown dependency) raises before any
    task runs.
    """

    def __init__(self, max_workers=None):
        if max_workers is not None and max_workers < 1:
            raise ValueError("max_workers must be >= 1 or None")
        self.max_workers = max_workers

    def run(self, dag, fail_fast=False):
        dag.validate()
        result = DagResult(statuses={n: TaskStatus.SKIPPED for n in dag.names})
        if len(dag) == 0:
            return result

        dependents = dag._dependents()
        # Dependencies still outstanding per task; a task whose count
        # reaches zero is ready only if none of them failed — tracked
        # separately because a failure must skip, not unblock.
        outstanding = {n: len(dag.task(n).dependencies) for n in dag.names}
        poisoned = set()   # failed, or skipped because a dependency did
        position = {n: i for i, n in enumerate(dag.names)}

        def execute(name, dep_results):
            task = dag.task(name)
            start = time.monotonic()
            try:
                value = _call_task(task.fn, dep_results)
            except BaseException as exc:
                return name, None, exc, time.monotonic() - start
            return name, value, None, time.monotonic() - start

        workers = min(self.max_workers or len(dag), len(dag))
        submitted, settled = set(), set()
        stopping = False
        with ThreadPoolExecutor(max_workers=workers,
                                thread_name_prefix="dag") as pool:
            in_flight = {}  # future -> name

            def submit_ready():
                # Submit at most one task per free worker slot. Queuing
                # extra tasks inside the pool would put them beyond
                # fail-fast's reach: submitted means committed to run.
                for name in dag.names:  # insertion order: deterministic
                    if len(in_flight) >= workers:
                        return
                    if (name not in submitted and name not in poisoned
                            and outstanding[name] == 0):
                        submitted.add(name)
                        # Snapshot dependency results here, in the main
                        # thread, so workers never read a mutating dict.
                        dep_results = {
                            d: result.results[d]
                            for d in dag.task(name).dependencies}
                        in_flight[pool.submit(
                            execute, name, dep_results)] = name

            submit_ready()
            while in_flight:
                done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
                # Settle in submission order, not completion race order,
                # so completion_order is stable for simultaneous tasks.
                for future in sorted(
                        done, key=lambda f: position[in_flight[f]]):
                    name, value, error, elapsed = future.result()
                    del in_flight[future]
                    settled.add(name)
                    result.durations[name] = elapsed
                    result.completion_order.append(name)
                    if error is None:
                        result.results[name] = value
                        result.statuses[name] = TaskStatus.SUCCEEDED
                    else:
                        result.errors[name] = error
                        result.statuses[name] = TaskStatus.FAILED
                        poisoned.add(name)
                        if fail_fast:
                            stopping = True
                    for nxt in dependents[name]:
                        outstanding[nxt] -= 1
                        if name in poisoned:
                            poisoned.add(nxt)
                if not stopping:
                    submit_ready()
        # Anything never submitted stays SKIPPED (poisoned or fail-fast).
        return result
