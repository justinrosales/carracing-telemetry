"""Geometry and truth-based scoring for user-drawn corridor boundaries."""

from itertools import pairwise
from math import dist

from simulator import normalize_polyline

EPSILON = 1e-8


def cross(u, v):
    return u[0] * v[1] - u[1] * v[0]


def subtract(a, b):
    return a[0] - b[0], a[1] - b[1]


def on_segment(point, a, b):
    return abs(cross(subtract(b, a), subtract(point, a))) <= EPSILON and all(
        min(start, end) - EPSILON <= value <= max(start, end) + EPSILON
        for value, start, end in zip(point, a, b)
    )


def intersection_fraction(a, b, c, d):
    travel, edge = subtract(b, a), subtract(d, c)
    denominator = cross(travel, edge)
    if abs(denominator) <= EPSILON:
        return None
    offset = subtract(c, a)
    along_travel = cross(offset, edge) / denominator
    along_edge = cross(offset, travel) / denominator
    if -EPSILON <= along_travel <= 1 + EPSILON and -EPSILON <= along_edge <= 1 + EPSILON:
        return max(0, min(1, along_travel))
    return None


def oriented_edge(points, route):
    start, finish = route[0], route[-1]
    forward = dist(points[0], start) + dist(points[-1], finish)
    reverse = dist(points[-1], start) + dist(points[0], finish)
    return points[::-1] if reverse < forward else points


class Corridor:
    def __init__(self, left, right, route):
        self.left = oriented_edge(normalize_polyline(left, "Left edge"), route)
        self.right = oriented_edge(normalize_polyline(right, "Right edge"), route)
        reversed_right = self.right[::-1]
        self.edges = (
            [(a, b, "left") for a, b in pairwise(self.left)]
            + [(self.left[-1], self.right[-1], "finish")]
            + [(a, b, "right") for a, b in pairwise(reversed_right)]
            + [(self.right[0], self.left[0], "start")]
        )
        count = len(self.edges)
        if len({a for a, _, _ in self.edges}) != count:
            raise ValueError("Draw two separate corridor edges with no overlapping points.")
        for index, (a, b, _) in enumerate(self.edges):
            for other in range(index + 2, count):
                if index == 0 and other == count - 1:
                    continue
                c, d, _ = self.edges[other]
                if (
                    intersection_fraction(a, b, c, d) is not None
                    or on_segment(c, a, b) or on_segment(d, a, b)
                    or on_segment(a, c, d) or on_segment(b, c, d)
                ):
                    raise ValueError("Draw corridor edges that do not cross or overlap.")
        area_twice = abs(sum(cross(a, b) for a, b, _ in self.edges))
        if area_twice <= EPSILON:
            raise ValueError("Leave space between the corridor edges.")

    def classify(self, point):
        """Return None for points on a boundary, True inside, and False outside."""
        x, y = point
        inside = False
        for a, b, _ in self.edges:
            if on_segment(point, a, b):
                return None
            if (a[1] > y) != (b[1] > y):
                edge_x = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                if x < edge_x:
                    inside = not inside
        return inside

    def breakpoints(self, a, b):
        """Return the ordered fractions where a truth step meets the boundary."""
        hits = [(0.0, None), (1.0, None)]
        for c, d, side in self.edges:
            fraction = intersection_fraction(a, b, c, d)
            if fraction is not None:
                hits.append((fraction, side))
        ordered = []
        for fraction, side in sorted(hits, key=lambda hit: hit[0]):
            if ordered and abs(fraction - ordered[-1][0]) <= EPSILON:
                if ordered[-1][1] is None:
                    ordered[-1] = (ordered[-1][0], side)
            else:
                ordered.append((fraction, side))
        return ordered


class CorridorMonitor:
    """Score the car's truth position along each physics step."""

    def __init__(self, corridor):
        self.corridor = corridor
        self.point = None
        self.time = 0
        self.inside = False
        self.exits = 0
        self.outside_s = 0.0

    def observe(self, pose, sim_time_s):
        point = pose["x"], pose["y"]
        previous, previous_time = self.point, self.time
        self.point, self.time = point, sim_time_s
        if previous is None:
            self.inside = self.corridor.classify(point) is not False
            if not self.inside:
                return [{"event": "corridor_started_outside", "sim_time_s": sim_time_s, "x": point[0], "y": point[1]}]
            return []
        if point == previous:
            if not self.inside:
                self.outside_s += sim_time_s - previous_time
            return []

        dx, dy = subtract(point, previous)
        step_s = sim_time_s - previous_time
        events = []
        for (start, boundary), (end, _) in pairwise(self.corridor.breakpoints(previous, point)):
            middle = (start + end) / 2
            inside = self.corridor.classify((previous[0] + dx * middle, previous[1] + dy * middle))
            if inside is None:
                inside = self.inside
            if inside != self.inside:
                self.inside = inside
                self.exits += not inside
                events.append({
                    "event": "corridor_enter" if inside else "corridor_exit",
                    "boundary": boundary,
                    "sim_time_s": round(previous_time + start * step_s, 6),
                    "x": previous[0] + dx * start,
                    "y": previous[1] + dy * start,
                })
            if not inside:
                self.outside_s += (end - start) * step_s
        return events
