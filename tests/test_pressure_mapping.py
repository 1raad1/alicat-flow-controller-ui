"""Pure numerical tests for the NO and pressure maps fitted after the fact."""

from copy import deepcopy
import unittest

import numpy as np

from flow_controller.domain.bayesian import SearchConfig
from flow_controller.domain.response_maps import (
    PRESSURE_METRICS, predict_maps, predict_slice, pressure_values)


NO_KEYS = {"no_mean", "no_sd"}
ONE_KEYS = NO_KEYS | {"pressure_mean", "pressure_sd"}
TWO_KEYS = NO_KEYS | {f"{name}_{suffix}" for name in ("pressure_1", "pressure_2", "pressure_larger")
                      for suffix in ("mean", "sd")}


def config(**changes):
    values = dict(power_kw=10, bounds=((.15, .65), (1.05, 1.6), (.5, .85)),
                  initial_points=4, window_seconds=5, candidate_pool_size=128)
    values.update(changes)
    return SearchConfig(**values)


def trial(point, no=40, pressure=5):
    return {"point": list(point), "status": "completed",
            "window": {"observed_point": list(point)},
            "result": {"corrected_no": no, "corrected_sem": .05},
            "pressure": {"rms_pa": pressure,
                         "dominant_amplitude_pa": pressure * .8}}


def response_data(count_exponent=3):
    from scipy.stats import qmc
    unit = qmc.Sobol(3, scramble=True, seed=81).random_base2(count_exponent)
    points = np.asarray([.15, 1.05, .5]) + unit * np.asarray([.5, .55, .35])
    return [trial(point, 40 + 15 * np.sin(5 * x[0]), 5 + 3 * np.cos(5 * x[1]))
            for point, x in zip(points, unit)]


def dual_response_data():
    data = response_data()
    for index, item in enumerate(data):
        rms = item["pressure"]["rms_pa"]
        item["pressure"] = {"transducers": [
            {"id": "pressure_1", "metrics": {"rms_pa": rms}},
            {"id": "pressure_2", "metrics": {"rms_pa": rms * (1.2 + .1 * (index % 3))}},
        ]}
    return data


def without_pressure(data):
    data = deepcopy(data)
    for item in data:
        item.pop("pressure")
    return data


def points_of(data):
    return [item["point"] for item in data]


class PressureValuesTests(unittest.TestCase):
    def test_one_transducer_gives_a_vector(self):
        data = response_data()
        for metric in PRESSURE_METRICS:
            with self.subTest(metric=metric):
                values = pressure_values(metric, data)
                self.assertEqual(values.shape, (len(data),))
                np.testing.assert_allclose(values, [item["pressure"][metric] for item in data])

    def test_two_transducers_give_a_matrix_in_transducer_order(self):
        data = dual_response_data()
        values = pressure_values("rms_pa", data)
        self.assertEqual(values.shape, (len(data), 2))
        expected = [[m["metrics"]["rms_pa"] for m in item["pressure"]["transducers"]] for item in data]
        np.testing.assert_allclose(values, expected)
        self.assertTrue(np.all(values[:, 1] > values[:, 0]))

    def test_invalid_summaries_are_rejected(self):
        data = response_data()
        with self.assertRaises(ValueError):
            pressure_values("mean_pa", data)
        missing = deepcopy(data)
        missing[2]["pressure"].pop("dominant_amplitude_pa")
        with self.assertRaisesRegex(ValueError, "dominant_amplitude_pa"):
            pressure_values("dominant_amplitude_pa", missing)
        # The peak excursion is no longer a response, even where an older test still carries it.
        carrying = deepcopy(data)
        for item in carrying:
            item["pressure"]["peak_abs_pa"] = 2 * item["pressure"]["rms_pa"]
        with self.assertRaises(ValueError):
            pressure_values("peak_abs_pa", carrying)
        negative = deepcopy(data)
        negative[1]["pressure"]["rms_pa"] = -.1
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            pressure_values("rms_pa", negative)
        mixed = dual_response_data()
        mixed[3] = data[3]
        with self.assertRaisesRegex(ValueError, "mix"):
            pressure_values("rms_pa", mixed)
        swapped = dual_response_data()
        swapped[0]["pressure"]["transducers"].reverse()
        with self.assertRaises(ValueError):
            pressure_values("rms_pa", swapped)
        lacking = dual_response_data()
        lacking[0]["pressure"]["transducers"][1]["metrics"].pop("rms_pa")
        with self.assertRaisesRegex(ValueError, "rms_pa for each transducer"):
            pressure_values("rms_pa", lacking)


