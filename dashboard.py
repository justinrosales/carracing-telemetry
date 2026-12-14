import argparse
import json
from pathlib import Path

from server import serve
from telemetry import (
    DEFAULT_DURATION_S, DEFAULT_POSITION_HZ, DEFAULT_SEED, DEFAULT_SPEED_HZ, FREEZE_END_S, FREEZE_START_S,
    SCENARIOS, ExperimentSettings, evaluate, new_run_id, record_run,
)


def main():
    parser = argparse.ArgumentParser(description="Drive, record, and replay seeded CarRacing scenarios.")
    parser.add_argument("--directory", type=Path, default=Path("recordings"), help="directory for JSONL recordings")
    commands = parser.add_subparsers(dest="command")
    server = commands.add_parser("serve", help="start the local dashboard (default)")
    server.add_argument("--port", type=int, default=8765)
    capture = commands.add_parser("record", help="record one drive without the dashboard")
    capture.add_argument("scenario", choices=SCENARIOS)
    capture.add_argument("--seed", type=int, default=DEFAULT_SEED)
    capture.add_argument("--duration", type=int, default=DEFAULT_DURATION_S, metavar="SECONDS")
    capture.add_argument("--position-hz", type=int, default=DEFAULT_POSITION_HZ)
    capture.add_argument("--speed-hz", type=int, default=DEFAULT_SPEED_HZ)
    capture.add_argument("--fault-start", type=float, default=FREEZE_START_S, metavar="SECONDS")
    capture.add_argument("--fault-end", type=float, default=FREEZE_END_S, metavar="SECONDS")
    capture.add_argument("--fast", action="store_true", help="step without waiting for wall-clock time")
    replay = commands.add_parser("evaluate", help="recompute freeze alerts from a JSONL recording")
    replay.add_argument("recording", type=Path)
    args = parser.parse_args()

    if args.command == "record":
        try:
            settings = ExperimentSettings(
                position_hz=args.position_hz, speed_hz=args.speed_hz,
                fault_start_s=args.fault_start, fault_end_s=args.fault_end, duration_s=args.duration,
            )
            settings.validate_scenario(args.scenario)
        except ValueError as error:
            capture.error(str(error))
        run_id = new_run_id()
        record_run(args.directory, run_id, args.scenario, args.seed, paced=not args.fast, settings=settings)
        print(args.directory / f"{run_id}.jsonl")
    elif args.command == "evaluate":
        print(json.dumps(evaluate(args.recording), indent=2))
    else:
        serve(getattr(args, "port", 8765), args.directory)


if __name__ == "__main__":
    main()
