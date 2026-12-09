"""Response maps fitted after the fact from a campaign's completed tests.

Nothing here chooses a test. The search in bayesian.py minimises corrected NO
and never reads a pressure result; these models only draw the operating-space
maps. No Qt, persistence, serial I/O or actuation.
"""

from __future__ import annotations

from collections import OrderedDict
import threading

import numpy as np

from .bayesian import finite, fit_gp, latent_prediction


PRESSURE_METRICS = ("rms_pa", "dominant_amplitude_pa")
_GP_CACHE_MAX = 16
_GP_CACHE: OrderedDict = OrderedDict()
_GP_CACHE_LOCK = threading.Lock()


def _fit_gp_cached(x, response, sem, scale, seed=0):
    x_arr = np.ascontiguousarray(x, dtype=np.float64)
    r_arr = np.ascontiguousarray(response, dtype=np.float64)
    s_arr = np.ascontiguousarray(sem, dtype=np.float64)
    key = (x_arr.shape, x_arr.tobytes(), r_arr.tobytes(), s_arr.tobytes(), float(scale), int(seed))
    with _GP_CACHE_LOCK:
        hit = _GP_CACHE.get(key)
        if hit is not None:
            _GP_CACHE.move_to_end(key)
            return hit
    fitted = fit_gp(x_arr, r_arr, s_arr, scale, seed=seed)
    with _GP_CACHE_LOCK:
        _GP_CACHE[key] = fitted
        _GP_CACHE.move_to_end(key)
        while len(_GP_CACHE) > _GP_CACHE_MAX:
            _GP_CACHE.popitem(last=False)
    return fitted


def pressure_values(metric, trials):
    """Chosen pressure response per trial: N values, or N x 2 for two transducers."""
    if metric not in PRESSURE_METRICS:
        raise ValueError("Pressure metric must be rms_pa or dominant_amplitude_pa.")
    values = []
    dual = None
    for trial in trials:
        pressure = trial.get("pressure")
        current_dual = isinstance(pressure, dict) and "transducers" in pressure
        if dual is None:
            dual = current_dual
        elif dual != current_dual:
            raise ValueError("Pressure maps cannot mix single and dual pressure summaries.")
        if current_dual:
            entries = pressure.get("transducers")
            if (not isinstance(entries, list) or len(entries) != 2
                    or [item.get("id") for item in entries if isinstance(item, dict)] != ["pressure_1", "pressure_2"]):
                raise ValueError("Dual pressure maps require pressure_1 and pressure_2 summaries.")
            row = []
            for item in entries:
                metrics = item.get("metrics")
                if not isinstance(metrics, dict) or metric not in metrics:
                    raise ValueError(f"Dual pressure maps require {metric} for each transducer.")
                row.append(metrics[metric])
            source = row
        else:
            if not isinstance(pressure, dict) or metric not in pressure:
                raise ValueError(f"Pressure maps require pressure {metric}.")
            source = [pressure[metric]]
        numbers = [finite(value, f"Pressure {metric}") for value in source]
        if min(numbers) < 0:
            raise ValueError("Pressure amplitude must be nonnegative.")
        values.append(numbers if current_dual else numbers[0])
    return np.asarray(values, dtype=float)