class PredictMapsTests(unittest.TestCase):
    def test_no_map_alone_when_no_test_has_pressure(self):
        data = without_pressure(response_data())
        points = points_of(data)[:5]
        result = predict_maps(config(), data, points)
        self.assertEqual(set(result), NO_KEYS)
        for key, values in result.items():
            self.assertEqual(len(values), len(points), key)
            self.assertTrue(np.all(np.isfinite(values)), key)
        self.assertTrue(np.all(np.asarray(result["no_sd"]) >= 0))

    def test_one_transducer_adds_a_pressure_map_that_follows_the_data(self):
        data = response_data()
        result = predict_maps(config(), data, points_of(data))
        self.assertEqual(set(result), ONE_KEYS)
        measured = [item["pressure"]["rms_pa"] for item in data]
        np.testing.assert_allclose(
            result["pressure_mean"], measured, atol=.75,
            err_msg="pressure map should pass within 0.75 Pa of smooth measured values (range 2 to 8 Pa)")
        self.assertTrue(np.all(np.asarray(result["pressure_sd"]) >= 0))
        self.assertTrue(np.all(np.isfinite(result["pressure_mean"])))

    def test_two_transducers_add_each_reading_and_the_larger(self):
        data = dual_response_data()
        result = predict_maps(config(), data, points_of(data)[:4])
        self.assertEqual(set(result), TWO_KEYS)
        for key, values in result.items():
            self.assertEqual(len(values), 4, key)
            self.assertTrue(np.all(np.isfinite(values)), key)

    def test_larger_map_models_the_larger_reading(self):
        data = dual_response_data()
        larger = pressure_values("rms_pa", data).max(axis=1)
        result = predict_maps(config(), data, points_of(data))
        np.testing.assert_allclose(
            result["pressure_larger_mean"], larger, atol=1.0,
            err_msg="the larger-transducer map should follow the larger of the two measured readings")

    def test_pressure_maps_need_the_initial_design_count_with_pressure(self):
        settings = config()
        data = without_pressure(response_data())
        originals = response_data()
        points = points_of(data)[:3]
        for index in range(settings.initial_points - 1):
            data[index]["pressure"] = originals[index]["pressure"]
        self.assertEqual(set(predict_maps(settings, data, points)), NO_KEYS)
        data[settings.initial_points - 1]["pressure"] = originals[settings.initial_points - 1]["pressure"]
        self.assertEqual(set(predict_maps(settings, data, points)), ONE_KEYS)

    def test_no_map_does_not_depend_on_pressure(self):
        data = response_data()
        points = points_of(data)
        with_pressure = predict_maps(config(), data, points)
        plain = predict_maps(config(), without_pressure(data), points)
        for key in ("no_mean", "no_sd"):
            np.testing.assert_allclose(with_pressure[key], plain[key], rtol=1e-10, atol=1e-10)
        partial = deepcopy(data)
        partial[0].pop("pressure")
        np.testing.assert_allclose(predict_maps(config(), partial, points)["no_mean"],
                                   plain["no_mean"], rtol=1e-10, atol=1e-10)

    def test_inputs_are_validated(self):
        settings = config()
        data = response_data()
        with self.assertRaisesRegex(ValueError, "initial design"):
            predict_maps(settings, data[:settings.initial_points - 1], [[.3, 1.2, .7]])
        incomplete = deepcopy(data)
        for item in incomplete[:len(data) - settings.initial_points + 1]:
            item["status"] = "invalid"
        with self.assertRaisesRegex(ValueError, "initial design"):
            predict_maps(settings, incomplete, [[.3, 1.2, .7]])
        for point in ([.3, 1.2], [.9, 1.2, .7], [float("nan"), 1.2, .7]):
            with self.subTest(point=point), self.assertRaises(ValueError):
                predict_maps(settings, data, [point])
        self.assertEqual(predict_maps(settings, data, []),
                         {"no_mean": [], "no_sd": [], "pressure_mean": [], "pressure_sd": []})
        self.assertEqual(predict_maps(settings, without_pressure(data), []),
                         {"no_mean": [], "no_sd": []})

    def test_metric_changes_the_pressure_map_but_not_the_no_map(self):
        data = response_data()
        for index, item in enumerate(data):
            item["pressure"]["dominant_amplitude_pa"] = 20 - 2 * item["pressure"]["rms_pa"] + .3 * index
        points = points_of(data)
        rms = predict_maps(config(), data, points, "rms_pa")
        dominant = predict_maps(config(), data, points, "dominant_amplitude_pa")
        self.assertEqual(set(dominant), ONE_KEYS)
        self.assertFalse(np.allclose(rms["pressure_mean"], dominant["pressure_mean"], rtol=.05))
        np.testing.assert_allclose(rms["no_mean"], dominant["no_mean"], rtol=1e-10, atol=1e-10)
        np.testing.assert_allclose(rms["no_sd"], dominant["no_sd"], rtol=1e-10, atol=1e-10)
        with self.assertRaises(ValueError):
            predict_maps(config(), data, points, "unknown")

    def test_pressure_units_rescale_the_map(self):
        data = response_data()
        points = points_of(data)[:5]
        original = predict_maps(config(), data, points)
        for multiplier in (.001, 1000):
            changed = deepcopy(data)
            for item in changed:
                item["pressure"]["rms_pa"] *= multiplier
            result = predict_maps(config(), changed, points)
            with self.subTest(multiplier=multiplier):
                np.testing.assert_allclose(result["pressure_mean"],
                                           np.asarray(original["pressure_mean"]) * multiplier, rtol=1e-4)
                np.testing.assert_allclose(result["pressure_sd"],
                                           np.asarray(original["pressure_sd"]) * multiplier, rtol=1e-4)
                np.testing.assert_allclose(result["no_mean"], original["no_mean"], rtol=1e-10)

    def test_constant_pressure_gives_finite_maps(self):
        data = response_data()
        for item in data:
            item["pressure"]["rms_pa"] = 3.0
        result = predict_maps(config(), data, points_of(data)[:3])
        self.assertTrue(np.all(np.isfinite(result["pressure_mean"])))
        np.testing.assert_allclose(result["pressure_mean"], 3.0, atol=1e-3)


