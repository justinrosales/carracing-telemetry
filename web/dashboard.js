"use strict";

const $ = id => document.getElementById(id);
const FEED_LIMIT = 120;
const CELL_PX = 48;
const MAX_DRAW_POINTS = 200;
const DRAW_BOUND = 300;
const DEFAULT_GRID_WU = 20;
const drawingLayers = {
  route: { label: "Route", points: [], undo: [], color: "planned-route" },
  left: { label: "Left edge", points: [], undo: [], color: "corridor-left" },
  right: { label: "Right edge", points: [], undo: [], color: "corridor-right" },
};
const draftRoute = drawingLayers.route.points;
const feedTypes = {
  sensor: {
    suffix: ".jsonl",
    endpoint: "",
    description: "Sensor reports and monitor events. Reported position can repeat during a freeze.",
  },
  truth: {
    suffix: ".truth.jsonl",
    endpoint: "/truth",
    description: "Simulator ground truth. The car’s actual position, heading, and speed at each physics frame.",
  },
};
const settingsInputs = {
  duration_s: "run-duration",
  seed: "seed",
  position_hz: "position-hz",
  speed_hz: "speed-hz",
  fault_start_s: "fault-start",
  fault_end_s: "fault-end",
};
let runSettings = readSettings();
const scenarioNames = {
  drive: "Healthy drive",
  stop: "Brake to a stop",
  freeze: "Freeze position sensor",
};
const colors = getComputedStyle(document.documentElement);
const color = name => colors.getPropertyValue("--" + name).trim();
const fixed = (value, places = 2) => value == null ? "—" : value.toFixed(places);
const eventLabels = {
  run_started: "Recording started",
  fault_started: "Position fault injected",
  fault_ended: "Position feed restored",
  freeze_alert: "Position freeze detected",
  corridor_started_outside: "Started outside corridor",
  corridor_exit: "Exited corridor",
  corridor_enter: "Back inside corridor",
  run_finished: "Recording finished",
};

function emptyFeed() {
  return { tail: [], count: 0, selected: null };
}

function emptyView() {
  return { meta: null, pose: null, position: null, speed: null, lastSample: null,
    change: null, events: [], trail: [], speeds: [], finish: null, time: 0,
    feeds: { sensor: emptyFeed(), truth: emptyFeed() } };
}

let mode = "live";
let drawing = false;
let draftVisible = false;
let activeLayer = "route";
let gridWuPerCell = DEFAULT_GRID_WU;
let drawingPointer = null;
let clearedDrawing = null;
let keyboardPoint = null;
let live = emptyView();
let replay = emptyView();
let stream = null;
let activeId = null;
let endingRun = false;
let feedKind = "sensor";
let renderedFeed = null;
let renderedFeedCount = 0;
let renderedSelection = null;
let inspectedRecord = null;
let replayRecords = [];
let replayIndex = 0;
let replayLength = 0;
let loadedId = null;
let loadRequest = 0;
let playing = false;
let lastTick = null;
let playbackFrame = null;
let nextPaint = false;
let eventList = null;
let comparisonRequest = 0;
const manuallySelected = new Set();

function ingest(view, row, raw) {
  const feed = view.feeds[row.source === "simulator_truth" ? "truth" : "sensor"];
  feed.count += 1;
  feed.tail.push({ index: feed.count, row, raw });
  if (feed.tail.length > FEED_LIMIT) feed.tail.shift();

  if (row.event === "run_started") view.meta = row;
  if (row.event === "run_finished") view.finish = row;
  if (row.event in eventLabels) view.events.push(row);
  if (row.sim_time_s != null) view.time = Math.max(view.time, row.sim_time_s);
  if (row.source === "simulator_truth") {
    view.pose = row.values;
    view.trail.push(view.pose);
  } else if (row.source === "position") {
    const previous = view.position;
    view.position = row.values;
    view.change = previous ? Math.hypot(previous.x - view.position.x, previous.y - view.position.y) : null;
    view.lastSample = row;
  } else if (row.source === "speed") {
    view.speed = row.values.speed;
    view.speeds.push({ time: row.sim_time_s, value: view.speed });
    view.lastSample = row;
  }
}

function setupCanvas(element) {
  const { width, height } = element.getBoundingClientRect();
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  const pixelWidth = Math.round(width * ratio);
  const pixelHeight = Math.round(height * ratio);
  if (element.width !== pixelWidth || element.height !== pixelHeight) {
    element.width = pixelWidth;
    element.height = pixelHeight;
  }
  const context = element.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  return { context, width, height };
}

function traceLine(ctx, points, toX, toY) {
  for (const [x, y] of points) ctx.lineTo(toX(x), toY(y));
}

function orientDraftEdge(points, route) {
  if (points.length < 2 || route.length < 2) return points;
  const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const start = route[0], end = route.at(-1);
  const forward = distance(points[0], start) + distance(points.at(-1), end);
  const reverse = distance(points[0], end) + distance(points.at(-1), start);
  return reverse < forward ? points.slice().reverse() : points;
}

