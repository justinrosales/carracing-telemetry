import json
import math
import tempfile
import unittest
from pathlib import Path
from threading import Event

from telemetry import ExperimentSettings, evaluate, record_run


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class SeededTelemetryTest(unittest.TestCase):
    def test_capture_replays_the_live_alerts_and_distinguishes_a_stop(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for scenario in ("drive", "stop", "freeze"):
                with self.subTest(scenario=scenario):
                    published = []
                    summary = record_run(
                        directory, scenario, scenario, 42,
                        lambda channel, line: published.append((channel, line)),
                        paced=False,
                    )
                    data = directory / f"{scenario}.jsonl"
                    truth = directory / f"{scenario}.truth.jsonl"
                    self.assertEqual(summary["sim_time_s"], 16)
                    self.assertEqual(
                        data.read_text().splitlines(),
                        [line for channel, line in published if channel == "record"],
                    )
                    self.assertEqual(
                        truth.read_text().splitlines(),
                        [line for channel, line in published if channel == "truth"],
                    )
                    result = evaluate(data)
                    self.assertTrue(result["matches_live_alerts"])
                    self.assertEqual(result["alert_count"], 1 if scenario == "freeze" else 0)
                    self.assertEqual(result["false_alert_count"], 0)
                    if scenario == "stop":
                        self.assertLess(read_jsonl(truth)[-1]["values"]["speed"], 0.05)
                    if scenario == "freeze":
                        self.assertGreater(result["detection_delay_s"], 0)
                        self.assertLess(result["detection_delay_s"], 2)
                        held = [
                            row for row in read_jsonl(data)
                            if row.get("source") == "position" and 7 <= row["sim_time_s"] < 11
                        ]
                        self.assertGreater(len(held), 1)
                        self.assertEqual(len({row["frame"] for row in held}), len(held))
                        self.assertTrue(all(row["values"] == held[0]["values"] for row in held))
                        poses = [
                            row["values"] for row in read_jsonl(truth)
                            if row["frame"] in (held[0]["frame"], held[-1]["frame"])
                        ]
                        self.assertGreater(
                            math.hypot(poses[-1]["x"] - poses[0]["x"], poses[-1]["y"] - poses[0]["y"]),
                            10,
                        )


    def test_custom_rates_and_fault_window_align_to_sensor_samples(self):
        settings = ExperimentSettings(
            position_hz=7, speed_hz=13, fault_start_s=6.03, fault_end_s=10.13,
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            record_run(directory, "custom", "freeze", 42, paced=False, settings=settings)
            path = directory / "custom.jsonl"
            records = read_jsonl(path)
            for source, rate in (("position", 7), ("speed", 13)):
                samples = [row for row in records if row.get("source") == source]
                frames = [row["frame"] for row in samples]
                self.assertEqual(frames[0], 0)
                self.assertEqual(frames[-1], 800)
                self.assertEqual(len(frames), 16 * rate + 1)
                self.assertTrue(all(frame == math.ceil(i * 50 / rate) for i, frame in enumerate(frames)))

            summary = evaluate(path)
            self.assertEqual(summary["position_hz"], 7)
            self.assertEqual(summary["speed_hz"], 13)
            self.assertEqual(summary["requested_fault_start_s"], 6.03)
            self.assertEqual(summary["requested_fault_end_s"], 10.13)
            self.assertEqual(summary["observed_fault_start_s"], 6.16)
            self.assertEqual(summary["observed_fault_end_s"], 10.16)
            self.assertEqual(summary["outcome"], "detected")
            self.assertGreater(summary["detection_delay_s"], 0)
            self.assertEqual(summary["false_alert_count"], 0)
            self.assertTrue(summary["matches_live_alerts"])

    def test_alerts_outside_a_legacy_fault_window_count_as_false(self):
        rows = [{"event": "run_started", "scenario": "freeze", "seed": 42}]
        for time_s, x in ((5, 0), (6.2, 0), (7, 4), (8.2, 4), (11, 12), (12.2, 12)):
            if time_s in (7, 11):
                rows.append({"event": "fault_started" if time_s == 7 else "fault_ended", "sim_time_s": time_s})
            for source, values in (("speed", {"speed": 8}), ("position", {"x": x, "y": 0})):
                rows.append({
                    "run_id": "legacy",
                    "source": source,
                    "values": values,
                    "frame": round(time_s * 50),
                    "sim_time_s": time_s,
                    "received_elapsed_s": time_s,
                })
            if time_s in (6.2, 8.2, 12.2):
                rows.append({"event": "freeze_alert", "sim_time_s": time_s})
        rows.append({"event": "run_finished", "reason": "duration"})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            summary = evaluate(path)
        self.assertEqual(summary["first_alert_s"], 6.2)
        self.assertEqual(summary["detection_delay_s"], 1.2)
        self.assertEqual(summary["false_alert_count"], 2)
        self.assertEqual(summary["requested_fault_start_s"], 7)
        self.assertEqual(summary["requested_fault_end_s"], 11)
        self.assertTrue(summary["matches_live_alerts"])

    def test_duration_can_extend_past_the_simulators_default_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            summary = record_run(
                directory, "longer", "drive", 42, paced=False,
                settings=ExperimentSettings(duration_s=22),
            )
            self.assertEqual(summary["reason"], "duration")
            self.assertEqual(summary["sim_time_s"], 22)
            truth = read_jsonl(directory / "longer.truth.jsonl")
            self.assertEqual(truth[-1]["sim_time_s"], 22)
            self.assertEqual(len(truth), 1101)

    def test_ending_early_keeps_both_recordings_at_the_same_cutoff(self):
        for stop_before_start in (False, True):
            with self.subTest(stop_before_start=stop_before_start), tempfile.TemporaryDirectory() as folder:
                directory = Path(folder)
                cancelled = Event()
                if stop_before_start:
                    cancelled.set()

                def stop_after_sample(channel, raw):
                    if channel == "truth" and json.loads(raw)["frame"] == 64:
                        cancelled.set()

                result = record_run(
                    directory, "partial", "drive", 42, stop_after_sample,
                    paced=False, cancelled=cancelled, settings=ExperimentSettings(duration_s=12),
                )
                samples = read_jsonl(directory / "partial.truth.jsonl")
                telemetry_path = directory / "partial.jsonl"
                records = read_jsonl(telemetry_path)
                self.assertEqual(records[-1], result)
                self.assertEqual(result["reason"], "stopped")
                self.assertEqual(result["frame"], 0 if stop_before_start else 64)
                self.assertEqual(result["sim_time_s"], samples[-1]["sim_time_s"])
                self.assertEqual(len(samples), result["frame"] + 1)
                self.assertTrue(any(record.get("source") == "position" for record in records))
                evaluated = evaluate(telemetry_path)
                self.assertEqual(evaluated["planned_duration_s"], 12)
                self.assertEqual(evaluated["recorded_duration_s"], result["sim_time_s"])
                self.assertTrue(evaluated["matches_live_alerts"])

    def test_freeze_window_must_fit_the_requested_run(self):
        settings = ExperimentSettings(duration_s=4)
        settings.validate_scenario("drive")
        with self.assertRaisesRegex(ValueError, "run duration"):
            settings.validate_scenario("freeze")
        for duration in (0, 121, 3.5, True):
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, "Run duration"):
                ExperimentSettings(duration_s=duration)

    def test_rejects_unavailable_rates_and_backwards_fault_windows(self):
        for options in ({"speed_hz": 51}, {"position_hz": 0}, {"position_hz": 7.5},
                        {"fault_start_s": 0}, {"fault_start_s": 9, "fault_end_s": 8}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ExperimentSettings(**options)


if __name__ == "__main__":
    unittest.main()
