"""Linux kernel fault environments.

EnvironmentSpec factories and AdversarialNodes for Linux process and filesystem faults:
OOM kills, signals, and filesystem errors.

Model checking::

    from dataclasses import replace
    from musil.env import check_open
    from musil.environments.linux import process_faults
    env = process_faults(
        can_oom_kill=lambda s: s.status == "running",
        on_oom_kill=lambda s: replace(s, status="killed", exit_code=137),
    )
    result = check_open(model, env)

Simulation::

    from musil.environments.linux import oom_notifier
    nodes = {"worker": Worker(), "kernel": oom_notifier()}
    report = simulate(lambda: nodes, seeds=range(100), ...)
"""

from __future__ import annotations

from collections.abc import Callable, Hashable

from musil.core import Action
from musil.env import Assumption, EnvironmentSpec
from musil.faults import accumulator
from musil.sim import AdversarialNode, Context

# ---------------------------------------------------------------------------
# Assumptions (cite Linux kernel documentation)
# ---------------------------------------------------------------------------

OOM_KILLER_BOUNDED = Assumption(
    name="linux:oom-killer-bounded",
    description=(
        "The OOM killer fires only under genuine memory pressure; "
        "it selects victims by oom_score and kills at most one process per invocation"
    ),
    status="unverified",
    source="Linux kernel docs: admin-guide/mm/concepts § OOM killer",
)

SIGNAL_DELIVERY = Assumption(
    name="linux:signal-delivery",
    description=(
        "Signals sent to a process are eventually delivered "
        "(subject to signal masks and process state)"
    ),
    status="unverified",
    source="Linux man-pages: signal(7) § Standard signals",
)

FS_RENAME_ATOMIC = Assumption(
    name="linux:fs-rename-atomic",
    description=(
        "rename(2) is atomic within the same filesystem; "
        "either the old name or the new name is visible, never both nor neither"
    ),
    status="verified",
    source="Linux man-pages: rename(2) § NOTES",
)

LEAK_MONOTONE = Assumption(
    name="linux:leak-monotone",
    description=(
        "The leaked resource is never returned while the process runs -- no GC pass, compaction, "
        "or cache eviction gives any of it back. A process that CAN return memory is "
        "over-approximated by this contract, so an OOM it finds may be spurious"
    ),
    status="unverified",
    source="Operational assumption -- must be verified per process",
)

ENOSPC_RECOVERABLE = Assumption(
    name="linux:enospc-recoverable",
    description=(
        "ENOSPC conditions are transient; disk space becomes available "
        "after log rotation or other cleanup"
    ),
    status="unverified",
    source="Operational assumption — must be verified per deployment",
)


# ---------------------------------------------------------------------------
# EnvironmentSpec factories
# ---------------------------------------------------------------------------

def process_faults[S: Hashable](
    *,
    can_oom_kill: Callable[[S], bool],
    on_oom_kill: Callable[[S], S],
    can_sigterm: Callable[[S], bool] | None = None,
    on_sigterm: Callable[[S], S] | None = None,
    extra_assumptions: dict[str, Assumption] | None = None,
) -> EnvironmentSpec[S]:
    """EnvironmentSpec for Linux process faults: OOM kills and optional SIGTERM.

    Behaviors added:
    - ``linux:oom-kill``: kernel OOM killer terminates the process (SIGKILL, exit 137)
    - ``linux:sigterm``: graceful shutdown signal (optional)

    Pre-wired assumptions: ``OOM_KILLER_BOUNDED``, ``SIGNAL_DELIVERY``.
    """
    behaviors: list[Action[S]] = [Action("linux:oom-kill", can_oom_kill, on_oom_kill)]
    if can_sigterm is not None and on_sigterm is not None:
        behaviors.append(Action("linux:sigterm", can_sigterm, on_sigterm))

    assumptions: dict[str, Assumption] = {
        OOM_KILLER_BOUNDED.name: OOM_KILLER_BOUNDED,
        SIGNAL_DELIVERY.name: SIGNAL_DELIVERY,
    }
    if extra_assumptions:
        assumptions.update(extra_assumptions)

    return EnvironmentSpec[S](name="linux", behaviors=behaviors, assumptions=assumptions)


