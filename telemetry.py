import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from corridor import Corridor, CorridorMonitor
from simulator import CarRacing, normalize_route

SCENARIOS = {"drive": "Healthy drive", "stop": "Brake to a stop", "freeze": "Freeze position sensor"}
DEFAULT_DURATION_S = 16
MAX_DURATION_S = 120
FREEZE_START_S = 7
FREEZE_END_S = 11
DEFAULT_SEED = 42
SIMULATION_HZ = 50
DEFAULT_POSITION_HZ = 10
DEFAULT_SPEED_HZ = 25
DEFAULT_GRID_WU = 20


@dataclass(frozen=True)
class ExperimentSettings:
    position_hz: int = DEFAULT_POSITION_HZ
    speed_hz: int = DEFAULT_SPEED_HZ
    fault_start_s: float = FREEZE_START_S
    fault_end_s: float = FREEZE_END_S
    duration_s: int = DEFAULT_DURATION_S
    route: tuple[tuple[float, float], ...] | None = None
    left_edge: tuple[tuple[float, float], ...] | None = None
    right_edge: tuple[tuple[float, float], ...] | None = None
    grid_wu_per_cell: int = DEFAULT_GRID_WU
    corridor: Corridor | None = field(init=False, default=None, repr=False, compare=False)

    def __post_init__(self):
        for name, rate in (("Position", self.position_hz), ("Speed", self.speed_hz)):
            if type(rate) is not int or not 1 <= rate <= SIMULATION_HZ:
                raise ValueError(f"{name} rate must be a whole number from 1 to {SIMULATION_HZ} Hz.")
        if type(self.duration_s) is not int or not 1 <= self.duration_s <= MAX_DURATION_S:
            raise ValueError(f"Run duration must be a whole number from 1 to {MAX_DURATION_S} seconds.")
        if any(type(t) not in (int, float) for t in (self.fault_start_s, self.fault_end_s)) or not (
            0 < self.fault_start_s < self.fault_end_s <= MAX_DURATION_S
        ):
            raise ValueError(f"Choose a fault window with 0 < start < end ≤ {MAX_DURATION_S} s.")

        if type(self.grid_wu_per_cell) is not int or not 5 <= self.grid_wu_per_cell <= 100:
            raise ValueError("Grid scale must be a whole number from 5 to 100 world units per cell.")
        route = normalize_route(self.route)
        object.__setattr__(self, "route", route)
        if self.left_edge is not None or self.right_edge is not None:
            if route is None or self.left_edge is None or self.right_edge is None:
                raise ValueError("Draw a route and both corridor edges.")
            corridor = Corridor(self.left_edge, self.right_edge, route)
            object.__setattr__(self, "left_edge", corridor.left)
            object.__setattr__(self, "right_edge", corridor.right)
            object.__setattr__(self, "corridor", corridor)

    def validate_scenario(self, scenario):
        if scenario == "freeze" and self.fault_end_s > self.duration_s:
            raise ValueError(f"Set the freeze end at or before the run duration ({self.duration_s} s).")


class FreezeMonitor:
    """Use only position and speed sensor records, timed by the simulation clock."""

    def __init__(self):
        self.speed = None
        self.anchor = None
        self.alerted = False

    def observe(self, sample):
        source = sample.get("source")
        if source == "speed":
            self.speed = sample
            return None
        if source != "position":
            return None

        now = sample["sim_time_s"]
        if self.speed is None or not 0 <= now - self.speed["sim_time_s"] <= 0.15:
            self.anchor = None
            self.alerted = False
            return None
        speed = self.speed["values"]["speed"]
        position = sample["values"]
        if speed < 2.0:
            self.anchor = None
            self.alerted = False
            return None
        if self.anchor is None or math.hypot(
            position["x"] - self.anchor["values"]["x"],
            position["y"] - self.anchor["values"]["y"],
        ) > 0.25:
            self.anchor = sample
            self.alerted = False
            return None

        held_s = round(now - self.anchor["sim_time_s"], 6)
        if held_s < 1.2 or self.alerted:
            return None
        self.alerted = True
        return {
            "run_id": sample["run_id"],
            "event": "freeze_alert",
            "frame": sample["frame"],
            "sim_time_s": now,
            "elapsed_s": sample["received_elapsed_s"],
            "held_s": held_s,
            "speed": speed,
        }


