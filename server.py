import json
import logging
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Condition, Event, Lock, Thread
from urllib.parse import urlsplit

from telemetry import DEFAULT_SEED, SCENARIOS, ExperimentSettings, evaluate, new_run_id, record_run

LOGGER = logging.getLogger(__name__)
WEB = Path(__file__).resolve().parent / "web"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
}
RUN_PATH = re.compile(r"/api/runs/(?P<id>\d{8}T\d{6}Z-[a-f0-9]{8})(?P<tail>/truth|/live|/summary|/stop)?")


class LiveRun:
    def __init__(self, directory, scenario, seed, settings):
        self.id = new_run_id()
        self.cancelled = Event()
        self.changed = Condition()
        self.messages = []
        self.done = False
        self.worker = Thread(target=self.capture, args=(directory, scenario, seed, settings), daemon=True)

    def publish(self, channel, line):
        with self.changed:
            self.messages.append((channel, line))
            self.changed.notify_all()

    def capture(self, directory, scenario, seed, settings):
        try:
            record_run(
                directory, self.id, scenario, seed, self.publish,
                cancelled=self.cancelled, settings=settings,
            )
        except Exception as error:
            LOGGER.exception("Capture failed")
            self.publish("run_failure", json.dumps({"message": str(error)}))
        finally:
            with self.changed:
                self.done = True
                self.changed.notify_all()


class DashboardServer(ThreadingHTTPServer):
    def __init__(self, port, directory):
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.directory = directory
        self.run = None
        self.run_lock = Lock()

    def start_run(self, scenario, seed, settings):
        with self.run_lock:
            if self.run is not None and not self.run.done:
                return None
            self.run = LiveRun(self.directory, scenario, seed, settings)
            self.run.worker.start()
            return self.run

    def stop_run(self, run_id):
        with self.run_lock:
            run = self.run
            if run is None or run.id != run_id:
                return None
            if run.done:
                return False
            run.cancelled.set()
            return True

    def catalog(self):
        with self.run_lock:
            active = self.run.id if self.run is not None and not self.run.done else None
            runs = []
            for file in sorted(self.directory.glob("*.jsonl"), reverse=True):
                if file.stem == active or RUN_PATH.fullmatch(f"/api/runs/{file.stem}") is None:
                    continue
                with file.open(encoding="utf-8") as recording:
                    try:
                        meta = json.loads(recording.readline())
                    except json.JSONDecodeError:
                        continue
                if isinstance(meta, dict) and meta.get("event") == "run_started":
                    runs.append({
                        "id": file.stem, "scenario": meta["scenario"], "seed": meta["seed"],
                        "drawn_route": bool(meta.get("drawn_route")),
                    })
            return {"active": active, "runs": runs}


class DashboardHandler(BaseHTTPRequestHandler):
    def respond(self, body, content_type, status=HTTPStatus.OK):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def json(self, data, status=HTTPStatus.OK):
        self.respond(json.dumps(data).encode(), "application/json", status)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ASSETS:
            file, content_type = ASSETS[path]
            self.respond((WEB / file).read_bytes(), content_type)
        elif path == "/api/runs":
            self.json(self.server.catalog())
        elif match := RUN_PATH.fullmatch(path):
            run_id, tail = match.group("id", "tail")
            if tail == "/stop":
                self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)
                return
            if tail == "/live":
                run = self.server.run
                if run is None or run.id != run_id:
                    self.send_error(HTTPStatus.NOT_FOUND)
                else:
                    self.stream(run)
                return
            if tail == "/summary":
                self.summary(run_id)
                return
            suffix = ".truth.jsonl" if tail == "/truth" else ".jsonl"
            file = self.server.directory / (run_id + suffix)
            try:
                content = file.read_bytes()
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND)
            else:
                self.respond(content, "application/x-ndjson")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def summary(self, run_id):
        run = self.server.run
        if run is not None and run.id == run_id and not run.done:
            self.json({"message": "This run is still recording."}, HTTPStatus.CONFLICT)
            return
        try:
            summary = evaluate(self.server.directory / f"{run_id}.jsonl")
        except FileNotFoundError:
            self.json({"message": "The recording is unavailable."}, HTTPStatus.NOT_FOUND)
        except (KeyError, TypeError, ValueError):
            self.json({"message": "The recording could not be evaluated."}, HTTPStatus.UNPROCESSABLE_ENTITY)
        else:
            self.json(summary)

    def do_POST(self):
        match = RUN_PATH.fullmatch(self.path)
        stopping = match is not None and match["tail"] == "/stop"
        if self.path != "/api/runs" and not stopping:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        local_names = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host not in local_names or origin not in (None, f"http://{host}"):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if stopping:
            accepted = self.server.stop_run(match["id"])
            if accepted is None:
                self.json({"message": "This drive is no longer active."}, HTTPStatus.NOT_FOUND)
            else:
                self.json({"ending": accepted}, HTTPStatus.ACCEPTED if accepted else HTTPStatus.OK)
            return
        if self.headers.get_content_type() != "application/json":
            self.json({"message": "Expected a JSON request."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16 * 1024:
                raise ValueError
            options = json.loads(self.rfile.read(length))
            scenario = options.get("scenario", "drive")
            seed = options.get("seed", DEFAULT_SEED)
            if scenario not in SCENARIOS or type(seed) is not int or not 0 <= seed <= 999999:
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            self.json({"message": "Choose a scenario and a seed from 0 to 999999."}, HTTPStatus.BAD_REQUEST)
            return
        try:
            settings = ExperimentSettings(**{
                field: options[field]
                for field in (
                    "duration_s", "position_hz", "speed_hz", "fault_start_s", "fault_end_s",
                    "route", "left_edge", "right_edge", "grid_wu_per_cell",
                )
                if field in options
            })
            settings.validate_scenario(scenario)
        except ValueError as error:
            self.json({"message": str(error)}, HTTPStatus.BAD_REQUEST)
            return
        # Drawn routes use the fixed simulation surface and their own geometry.
        run = self.server.start_run(scenario, DEFAULT_SEED if settings.route else seed, settings)
        if run is None:
            self.json({"message": "A drive is already recording."}, HTTPStatus.CONFLICT)
        else:
            self.json({"id": run.id}, HTTPStatus.CREATED)

    def stream(self, run):
        try:
            cursor = max(0, int(self.headers.get("Last-Event-ID", "0")))
        except ValueError:
            cursor = 0
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            while True:
                with run.changed:
                    run.changed.wait_for(lambda: run.done or len(run.messages) > cursor, timeout=5)
                    pending = run.messages[cursor:]
                    done = run.done
                batch = []
                for channel, line in pending:
                    cursor += 1
                    batch.append(f"id: {cursor}\nevent: {channel}\ndata: {line}\n\n")
                if done:
                    batch.append("event: end\ndata: {}\n\n")
                self.wfile.write(("".join(batch) or ": keep-alive\n\n").encode())
                self.wfile.flush()
                if done:
                    return
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_request(self, code="-", size="-"):
        if str(code).startswith(("4", "5")):
            super().log_request(code, size)


def serve(port, directory):
    with DashboardServer(port, directory) as server:
        print(f"CarRacing Telemetry is ready at http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            run = server.run
            if run is not None:
                run.cancelled.set()
                run.worker.join()
