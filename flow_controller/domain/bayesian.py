"""One-point Bayesian design for the pilot-off NH3/H2 experiment.

No Qt, persistence, serial I/O or actuation. NO optimisation integrates over
uncertain latent baseline values (Monte Carlo noisy expected improvement).
Pressure results never enter the search; response_maps.py fits maps afterwards.
Parameter bounds and flow ceilings are known constraints, not learned safety.

Throughput is either a thermal input (fixed, or searched) or a searched Stage 1
inlet bulk velocity, in which case thermal input is a derived result of the
blend, stage-1 phi, fuel split and velocity rather than an independent input.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import warnings

import numpy as np

from .combustion import DENSITY, KW_PER_SLPM, O2_IN_AIR, O2_PER_FUEL
from .gas_properties import O2_CORRECTION_AIR_PERCENT
from .roles import LHV_H2, LHV_NH3
from .rql import (AutoCalcRequest, auto_calc, power_for_stage1_velocity,
                  stage1_bulk_velocity)


AIR_O2 = O2_CORRECTION_AIR_PERCENT  # compatibility name: reporting convention
BASE_VARIABLES = ("h2_fraction", "phi_stage1", "phi_overall")
OPTIONAL_VARIABLES = ("bulk_velocity", "power_kw", "split_rich")
THROUGHPUTS = ("power", "bulk_velocity")
MAX_INLET_AREA_MM2 = 3_141_592.6536  # a 2 m bore; anything larger is a units mistake
VARIABLE_LABELS = {
    "h2_fraction": "H2 fraction",
    "phi_stage1": "stage-1 phi",
    "phi_overall": "overall phi",
    "bulk_velocity": "stage-1 inlet bulk velocity",
    "power_kw": "thermal input",
    "split_rich": "stage-1 fuel split",
}
# Matérn length-scale bounds in normalised 0..1 coordinates (all GP models).
LENGTH_SCALE_BOUNDS = (.03, 3.0)
# Convergence diagnostics stored with each model suggestion; they
# never change which point is suggested.
LCB_MULTIPLIER = 2.0
ELSEWHERE_RADIUS = 0.15
# How far a measured thermal input may sit from a fixed one and still count as
# it, as a fraction: a campaign's default, and the range it may be set within.
FIXED_POWER_TOLERANCE = 0.03
FIXED_POWER_TOLERANCE_RANGE = (0.0, .5)
# Baseline fantasies averaged by noisy expected improvement.
MONTE_CARLO_DRAWS = 128


def finite(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number.")
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise ValueError(f"{name} must be a finite number.") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number.")
    return number


@dataclass(frozen=True)
class SearchConfig:
    power_kw: float
    bounds: tuple[tuple[float, float], ...]
    split_rich: float = 1.0
    reference_o2: float = 15.0
    initial_points: int | None = None
    window_seconds: float = 30.0
    optimise_power: bool = False
    optimise_split: bool = False
    candidate_pool_size: int | None = None
    throughput: str = "power"
    inlet_area_mm2: float | None = None
    power_tolerance: float = FIXED_POWER_TOLERANCE

    def __post_init__(self):
        if self.throughput not in THROUGHPUTS:
            raise ValueError("Throughput must be power or bulk_velocity.")
        velocity = self.throughput == "bulk_velocity"
        if self.inlet_area_mm2 is not None or velocity:
            if self.inlet_area_mm2 is None:
                raise ValueError("Bulk-velocity limits require the Stage 1 inlet area.")
            area = finite(self.inlet_area_mm2, "Stage 1 inlet area")
            if not 0 < area <= MAX_INLET_AREA_MM2:
                raise ValueError("Stage 1 inlet area must be greater than 0 and at most "
                                 f"{MAX_INLET_AREA_MM2:g} mm2.")
            object.__setattr__(self, "inlet_area_mm2", area)
        for name in ("power_kw", "split_rich", "reference_o2", "window_seconds"):
            object.__setattr__(self, name, finite(getattr(self, name), name))
        tolerance = finite(self.power_tolerance, "Thermal input tolerance")
        low, high = FIXED_POWER_TOLERANCE_RANGE
        if not low <= tolerance <= high:
            raise ValueError(f"Thermal input tolerance must be {low * 100:g} to {high * 100:g}% "
                             "of the fixed thermal input.")
        object.__setattr__(self, "power_tolerance", tolerance)
        if self.power_kw <= 0:
            raise ValueError("Thermal input must be greater than zero.")
        if not 0 < self.split_rich <= 1:
            raise ValueError("Stage-1 fuel split must be greater than 0 and at most 100%.")
        if not 0 <= self.reference_o2 < AIR_O2:
            raise ValueError("Reference O2 must be between 0 and 20.9%, exclusive at 20.9.")
        if not 5 <= self.window_seconds <= 3600:
            raise ValueError("Measurement window must be between 5 and 3600 seconds.")
        for name in ("optimise_power", "optimise_split"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be true or false.")
        if velocity and self.optimise_power:
            raise ValueError("Thermal input follows from bulk velocity, blend, stage-1 phi and "
                             "fuel split; it cannot also be searched.")
        dimensions = 3 + velocity + self.optimise_power + self.optimise_split
        if self.initial_points is None:
            object.__setattr__(self, "initial_points", 2 * dimensions)
        if (isinstance(self.initial_points, bool)
                or not isinstance(self.initial_points, int)
                or not dimensions + 1 <= self.initial_points <= 100):
            raise ValueError(
                f"A {dimensions}-variable initial design must contain "
                f"{dimensions + 1} to 100 completed points.")
        pool_size = self.candidate_pool_size
        if pool_size is None:
            pool_size = max(1024, 256 * dimensions)
        if (isinstance(pool_size, bool) or not isinstance(pool_size, int)
                or not 64 <= pool_size <= 65_536):
            raise ValueError("Candidate pool size must be an integer from 64 to 65536.")
        object.__setattr__(self, "candidate_pool_size", pool_size)
        if len(self.bounds) != dimensions or any(len(pair) != 2 for pair in self.bounds):
            raise ValueError(f"Supply lower and upper bounds for all {dimensions} variables.")
        names = list(BASE_VARIABLES)
        enabled = {"bulk_velocity": velocity,
                   "power_kw": self.optimise_power, "split_rich": self.optimise_split}
        names.extend(name for name in OPTIONAL_VARIABLES if enabled[name])
        names = tuple(names)
        object.__setattr__(self, "_variable_names", names)
        bounds = tuple(tuple(finite(v, name) for v in pair)
                       for name, pair in zip(names, self.bounds))
        object.__setattr__(self, "bounds", bounds)
        for name, (lo, hi) in zip(names, bounds):
            if not 0 < lo < hi:
                raise ValueError(f"{VARIABLE_LABELS[name]}: require 0 < lower < upper.")
        if bounds[0][1] >= 1:
            raise ValueError("H2 bounds must lie strictly between 0 and 100%.")
        if bounds[1][0] < 1 or bounds[2][1] >= 1:
            raise ValueError("This rich/lean experiment requires stage-1 phi >= 1 and overall phi < 1.")
        values = dict(zip(names, bounds))
        if self.optimise_power and not values["power_kw"][0] <= self.power_kw <= values["power_kw"][1]:
            raise ValueError("Nominal thermal input must lie inside its optimisation bounds.")
        if self.optimise_split:
            lo, hi = values["split_rich"]
            if hi > 1:
                raise ValueError("Stage-1 fuel-split bounds cannot exceed 100%.")
            if not lo <= self.split_rich <= hi:
                raise ValueError("Nominal stage-1 fuel split must lie inside its optimisation bounds.")

    @property
    def variable_names(self):
        return self._variable_names

    @property
    def dimensions(self):
        return len(self.variable_names)

    def values(self, point):
        if len(point) != self.dimensions:
            raise ValueError(f"An operating point must have {self.dimensions} coordinates.")
        values = {name: finite(value, VARIABLE_LABELS[name])
                  for name, value in zip(self.variable_names, point)}
        for name, (lo, hi) in zip(self.variable_names, self.bounds):
            if not lo <= values[name] <= hi:
                raise ValueError(f"{VARIABLE_LABELS[name]} is outside this experiment's bounds.")
        values.setdefault("split_rich", self.split_rich)
        if self.throughput == "bulk_velocity":
            # Thermal input is a result here, not an input: see rql.py.
            values["power_kw"] = power_for_stage1_velocity(
                values["bulk_velocity"], self.inlet_area_mm2, values["h2_fraction"],
                values["phi_stage1"], values["split_rich"])
        else:
            values.setdefault("power_kw", self.power_kw)
        return values

    def request(self, point):
        values = self.values(point)
        return AutoCalcRequest(values["power_kw"], values["h2_fraction"],
                               values["phi_stage1"], values["phi_overall"],
                               split_rich=values["split_rich"])

    def observed_vector(self, window):
        point = list(window["observed_point"])
        if len(point) != 3:
            raise ValueError("Measured operating point must have three combustion coordinates.")
        if self.throughput == "bulk_velocity":
            point.append(finite(stage1_bulk_velocity(window["mean_flows"], self.inlet_area_mm2),
                                "Measured stage-1 inlet bulk velocity"))
        if self.optimise_power:
            point.append(finite(window["power_kw"], "Measured thermal input"))
        if self.optimise_split:
            split = window.get("split_rich")
            if split is None:
                flows = window["mean_flows"]
                rich = flows.get("nh3_rich", 0) + flows.get("h2_rich", 0)
                lean = flows.get("nh3_lean", 0) + flows.get("h2_lean", 0)
                split = rich / (rich + lean)
            point.append(finite(split, "Measured stage-1 fuel split"))
        return point

    def targets(self, point):
        targets = auto_calc(self.request(point))
        if any(not math.isfinite(value) or value < 0 for value in targets.values()):
            raise ValueError("These settings produce non-finite or negative flow targets.")
        return targets

    def targets_batch(self, points, *, limits=None, raise_on_invalid=True):
        """Vectorised equivalent of ``targets()`` over an (M, D) point array.

        Matches ``rql.auto_calc`` and ``power_for_stage1_velocity`` in float64.
        When ``limits`` is provided, returns a boolean feasibility mask of shape
        ``(M,)``; otherwise returns a dict of role flow arrays. Any invalid row
        delegates to scalar ``self.targets()`` when ``raise_on_invalid=True``
        so error messages remain identical.
        """
        pts = np.asarray(points, dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] != self.dimensions:
            raise ValueError(f"An operating point must have {self.dimensions} coordinates.")
        count = len(pts)
        if count == 0:
            if limits is not None:
                return np.empty(0, dtype=bool)
            return {role: np.empty(0, dtype=np.float64)
                    for role in ("nh3_rich", "h2_rich", "nh3_lean", "h2_lean", "rich_air", "lean_air")}
        names = self._variable_names
        valid = np.all(np.isfinite(pts), axis=1)
        for col, (lo, hi) in enumerate(self.bounds):
            valid &= (pts[:, col] >= lo) & (pts[:, col] <= hi)
        h2_frac = pts[:, 0]
        phi_s1 = pts[:, 1]
        phi_ov = pts[:, 2]
        nh3_frac = 1.0 - h2_frac
        if self.optimise_split:
            split_rich = pts[:, names.index("split_rich")]
        else:
            split_rich = np.full(count, self.split_rich, dtype=np.float64)
        valid &= (split_rich > 0.0) & (split_rich <= 1.0) & (h2_frac > 0.0) & (h2_frac < 1.0)
        valid &= (phi_s1 > 0.0) & (phi_ov > 0.0)
        o2_nh3 = O2_PER_FUEL["NH3"]
        o2_h2 = O2_PER_FUEL["H2"]
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            if self.throughput == "bulk_velocity":
                vel = pts[:, names.index("bulk_velocity")]
                stage1_total = vel * self.inlet_area_mm2 * 1e-6 * 60000.0
                stoich_blend = (o2_nh3 * np.maximum(nh3_frac, 0.0)
                                + o2_h2 * np.maximum(h2_frac, 0.0)) / O2_IN_AIR
                air_per_fuel = stoich_blend / phi_s1
                fuel_stage1 = stage1_total / (1.0 + air_per_fuel)
                fuel_total = fuel_stage1 / split_rich
                power_kw = (np.maximum(fuel_total * nh3_frac, 0.0) * KW_PER_SLPM["NH3"]
                            + np.maximum(fuel_total * h2_frac, 0.0) * KW_PER_SLPM["H2"])
            elif self.optimise_power:
                power_kw = pts[:, names.index("power_kw")]
            else:
                power_kw = np.full(count, self.power_kw, dtype=np.float64)
            valid &= np.isfinite(power_kw) & (power_kw > 0.0)
            rho_mix = nh3_frac * DENSITY["NH3"] + h2_frac * DENSITY["H2"]
            m_nh3 = nh3_frac * DENSITY["NH3"] / rho_mix
            m_h2 = h2_frac * DENSITY["H2"] / rho_mix
            lhv_mix = m_nh3 * LHV_NH3 + m_h2 * LHV_H2
            m_dot = power_kw / (lhv_mix * 1000.0)
            v_total = m_dot / rho_mix * 60.0 * 1000.0
            v_rich = v_total * split_rich
            v_lean = v_total * (1.0 - split_rich)
            nh3_rich = v_rich * nh3_frac
            h2_rich = v_rich * h2_frac
            nh3_lean = v_lean * nh3_frac
            h2_lean = v_lean * h2_frac
            air_stoich_rich = (o2_nh3 * np.maximum(nh3_rich, 0.0)
                               + o2_h2 * np.maximum(h2_rich, 0.0)) / O2_IN_AIR
            air_stoich_total = (o2_nh3 * np.maximum(nh3_rich + nh3_lean, 0.0)
                                + o2_h2 * np.maximum(h2_rich + h2_lean, 0.0)) / O2_IN_AIR
            air_rich = air_stoich_rich / phi_s1
            air_total = air_stoich_total / phi_ov
            air_lean = air_total - air_rich
        role_arrays = {
            "nh3_rich": nh3_rich,
            "h2_rich": h2_rich,
            "nh3_lean": nh3_lean,
            "h2_lean": h2_lean,
            "rich_air": air_rich,
            "lean_air": air_lean,
        }
        for arr in role_arrays.values():
            valid &= np.isfinite(arr) & (arr >= 0.0)
        if not np.all(valid) and raise_on_invalid:
            bad_idx = int(np.flatnonzero(~valid)[0])
            self.targets(pts[bad_idx])
        if limits is not None:
            feasible = valid.copy()
            for role, ceiling in limits.items():
                if role in role_arrays:
                    feasible &= role_arrays[role] <= ceiling
                elif 0.0 > ceiling:
                    feasible[:] = False
            return feasible
        return role_arrays

    def to_dict(self):
        return asdict(self)


def corrected_no(no_ppm, o2_percent, reference_o2, no_sem=None):
    """Return corrected dry NO and optional NO-only standard error.

    O2 uncertainty is not propagated: the UI and saved metadata say so.
    Inputs must be uncorrected, dry, co-averaged analyser readings.
    """
    no = finite(no_ppm, "NO")
    oxygen = finite(o2_percent, "O2")
    reference = finite(reference_o2, "Reference O2")
    if not 0 <= no <= 5000:
        raise ValueError("NO must be within the MEXA-584L range of 0 to 5000 ppm.")
    if not 0 <= oxygen < AIR_O2 or not 0 <= reference < AIR_O2:
        raise ValueError("O2 correction requires 0 <= O2 < 20.9%.")
    factor = (AIR_O2 - reference) / (AIR_O2 - oxygen)
    sem = None if no_sem is None else finite(no_sem, "NO standard error")
    if sem is not None and sem <= 0:
        raise ValueError("Standard error must be positive, or left blank if unknown.")
    return no * factor, None if sem is None else sem * factor


def _latent_posterior(gp, baseline, candidates, *, baseline_train_idx=None):
    """Latent posterior blocks, excluding observation (WhiteKernel) noise."""
    from scipy.linalg import solve_triangular
    kernel = gp.kernel_.k1
    cross_c = kernel(candidates, gp.X_train_)
    v_c = solve_triangular(gp.L_, cross_c.T, lower=True, check_finite=False)
    mu_c = cross_c @ gp.alpha_
    variance = np.maximum(kernel.diag(candidates) - np.einsum("ij,ij->j", v_c, v_c), 0.0)
    n = len(baseline)
    if n == 0:
        return (np.empty(0, dtype=float), mu_c,
                np.empty((0, 0), dtype=float), np.empty((0, len(candidates)), dtype=float),
                variance)
    cross_b = kernel(baseline, gp.X_train_)
    v_b = solve_triangular(gp.L_, cross_b.T, lower=True, check_finite=False)
    mu_b = cross_b @ gp.alpha_
    if baseline_train_idx is not None:
        k_bb = cross_b[:, baseline_train_idx]
        k_bc = cross_c[:, baseline_train_idx].T
    else:
        k_bb = kernel(baseline)
        k_bc = kernel(baseline, candidates)
    cov_bb = k_bb - v_b.T @ v_b
    cov_bc = k_bc - v_b.T @ v_c
    return mu_b, mu_c, cov_bb, cov_bc, variance


def fit_gp(x, response, sem, scale, seed=0):
    """Fit the standardised Matérn-5/2 model with fitted white noise.

    ``x`` is in normalised 0..1 coordinates. ``sem`` is the known standard error
    of each response, in response units (0 where unknown). Returns the fitted
    model and the centre that was subtracted before dividing by ``scale``.
    """
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

    centre = float(response.mean())
    kernel = ConstantKernel(1.0, (1e-3, 1e3)) * Matern(
        [.3] * x.shape[1], LENGTH_SCALE_BOUNDS, nu=2.5) + WhiteKernel(.01, (1e-6, 1.0))
    gp = GaussianProcessRegressor(kernel=kernel, alpha=(sem / scale) ** 2 + 1e-8,
                                 n_restarts_optimizer=1, random_state=seed)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        gp.fit(x, (response - centre) / scale)
    return gp, centre


def power_offsets(config, tests):
    """Each test's measured thermal input as a fraction off the set one, or
    ``None`` when the model needs no thermal-input axis.

    A fixed thermal input is a target. While every test is within the
    campaign's ``power_tolerance`` of it the input counts as the target and
    the model has no such axis. Once a flow that fell short has moved a test
    further off, each test is placed at its measured input, so that test is
    not mistaken for one at the set value.
    """
    if not (getattr(config, "throughput", None) == "power"
            and getattr(config, "optimise_power", True) is False):
        return None
    offsets = np.array([finite(t["window"].get("power_kw", config.power_kw),
                               "Measured thermal input") / config.power_kw - 1
                        for t in tests], dtype=float)
    tolerance = getattr(config, "power_tolerance", FIXED_POWER_TOLERANCE)
    return offsets if np.any(np.abs(offsets) > tolerance) else None


def model_inputs(config, tests):
    """Normalised model coordinates of completed tests, one row each.

    The searched variables are scaled to 0..1 over their bounds. A last column
    of ``power_offsets`` is added when there are any; it is a narrow axis, a
    few hundredths wide unless a flow fell well short.
    """
    bounds = np.asarray(config.bounds, dtype=float)
    lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
    x = (np.asarray([config.observed_vector(t["window"]) for t in tests], dtype=float)
         .reshape(len(tests), len(lower)) - lower) / span
    offsets = power_offsets(config, tests)
    return x if offsets is None else np.column_stack((x, offsets))


def model_queries(normalised, inputs):
    """Normalised search points as model coordinates matching ``inputs``: on a
    thermal-input axis they sit at the set value."""
    u = np.asarray(normalised, dtype=float)
    extra = inputs.shape[1] - u.shape[1]
    return np.column_stack((u, np.zeros((len(u), extra)))) if extra else u


def latent_prediction(gp, points):
    """Latent posterior mean and variance at ``points``, in standardised units."""
    from scipy.linalg import solve_triangular
    kernel = gp.kernel_.k1
    cross = kernel(points, gp.X_train_)
    v = solve_triangular(gp.L_, cross.T, lower=True, check_finite=False)
    mean = cross @ gp.alpha_
    variance = np.maximum(kernel.diag(points) - np.einsum("ij,ij->j", v, v), 0.0)
    return mean, variance


def _noisy_expected_improvement(gp, baseline, candidates, rng, draws=MONTE_CARLO_DRAWS,
                                *, baseline_train_idx=None):
    """Integrate conditional analytic EI over posterior baseline fantasies."""
    from scipy.linalg import solve_triangular
    from scipy.special import ndtr
    mu_b, mu_c, cov_b, cov_bc, var_c = _latent_posterior(
        gp, baseline, candidates, baseline_train_idx=baseline_train_idx)
    jitter = max(1e-10, float(np.max(np.diag(cov_b))) * 1e-8)
    chol = np.linalg.cholesky(cov_b + np.eye(len(baseline)) * jitter)
    z_draws = rng.standard_normal((len(baseline), draws))
    fantasies = mu_b[:, None] + chol @ z_draws
    min_fantasy = fantasies.min(axis=0)[:, None]
    u = solve_triangular(chol, cov_bc, lower=True, check_finite=False)
    inv_sqrt_2pi = 1.0 / math.sqrt(2.0 * math.pi)
    z_draws_t = z_draws.T
    count = len(candidates)
    ei_out = np.empty(count, dtype=np.float64)
    block = 4096
    for start in range(0, count, block):
        stop = min(count, start + block)
        u_blk = u[:, start:stop]
        mu_blk = mu_c[start:stop]
        var_blk = var_c[start:stop]
        means = mu_blk[None, :] + z_draws_t @ u_blk
        sigma = np.sqrt(np.maximum(var_blk - np.einsum("ij,ij->j", u_blk, u_blk), 1e-12))
        improvement = min_fantasy - means
        z = improvement / sigma[None, :]
        ei = improvement * ndtr(z) + sigma[None, :] * np.exp(-0.5 * z * z) * inv_sqrt_2pi
        ei_out[start:stop] = np.maximum(ei.mean(axis=0), 0.0)
    return ei_out, mu_c, np.sqrt(var_c), mu_b


def noisy_expected_improvement(gp, baseline, candidates, rng, draws=MONTE_CARLO_DRAWS):
    """Integrate conditional analytic EI over posterior baseline fantasies."""
    ei, mu_c, std_c, _mu_b = _noisy_expected_improvement(gp, baseline, candidates, rng, draws=draws)
    return ei, mu_c, std_c


def suggest(config, trials, limits=None, seed=0, pool_size=None):
    """Return a feasible suggestion, never a flow command.

    Initial design uses space-filling maximin selection from a Sobol pool.
    Later calls use a Matérn-5/2 GP with fitted residual observation noise and
    noisy expected improvement of corrected NO. Pressure results are not read.
    Rejected/invalid points are excluded from the candidate pool, not given
    fabricated zero emissions. Repeats are explicit operator actions.
    """
    from scipy.stats import qmc
    from threadpoolctl import threadpool_limits

    rng = np.random.default_rng(seed)
    dimensions = config.dimensions
    pool_size = config.candidate_pool_size if pool_size is None else pool_size
    bounds = np.array(config.bounds)
    lower, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
    pool = qmc.Sobol(dimensions, scramble=True, seed=seed).random_base2(
        int(math.ceil(math.log2(pool_size))))
    sobol_count = len(pool)
    completed = [t for t in trials if t["status"] == "completed"]
    # A completed test counts where the meters put it, which may be off its
    # request and outside the bounds; candidates always stay inside them.
    observed = [config.observed_vector(trial["window"]) for trial in completed]
    if completed:
        best = min(range(len(completed)), key=lambda i: completed[i]["result"]["corrected_no"])
        centre = np.clip((np.asarray(observed[best]) - lower) / span, 0, 1)
        pool = np.vstack((pool, np.clip(
            centre + rng.normal(0, .08, (128, dimensions)), 0, 1)))
    generated_count = len(pool)
    # Neither a request already made nor a condition already measured is proposed again.
    tried = np.array([(np.asarray(point) - lower) / span
                      for point in [t["point"] for t in trials] + observed])
    pool_distance = None
    if len(tried):
        from scipy.spatial import cKDTree
        distance = cKDTree(tried).query(pool)[0]
        keep = distance > 1e-4
        pool = pool[keep]
        pool_distance = distance[keep]
    if len(pool):
        feasible_mask = config.targets_batch(lower + pool * span, limits=limits or {},
                                             raise_on_invalid=True)
        pool = pool[feasible_mask]
        if pool_distance is not None:
            pool_distance = pool_distance[feasible_mask]
    if not len(pool):
        raise ValueError("No candidate in this sampling pool fits the current flow ceilings. Review bounds and limits.")
    offsets = power_offsets(config, completed)
    training_payload = [{
        "id": trial.get("id"),
        "observed": vector,
        **({} if offsets is None else {"power_kw": trial["window"]["power_kw"]}),
        "corrected_no": trial["result"]["corrected_no"],
        "corrected_sem": trial["result"].get("corrected_sem"),
    } for trial, vector in zip(completed, observed)]
    provenance = {
        "algorithm_version": "fcbo-sobol-maximin-v1",
        "seed": int(seed),
        "candidate_pool_requested": int(pool_size),
        "sobol_candidate_count": int(sobol_count),
        "candidate_pool_generated": int(generated_count),
        "candidate_count_feasible": int(len(pool)),
        "flow_ceilings_slpm": {str(role): finite(value, f"Flow ceiling for {role}")
                               for role, value in (limits or {}).items()},
        "training_trial_count": len(completed),
        "training_data_sha256": hashlib.sha256(json.dumps(
            training_payload, sort_keys=True, allow_nan=False,
            separators=(",", ":")).encode("utf-8")).hexdigest(),
    }
    if len(completed) < config.initial_points:
        if len(tried):
            index = int(np.argmax(pool_distance))
        else:
            index = int(np.argmin(np.linalg.norm(pool - .5, axis=1)))
        return {"point": (lower + pool[index] * span).tolist(),
                "method": "Space-filling initial design", **provenance}

    x = model_inputs(config, completed)
    y = np.array([t["result"]["corrected_no"] for t in completed])
    scale = max(float(y.std()), 1.0)
    errors = np.array([t["result"].get("corrected_sem") or 0 for t in completed])
    power_axis = x.shape[1] > dimensions
    if power_axis:
        # The best so far is judged where the tests were run, at the set thermal
        # input: a test that ran short of it is not the value to beat.
        tested, unique_idx = np.unique(model_queries(x[:, :dimensions], x), axis=0), None
    else:
        tested, unique_idx = np.unique(x, axis=0, return_index=True)
    with threadpool_limits(limits=1):
        gp, centre = fit_gp(x, y, errors, scale, seed)
        acquisition, mean, std, tested_mean = _noisy_expected_improvement(
            gp, tested, model_queries(pool, x), rng, baseline_train_idx=unique_idx)
    index = int(np.argmax(acquisition))
    best_index = int(np.argmin(tested_mean))
    best_location = tested[best_index, :dimensions]
    length_scales = np.atleast_1d(gp.kernel_.k1.k2.length_scale).astype(float).tolist()
    elsewhere = np.max(np.abs(pool - best_location[None, :]), axis=1) > ELSEWHERE_RADIUS
    lower_bound = (mean - LCB_MULTIPLIER * std) * scale + centre
    provenance.update({
        "best_model_no": float(tested_mean[best_index] * scale + centre),
        "best_model_point": (lower + best_location * span).tolist(),
        "lowest_lcb_elsewhere": float(lower_bound[elsewhere].min()) if elsewhere.any() else None,
        "lcb_multiplier": LCB_MULTIPLIER,
        "elsewhere_radius": ELSEWHERE_RADIUS,
        "noise_sd_ppm": float(math.sqrt(float(gp.kernel_.k2.noise_level)) * scale),
        "algorithm_version": "fcbo-matern52-nei-v1",
        "fitted_kernel": str(gp.kernel_),
        "signal_variance": float(gp.kernel_.k1.k1.constant_value),
        "matern_length_scales": length_scales[:dimensions],
        "white_noise_level": float(gp.kernel_.k2.noise_level),
        "response_centre_ppm": centre,
        "response_scale_ppm": scale,
        "monte_carlo_draws": MONTE_CARLO_DRAWS,
    })
    if power_axis:
        # Both in fractions of the set thermal input. The tolerance can change
        # during a campaign, so the one this model was fitted under is kept.
        provenance["thermal_input_length_scale"] = length_scales[dimensions]
        provenance["thermal_input_tolerance"] = config.power_tolerance
    return {"point": (lower + pool[index] * span).tolist(),
            "method": "Bayesian noisy expected improvement",
            "predicted_no": float(mean[index] * scale + centre),
            "latent_sd": float(std[index] * scale),
            "expected_improvement": float(acquisition[index] * scale),
            **provenance}