function drawCorridor(ctx, left, right, toX, toY) {
  if (left.length >= 2 && right.length >= 2) {
    ctx.beginPath();
    traceLine(ctx, left, toX, toY);
    traceLine(ctx, right.slice().reverse(), toX, toY);
    ctx.closePath();
    ctx.globalAlpha = 0.14;
    ctx.fillStyle = color("corridor-left");
    ctx.fill("evenodd");
    ctx.globalAlpha = 1;
    ctx.beginPath();
    for (const index of [0, -1]) {
      const a = left.at(index), b = right.at(index);
      ctx.moveTo(toX(a[0]), toY(a[1]));
      ctx.lineTo(toX(b[0]), toY(b[1]));
    }
    ctx.lineWidth = 1;
    ctx.strokeStyle = color("center");
    ctx.setLineDash([3, 4]);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  for (const [points, name] of [[left, "corridor-left"], [right, "corridor-right"]]) {
    if (!points.length) continue;
    ctx.beginPath();
    traceLine(ctx, points, toX, toY);
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = color(name);
    ctx.stroke();
    const [x, y] = points.at(-1);
    ctx.beginPath();
    ctx.arc(toX(x), toY(y), 2.4, 0, Math.PI * 2);
    ctx.fillStyle = color(name);
    ctx.fill();
  }
}

function drawGridCoordinates(ctx, width, height, step, toX, toY) {
  const originX = toX(0), originY = toY(0);
  ctx.save();
  ctx.fillStyle = color("dim");
  ctx.font = "11px " + getComputedStyle(document.documentElement).getPropertyValue("--mono");
  ctx.textAlign = "center";
  ctx.textBaseline = "top";
  for (let col = Math.ceil((28 - originX) / CELL_PX); originX + col * CELL_PX < width - 18; col++) {
    ctx.fillText(String(col * step), originX + col * CELL_PX, 7);
  }
  ctx.textAlign = "left";
  ctx.textBaseline = "middle";
  for (let row = Math.ceil((24 - originY) / CELL_PX); originY + row * CELL_PX < height - 10; row++) {
    ctx.fillText(String(-row * step), 7, originY + row * CELL_PX);
  }
  ctx.restore();
}

function drawMap(view) {
  const { context: ctx, width, height } = setupCanvas($("map"));
  if (width === 0 || height === 0) return;
  const showingDraft = mode === "live" && draftVisible && !activeId;
  const track = view.meta?.track ?? [];
  const trackWidth = view.meta?.track_width ?? 0;
  const planned = showingDraft ? draftRoute : view.meta?.drawn_route ?? [];
  const customGrid = showingDraft || planned.length > 0;
  const trail = showingDraft ? [] : view.trail;
  const left = showingDraft ? orientDraftEdge(drawingLayers.left.points, planned) : view.meta?.corridor?.left ?? [];
  const right = showingDraft ? orientDraftEdge(drawingLayers.right.points, planned) : view.meta?.corridor?.right ?? [];
  const exits = showingDraft ? [] : view.events.filter(event => event.event === "corridor_exit");
  const extentPoints = customGrid ? planned.concat(left, right, trail) : track.concat(trail);
  $("route-key").hidden = planned.length === 0;
  $("corridor-key").hidden = !left.length && !right.length;
  $("crossing-key").hidden = exits.length === 0;
  const xs = extentPoints.map(point => point.x ?? point[0]);
  const ys = extentPoints.map(point => point.y ?? point[1]);
  const padding = customGrid ? 4 : trackWidth;
  const minSpan = customGrid ? 0.5 : 30;
  const xmin = (xs.length ? Math.min(...xs) : -minSpan) - padding;
  const xmax = (xs.length ? Math.max(...xs) : minSpan) + padding;
  const ymin = (ys.length ? Math.min(...ys) : -minSpan) - padding;
  const ymax = (ys.length ? Math.max(...ys) : minSpan) + padding;
  const fit = Math.min(Math.max(20, width - 42) / (xmax - xmin), Math.max(20, height - 40) / (ymax - ymin));
  const gridWu = showingDraft ? gridWuPerCell : view.meta?.grid_wu_per_cell ?? DEFAULT_GRID_WU;
  const scale = showingDraft ? CELL_PX / gridWu : customGrid ? Math.min(fit, CELL_PX / gridWu) : track.length ? fit : 1;
  const toX = x => width / 2 + (x - (showingDraft ? 0 : (xmin + xmax) / 2)) * scale;
  const toY = y => height / 2 - (y - (showingDraft ? 0 : (ymin + ymax) / 2)) * scale;
  const grid = customGrid ? gridWu * Math.max(1, Math.ceil(12 / (gridWu * scale)))
    : track.length ? [10, 20, 50, 100, 200].find(step => step * scale >= 31) ?? 200 : 44;
  $("grid-scale").textContent = !drawing && (customGrid || track.length) ? grid + " WU / cell" : "";
  ctx.strokeStyle = color("grid");
  ctx.lineWidth = 1;
  ctx.beginPath();
  const gridPixels = grid * scale;
  for (let x = toX(0) % gridPixels; x < width; x += gridPixels) {
    ctx.moveTo(Math.round(x) + 0.5, 0);
    ctx.lineTo(Math.round(x) + 0.5, height);
  }
  for (let y = toY(0) % gridPixels; y < height; y += gridPixels) {
    ctx.moveTo(0, Math.round(y) + 0.5);
    ctx.lineTo(width, Math.round(y) + 0.5);
  }
  ctx.stroke();

  ctx.lineJoin = "round";
  ctx.lineCap = "round";
  if (!customGrid && track.length) {
    ctx.beginPath();
    for (const [x, y] of track) ctx.lineTo(toX(x), toY(y));
    ctx.closePath();
    const roadWidth = Math.max(7, trackWidth * scale);
    ctx.lineWidth = roadWidth + 2;
    ctx.strokeStyle = color("road-rim");
    ctx.stroke();
    ctx.lineWidth = roadWidth;
    ctx.strokeStyle = color("road");
    ctx.stroke();
    ctx.setLineDash([3, 6]);
    ctx.lineWidth = 1;
    ctx.strokeStyle = color("center");
    ctx.stroke();
    ctx.setLineDash([]);
  }

  if (showingDraft && drawing) {
    ctx.strokeStyle = color("center");
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.strokeRect(toX(-DRAW_BOUND), toY(DRAW_BOUND), DRAW_BOUND * 2 * scale, DRAW_BOUND * 2 * scale);
    ctx.setLineDash([]);
    drawGridCoordinates(ctx, width, height, gridWu, toX, toY);
  }
  drawCorridor(ctx, left, right, toX, toY);

  if (planned.length) {
    ctx.beginPath();
    for (const [x, y] of planned) ctx.lineTo(toX(x), toY(y));
    ctx.strokeStyle = color("planned-route");
    ctx.lineWidth = 2.3;
    ctx.setLineDash([6, 4]);
    ctx.stroke();
    ctx.setLineDash([]);
    const [startX, startY] = planned[0];
    ctx.beginPath();
    ctx.arc(toX(startX), toY(startY), 4, 0, Math.PI * 2);
    ctx.fillStyle = color("planned-route");
    ctx.fill();
    if (planned.length > 1) {
      const [endX, endY] = planned.at(-1);
      ctx.strokeRect(toX(endX) - 4, toY(endY) - 4, 8, 8);
    }
  }
  if (drawing && showingDraft && keyboardPoint) {
    const x = toX(keyboardPoint[0]);
    const y = toY(keyboardPoint[1]);
    ctx.beginPath();
    ctx.moveTo(x - 5, y);
    ctx.lineTo(x + 5, y);
    ctx.moveTo(x, y - 5);
    ctx.lineTo(x, y + 5);
    ctx.strokeStyle = color(drawingLayers[activeLayer].color);
    ctx.lineWidth = 1;
    ctx.stroke();
  }
  if (trail.length > 1) {
    ctx.beginPath();
    for (const point of trail) ctx.lineTo(toX(point.x), toY(point.y));
    ctx.globalAlpha = 0.64;
    ctx.lineWidth = 2;
    ctx.strokeStyle = color("mint");
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  for (const exit of exits) {
    const x = toX(exit.x), y = toY(exit.y);
    ctx.beginPath();
    ctx.moveTo(x, y - 4);
    ctx.lineTo(x + 4, y);
    ctx.lineTo(x, y + 4);
    ctx.lineTo(x - 4, y);
    ctx.closePath();
    ctx.fillStyle = color("amber");
    ctx.fill();
  }
  if (!showingDraft && view.position) {
    ctx.beginPath();
    ctx.arc(toX(view.position.x), toY(view.position.y), 11, 0, Math.PI * 2);
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = color("amber");
    ctx.stroke();
  }
  if (!showingDraft && view.pose) {
    ctx.save();
    ctx.translate(toX(view.pose.x), toY(view.pose.y));
    ctx.rotate(-view.pose.heading_rad);
    ctx.beginPath();
    ctx.moveTo(8, 0);
    ctx.lineTo(-5, 5);
    ctx.lineTo(-3, 0);
    ctx.lineTo(-5, -5);
    ctx.closePath();
    ctx.fillStyle = color("mint");
    ctx.strokeStyle = color("background");
    ctx.lineWidth = 1.2;
    ctx.stroke();
    ctx.fill();
    ctx.restore();
  }
}

function updateRouteControls() {
  const isLive = mode === "live";
  const map = $("map");
  const draw = $("draw-route");
  const layer = drawingLayers[activeLayer];
  $("route-tools").hidden = !isLive;
  $("drawing-tools").hidden = !isLive || !drawing;
  draw.disabled = activeId !== null || $("start").disabled;
  draw.textContent = drawing ? "Done drawing" : "Draw route";
  draw.setAttribute("aria-pressed", String(drawing));
  for (const button of $("drawing-tools").querySelectorAll("[data-layer]")) {
    button.setAttribute("aria-pressed", String(button.dataset.layer === activeLayer));
    button.disabled = button.dataset.layer !== "route" && draftRoute.length < 2
      && drawingLayers[button.dataset.layer].points.length === 0;
  }
  const undo = $("undo-route");
  undo.disabled = !clearedDrawing && !layer.undo.length;
  undo.textContent = clearedDrawing ? "Undo clear" : "Undo";
  $("clear-route").disabled = !layer.points.length;
  $("clear-drawing").disabled = !draftRoute.length && !hasDrawnEdges();
  map.dataset.drawing = String(drawing && isLive);
  map.tabIndex = drawing && isLive ? 0 : -1;
  map.setAttribute("aria-label", drawing && isLive
    ? layer.label + " drawing canvas. Use arrow keys to move and Enter to add a point."
    : "Top-down route grid with simulator car, position report, and path");
  const hint = $("route-hint");
  hint.hidden = !isLive || !draftVisible;
  if (drawing) {
    const help = activeLayer === "route" ? "Click points or drag the route. The car starts at the first point."
      : "Draw this edge from the start toward the finish, past both route ends.";
    hint.textContent = layer.points.length === MAX_DRAW_POINTS
      ? "Point limit reached. Undo a stroke to make more room."
      : help + " " + layer.points.length + " points.";
  } else if (draftRoute.length === 1) {
    hint.textContent = "Add another route point before starting the drive.";
  } else if (draftRoute.length) {
    hint.textContent = draftRoute.length + " route points" + (hasDrawnEdges() ? " · Corridor edges saved with the drive" : "");
  } else {
    hint.textContent = "The next drive follows the seeded track.";
  }
}

function hasDrawnEdges() {
  return drawingLayers.left.points.length > 0 || drawingLayers.right.points.length > 0;
}

function finishDrawingStroke() {
  if (!drawingPointer) return;
  const { layer, startIndex } = drawingPointer;
  if (layer.points.length > startIndex) layer.undo.push(startIndex);
  drawingPointer = null;
}

function setDrawing(next) {
  finishDrawingStroke();
  drawing = next;
  keyboardPoint = null;
  if (drawing) {
    draftVisible = true;
    if (draftRoute.length < 2) activeLayer = "route";
    error();
  }
  updateRouteControls();
  if (drawing) $("map").focus({ preventScroll: true });
  paintSoon();
}

function addRoutePoint(point, spacing) {
  const { points } = drawingLayers[activeLayer];
  if (points.length >= MAX_DRAW_POINTS) return false;
  const bounded = point.map(value => Math.round(Math.max(-DRAW_BOUND, Math.min(DRAW_BOUND, value)) * 100) / 100);
  const previous = points.at(-1);
  if (previous && Math.hypot(bounded[0] - previous[0], bounded[1] - previous[1]) < spacing) return false;
  clearedDrawing = null;
  points.push(bounded);
  updateRouteControls();
  paintSoon();
  return true;
}

function drawFromPointer(event, spacing) {
  const rect = $("map").getBoundingClientRect();
  const x = Math.max(0, Math.min(rect.width, event.clientX - rect.left));
  const y = Math.max(0, Math.min(rect.height, event.clientY - rect.top));
  const unitsPerPixel = gridWuPerCell / CELL_PX;
  addRoutePoint([(x - rect.width / 2) * unitsPerPixel, (rect.height / 2 - y) * unitsPerPixel], spacing);
}

function startRouteStroke(event) {
  if (!drawing || event.button !== 0 || drawingPointer) return;
  event.preventDefault();
  keyboardPoint = null;
  const layer = drawingLayers[activeLayer];
  drawingPointer = { id: event.pointerId, layer, startIndex: layer.points.length };
  $("map").setPointerCapture(event.pointerId);
  drawFromPointer(event, 1);
}

function extendRouteStroke(event) {
  if (drawingPointer?.id === event.pointerId) drawFromPointer(event, 2);
}

function endRouteStroke(event) {
  if (drawingPointer?.id !== event.pointerId) return;
  if (event.type === "pointerup") drawFromPointer(event, 1);
  finishDrawingStroke();
  updateRouteControls();
}

function drawWithKeyboard(event) {
  if (!drawing) return;
  if (event.key === "Escape") {
    setDrawing(false);
    $("draw-route").focus();
    return;
  }
  const offsets = { ArrowUp: [0, 1], ArrowDown: [0, -1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };
  const offset = offsets[event.key];
  const place = event.key === "Enter" || event.key === " ";
  if (!offset && !place) return;
  event.preventDefault();
  const layer = drawingLayers[activeLayer];
  keyboardPoint ??= [...(layer.points.at(-1) ?? [0, 0])];
  if (offset) {
    keyboardPoint = keyboardPoint.map((value, i) =>
      Math.max(-DRAW_BOUND, Math.min(DRAW_BOUND, value + offset[i] * gridWuPerCell / 4))
    );
  } else {
    const index = layer.points.length;
    if (addRoutePoint(keyboardPoint, 1)) layer.undo.push(index);
    updateRouteControls();
  }
  paintSoon();
}

function drawSpeed(view) {
  const { context: ctx, width, height } = setupCanvas($("speed-chart"));
  const end = view.speeds.at(-1)?.time ?? 0;
  const points = view.speeds.filter(point => point.time >= end - 6);
  if (points.length < 2 || width <= 2 || height <= 2) return;
  const duration = Math.max(0.04, end - points[0].time);
  const maximum = Math.max(30, ...points.map(point => point.value));
  ctx.beginPath();
  for (const point of points) {
    ctx.lineTo(1 + (width - 2) * (point.time - points[0].time) / duration,
      height - 1 - (height - 2) * point.value / maximum);
  }
  ctx.strokeStyle = color("mint");
  ctx.lineWidth = 1.7;
  ctx.stroke();
}

function feedLine(entry, selected) {
  const item = document.createElement("li");
  const button = document.createElement("button");
  const label = document.createElement("span");
  const raw = document.createElement("code");

  const { row } = entry;
  const source = { position: "Position", speed: "Speed", simulator_truth: "Ground truth" };
  const name = source[row.source] ?? eventLabels[row.event] ?? row.event ?? "Record";
  label.textContent = name + (row.sim_time_s == null ? "" : " · " + fixed(row.sim_time_s) + " s");
  raw.textContent = entry.raw;
  button.type = "button";
  button.dataset.index = entry.index;
  button.setAttribute("aria-label", label.textContent);
  button.setAttribute("aria-pressed", String(entry === selected));
  button.append(label, raw);
  item.append(button);
  return item;
}

function paintFeed(view) {
  if (!$("live-feed").open) return;
  const feed = view.feeds[feedKind];
  const { suffix, endpoint, description } = feedTypes[feedKind];
  const runId = view.meta?.run_id;
  const isLive = mode === "live";
  const download = $("feed-download");
  const filename = (runId ?? "<run-id>") + suffix;
  $("feed-description").textContent = description;
  $("feed-file").textContent = filename;
  download.hidden = !runId || !feed.count || (isLive && activeId !== null);
  if (!download.hidden) {
    download.href = "/api/runs/" + runId + endpoint;
    download.download = filename;
    download.textContent = "Download " + (feedKind === "truth" ? "truth" : "sensor") + " JSONL";
  }

  const empty = feed.count === 0;
  $("feed-empty").hidden = !empty;
  $("feed-empty").textContent = isLive ? "Start a drive to see the incoming records." : "Choose a recording to inspect its records.";
  $("feed-content").hidden = empty;
  $("feed-count").hidden = empty;
  const list = $("feed-lines");
  const output = $("feed-scroll");
  if (renderedFeed !== feed) {
    renderedFeed = feed;
    renderedFeedCount = 0;
    renderedSelection = null;
    inspectedRecord = null;
    list.replaceChildren();
    output.scrollTop = 0;
  }
  if (empty) return;

  if (renderedFeedCount !== feed.count) {
    const follow = output.scrollHeight - output.clientHeight - output.scrollTop < 12;
    let savedScroll = output.scrollTop;
    const oldest = feed.count - feed.tail.length;
    const incoming = feed.tail.slice(Math.max(0, renderedFeedCount - oldest));
    const keep = Math.max(0, renderedFeedCount - oldest);
    while (list.childElementCount > keep) {
      savedScroll -= list.firstElementChild.getBoundingClientRect().height;
      list.firstElementChild.remove();
    }
    for (const entry of incoming) list.append(feedLine(entry, feed.selected));
    output.scrollTop = follow ? output.scrollHeight : Math.max(0, savedScroll);
    renderedFeedCount = feed.count;
    const label = feed.count === 1 ? " line" : " lines";
    $("feed-count").textContent = (feed.count > FEED_LIMIT ? "Last " + FEED_LIMIT + " of " : "") + feed.count + label;
  }

  if (renderedSelection !== feed.selected) {
    renderedSelection = feed.selected;
    for (const button of list.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(Number(button.dataset.index) === feed.selected?.index));
    }
  }
  $("feed-inspector-title").textContent = feed.selected ? "Selected record" : "Latest record";
  $("feed-follow").hidden = feed.selected === null;
  const entry = feed.selected ?? feed.tail.at(-1);
  if (inspectedRecord !== entry) {
    inspectedRecord = entry;
    $("feed-record-json").textContent = JSON.stringify(entry.row, null, 2);
    $("feed-record-json").scrollTop = 0;
  }
}

function chooseFeed(kind) {
  feedKind = kind;
  for (const key of Object.keys(feedTypes)) {
    $(key + "-feed-tab").setAttribute("aria-pressed", String(key === kind));
  }
  paintSoon();
}

function paint() {
  if (mode === "compare") return;
  const view = mode === "live" ? live : replay;
  paintFeed(view);
  const showingDraft = mode === "live" && draftVisible && !activeId;
  $("map-empty").hidden = showingDraft || Boolean(view.meta);
  $("map-empty").textContent = mode === "live" ? "Start a drive or draw a route." : "Choose a recording to load the track.";
  $("sample-rate").textContent = view.meta ? view.meta.position_hz + " Hz position / " + view.meta.speed_hz + " Hz speed" : "";
  $("speed").textContent = fixed(view.speed, 1);
  const target = mode === "live" && view.meta ? " / " + view.meta.duration_s : "";
  $("sim-time").textContent = view.meta ? fixed(view.time) + target + " s" : "—";
  $("frame").textContent = view.lastSample?.frame ?? "—";
  $("position").textContent = view.position ? fixed(view.position.x, 1) + ", " + fixed(view.position.y, 1) + " wu" : "—";
  $("change").textContent = view.change == null ? "—" : fixed(view.change) + " wu";
  $("arrival").textContent = view.lastSample ? fixed(view.lastSample.received_elapsed_s, 3) + " s" : "—";
  const routeName = view.meta?.drawn_route ? "Drawn route" : "Seed " + view.meta?.seed;
  const runTitle = view.meta ? scenarioNames[view.meta.scenario] + " · " + routeName + " · " + view.meta.run_id : "No recording selected";
  $("run-label").textContent = runTitle;
  const labels = view.events.map(event => event.event + "/" + event.sim_time_s + "/" + event.reason).join("|");
  if (eventList !== labels) {
    eventList = labels;
    const items = view.events.map(event => {
      const listItem = document.createElement("li");
      const time = document.createElement("time");
      const label = document.createElement("span");
      time.textContent = fixed(event.sim_time_s ?? 0, 1) + " s";
      const finishLabels = { stopped: "Drive ended early · recording saved", route_completed: "Drawn route completed" };
      const boundaryNames = { left: "left edge", right: "right edge", start: "start cap", finish: "finish cap" };
      const caption = (event.event === "run_finished" && finishLabels[event.reason]) || eventLabels[event.event];
      label.textContent = event.boundary && boundaryNames[event.boundary]
        ? caption + " · " + boundaryNames[event.boundary] : caption;
      listItem.classList.toggle("alert", ["freeze_alert", "corridor_exit", "corridor_started_outside"].includes(event.event));
      listItem.append(time, label);
      return listItem;
    });
    if (!items.length) {
      const none = document.createElement("li");
      none.className = "subtle";
      none.textContent = "No events yet";
      items.push(none);
    }
    const list = $("events");
    const scroll = list.scrollTop;
    const following = list.scrollHeight - list.clientHeight - scroll <= 4;
    list.replaceChildren(...items);
    list.scrollTop = following ? list.scrollHeight : scroll;
  }
  drawMap(view);
  drawSpeed(view);
}

function paintSoon() {
  if (nextPaint) return;
  nextPaint = true;
  requestAnimationFrame(() => {
    nextPaint = false;
    paint();
  });
}

function updateStatus(label, state = "") {
  $("connection").textContent = label;
  $("connection").dataset.state = state;
}

function error(message = "") {
  $("error").hidden = !message;
  $("error").textContent = message;
}

function showMode(next) {
  mode = next;
  const isLive = mode === "live";
  const isReplay = mode === "replay";
  const isCompare = mode === "compare";
  for (const tab of ["live", "replay", "compare"]) {
    $(tab + "-tab").setAttribute("aria-pressed", String(mode === tab));
  }
  $("live-controls").hidden = !isLive;
  $("replay-controls").hidden = !isReplay;
  $("playback").hidden = !isReplay || !loadedId;
  $("comparison").hidden = !isCompare;
  $("run-panels").hidden = isCompare;
  $("live-feed").hidden = isCompare;
  $("feed-title").textContent = isLive ? "Live feed" : "Recording feed";
  $("run-footer").hidden = isCompare;
  if (!isLive && drawing) setDrawing(false);
  updateRouteControls();
  error();
  if (!isReplay) setPlaying(false);
  if (isLive) {
    if (activeId) updateStatus(endingRun ? "Ending drive" : "Recording", "capture");
    else updateStatus(live.finish?.reason === "stopped" ? "Partial run saved" : live.finish ? "Recorded" : "Ready");
  } else if (isReplay) {
    updateStatus(loadedId ? "Replay" : "Choose recording");
    if ($("recordings").value && loadedId !== $("recordings").value) loadReplay($("recordings").value);
  } else {
    updateStatus("Compare");
    loadComparison();
  }
  paintSoon();
}

async function request(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.message || "Request failed (" + response.status + ").");
  }
  return response;
}

