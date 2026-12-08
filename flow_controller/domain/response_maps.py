"""Response maps fitted after the fact from a campaign's completed tests.

Nothing here chooses a test. The search in bayesian.py minimises corrected NO
and never reads a pressure result; these models only draw the operating-space
maps. No Qt, persistence, serial I/O or actuation.
"""

from __future__ import annotations

import numpy as np

from .bayesian import finite, fit_gp, latent_prediction


PRESSURE_METRICS = ("rms_pa", "peak_abs_pa", "dominant_amplitude_pa")


def pressure_values(metric, trials):
    """Chosen pressure response per trial: N values, or N x 2 for two transducers."""
    if metric not in PRESSURE_METRICS:
        raise ValueError("Pressure metric must be rms_pa, peak_abs_pa or dominant_amplitude_pa.")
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
    for point in points:
        config.targets(point)
    bounds = np.asarray(config.bounds)
    lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]

    def coordinates(tests):
        return (np.asarray([config.observed_vector(t["window"]) for t in tests]) - lower) / span

    no = np.asarray([finite(t["result"]["corrected_no"], "Corrected NO") for t in completed])
    sem = np.asarray([0 if t["result"].get("corrected_sem") is None
                      else finite(t["result"]["corrected_sem"], "Corrected NO SEM")
                      for t in completed])
    if np.any(sem < 0):
        raise ValueError("Corrected NO SEM must be nonnegative.")
    responses = [("no", completed, no, sem, max(float(no.std()), 1.0))]
    measured = [trial for trial in completed if trial.get("pressure")]
    if len(measured) >= config.initial_points:
        pressure = pressure_values(metric, measured)
        columns = ([("pressure", pressure)] if pressure.ndim == 1 else
                   [("pressure_1", pressure[:, 0]), ("pressure_2", pressure[:, 1]),
                    ("pressure_larger", pressure.max(axis=1))])
        for name, column in columns:
            # Use actual response units even below 1 Pa; a unit-size floor would
            # change the map when the same pressure data are rescaled.
            scale = float(column.std()) or max(abs(float(column.mean())), 1.0)
            responses.append((name, measured, column, np.zeros(len(measured)), scale))
    result = {f"{name}_{suffix}": [] for name, *_rest in responses for suffix in ("mean", "sd")}
    if not points:
        return result
    x = (np.asarray(points, dtype=float) - lower) / span
    with threadpool_limits(limits=1):
        for name, tests, response, errors, scale in responses:
            gp, centre = fit_gp(coordinates(tests), response, errors, scale)
            mean, variance = latent_prediction(gp, x)
            result[name + "_mean"] = (mean * scale + centre).tolist()
            result[name + "_sd"] = (np.sqrt(variance) * scale).tolist()
    return result
