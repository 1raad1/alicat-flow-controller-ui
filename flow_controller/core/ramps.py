"""Linear setpoint ramps.

Nothing here talks to hardware.  A ramp interpolates and hands each step to
``emit``, which is the session's setpoint queue; the monitor loop is what
actually writes to the instruments.  Keeping it that way means a ramp cannot
bypass the zero-lock, and a zero command issued mid-ramp still wins.

One controller answers to one ramp at a time.  :meth:`RampRunner.release` takes
a controller out of whatever ramp is moving it, and starting a ramp does the
same for each of its own, so the last thing asked of a line is what it gets.

Every ramp checks a guard before each step and again before the final snap,
so cancelling one is immediate at step granularity rather than having to wait
out the remaining interval.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RampLeg:
    """One controller's journey during a ramp."""

    unit: str
    start: float
    target: float

    def at(self, fraction):
        return self.start + (self.target - self.start) * fraction


class RampRunner:
    """Runs named ramps on daemon threads, one at a time per name."""

    def __init__(self, emit, log=None, sleep=None):
        self._emit = emit
        self._log = log if log is not None else (lambda _message: None)
        self._custom_sleep = sleep is not None
        self._sleep = sleep if sleep is not None else time.sleep
        #: Held across each single emission, so that once a release or a cancel
        #: has returned, the ramp cannot still send a step it had decided on.
        #: Re-entrant because ``emit`` is the caller's code and may cancel.
        self._lock = threading.RLock()
        self._generation: dict[str, int] = {}
        #: Name to the generation token of the thread currently running under
        #: it.  A dict rather than a set because a replaced ramp is still awake
        #: until its sleep ends, and the thread taking over has to be able to
        #: tell "I am the current one" from "I was superseded".
        self._running: dict[str, int] = {}
        self._events: dict[str, threading.Event] = {}
        #: Name to the units its current ramp is still moving.
        self._units: dict[str, set[str]] = {}

    # -- state ------------------------------------------------------------ #

    def is_active(self, name):
        with self._lock:
            return name in self._running

    @property
    def active(self):
        with self._lock:
            return set(self._running)

    def cancel(self, name):
        """Stop ``name`` at its next step boundary.

        The name stops counting as active immediately, before the thread has
        woken up to notice: it will emit nothing further, and a caller asking
        "is a ramp in force on this line" is owed the answer no.
        """
        with self._lock:
            self._generation[name] = self._generation.get(name, 0) + 1
            self._running.pop(name, None)
            self._units.pop(name, None)
            event = self._events.pop(name, None)
        if event is not None:
            event.set()

    def release(self, unit):
        """Take ``unit`` out of every running ramp; return their names.

        The ramps' other controllers carry on to their targets.  A ramp left
        with no controller to move is cancelled.
        """
        with self._lock:
            return self._release_locked({unit})

    def _release_locked(self, units, keep=None):
        """Release ``units`` from every ramp but ``keep``.  Lock held."""
        names = []
        for name, driven in list(self._units.items()):
            if name == keep or not driven & units:
                continue
            driven -= units
            names.append(name)
            if not driven:
                self.cancel(name)
        return names

    def cancel_all(self):
        with self._lock:
            for name in list(self._generation) + list(self._running):
                self._generation[name] = self._generation.get(name, 0) + 1
            # Nothing is current any more, so the name is free at once rather
            # than when each thread next wakes.  Otherwise an E-STOP followed by
            # a fresh setpoint on the same line would be refused for up to one
            # step interval, which is exactly when it must not be.
            self._running.clear()
            self._units.clear()
            events = list(self._events.values())
            self._events.clear()
        for event in events:
            event.set()

    # -- running ---------------------------------------------------------- #

    def start(self, name, legs, steps, interval, *, guard=None,
              on_progress=None, on_done=None, label=None, replace=False):
        """Begin a ramp.  Returns False if one is already running under ``name``.

        ``guard`` is an additional predicate consulted before every step, used
        by the ignition sequence so that leaving the PRE_IGNITION state stops
        the ramp without anyone having to call :meth:`cancel`.

        ``replace`` supersedes a ramp already running under ``name`` instead of
        refusing: the running one is cancelled and this one takes over in the
        same breath, because an operator giving a line a new setpoint while it
        is still moving means the new one, not "ignore me, I'm busy".  The
        cancelled thread may still be asleep, so the takeover is recorded by
        generation token rather than by the name being free.

        Whatever its name, a ramp takes its controllers from any other ramp
        that is moving them: two ramps on one line would send it alternate
        steps, and the one to finish last would decide where it ended up.
        """
        legs = [leg for leg in legs if leg.unit]
        if not legs:
            return False
        old_event = None
        cancel_event = threading.Event()
        with self._lock:
            if name in self._running:
                if not replace:
                    return False
                self._generation[name] = self._generation.get(name, 0) + 1
                old_event = self._events.pop(name, None)
            token = self._generation.get(name, 0)
            units = {leg.unit for leg in legs}
            self._release_locked(units, keep=name)
            self._running[name] = token
            self._events[name] = cancel_event
            self._units[name] = units
        if old_event is not None:
            old_event.set()
        thread = threading.Thread(
            target=self._run,
            args=(name, token, legs, steps, interval, guard, on_progress,
                  on_done, label or name, cancel_event),
            daemon=True, name=f"ramp-{name}")
        thread.start()
        return True

    def _still_wanted(self, name, token, guard):
        with self._lock:
            if self._generation.get(name, 0) != token:
                return False
        return guard is None or bool(guard())

    def _send(self, name, token, guard, unit, value):
        """Emit one value, unless the ramp has lost this controller."""
        with self._lock:
            if (self._still_wanted(name, token, guard)
                    and unit in self._units.get(name, ())):
                self._emit(unit, value)

    def _run(self, name, token, legs, steps, interval, guard, on_progress,
             on_done, label, cancel_event):
        completed = False
        try:
            for step in range(1, steps + 1):
                if not self._still_wanted(name, token, guard):
                    break
                fraction = step / steps
                for leg in legs:
                    self._send(name, token, guard, leg.unit,
                               leg.at(fraction))
                if on_progress is not None:
                    on_progress(int(fraction * 100))
                if self._custom_sleep:
                    self._sleep(interval)
                elif cancel_event.wait(interval):
                    break
            if self._still_wanted(name, token, guard):
                # Snap to the exact targets.  Accumulated floating-point error
                # over the interpolation is small, but a flow left 0.4% shy of
                # its commanded value is a phi that does not match the log.
                for leg in legs:
                    self._send(name, token, guard, leg.unit, leg.target)
                if on_progress is not None:
                    on_progress(100)
                completed = True
                self._log(f"{label} ramp complete. ✓")
            else:
                if on_progress is not None:
                    on_progress(0)
                self._log(f"{label} ramp stopped.")
        except Exception as exc:
            self._log(f"Ramp error ({label}): {type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                # Only if this thread is still the one running under the name.
                # A superseded ramp that clears the entry would leave the ramp
                # that replaced it invisible to :meth:`is_active`.
                if self._running.get(name) == token:
                    del self._running[name]
                    self._units.pop(name, None)
                    if self._events.get(name) is cancel_event:
                        del self._events[name]
            if on_done is not None:
                try:
                    on_done(completed)
                except Exception:
                    pass


def scaled_targets(targets, fuel_keys, fuel_scale, air_scale):
    """Pre-ignition targets: fuels at ``fuel_scale``, everything else at ``air_scale``."""
    return {
        key: value * (fuel_scale if key in fuel_keys else air_scale)
        for key, value in targets.items()
    }