async function refreshCatalog(preferredReplayId = "") {
  const catalog = await (await request("/api/runs")).json();
  for (const [id, defaultIndex] of [["recordings", 0], ["compare-a", 1], ["compare-b", 0]]) {
    const picker = $(id);
    const previous = id === "recordings" && preferredReplayId ? preferredReplayId : picker.value;
    picker.replaceChildren(new Option(catalog.runs.length ? "Choose a recording" : "No saved recordings", ""));
    for (const run of catalog.runs) {
      const routeLabel = run.drawn_route ? "drawn route" : "seed " + run.seed;
      picker.add(new Option(scenarioNames[run.scenario] + " · " + routeLabel + " · " + run.id, run.id));
    }
    const preserve = (id === "recordings" || manuallySelected.has(id)) &&
      catalog.runs.some(run => run.id === previous);
    picker.value = preserve ? previous : catalog.runs[defaultIndex]?.id ?? "";
    picker.disabled = !catalog.runs.length;
  }
  if (mode === "compare") loadComparison();
  return catalog;
}

const outcomeLabels = {
  control: "No fault injected",
  detected: "Freeze detected",
  missed: "Freeze missed",
  no_held_sample: "No held position sample",
  interrupted: "Freeze still active at end",
};

function faultWindow(start, end) {
  if (start == null) return "—";
  return end == null ? fixed(start) + " s onward" : fixed(start) + "–" + fixed(end) + " s";
}