class PredictSliceTests(unittest.TestCase):
    def test_the_fit_is_drawn_before_the_initial_design_is_complete(self):
        data = without_pressure(response_data())[:2]
        points = points_of(response_data())
        with self.assertRaisesRegex(ValueError, "initial design"):
            predict_maps(config(), data, points)
        result = predict_slice(config(), data, points)
        self.assertEqual(result["tests"], 2)
        for key in ("mean", "sd"):
            self.assertEqual(len(result[key]), len(points), key)
            self.assertTrue(np.all(np.isfinite(result[key])), key)
        self.assertTrue(np.all(np.asarray(result["sd"]) >= 0))
        self.assertGreaterEqual(result["noise_sd"], 0)

    def test_one_test_is_too_few_to_fit(self):
        with self.assertRaisesRegex(ValueError, "2 completed tests"):
            predict_slice(config(), response_data()[:1], points_of(response_data()))
        pending = response_data()[:3]
        pending[1]["status"] = pending[2]["status"] = "invalid"
        with self.assertRaisesRegex(ValueError, "2 completed tests"):
            predict_slice(config(), pending, points_of(response_data()))

    def test_it_is_the_model_the_maps_are_drawn_from(self):
        data = without_pressure(response_data())
        points = points_of(data) + [[.4, 1.3, .7], [.65, 1.6, .85]]
        maps = predict_maps(config(), data, points)
        result = predict_slice(config(), data, points)
        np.testing.assert_allclose(result["mean"], maps["no_mean"])
        np.testing.assert_allclose(result["sd"], maps["no_sd"])

    def test_the_band_is_wider_away_from_the_tests(self):
        data = without_pressure(response_data())
        tested = np.asarray(points_of(data))
        bounds = np.asarray(config().bounds)
        corners = np.asarray([[bounds[0][a], bounds[1][b], bounds[2][c]]
                              for a in (0, 1) for b in (0, 1) for c in (0, 1)])
        span = bounds[:, 1] - bounds[:, 0]
        gaps = [np.linalg.norm((tested - corner) / span, axis=1).min() for corner in corners]
        far = corners[int(np.argmax(gaps))]
        result = predict_slice(config(), data, list(tested) + [far])
        self.assertGreater(result["sd"][-1], max(result["sd"][:-1]))


if __name__ == "__main__":
    unittest.main()
