import math
import random
import unittest

from flow_controller.domain.analyser_response import AnalyserResponseDetector, ResponseCriteria


def ready_detector(*, baseline=50.0, criteria=None):
    detector = AnalyserResponseDetector(criteria)
    sequence = 100
    for timestamp in range(16):
        detector.add_sample(timestamp, baseline + 0.05 * math.sin(timestamp), "mexa-no", sequence)
        sequence += 1
    assert detector.baseline_ready
    detector.begin_step(16.0)
    return detector, sequence


def complete_response(*, rising=True):
    detector, sequence = ready_detector()
    result = None
    target = 100.0 if rising else 10.0
    for timestamp in range(16, 61):
        elapsed = timestamp - 16
        value = 50.0 + (target - 50.0) * (1.0 - math.exp(-elapsed / 3.0))
        result = detector.add_sample(
            timestamp, value, "mexa-no", sequence, allow_stable=timestamp >= 22
        ) or result
        sequence += 1
        if result:
            break
    return detector, result


def fluctuation(sd, seed):
    """Endless NO fluctuation that, like the rig's, stays correlated over about 5 s."""
    source = random.Random(seed)
    recent = [source.gauss(0.0, 1.0) for _ in range(5)]
    while True:
        recent = recent[1:] + [source.gauss(0.0, 1.0)]
        yield sd * sum(recent) / math.sqrt(5)


def noisy_response(level, *, sd, seed, before=200.0, seconds=880):
    """Step from ``before`` to ``level(elapsed)``, fluctuating by ``sd`` around both."""
    noise = fluctuation(sd, seed)
    detector = AnalyserResponseDetector()
    timestamp = sequence = 0
    while not detector.baseline_ready:
        timestamp += 1
        sequence += 1
        detector.add_sample(timestamp, before + next(noise), "mexa-no", sequence)
    detector.begin_step(timestamp)
    for elapsed in range(1, seconds):
        sequence += 1
        value = max(0.0, level(elapsed) + next(noise))
        result = detector.add_sample(
            timestamp + elapsed, value, "mexa-no", sequence, allow_stable=elapsed > 5)
        if result:
            return detector, result
    return detector, None