def fs_faults[S: Hashable](
    *,
    can_enospc: Callable[[S], bool],
    on_enospc: Callable[[S], S],
    extra_assumptions: dict[str, Assumption] | None = None,
) -> EnvironmentSpec[S]:
    """EnvironmentSpec for Linux filesystem faults: ENOSPC (disk full).

    Behaviors added:
    - ``linux:enospc``: write fails with ENOSPC (no space left on device)

    Pre-wired assumptions: ``FS_RENAME_ATOMIC``, ``ENOSPC_RECOVERABLE``.
    """
    assumptions: dict[str, Assumption] = {
        FS_RENAME_ATOMIC.name: FS_RENAME_ATOMIC,
        ENOSPC_RECOVERABLE.name: ENOSPC_RECOVERABLE,
    }
    if extra_assumptions:
        assumptions.update(extra_assumptions)

    return EnvironmentSpec[S](
        name="linux",
        behaviors=[Action("linux:enospc", can_enospc, on_enospc)],
        assumptions=assumptions,
    )


def memory_leak[S: Hashable](
    *,
    get_used: Callable[[S], int],
    put_used: Callable[[S, int], S],
    limit: int,
    on_oom_kill: Callable[[S], S],
    step: int = 1,
    can_leak: Callable[[S], bool] | None = None,
    threshold: int | None = None,
    extra_assumptions: dict[str, Assumption] | None = None,
) -> EnvironmentSpec[S]:
    """EnvironmentSpec for a resource that GROWS until the kernel kills the process -- the
    counterpart to ``process_faults``' instantaneous OOM.

    ``process_faults`` models an OOM kill that can happen at any moment; nothing in the model says
    *why*, so it cannot answer whether a cap, a restart interval, or a smaller cache would prevent
    it. This one carries the cause: a counter in the caller's state (``get_used`` / ``put_used``)
    that climbs by ``step`` per leak step while ``can_leak`` holds, and a kill that fires exactly
    when it reaches ``threshold`` (defaulting to ``limit``).

    Behaviors added:
    - ``linux:memory:grow``: the process leaks another ``step`` (bounded at ``limit``)
    - ``linux:oom-kill-on-growth``: the OOM killer terminates the process once the counter crosses
      ``threshold``. Named apart from ``process_faults``' ``linux:oom-kill`` so the two stay
      distinguishable in a trace, and in ``coverage``, when a model uses both.

    ``on_oom_kill`` should also reset the counter if the process restarts (``put_used(s, 0)``) --
    a restarted process starts leaking from zero, and a model that forgets this pins the state at
    the limit forever and reports a deadlock or an immediate re-kill.

    Pre-wired assumptions: ``OOM_KILLER_BOUNDED``, ``LEAK_MONOTONE``.
    """
    leak = accumulator(
        get=get_used, put=put_used, limit=limit, step=step, name="linux:memory", grows=can_leak
    )
    kill = leak.fault(
        name="linux:oom-kill-on-growth",
        threshold=limit if threshold is None else threshold,
        effect=on_oom_kill,
    )

    assumptions: dict[str, Assumption] = {
        OOM_KILLER_BOUNDED.name: OOM_KILLER_BOUNDED,
        LEAK_MONOTONE.name: LEAK_MONOTONE,
    }
    if extra_assumptions:
        assumptions.update(extra_assumptions)

    return EnvironmentSpec[S](name="linux", behaviors=[leak.action, kill], assumptions=assumptions)


# ---------------------------------------------------------------------------
# AdversarialNode factories
# ---------------------------------------------------------------------------

def oom_notifier(*, msg: object = "linux:oom-kill") -> AdversarialNode:
    """AdversarialNode that sends an OOM kill notification to any node that contacts it.

    Models the Linux OOM killer notifying a process before terminating it.
    """
    def guard(_src: str, _payload: object) -> bool:
        return True

    def _make_response(m: object) -> Callable[[Context, str, object], None]:
        def response(ctx: Context, src: str, _payload: object) -> None:
            ctx.send(src, m)
        return response

    return AdversarialNode(behaviors=[(guard, _make_response(msg))])


def signal_sender(*, signal: str = "SIGTERM") -> AdversarialNode:
    """AdversarialNode that sends a Linux signal to any node that contacts it.

    Models the kernel (or another process) sending SIGTERM/SIGKILL/etc.
    The signal value is passed as the payload string.
    """
    def guard(_src: str, _payload: object) -> bool:
        return True

    def _make_response(sig: str) -> Callable[[Context, str, object], None]:
        def response(ctx: Context, src: str, _payload: object) -> None:
            ctx.send(src, sig)
        return response

    return AdversarialNode(behaviors=[(guard, _make_response(signal))])
