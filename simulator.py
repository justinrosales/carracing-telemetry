import math
import os
from bisect import bisect_right
from itertools import pairwise

MAX_ROUTE_POINTS = 200
ROUTE_BOUND = 300
ROUTE_ARRIVAL_DISTANCE = 3


def normalize_route(route):
    if route is None:
        return None
    return normalize_polyline(route, "Route")


def normalize_polyline(raw_points, label):
    if not isinstance(raw_points, (list, tuple)) or not 2 <= len(raw_points) <= MAX_ROUTE_POINTS:
        raise ValueError(f"{label} needs 2 to {MAX_ROUTE_POINTS} points.")
    points = []
    for point in raw_points:
        if not isinstance(point, (list, tuple)) or len(point) != 2 or any(
            type(value) not in (int, float) or not -ROUTE_BOUND <= value <= ROUTE_BOUND
            for value in point
        ):
            raise ValueError(f"Keep {label.lower()} points inside the drawing area.")
        point = tuple(point)
        if not points or math.dist(points[-1], point) >= 1:
            points.append(point)
    if sum(math.dist(a, b) for a, b in pairwise(points)) < 6:
        raise ValueError(f"{label} must be at least 6 world units long.")
    return tuple(points)


class RouteFollower:
    """Look ahead along an ordered polyline, keeping progress through crossings."""

    def __init__(self, points):
        self.points = points
        self.distances = [0.0]
        for a, b in pairwise(points):
            self.distances.append(self.distances[-1] + math.dist(a, b))
        self.segment = 0

    def target(self, x, y, speed):
        final_segment = len(self.points) - 2
        # Advance through nearby corners in drawing order. Retain the current
        # segment when the car is far from it, even if another segment is closer.
        while True:
            index = self.segment
            a, b = self.points[index:index + 2]
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = self.distances[index + 1] - self.distances[index]
            along = ((x - a[0]) * dx + (y - a[1]) * dy) / length
            cross_track = abs((x - a[0]) * dy - (y - a[1]) * dx) / length
            if index == final_segment or not (
                math.dist((x, y), b) <= 3.5 or (along >= length and cross_track <= 7)
            ):
                break
            self.segment += 1

        progress = self.distances[index] + max(0, min(length, along))
        lookahead = max(5, min(10, 0.45 * speed))
        aim = min(self.distances[-1], progress + lookahead)
        target_index = min(final_segment, bisect_right(self.distances, aim) - 1)
        a, b = self.points[target_index:target_index + 2]
        fraction = (aim - self.distances[target_index]) / (
            self.distances[target_index + 1] - self.distances[target_index]
        )
        return (a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1]))

    def arrived(self, pose):
        return self.segment == len(self.points) - 2 and math.dist(
            (pose["x"], pose["y"]), self.points[-1]
        ) <= ROUTE_ARRIVAL_DISTANCE


class CarRacing:
    """Translate Gymnasium and Box2D internals into route geometry and raw pose."""

    def __init__(self, seed, route=None):
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import gymnasium as gym
        import numpy as np
        from gymnasium.envs.box2d.car_dynamics import Car
        from gymnasium.envs.box2d.car_racing import TRACK_WIDTH

        self.array = np.array
        self.dtype = np.float32
        # Capture sets the time limit. CarRacing can still end the episode itself.
        self.env = gym.make("CarRacing-v3", max_episode_steps=-1)
        try:
            self.env.reset(seed=seed)
            self.car = self.env.unwrapped.car
            self.hz = self.env.metadata["render_fps"]
            self.track = [[x, y] for _, _, x, y in self.env.unwrapped.track]
            self.track_width = TRACK_WIDTH * 2
            self.follower = RouteFollower(route) if route is not None else None
            if self.follower is not None:
                (x, y), (next_x, next_y) = route[:2]
                heading = math.atan2(next_y - y, next_x - x)
                world = self.env.unwrapped.world
                self.car.destroy()
                self.car = self.env.unwrapped.car = Car(world, heading - math.pi / 2, x, y)
        except BaseException:
            self.env.close()
            raise

    def close(self):
        self.env.close()

    def pose(self):
        hull = self.car.hull
        return {
            "x": float(hull.position.x),
            "y": float(hull.position.y),
            "heading_rad": float(hull.angle) + math.pi / 2,
            "speed": math.hypot(*hull.linearVelocity),
        }

    def step(self, stop=False):
        pose = self.pose()
        x, y = pose["x"], pose["y"]
        if self.follower is None:
            nearest = min(
                range(len(self.track)),
                key=lambda i: (self.track[i][0] - x) ** 2 + (self.track[i][1] - y) ** 2,
            )
            target_x, target_y = self.track[(nearest + 3) % len(self.track)]
        else:
            target_x, target_y = self.follower.target(x, y, pose["speed"])
        error = math.atan2(target_y - y, target_x - x) - pose["heading_rad"]
        error = math.atan2(math.sin(error), math.cos(error))
        steering = max(-1.0, min(1.0, -1.65 * error))
        target_speed = 26.0 - min(abs(error) * 25.0, 11.0)
        if self.follower is not None:
            target_speed = 18.0 - min(abs(error) * 20.0, 11.0)
        throttle = max(0.0, min(0.55, (target_speed - pose["speed"]) * 0.09))
        brake = min(0.45, max(0.0, (pose["speed"] - target_speed - 2) * 0.035)) if self.follower else 0.0
        action = [steering, 0.0, 0.9] if stop else [steering, throttle, brake]
        _, _, terminated, truncated, info = self.env.step(self.array(action, dtype=self.dtype))
        if self.follower is not None:
            if self.follower.arrived(self.pose()):
                return "route_completed"
            # On a drawn route, the finish marker replaces the stock lap goal.
            if info.get("lap_finished"):
                return None
        return "episode_ended" if terminated or truncated else None