def new_run_id():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid4().hex[:8]}"


def sample_due(frame, rate, simulation_hz):
    """Emit at the first simulation tick at or after each sensor deadline."""
    return frame * rate // simulation_hz > (frame - 1) * rate // simulation_hz


def record_run(directory, run_id, scenario, seed, publish=None, paced=True, cancelled=None, *, settings=None):
    """Write each record before publishing it to dashboard clients."""
    settings = settings if settings is not None else ExperimentSettings()
    settings.validate_scenario(scenario)
    directory.mkdir(parents=True, exist_ok=True)
    simulator = CarRacing(seed, settings.route)
    try:
        with (directory / f"{run_id}.jsonl").open("x", encoding="utf-8", buffering=1) as data, (
            directory / f"{run_id}.truth.jsonl"
        ).open("x", encoding="utf-8", buffering=1) as truth:
            playback = {"record": data, "truth": truth}
            monitor = FreezeMonitor()
            corridor = CorridorMonitor(settings.corridor) if settings.corridor is not None else None
            alerts = 0
            clock_start = time.monotonic()

            def emit(channel, fields):
                record = {"run_id": run_id, **fields}
                line = json.dumps(record, separators=(",", ":"), allow_nan=False)
                playback[channel].write(line + "\n")
                if publish is not None:
                    publish(channel, line)
                return record

            def elapsed():
                return round(time.monotonic() - clock_start, 6)

            def sample(source, values, channel="record"):
                return emit(channel, {
                    "source": source,
                    "frame": frame,
                    "sim_time_s": sim_time,
                    "received_elapsed_s": elapsed(),
                    "values": values,
                })

            emit("record", {
                "event": "run_started",
                "elapsed_s": elapsed(),
                "scenario": scenario,
                "seed": seed,
                "simulator": "CarRacing-v3",
                "coordinate_frame": "Box2D world (x right, y up)",
                "position_units": "world units",
                "speed_units": "world units/s",
                "simulation_hz": simulator.hz,
                "position_hz": settings.position_hz,
                "speed_hz": settings.speed_hz,
                "fault_start_s": settings.fault_start_s if scenario == "freeze" else None,
                "fault_end_s": settings.fault_end_s if scenario == "freeze" else None,
                "duration_s": settings.duration_s,
                "track": simulator.track,
                "track_width": simulator.track_width,
                **({
                    "drawn_route": settings.route,
                    "grid_wu_per_cell": settings.grid_wu_per_cell,
                } if settings.route is not None else {}),
                **({"corridor": {"left": settings.left_edge, "right": settings.right_edge}} if corridor else {}),
            })
            position = None
            position_held = False
            reason = "duration"
            last_frame = 0
            finish_reason = None
            final_frame = simulator.hz * settings.duration_s
            for frame in range(final_frame + 1):
                # Save the initial pose even if End drive arrives during setup.
                if frame and cancelled is not None and cancelled.is_set():
                    reason = "stopped"
                    break
                sim_time = frame / simulator.hz
                if paced and frame:
                    wait = max(0.0, clock_start + sim_time - time.monotonic())
                    if cancelled is not None:
                        if cancelled.wait(wait):
                            reason = "stopped"
                            break
                    else:
                        time.sleep(wait)
                if frame:
                    finish_reason = simulator.step(stop=scenario == "stop" and sim_time >= 7)
                last_frame = frame
                pose = simulator.pose()
                sample("simulator_truth", pose, "truth")
                if corridor is not None:
                    for crossing in corridor.observe(pose, sim_time):
                        emit("record", {"frame": frame, "elapsed_s": elapsed(), **crossing})
                if sample_due(frame, settings.speed_hz, simulator.hz):
                    monitor.observe(sample("speed", {"speed": pose["speed"]}))
                if sample_due(frame, settings.position_hz, simulator.hz):
                    frozen = scenario == "freeze" and settings.fault_start_s <= sim_time < settings.fault_end_s
                    if not frozen:
                        position = {"x": pose["x"], "y": pose["y"]}
                    if frozen != position_held:
                        position_held = frozen
                        emit("record", {
                            "event": "fault_started" if frozen else "fault_ended",
                            "frame": frame,
                            "sim_time_s": sim_time,
                            "elapsed_s": elapsed(),
                        })
                    alert = monitor.observe(sample("position", position))
                    if alert is not None:
                        emit("record", alert)
                        alerts += 1
                if finish_reason == "route_completed" or (finish_reason and frame < final_frame):
                    reason = finish_reason
                    break

            return emit("record", {
                "event": "run_finished",
                "frame": last_frame,
                "sim_time_s": last_frame / simulator.hz,
                "elapsed_s": elapsed(),
                "reason": reason,
                "alert_count": alerts,
                **({
                    "corridor_exits": corridor.exits,
                    "corridor_outside_s": round(corridor.outside_s, 6),
                } if corridor else {}),
            })
    finally:
        simulator.close()