class AnalyserResponseTests(unittest.TestCase):
    def test_completes_rising_and_falling_response(self):
        for rising in (True, False):
            with self.subTest(rising=rising):
                detector, result = complete_response(rising=rising)
                self.assertEqual(detector.state, "completed")
                self.assertIsNotNone(result)
                self.assertGreater(result.signed_amplitude_ppm * (1 if rising else -1), 35)
                self.assertGreaterEqual(result.t10_s, 0)
                self.assertLess(result.t10_s, result.t50_s)
                self.assertLess(result.t50_s, result.t90_s)
                self.assertAlmostEqual(result.rise_10_90_s, result.t90_s - result.t10_s)
                self.assertIn("not an analyser-only", " ".join(result.caveats))
                self.assertEqual(
                    len(result.raw_accepted_samples),
                    result.last_sequence - result.first_sequence + 1,
                )

    def test_completes_at_a_real_analyser_cadence(self):
        """Readings never arrive a whole number of seconds apart on hardware."""
        for interval in (0.74, 0.998, 1.3, 2.9):
            with self.subTest(interval=interval):
                detector = AnalyserResponseDetector()
                timestamp, sequence = 1_800_000_000.123, 0
                while not detector.baseline_ready:
                    timestamp += interval
                    sequence += 1
                    detector.add_sample(timestamp, 50.0, "mexa-no", sequence)
                command = timestamp
                detector.begin_step(command)
                result = None
                while result is None and timestamp - command < 120:
                    timestamp += interval
                    sequence += 1
                    value = 50.0 + 50.0 * (1.0 - math.exp(-(timestamp - command) / 3.0))
                    result = detector.add_sample(
                        timestamp, value, "mexa-no", sequence, allow_stable=True)
                self.assertIsNotNone(result, detector.waiting_for)
                span = result.stable_window_end - result.stable_window_start
                expected = result.criteria.stable_window_s + result.criteria.stable_confirm_s
                self.assertGreaterEqual(span, expected)
                self.assertLess(span, expected + 2 * interval)
                self.assertEqual(result.final.span_s, span)

    def test_baseline_equal_window_and_min_span_completes_at_real_cadence(self):
        criteria = ResponseCriteria(baseline_window_s=15.0, baseline_min_span_s=15.0)
        detector = AnalyserResponseDetector(criteria)
        timestamp, sequence = 1_800_000_000.123, 0
        while not detector.baseline_ready and sequence < 50:
            timestamp += 0.74
            sequence += 1
            detector.add_sample(timestamp, 50.0, "mexa-no", sequence)
        self.assertTrue(detector.baseline_ready, detector.waiting_for)
        self.assertGreaterEqual(detector.baseline_metrics.span_s, 15.0)

    def test_slow_cadence_waiting_for_names_missing_sample_count(self):
        # 4.5 s intervals: 6 post-step samples span 22.5 s (>= 20 s) while still
        # short of stable_min_samples=7.
        detector, sequence = ready_detector(criteria=ResponseCriteria(stable_min_samples=7))
        ts = 15.0
        for _ in range(6):
            ts += 4.5
            detector.add_sample(ts, 90.0, "mexa-no", sequence, allow_stable=True)
            sequence += 1
        self.assertIn("6 of the 7 readings", detector.waiting_for)
        self.assertNotIn("of the 20 s", detector.waiting_for)

    def test_waiting_for_names_what_is_missing_with_its_figures(self):
        detector = AnalyserResponseDetector()
        detector.add_sample(0, 50.0, "mexa-no", 0)
        self.assertIn("1 NO readings over 0 s", detector.waiting_for)
        for timestamp in range(1, 20):
            detector.add_sample(timestamp, 50.0 + timestamp, "mexa-no", timestamp)
        self.assertRegex(detector.waiting_for, r"baseline NO is drifting 19\.0 ppm over 19 s \(limit 1\.\d ppm\)")

        detector, sequence = ready_detector()
        self.assertIn("no sustained NO change yet", detector.waiting_for)
        self.assertIn("2.0 ppm away from the 50.0 ppm baseline", detector.waiting_for)
        steps = iter(range(16, 400))

        def feed(value, count, **gate):
            nonlocal sequence
            for _ in range(count):
                detector.add_sample(next(steps), value(), "mexa-no", sequence, **gate)
                sequence += 1

        feed(lambda: 90.0, 5)
        self.assertIn("B flows have not been confirmed settled", detector.waiting_for)
        feed(lambda: 90.0, 5, allow_stable=True)
        self.assertRegex(detector.waiting_for, r"plateau has \d+ of the 20 s it must hold")
        ramp = iter(range(1000))
        feed(lambda: 90.0 + next(ramp), 25, allow_stable=True)
        self.assertRegex(detector.waiting_for, r"still drifting 20\.0 ppm over 20 s \(limit \d+\.\d ppm")
        noise = iter(range(1000))
        feed(lambda: 100.0 + 20.0 * (next(noise) % 2), 25, allow_stable=True)
        self.assertRegex(detector.waiting_for, r"of the 2\d\d s it must hold to average out the NO fluctuation")
        feed(lambda: 100.0 + 40.0 * (next(noise) % 2), 25, allow_stable=True)
        self.assertRegex(
            detector.waiting_for,
            r"fluctuating by 2\d\.\d ppm \(SD\) on a \d+\.\d ppm step, which would take \d+ s "
            r"to average out \(limit 300 s\); if this persists, choose A and B further apart")
        feed(lambda: 50.5, 25, allow_stable=True)
        self.assertIn("not 2.0 ppm away from the 50.0 ppm baseline", detector.waiting_for)
        self.assertEqual(detector.state, "response")

    def test_normal_fluctuation_does_not_stop_a_settled_level_being_accepted(self):
        """The scatter is 10 % of the step, twice what one 20 s window can average out."""
        for seed in range(20):
            with self.subTest(seed=seed):
                detector, result = noisy_response(
                    lambda elapsed: 200.0 if elapsed < 6 else 600.0, sd=40.0, seed=seed)
                self.assertIsNotNone(result, detector.waiting_for)
                self.assertAlmostEqual(result.final.mean_ppm, 600.0, delta=40.0)
                self.assertLessEqual(
                    result.final.drift_ppm, 0.05 * abs(result.signed_amplitude_ppm))
                self.assertLess(result.stable_window_end - result.command_at, 450.0)

    def test_the_plateau_is_averaged_for_as_long_as_its_fluctuation_needs(self):
        _, quiet = complete_response()
        self.assertLess(quiet.final.span_s, 32.0)
        self.assertNotIn("fluctuated", " ".join(quiet.caveats))

        _, noisy = noisy_response(
            lambda elapsed: 200.0 if elapsed < 6 else 600.0, sd=40.0, seed=1)
        c = noisy.criteria
        self.assertGreater(noisy.final.span_s, c.stable_window_s + c.stable_confirm_s + 5.0)
        mean_error = noisy.final.fluctuation_ppm / math.sqrt(
            noisy.final.span_s / c.fluctuation_correlation_s)
        self.assertLessEqual(
            mean_error, c.stable_mean_error_rel_amplitude * abs(noisy.signed_amplitude_ppm))
        self.assertIn("repeat the test", " ".join(noisy.caveats))

    def test_a_level_still_climbing_under_the_fluctuation_is_not_settled(self):
        for seed in range(10):
            with self.subTest(seed=seed):
                detector, result = noisy_response(
                    lambda elapsed: 600.0 + 6.0 * elapsed, sd=12.0, seed=seed, seconds=120)
                self.assertIsNone(result)
                self.assertEqual(detector.state, "response")

    def test_fluctuation_without_a_step_is_never_a_response(self):
        for seed in range(10):
            with self.subTest(seed=seed):
                _, result = noisy_response(lambda elapsed: 200.0, sd=12.0, seed=seed)
                self.assertIsNone(result)

    def test_an_excursion_the_wrong_way_does_not_block_or_date_the_response(self):
        detector, sequence = ready_detector()
        values = [50.0, 45.0, 45.0, 45.0, 50.0, 50.0] + [90.0] * 40
        result = None
        for timestamp, value in enumerate(values, start=16):
            result = detector.add_sample(
                timestamp, value, "mexa-no", sequence, allow_stable=True)
            sequence += 1
            if result:
                break
        self.assertIsNotNone(result, detector.waiting_for)
        self.assertEqual(result.change_at, 22)
        self.assertEqual(result.command_to_change_s, 6.0)

    def test_the_change_is_never_dated_after_the_plateau_it_led_to(self):
        """A stored run is refused if it is, and a small noisy step can cause it."""
        for level, sd in ((250.0, 9.0), (300.0, 18.0)):
            with self.subTest(level=level):
                detector, result = noisy_response(lambda elapsed: level, sd=sd, seed=24)
                self.assertIsNotNone(result, detector.waiting_for)
                self.assertLessEqual(result.command_to_change_s, result.command_to_stable_s)

    def test_fluctuation_is_the_scatter_left_once_the_trend_is_removed(self):
        detector = AnalyserResponseDetector()
        for timestamp in range(20):
            detector.add_sample(timestamp, 50.0 + 2.0 * timestamp, "mexa-no", timestamp)
        self.assertGreater(detector.baseline_metrics.sd_ppm, 10.0)
        self.assertAlmostEqual(detector.baseline_metrics.fluctuation_ppm, 0.0)
        self.assertAlmostEqual(detector.baseline_metrics.drift_ppm, 38.0)

    def test_longest_plateau_window_cannot_be_below_the_shortest(self):
        with self.assertRaisesRegex(ValueError, "longest plateau window"):
            ResponseCriteria(stable_window_s=30.0, stable_window_max_s=20.0)

    def test_no_change_never_completes(self):
        detector, sequence = ready_detector()
        for timestamp in range(16, 80):
            self.assertIsNone(detector.add_sample(
                timestamp, 50.05, "mexa-no", sequence, allow_stable=True))
            sequence += 1
        self.assertEqual(detector.state, "response")

    def test_isolated_noisy_departures_do_not_trigger_change(self):
        detector, sequence = ready_detector()
        for index, timestamp in enumerate(range(16, 56)):
            value = 56.0 if index in {4, 13, 25} else 50.0
            self.assertIsNone(detector.add_sample(
                timestamp, value, "mexa-no", sequence, allow_stable=True))
            sequence += 1
        self.assertEqual(detector.state, "response")
        self.assertIsNone(detector.result)

    def test_first_sustained_departure_time_is_not_replaced(self):
        detector, sequence = ready_detector()
        for timestamp, value in zip(range(16, 25), [50, 55, 56, 57, 50, 50, 43, 42, 41]):
            detector.add_sample(timestamp, value, "mexa-no", sequence)
            sequence += 1
        self.assertEqual(detector._change_at, 17)

    def test_allow_stable_gate_prevents_early_completion(self):
        detector, sequence = ready_detector()
        for timestamp in range(16, 51):
            value = 90.0 if timestamp >= 18 else 50.0
            self.assertIsNone(detector.add_sample(timestamp, value, "mexa-no", sequence))
            sequence += 1
        self.assertEqual(detector.state, "response")
        for timestamp in range(51, 61):
            self.assertIsNone(detector.add_sample(
                timestamp, 90.0, "mexa-no", sequence, allow_stable=True))
            sequence += 1
        self.assertIn("must stay so for 1 s more", detector.waiting_for)
        self.assertIsNotNone(detector.add_sample(
            61, 90.0, "mexa-no", sequence, allow_stable=True))

    def test_a_plateau_that_does_not_last_is_not_the_settled_level(self):
        detector, sequence = ready_detector()
        values = [90.0] * 25 + [90.0 + 5.0 * step for step in range(1, 11)] + [140.0] * 40
        result = None
        for timestamp, value in enumerate(values, start=16):
            result = detector.add_sample(
                timestamp, value, "mexa-no", sequence, allow_stable=True)
            sequence += 1
            if result:
                break
        self.assertIsNotNone(result, detector.waiting_for)
        self.assertGreater(result.stable_window_start, 45.0)
        self.assertAlmostEqual(result.final.mean_ppm, 140.0, delta=2.0)

    def test_losing_flow_confirmation_restarts_the_plateau_check(self):
        detector, sequence = ready_detector()
        for timestamp in range(16, 60):
            self.assertIsNone(detector.add_sample(
                timestamp, 90.0, "mexa-no", sequence,
                allow_stable=timestamp >= 45 and timestamp != 54))
            sequence += 1
        self.assertRegex(detector.waiting_for, r"must stay so for \d s more")

    def test_rejects_invalid_stream(self):
        cases = [
            ({"timestamp_s": 15, "no_ppm": 50, "source_id": "mexa-no", "sequence": 116}, "timestamps"),
            ({"timestamp_s": 16, "no_ppm": 50, "source_id": "other", "sequence": 116}, "source"),
            ({"timestamp_s": 16, "no_ppm": 50, "source_id": "mexa-no", "sequence": 118}, "sequence"),
            ({"timestamp_s": 22, "no_ppm": 50, "source_id": "mexa-no", "sequence": 116}, "gap"),
        ]
        for kwargs, message in cases:
            with self.subTest(message=message):
                detector, _ = ready_detector()
                with self.assertRaisesRegex(ValueError, message):
                    detector.add_sample(**kwargs)
                self.assertEqual(detector.state, "failed")

    def test_recommendation_uses_start_of_stable_window_and_rounds_up(self):
        _, result = complete_response()
        flow_reached_at = result.command_at
        enriched = result.with_flow_reached_at(flow_reached_at)
        expected = result.stable_window_start - result.command_at
        quantum = result.criteria.recommendation_quantum_s
        rounded = math.ceil(result.criteria.recommendation_factor * expected / quantum) * quantum
        self.assertEqual(enriched.flow_to_stable_s, expected)
        self.assertEqual(enriched.recommended_delay_s, rounded)
        self.assertEqual(enriched.sample_resolution_s, 1.0)
        self.assertGreater(result.stable_window_end, result.stable_window_start)

    def test_flow_settling_after_stability_start_never_makes_negative_delay(self):
        _, result = complete_response()
        enriched = result.with_flow_reached_at(result.stable_window_end)
        self.assertEqual(enriched.flow_to_stable_s, 0.0)
        self.assertEqual(enriched.recommended_delay_s, 5.0)

    def test_the_drift_limit_is_a_share_of_the_step_or_a_fixed_ppm(self):
        def run(**limits):
            detector, sequence = ready_detector(criteria=ResponseCriteria(**limits))
            for elapsed in range(1, 60):  # a 50 ppm step still rising 0.15 ppm/s, 3 ppm in 20 s
                sequence += 1
                if detector.add_sample(16 + elapsed, 100 + .15 * elapsed, "mexa-no",
                                       sequence - 1, allow_stable=True):
                    break
            return detector

        self.assertEqual(run(stable_drift_rel_amplitude=.2).state, "completed")
        self.assertEqual(run(stable_drift_unit="ppm", stable_drift_ppm=6.0).state, "completed")
        strict = run(stable_drift_rel_amplitude=.2, stable_drift_unit="ppm", stable_drift_ppm=1.0)
        self.assertEqual(strict.state, "response")
        self.assertIn("(limit 1.0 ppm", strict.waiting_for)
        with self.assertRaises(ValueError):
            ResponseCriteria(stable_drift_unit="SLPM")

    def test_baseline_requires_span_and_low_drift(self):
        detector = AnalyserResponseDetector()
        for sequence, timestamp in enumerate(range(0, 16, 3)):
            detector.add_sample(timestamp, 20 + timestamp, "mexa-no", sequence)
        self.assertFalse(detector.baseline_ready)
        self.assertIsNotNone(detector.baseline_metrics)

    def test_timeout_and_cancel_are_terminal(self):
        detector, _ = ready_detector(criteria=ResponseCriteria(timeout_s=30.0))
        with self.assertRaises(TimeoutError):
            detector.check_timeout(47.0)
        self.assertEqual(detector.state, "failed")
        other = AnalyserResponseDetector()
        other.cancel("operator stop")
        self.assertEqual(other.state, "cancelled")
        self.assertEqual(other.failure_reason, "operator stop")


if __name__ == "__main__":
    unittest.main()