def predict_maps(config, trials, points, metric="rms_pa"):
    """Predict latent means and SDs in ppm/Pa at bounded feasible slice points.

    The NO map uses every completed test. The pressure maps use the completed
    tests that have a pressure result, and are left out when fewer of those
    exist than the initial design. NO's supplied SEM contributes known
    observation variance; pressure noise is fitted from the data. Deterministic
    fits (seed 0); no candidate selection or actuation. Flow ceilings are
    campaign-specific and are applied by the slice caller.

    Returns ``{"no_mean", "no_sd"}`` plus, per pressure model, ``pressure_*``
    with one transducer or ``pressure_1_*``, ``pressure_2_*`` and
    ``pressure_larger_*`` (the larger of the two readings at each test) with two.
    """
    from threadpoolctl import threadpool_limits

    completed = [trial for trial in trials if trial["status"] == "completed"]
    if len(completed) < config.initial_points:
        raise ValueError("Maps require the completed initial design.")
    points = list(points)
    if points:
        if hasattr(config, "targets_batch"):
            config.targets_batch(points, raise_on_invalid=True)
        else:
            for point in points:
                config.targets(point)
    bounds = np.asarray(config.bounds)
    lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]

    def coordinates(tests):
        return (np.asarray([config.observed_vector(t["window"]) for t in tests]) - lower) / span

    completed_coords = coordinates(completed)
    no = np.asarray([finite(t["result"]["corrected_no"], "Corrected NO") for t in completed])
    sem = np.asarray([0 if t["result"].get("corrected_sem") is None
                      else finite(t["result"]["corrected_sem"], "Corrected NO SEM")
                      for t in completed])
    if np.any(sem < 0):
        raise ValueError("Corrected NO SEM must be nonnegative.")
    responses = [("no", completed_coords, no, sem, max(float(no.std()), 1.0))]
    measured = [trial for trial in completed if trial.get("pressure")]
    if len(measured) >= config.initial_points:
        measured_coords = coordinates(measured)
        pressure = pressure_values(metric, measured)
        columns = ([("pressure", pressure)] if pressure.ndim == 1 else
                   [("pressure_1", pressure[:, 0]), ("pressure_2", pressure[:, 1]),
                    ("pressure_larger", pressure.max(axis=1))])
        for name, column in columns:
            # Use actual response units even below 1 Pa; a unit-size floor would
            # change the map when the same pressure data are rescaled.
            scale = float(column.std()) or max(abs(float(column.mean())), 1.0)
            responses.append((name, measured_coords, column, np.zeros(len(measured)), scale))
    result = {f"{name}_{suffix}": [] for name, *_rest in responses for suffix in ("mean", "sd")}
    if not points:
        return result
    x = (np.asarray(points, dtype=float) - lower) / span
    with threadpool_limits(limits=1):
        for name, coords, response, errors, scale in responses:
            gp, centre = _fit_gp_cached(coords, response, errors, scale)
            mean, variance = latent_prediction(gp, x)
            result[name + "_mean"] = (mean * scale + centre).tolist()
            result[name + "_sd"] = (np.sqrt(variance) * scale).tolist()
    return result


#: Fewest completed tests a slice is drawn from. One test fixes no trend.
MIN_SLICE_TESTS = 2


def predict_slice(config, trials, points):
    """Corrected-NO mean and SD in ppm at ``points``, from the tests so far.

    The same model the search fits: the measured operating points in
    normalised coordinates, corrected NO standardised by its spread, known SEM
    as observation variance and the remaining noise fitted. Unlike
    ``predict_maps`` it does not wait for the initial design, so the fit can
    be watched from the second test on; before the initial design is complete
    the search itself is still space-filling and does not use it.

    ``points`` are operating points inside the bounds. They are not checked
    against flow ceilings: this reports what the model expects, not what may
    be run. Returns ``{"mean", "sd", "noise_sd", "tests"}``, where
    ``noise_sd`` is the fitted test-to-test noise in ppm.
    """
    from threadpoolctl import threadpool_limits

    completed = [trial for trial in trials if trial["status"] == "completed"]
    if len(completed) < MIN_SLICE_TESTS:
        raise ValueError(f"The model needs {MIN_SLICE_TESTS} completed tests.")
    bounds = np.asarray(config.bounds, dtype=float)
    lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
    train = (np.asarray([config.observed_vector(t["window"]) for t in completed]) - lower) / span
    no = np.asarray([finite(t["result"]["corrected_no"], "Corrected NO") for t in completed])
    sem = np.asarray([0 if t["result"].get("corrected_sem") is None
                      else finite(t["result"]["corrected_sem"], "Corrected NO SEM")
                      for t in completed])
    if np.any(sem < 0):
        raise ValueError("Corrected NO SEM must be nonnegative.")
    scale = max(float(no.std()), 1.0)
    x = (np.asarray(points, dtype=float).reshape(-1, len(lower)) - lower) / span
    with threadpool_limits(limits=1):
        gp, centre = _fit_gp_cached(train, no, sem, scale)
        mean, variance = latent_prediction(gp, x)
    return {"mean": (mean * scale + centre).tolist(),
            "sd": (np.sqrt(variance) * scale).tolist(),
            "noise_sd": float(np.sqrt(gp.kernel_.k2.noise_level)) * scale,
            "tests": len(completed)}