def evaluate(path: Path):
    monitor = FreezeMonitor()
    alerts = []
    recorded_alerts = []
    start = None
    finish = None
    metadata = {}
    completion = {}
    with path.open(encoding="utf-8") as recording:
        for line in recording:
            record = json.loads(line)
            event = record.get("event")
            if event == "run_started":
                metadata = record
            elif event == "run_finished":
                completion = record
            elif event == "fault_started":
                start = record["sim_time_s"]
            elif event == "fault_ended":
                finish = record["sim_time_s"]
            elif event == "freeze_alert":
                recorded_alerts.append(record["sim_time_s"])
            alert = monitor.observe(record)
            if alert is not None:
                alerts.append(alert["sim_time_s"])
    if not metadata:
        raise ValueError("The recording has no run metadata.")

    scenario = metadata["scenario"]
    fault_alerts = [
        at for at in alerts if start is not None and start <= at and (finish is None or at < finish)
    ]
    first_in_fault = fault_alerts[0] if fault_alerts else None
    if scenario != "freeze":
        outcome = "control"
    elif start is None:
        outcome = "no_held_sample"
    elif first_in_fault is not None:
        outcome = "detected"
    elif finish is None:
        outcome = "interrupted"
    else:
        outcome = "missed"

    return {
        "scenario": scenario,
        "seed": metadata["seed"],
        "position_hz": metadata.get("position_hz", DEFAULT_POSITION_HZ),
        "speed_hz": metadata.get("speed_hz", DEFAULT_SPEED_HZ),
        "requested_fault_start_s": metadata.get("fault_start_s", FREEZE_START_S) if scenario == "freeze" else None,
        "requested_fault_end_s": metadata.get("fault_end_s", FREEZE_END_S) if scenario == "freeze" else None,
        "observed_fault_start_s": start,
        "observed_fault_end_s": finish,
        "outcome": outcome,
        "finish_reason": completion.get("reason"),
        "drawn_route": bool(metadata.get("drawn_route")),
        "corridor_exits": completion.get("corridor_exits"),
        "corridor_outside_s": completion.get("corridor_outside_s"),
        "planned_duration_s": metadata.get("duration_s", DEFAULT_DURATION_S),
        "recorded_duration_s": completion.get("sim_time_s"),
        "first_alert_s": alerts[0] if alerts else None,
        "alert_count": len(alerts),
        "false_alert_count": len(alerts) - len(fault_alerts),
        "detection_delay_s": None if first_in_fault is None else round(first_in_fault - start, 6),
        "matches_live_alerts": alerts == recorded_alerts,
    }