function showComparison(first, second) {
  const metrics = [
    ["Detection delay", run => run.detection_delay_s == null ? "—" : fixed(run.detection_delay_s) + " s"],
    ["False alerts", run => run.false_alert_count],
    ["Detection result", run => outcomeLabels[run.outcome]],
    ["Scenario", run => scenarioNames[run.scenario]],
    ["Route", run => run.drawn_route ? "Drawn route" : "Seeded track · " + run.seed],
    ["Corridor exits", run => run.corridor_exits ?? "—"],
    ["Time outside corridor", run => run.corridor_outside_s == null ? "—" : fixed(run.corridor_outside_s) + " s"],
    ["Position rate", run => run.position_hz + " Hz"],
    ["Speed rate", run => run.speed_hz + " Hz"],
    ["Requested freeze", run => faultWindow(run.requested_fault_start_s, run.requested_fault_end_s)],
    ["Observed freeze", run => faultWindow(run.observed_fault_start_s, run.observed_fault_end_s)],
    ["Run duration", run => fixed(run.planned_duration_s, 0) + " s"],
    ["Recorded time", run => run.recorded_duration_s == null ? "—" : fixed(run.recorded_duration_s) + " s"],
    ["Capture", run => ({ duration: "Full run", route_completed: "Route completed" })[run.finish_reason] ?? "Ended early"],
  ];
  const rows = metrics.map(([label, value], index) => {
    const row = document.createElement("tr");
    const title = document.createElement("th");
    row.classList.toggle("primary-metric", index < 2);
    title.scope = "row";
    title.textContent = label;
    row.append(title);
    for (const run of [first, second]) {
      const cell = document.createElement("td");
      cell.textContent = value(run);
      cell.classList.toggle("missing", cell.textContent === "—");
      cell.classList.toggle("alert-count", label === "False alerts" && run.false_alert_count > 0);
      row.append(cell);
    }
    return row;
  });
  $("compare-metrics").replaceChildren(...rows);
}

