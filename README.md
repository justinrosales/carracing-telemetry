# CarRacing Telemetry

A local Python dashboard for running repeatable vehicle telemetry experiments. Watch a Gymnasium CarRacing car drive, inspect the position and speed streams as they arrive, and replay the saved JSONL on the same route grid.

The first experiment asks whether the car stopped or the position sensor froze while the car kept moving.

## Run locally

Use Python 3.13 and [uv](https://docs.astral.sh/uv/) to run the dashboard locally.

~~~sh
git clone https://github.com/justinrosales/carracing-telemetry.git
cd carracing-telemetry
uv venv --python 3.13
uv pip install -r requirements.txt
.venv/bin/python dashboard.py
~~~

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). In **Live**, choose a scenario and open **Run settings** to change the duration, sensor rates, or fault timing. Select **Start drive**. The default duration is 16 seconds, and CarRacing may finish earlier if the episode ends. Select **End drive** to save a partial run.

Expand **Live feed** below the route grid and telemetry to see **Sensor JSONL** or **Truth JSONL**. Select a line to inspect that record. In **Replay**, choose the recording and press **Play** or scrub to a particular moment. Open **Recording feed** to inspect the same streams at the current replay time. The terminal stays open while the dashboard is running.

| Scenario | What to look for |
| --- | --- |
| Healthy drive | The car, reported position, and speed change together. |
| Brake to a stop | The car brakes at 7 seconds. The position and speed both settle. |
| Freeze position sensor | Position values repeat from 7 to 11 seconds by default while frame numbers and timestamps advance. The speed feed and simulator car keep moving. |

For a seeded drive, change **Seeded track seed** in **Run settings**. Keep it fixed when comparing runs on a preset track.

## Draw a route and corridor

1. In **Live**, select **Draw route**. Set **WU per cell** to choose how many world units each square represents. Lower values zoom in, and the coordinate labels reflect the current scale. With **Route** selected, click waypoints or drag to draw a path. The arrow keys and **Enter** also work when the grid has focus.
2. Select **Left edge** and **Right edge** to draw the two sides of a corridor. Draw both edges from the start toward the finish, a little past each route endpoint. The editor connects the tips to close the corridor. Use **Undo** and **Clear line** on the selected line. **Clear drawing** removes the draft route and both corridor edges together. **Undo clear** restores them until you place another point.
3. Select **Done drawing**, then **Start drive**. The car follows the centerline, and Events records when its true position exits or re-enters the corridor. The car continues driving after a crossing. The run finishes when it reaches the final route marker or the selected duration elapses.

Replay shows the saved route, corridor, and exit markers alongside the actual driven path. Compare reports corridor exits and total time outside. The corridor is a visual guide and scoring region. The scripted controller uses the centerline, and the existing Box2D surface determines vehicle grip.

## Compare two experiments

1. In **Run settings**, set the position and speed rates from 1 to 50 Hz. Choose **Freeze position sensor** to configure its start and end within the run duration.
2. Record two runs. For example, try a healthy drive and a freeze at the same seed, or run the freeze twice with different position rates.
3. In **Compare**, choose both saved runs. Compare the detection delay, false-alert count, and the settings beside each result.

Detection delay starts at the first actual held position sample. The observed fault window ends when a fresh position is published again. A false alert is a freeze alert outside that window. Every alert in a control run is a false alert. A run without an in-window alert has no detection delay to report.

## Record and evaluate from the terminal

~~~sh
.venv/bin/python dashboard.py record freeze --seed 42 --duration 20 --position-hz 7 --speed-hz 13 --fault-start 6.03 --fault-end 10.13 --fast
.venv/bin/python dashboard.py evaluate recordings/<run-id>.jsonl
.venv/bin/python -m unittest discover -s tests -v
~~~

Replace `<run-id>` with the ID printed by the record command. Use the fast option for batch experiments. Saved simulation timestamps stay fixed so the freeze monitor reaches the same result in live capture and offline evaluation. Choose a different run directory with the global option `--directory` before the subcommand.

## The two recording files

Each run saves two files with the same ID. Both are JSONL, with one JSON record per line.

| File | What it tells you |
| --- | --- |
| `recordings/<run-id>.truth.jsonl` | What the simulated car actually did. It records the car's position, heading, and speed at every physics frame. The route grid uses it to draw the car. |
| `recordings/<run-id>.jsonl` | What the sensors reported and what the monitor flagged. It includes position and speed samples, the fault window, and any alerts. The start record also stores the drawn route, drawing scale, and corridor edges when present. |

During a position freeze, the sensor keeps sending new messages with fresh frames and timestamps. Each message reuses the last position. Meanwhile, the simulator keeps moving the car, so its position continues to change in the truth file. Keep both files together for full dashboard replay.

### Sensor record format

The simulator steps at 50 Hz. The default position and speed rates are 10 Hz and 25 Hz. When a sensor deadline falls between physics ticks, its sample appears on the next tick.

~~~json
{
  "run_id": "20261213T222302Z-4b822da7",
  "source": "position",
  "frame": 350,
  "sim_time_s": 7.0,
  "received_elapsed_s": 7.003,
  "values": {"x": 188.6, "y": 41.5}
}
~~~

- `sim_time_s` is simulation time. `received_elapsed_s` is local monotonic time since capture began. Coordinates and speeds use Box2D world units.
- The freeze monitor looks for position staying within 0.25 world units for at least 1.2 simulation seconds while the latest speed sample shows motion. Speed must have been sampled within the last 0.15 simulation seconds. Low speed-sensor rates can leave gaps in that evidence. The evaluator compares alert times with fault events.

For the bundled scenarios at seed 42, capture and evaluation produced zero freeze alerts on the healthy drive and genuine stop. The frozen position feed produced one alert at 8.1 simulation seconds, 1.1 seconds after the first held sample.

## Project layout

~~~text
dashboard.py     Command-line entry point
server.py        Local dashboard, live event stream, and recording endpoints
simulator.py     Gymnasium / Box2D adapter and scripted driving
telemetry.py     Scenario capture, JSONL writing, freeze monitor, and evaluation
corridor.py      Corridor geometry and crossing detection from simulator truth
web/             Route grid, live readouts, and playback controls
tests/           Seeded simulation and capture-to-replay regression checks
recordings/      Generated telemetry and simulator truth
~~~

## Extend the experiments

Add dropped or delayed samples to distinguish a stalled sensor value from a stall in delivery. To bring in another vehicle or simulator, expose its route and pose through an adapter and keep the same sensor record fields. A CARLA adapter can then add GNSS and IMU while using the same capture, replay, and evaluation workflow.
