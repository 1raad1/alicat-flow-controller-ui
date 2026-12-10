"""Tests verifying numerical equivalence and invariants of performance fast paths."""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

from flow_controller.core.csv_logger import CsvLogger
from flow_controller.core.ramps import RampLeg, RampRunner
from flow_controller.core.sequence import (
    HOLD, LINEAR, SMOOTH, Keyframe, Sequence, SequencePlayer, Track,
)
from flow_controller.domain.bayesian import (
    SearchConfig, fit_gp, latent_prediction, noisy_expected_improvement,
)
from flow_controller.domain.pressure import pressure_metrics
from flow_controller.domain.response_maps import predict_maps


class BayesianFastPathTests(unittest.TestCase):
    def test_targets_batch_matches_scalar_power_and_velocity_modes(self):
        configs = [
            SearchConfig(
                power_kw=12.0,
                bounds=((0.15, 0.65), (1.05, 1.8), (0.55, 0.85)),
            ),
            SearchConfig(
                power_kw=12.0,
                bounds=((0.15, 0.65), (1.05, 1.8), (0.55, 0.85), (8.0, 20.0), (0.6, 1.0)),
                split_rich=0.8,
                optimise_power=True,
                optimise_split=True,
            ),
            SearchConfig(
                power_kw=12.0,
                bounds=((0.15, 0.65), (1.05, 1.8), (0.55, 0.85), (5.0, 15.0)),
                throughput="bulk_velocity",
                inlet_area_mm2=800.0,
            ),
        ]
        rng = np.random.default_rng(42)
        for cfg in configs:
            bounds = np.asarray(cfg.bounds, dtype=float)
            pts = bounds[:, 0] + rng.random((40, cfg.dimensions)) * (bounds[:, 1] - bounds[:, 0])
            batch = cfg.targets_batch(pts)
            for idx, pt in enumerate(pts):
                scalar = cfg.targets(pt)
                for role, value in scalar.items():
                    self.assertAlmostEqual(
                        float(batch[role][idx]), value, places=12,
                        msg=f"Mismatch for {role} in throughput={cfg.throughput}",
                    )
            limits = {"rich_air": 80.0, "lean_air": 120.0, "nh3_rich": 25.0}
            mask = cfg.targets_batch(pts, limits=limits)
            expected_mask = np.array([
                all(cfg.targets(pt).get(r, 0.0) <= c for r, c in limits.items())
                for pt in pts
            ], dtype=bool)
            np.testing.assert_array_equal(mask, expected_mask)

    def test_targets_batch_raises_same_error_on_out_of_bounds(self):
        cfg = SearchConfig(power_kw=10.0, bounds=((0.2, 0.6), (1.1, 1.6), (0.6, 0.85)))
        bad = np.array([[0.3, 1.3, 0.7], [0.9, 1.3, 0.7]])
        with self.assertRaisesRegex(ValueError, "outside this experiment's bounds"):
            cfg.targets_batch(bad, raise_on_invalid=True)
        mask = cfg.targets_batch(bad, limits={}, raise_on_invalid=False)
        np.testing.assert_array_equal(mask, np.array([True, False]))

    def test_nei_matches_reference_formula(self):
        rng_data = np.random.default_rng(7)
        x = rng_data.random((12, 3))
        y = 30.0 + 40.0 * np.sum((x - 0.4) ** 2, axis=1)
        sem = np.full(len(x), 0.5)
        scale = max(float(y.std()), 1.0)
        gp, _centre = fit_gp(x, y, sem, scale, seed=0)
        tested = np.unique(x, axis=0)
        candidates = rng_data.random((64, 3))

        ei, mu_c, std_c = noisy_expected_improvement(
            gp, tested, candidates, np.random.default_rng(123), draws=32
        )
        ref_mean, ref_var = latent_prediction(gp, candidates)
        np.testing.assert_allclose(mu_c, ref_mean, rtol=1e-13, atol=1e-14)
        np.testing.assert_allclose(std_c, np.sqrt(ref_var), rtol=1e-13, atol=1e-14)
        self.assertTrue(np.all(np.isfinite(ei)) and np.all(ei >= 0.0))

    def test_predict_maps_cache_returns_identical_predictions(self):
        cfg = SearchConfig(power_kw=10.0, bounds=((0.2, 0.6), (1.1, 1.6), (0.6, 0.85)), initial_points=4)
        pts = [[0.25, 1.2, 0.65], [0.45, 1.4, 0.72], [0.35, 1.5, 0.80], [0.55, 1.15, 0.70]]
        trials = [
            {
                "status": "completed",
                "point": pt,
                "window": {"observed_point": pt, "mean_flows": {}},
                "result": {"corrected_no": 40.0 + 10.0 * i, "corrected_sem": 0.5},
            }
            for i, pt in enumerate(pts)
        ]
        query = np.array([[0.3, 1.3, 0.7], [0.5, 1.2, 0.75]])
        first = predict_maps(cfg, trials, query)
        second = predict_maps(cfg, trials, query)
        self.assertEqual(first, second)