async function loadComparison() {
  const token = ++comparisonRequest;
  const first = $("compare-a").value;
  const second = $("compare-b").value;
  const message = $("compare-message");
  const table = $("compare-results");
  table.hidden = true;
  message.hidden = false;
  if (!first || !second) {
    message.textContent = $("compare-b").options.length <= 2
      ? "Record two drives from Live to compare their results."
      : "Choose two saved runs.";
    return;
  }
  if (first === second) {
    message.textContent = "Choose a different recording for each run.";
    return;
  }
  message.textContent = "Evaluating saved sensor records…";
  try {
    const results = await Promise.all([first, second].map(async id =>
      (await request("/api/runs/" + id + "/summary")).json()
    ));
    if (token !== comparisonRequest || mode !== "compare") return;
    showComparison(...results);
    table.hidden = false;
    message.hidden = true;
  } catch (problem) {
    if (token === comparisonRequest && mode === "compare") message.textContent = problem.message;
  }
}

function watch(runId) {
  if (stream) stream.close();
  live = emptyView();
  activeId = runId;
  endingRun = false;
  $("start").disabled = true;
  $("end-drive").disabled = false;
  draftVisible = false;
  setDrawing(false);
  paintSoon();
  if (mode === "live") updateStatus("Recording", "capture");
  stream = new EventSource("/api/runs/" + runId + "/live");
  const capture = stream;
  function apply(event) {
    ingest(live, JSON.parse(event.data), event.data);
    if (mode === "live") paintSoon();
  }
  capture.addEventListener("record", apply);
  capture.addEventListener("truth", apply);
  capture.addEventListener("run_failure", event => {
    if (mode === "live") error(JSON.parse(event.data).message);
  });
  capture.addEventListener("end", () => {
    capture.close();
    stream = null;
    activeId = null;
    endingRun = false;
    $("start").disabled = false;
    $("end-drive").disabled = true;
    updateRouteControls();
    paintSoon();
    if (mode === "live") {
      const status = live.finish?.reason === "stopped" ? "Partial run saved" : live.finish ? "Recorded" : "Capture failed";
      updateStatus(status, live.finish ? "" : "notice");
    }
    refreshCatalog(mode === "live" && live.finish ? runId : "").catch(problem => error(problem.message));
  });
  capture.onopen = () => {
    if (mode === "live") updateStatus(endingRun ? "Ending drive" : "Recording", "capture");
  };
  capture.onerror = () => {
    if (capture.readyState === EventSource.CLOSED) {
      stream = null;
      activeId = null;
      endingRun = false;
      $("start").disabled = false;
      $("end-drive").disabled = true;
      updateRouteControls();
      if (mode === "live") updateStatus("Stream ended", "notice");
    } else if (mode === "live") {
      updateStatus("Reconnecting", "notice");
    }
  };
}

