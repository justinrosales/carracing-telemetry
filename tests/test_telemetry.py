import json
import math
import tempfile
import unittest
from pathlib import Path
from threading import Event

from corridor import Corridor, CorridorMonitor
from simulator import MAX_ROUTE_POINTS, ROUTE_ARRIVAL_DISTANCE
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

    def test_drawn_route_follows_waypoints_and_records_both_streams(self):
        route = [[-38, -25], [5, -25], [5, 23]]
        settings = ExperimentSettings(route=route, fault_start_s=2, fault_end_s=4, duration_s=12)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            result = record_run(directory, "drawn", "freeze", 42, paced=False, settings=settings)
            samples = directory / "drawn.jsonl"
            records = read_jsonl(samples)
            poses = [row["values"] for row in read_jsonl(directory / "drawn.truth.jsonl")]
            diagnosis = evaluate(samples)

        self.assertEqual(records[0]["drawn_route"], route)
        self.assertEqual(records[-1], result)
        self.assertEqual(result["reason"], "route_completed")
        self.assertLess(result["sim_time_s"], settings.duration_s)
        self.assertEqual(len(poses), result["frame"] + 1)
        self.assertEqual([poses[0]["x"], poses[0]["y"]], route[0])
        self.assertLess(min(math.dist((pose["x"], pose["y"]), route[1]) for pose in poses), 8)
        self.assertLessEqual(math.dist((poses[-1]["x"], poses[-1]["y"]), route[-1]), ROUTE_ARRIVAL_DISTANCE)
        held = [
            row for row in records
            if row.get("source") == "position" and 2 <= row["sim_time_s"] < 4
        ]
        self.assertGreater(len(held), 1)
        self.assertTrue(all(row["values"] == held[0]["values"] for row in held))
        self.assertGreater(math.dist(
            (poses[held[0]["frame"]]["x"], poses[held[0]["frame"]]["y"]),
            (poses[held[-1]["frame"]]["x"], poses[held[-1]["frame"]]["y"]),
        ), 10)
        self.assertTrue(diagnosis["drawn_route"])
        self.assertTrue(diagnosis["matches_live_alerts"])
        self.assertEqual(diagnosis["alert_count"], 1)
        self.assertEqual(diagnosis["false_alert_count"], 0)

    def test_corridor_crossings_are_recorded_without_ending_the_drive(self):
        route = [[-52, 0], [52, 0]]
        left = [[-55, 5], [-18, 5], [-7, -3], [7, -3], [18, 5], [55, 5]]
        right = [[55, -10], [-55, -10]]
        settings = ExperimentSettings(
            route=route, left_edge=left, right_edge=right, grid_wu_per_cell=15,
            fault_start_s=2, fault_end_s=4, duration_s=14,
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            result = record_run(directory, "corridor", "freeze", 42, paced=False, settings=settings)
            data = directory / "corridor.jsonl"
            rows = read_jsonl(data)
            truth = read_jsonl(directory / "corridor.truth.jsonl")
            evaluated = evaluate(data)

        self.assertEqual(rows[0]["drawn_route"], route)
        self.assertEqual(rows[0]["corridor"], {"left": left, "right": right[::-1]})
        self.assertEqual(rows[0]["grid_wu_per_cell"], 15)
        crossings = [row for row in rows if row.get("event", "").startswith("corridor_")]
        self.assertEqual([row["event"] for row in crossings], ["corridor_exit", "corridor_enter"])
        self.assertEqual([row["boundary"] for row in crossings], ["left", "left"])
        self.assertGreater(result["sim_time_s"], crossings[-1]["sim_time_s"])
        self.assertEqual(result["reason"], "route_completed")
        self.assertEqual(result["frame"], truth[-1]["frame"])
        self.assertEqual(evaluated["corridor_exits"], 1)
        self.assertAlmostEqual(
            evaluated["corridor_outside_s"], crossings[1]["sim_time_s"] - crossings[0]["sim_time_s"], places=5,
        )
        self.assertTrue(evaluated["matches_live_alerts"])
        self.assertEqual(evaluated["alert_count"], 1)

    def test_subframe_crossings_and_boundary_grazes(self):
        zone = Corridor([[0, 2], [10, 2]], [[0, -2], [10, -2]], [[0, 0], [10, 0]])
        transit = CorridorMonitor(zone)
        self.assertEqual(transit.observe({"x": 5, "y": 3}, 0)[0]["event"], "corridor_started_outside")
        hits = transit.observe({"x": 5, "y": -3}, 0.06)
        self.assertEqual([(hit["event"], hit["boundary"], hit["sim_time_s"]) for hit in hits],
                         [("corridor_enter", "left", 0.01), ("corridor_exit", "right", 0.05)])
        self.assertAlmostEqual(transit.outside_s, 0.02)

        graze = CorridorMonitor(zone)
        graze.observe({"x": -1, "y": 2}, 0)
        self.assertEqual(graze.observe({"x": 5, "y": 2}, 1), [])
        self.assertEqual(graze.exits, 0)
        self.assertEqual(graze.observe({"x": 5, "y": 1}, 2)[0]["event"], "corridor_enter")

    def test_corridor_checks_for_closed_noncrossing_edges_and_valid_grid_scale(self):
        route = [[0, 0], [20, 0]]
        with self.assertRaisesRegex(ValueError, "both corridor edges"):
            ExperimentSettings(route=route, left_edge=[[0, 2], [20, 2]])
        with self.assertRaisesRegex(ValueError, "cross or overlap"):
            ExperimentSettings(route=route, left_edge=[[0, 4], [20, -4]], right_edge=[[0, -4], [20, 4]])
        with self.assertRaisesRegex(ValueError, "Grid scale"):
            ExperimentSettings(route=route, grid_wu_per_cell=0)

    def test_drawn_route_rejects_invalid_points_and_removes_duplicates(self):
        for invalid in (
            [],
            [[0, 0], [0, 0]],
            [[0, 0], [float("nan"), 20]],
            [[0, 0], [301, 0]],
            [[True, 0], [20, 40]],
            [[0, 0]] * (MAX_ROUTE_POINTS + 1),
        ):
            with self.subTest(route=invalid), self.assertRaises(ValueError):
                ExperimentSettings(route=invalid)
        valid = ExperimentSettings(route=[[0, 0], [0, 0], [20, 0]])
        self.assertEqual(valid.route, ((0, 0), (20, 0)))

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