class PressureMetricsEquivalenceTests(unittest.TestCase):
    def test_block_rms_and_in_place_match_reference(self):
        rng = np.random.default_rng(99)
        rate = 20_000.0
        n = 50_123  # non-multiple of segment to exercise tail remainder
        samples = 12.5 + 3.2 * np.sin(2 * np.pi * 250.0 * np.arange(n) / rate) + 0.4 * rng.standard_normal(n)
        analysis = {
            "id": "test",
            "band_hz": [20.0, 2000.0],
            "window": "flattop",
            "segment_samples": 1024,
            "overlap_samples": 512,
            "detrend": "constant",
            "amplitude_convention": "rms_spectrum",
        }
        scale, offset = 2.5, -1.3
        out_copy = pressure_metrics(samples, rate, analysis, scale=scale, offset=offset, in_place=False)

        # Reference float64 calculation
        p = samples * scale + offset
        p = p - p.mean()
        peak = float(np.max(np.abs(p)))
        ref_rms = peak * float(np.sqrt(np.mean((p / peak) ** 2)))
        chunks = len(p) // 1024
        chunk_rms = peak * np.sqrt(np.mean((p[:chunks * 1024].reshape(chunks, 1024) / peak) ** 2, axis=1))
        ref_sd = float(np.std(chunk_rms / peak) * peak)

        self.assertLessEqual(abs(out_copy["rms_pa"] - ref_rms) / ref_rms, 1e-14)
        self.assertLessEqual(abs(out_copy["rms_window_sd_pa"] - ref_sd) / ref_sd, 1e-14)

        buf = samples.copy()
        out_inplace = pressure_metrics(buf, rate, analysis, scale=scale, offset=offset, in_place=True)
        self.assertEqual(out_copy, out_inplace)


class CsvLoggerDetachTests(unittest.TestCase):
    def test_detach_and_close_handle_off_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flows.csv"
            logger = CsvLogger()
            logger.start(path, {"A": ("NH3", "Rich")})
            self.assertTrue(logger.write_row({"A": {"mass_flow": 1.0, "setpoint": 1.0}}, (None, None, None)))
            detached_path, handle = logger.detach()
            self.assertEqual(detached_path, str(path))
            self.assertIsNotNone(handle)
            self.assertFalse(logger.active)
            self.assertEqual(logger.detach(), (None, None))
            CsvLogger.close_handle(handle)
            self.assertTrue(handle.closed)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)


class RampWakeupTests(unittest.TestCase):
    def test_cancel_wakes_sleeping_ramp_thread_immediately(self):
        import threading
        sent = []
        done = threading.Event()
        runner = RampRunner(emit=lambda u, v: sent.append((u, v)))
        started = runner.start(
            "A", [RampLeg("A", 0.0, 10.0)],
            steps=5, interval=2.0,
            on_done=lambda _completed: done.set(),
        )
        self.assertTrue(started)
        time.sleep(0.05)
        t0 = time.monotonic()
        runner.cancel("A")
        self.assertTrue(done.wait(timeout=1.0))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.25)
        self.assertFalse(runner.is_active("A"))


class SequenceFastPathTests(unittest.TestCase):
    def test_track_samples_matches_value_at_for_all_interps(self):
        track = Track(
            key="A",
            label="NH3",
            keyframes=[
                Keyframe(0.0, 0.0, LINEAR),
                Keyframe(2.0, 4.0, HOLD),
                Keyframe(4.0, 8.0, SMOOTH),
                Keyframe(7.0, 2.0, LINEAR),
            ],
        )
        times, values = track.samples(step=0.25)
        for t, v in zip(times, values):
            if t == 4.0:
                continue  # HOLD segment ending at t=4.0 emits both pre- and post-step points
            self.assertAlmostEqual(v, track.value_at(t), places=12)

        seq = Sequence(name="test", tracks=[track])
        emitted = []
        player = SequencePlayer(seq, {"A": "A"}, emit=lambda u, v: emitted.append((u, v)))
        self.assertAlmostEqual(player.duration, 7.0)
        player.prime()
        self.assertEqual(emitted, [("A", 0.0)])
        player.tick(5.5, 5.5)
        self.assertAlmostEqual(emitted[-1][1], track.value_at(5.5), places=12)


class WorkerProjectionTests(unittest.TestCase):
    def test_projected_trials_predict_the_same_slice_as_full_trials(self):
        from flow_controller.domain.response_maps import predict_slice
        from flow_controller.ui.qt_optimiser import _project_trials_for_worker

        config = SearchConfig(
            10, ((.15, .65), (1.05, 1.6), (.5, .85), (5, 15), (.3, 1.0)),
            optimise_power=True, optimise_split=True)
        trials = []
        for index in range(config.initial_points + 2):
            step = index / (config.initial_points + 2)
            point = [.2 + .4 * step, 1.1 + .4 * step, .55 + .25 * step,
                     6 + 8 * step, .4 + .5 * step]
            trials.append({
                "id": str(index), "number": index + 1, "status": "completed", "point": point,
                "window": {"observed_point": point[:3], "mean_flows": config.targets(point),
                           "power_kw": point[3], "split_rich": point[4],
                           "labview_capture": {"unused": list(range(50))}},
                "result": {"corrected_no": 40.0 + 3 * index, "corrected_sem": 1.0},
            })
        points = np.array([[.3, 1.2, .6, 8, .6], [.5, 1.4, .7, 12, .8]])
        full = predict_slice(config, trials, points)
        projected = _project_trials_for_worker(trials)
        self.assertNotIn("labview_capture", projected[0]["window"])
        self.assertEqual(predict_slice(config, projected, points), full)


if __name__ == "__main__":
    unittest.main()