function updateFaultSettings() {
  const freeze = $("scenario").value === "freeze";
  $("fault-settings").hidden = !freeze;
  $("fault-settings").disabled = !freeze;
}

function readSettings() {
  return Object.fromEntries(Object.entries(settingsInputs).map(([key, id]) => [key, $(id).valueAsNumber]));
}

function updateFaultBounds() {
  const duration = $("run-duration").valueAsNumber;
  const start = $("fault-start");
  const end = $("fault-end");
  start.max = Number.isInteger(duration) ? duration - 0.01 : 120;
  end.max = Number.isInteger(duration) ? duration : 120;
  end.setCustomValidity(end.valueAsNumber <= start.valueAsNumber ? "Freeze end must be after freeze start." : "");
}

function openSettings() {
  for (const [key, id] of Object.entries(settingsInputs)) $(id).value = runSettings[key];
  const seeded = !drawing && !draftRoute.length;
  $("seed-field").hidden = !seeded;
  $("seed").disabled = !seeded;
  updateFaultSettings();
  updateFaultBounds();
  $("settings-dialog").showModal();
}

function applySettings(event) {
  event.preventDefault();
  runSettings = readSettings();
  const { duration_s, position_hz, speed_hz } = runSettings;
  $("settings-summary").textContent = duration_s + " s · Position " + position_hz + " Hz · Speed " + speed_hz + " Hz";
  $("settings-dialog").close();
}

async function endDrive() {
  if (!activeId || endingRun) return;
  const runId = activeId;
  endingRun = true;
  $("end-drive").disabled = true;
  error();
  updateStatus("Ending drive", "capture");
  try {
    await request("/api/runs/" + runId + "/stop", { method: "POST" });
  } catch (problem) {
    if (activeId !== runId) return;
    endingRun = false;
    $("end-drive").disabled = false;
    if (mode === "live") {
      updateStatus("Recording", "capture");
      error(problem.message);
    }
  }
}

async function start(event) {
  event.preventDefault();
  error();
  const scenario = $("scenario").value;
  const left = drawingLayers.left.points, right = drawingLayers.right.points;
  if (hasDrawnEdges() && (draftRoute.length < 2 || left.length < 2 || right.length < 2)) {
    error("Draw the route and both edges, or clear both edges to drive the route alone.");
    return;
  }
  if (draftRoute.length === 1 || (drawing && !draftRoute.length)) {
    error("Draw at least two points, or finish editing with an empty route to use the seeded track.");
    return;
  }
  if (draftRoute.length && !$("drawing-grid-wu").validity.valid) {
    setDrawing(true);
    $("drawing-grid-wu").reportValidity();
    return;
  }
  const { seed, fault_start_s, fault_end_s, ...settings } = runSettings;
  if (scenario === "freeze" && fault_end_s > settings.duration_s) {
    openSettings();
    $("settings-form").reportValidity();
    return;
  }
  $("start").disabled = true;
  setDrawing(false);
  updateStatus("Starting");
  try {
    const result = await request("/api/runs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        ...settings,
        scenario,
        ...(draftRoute.length ? { route: draftRoute, grid_wu_per_cell: gridWuPerCell } : { seed }),
        ...(hasDrawnEdges() ? { left_edge: left, right_edge: right } : {}),
        ...(scenario === "freeze" ? { fault_start_s, fault_end_s } : {}),
      }),
    });
    watch((await result.json()).id);
  } catch (problem) {
    $("start").disabled = false;
    updateRouteControls();
    updateStatus("Ready");
    error(problem.message);
  }
}

function decode(text) {
  return text.split(/\r?\n/).filter(line => line.trim()).map(raw => ({ row: JSON.parse(raw), raw }));
}

async function loadReplay(id) {
  const token = ++loadRequest;
  setPlaying(false);
  error();
  loadedId = null;
  replay = emptyView();
  $("playback").hidden = true;
  $("download").hidden = true;
  paintSoon();
  if (!id) return;
  if (mode === "replay") updateStatus("Loading replay");
  const base = "/api/runs/" + id;
  try {
    const [records, poses] = await Promise.all([
      request(base).then(response => response.text()).then(decode),
      request(base + "/truth").then(response => response.text()).then(decode),
    ]);
    if (token !== loadRequest) return;
    replayRecords = records.concat(poses).sort(({ row: a }, { row: b }) =>
      (a.sim_time_s ?? -1) - (b.sim_time_s ?? -1) ||
      (a.elapsed_s ?? a.received_elapsed_s) - (b.elapsed_s ?? b.received_elapsed_s)
    );
    replayLength = replayRecords.at(-1)?.row.sim_time_s ?? 0;
    replayIndex = 0;
    loadedId = id;
    $("seek").max = replayLength;
    $("download").href = base;
    $("download").download = id + ".jsonl";
    $("download").hidden = false;
    $("playback").hidden = mode !== "replay";
    seek(0);
    if (mode === "replay") updateStatus("Replay");
  } catch (problem) {
    if (token !== loadRequest) return;
    if (mode === "replay") {
      updateStatus("Replay unavailable", "notice");
      error(problem.message);
    }
  }
}

function seek(time) {
  if (time < replay.time) {
    replayIndex = 0;
    replay = emptyView();
  }
  while (replayIndex < replayRecords.length && (replayRecords[replayIndex].row.sim_time_s ?? 0) <= time + 1e-7) {
    const { row, raw } = replayRecords[replayIndex++];
    ingest(replay, row, raw);
  }
  replay.time = time;
  $("seek").value = time;
  $("replay-time").textContent = fixed(time) + " / " + fixed(replayLength) + " s";
  paintSoon();
}

function tick(clock) {
  playbackFrame = null;
  if (!playing) return;
  const elapsed = lastTick == null ? 0 : (clock - lastTick) / 1000;
  lastTick = clock;
  const time = Math.min(replayLength, replay.time + elapsed * Number($("rate").value));
  seek(time);
  if (time >= replayLength) setPlaying(false);
  else playbackFrame = requestAnimationFrame(tick);
}

function setPlaying(next) {
  if (playing === next) return;
  playing = next;
  lastTick = null;
  $("play").textContent = playing ? "Pause" : "Play";
  if (playing) {
    if (replay.time >= replayLength) seek(0);
    playbackFrame = requestAnimationFrame(tick);
  } else if (playbackFrame !== null) {
    cancelAnimationFrame(playbackFrame);
    playbackFrame = null;
  }
}

$("draw-route").addEventListener("click", () => {
  if (drawing && !$("drawing-grid-wu").reportValidity()) return;
  setDrawing(!drawing);
});
for (const button of $("drawing-tools").querySelectorAll("[data-layer]")) {
  button.addEventListener("click", () => {
    finishDrawingStroke();
    activeLayer = button.dataset.layer;
    keyboardPoint = null;
    updateRouteControls();
    $("map").focus({ preventScroll: true });
    paintSoon();
  });
}
$("undo-route").addEventListener("click", () => {
  if (clearedDrawing) {
    for (const [key, saved] of Object.entries(clearedDrawing.layers)) {
      drawingLayers[key].points.push(...saved.points);
      drawingLayers[key].undo.push(...saved.undo);
    }
    activeLayer = clearedDrawing.activeLayer;
    clearedDrawing = null;
  } else {
    const layer = drawingLayers[activeLayer];
    const previousLength = layer.undo.pop();
    if (previousLength !== undefined) layer.points.length = previousLength;
  }
  keyboardPoint = null;
  updateRouteControls();
  paintSoon();
});
$("clear-drawing").addEventListener("click", () => {
  finishDrawingStroke();
  clearedDrawing = {
    activeLayer,
    layers: Object.fromEntries(Object.entries(drawingLayers).map(([key, layer]) => [
      key, { points: layer.points.splice(0), undo: layer.undo.splice(0) },
    ])),
  };
  activeLayer = "route";
  keyboardPoint = null;
  updateRouteControls();
  $("undo-route").focus({ preventScroll: true });
  paintSoon();
});
$("clear-route").addEventListener("click", () => {
  const layer = drawingLayers[activeLayer];
  layer.points.length = 0;
  layer.undo.length = 0;
  keyboardPoint = null;
  updateRouteControls();
  paintSoon();
});
$("drawing-grid-wu").addEventListener("input", event => {
  if (!event.target.validity.valid) return;
  gridWuPerCell = event.target.valueAsNumber;
  paintSoon();
});
$("map").addEventListener("pointerdown", startRouteStroke);
$("map").addEventListener("pointermove", extendRouteStroke);
$("map").addEventListener("pointerup", endRouteStroke);
$("map").addEventListener("lostpointercapture", endRouteStroke);
$("map").addEventListener("keydown", drawWithKeyboard);
$("live-controls").addEventListener("submit", start);
$("end-drive").addEventListener("click", endDrive);
$("settings-open").addEventListener("click", openSettings);
$("settings-cancel").addEventListener("click", () => $("settings-dialog").close());
$("settings-form").addEventListener("submit", applySettings);
for (const id of ["run-duration", "fault-start", "fault-end"]) {
  $(id).addEventListener("input", updateFaultBounds);
}
$("live-feed").addEventListener("toggle", paintSoon);
for (const kind of Object.keys(feedTypes)) {
  $(kind + "-feed-tab").addEventListener("click", () => chooseFeed(kind));
}
$("feed-lines").addEventListener("click", event => {
  const button = event.target.closest("button[data-index]");
  if (!button) return;
  const feed = (mode === "live" ? live : replay).feeds[feedKind];
  feed.selected = feed.tail.find(entry => entry.index === Number(button.dataset.index)) ?? null;
  paintSoon();
});
$("feed-follow").addEventListener("click", () => {
  const feed = (mode === "live" ? live : replay).feeds[feedKind];
  feed.selected = null;
  $("feed-scroll").scrollTop = $("feed-scroll").scrollHeight;
  paintSoon();
});
$("live-tab").addEventListener("click", () => showMode("live"));
$("replay-tab").addEventListener("click", () => showMode("replay"));
$("compare-tab").addEventListener("click", () => showMode("compare"));
for (const id of ["compare-a", "compare-b"]) {
  $(id).addEventListener("change", () => {
    manuallySelected.add(id);
    loadComparison();
  });
}
$("recordings").addEventListener("change", event => loadReplay(event.target.value));
$("play").addEventListener("click", () => setPlaying(!playing));
$("seek").addEventListener("input", event => seek(Number(event.target.value)));
window.addEventListener("resize", paintSoon);
refreshCatalog().then(catalog => {
  if (catalog.active && !activeId) watch(catalog.active);
  if (mode === "replay" && !loadedId && $("recordings").value) loadReplay($("recordings").value);
}).catch(problem => error(problem.message));
paintSoon();
