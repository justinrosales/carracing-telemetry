import math
import os


class CarRacing:
    """Translate Gymnasium and Box2D internals into route geometry and raw pose."""

    def __init__(self, seed):
        os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
        import gymnasium as gym
        import numpy as np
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
        nearest = min(
            range(len(self.track)),
            key=lambda i: (self.track[i][0] - x) ** 2 + (self.track[i][1] - y) ** 2,
        )
        target_x, target_y = self.track[(nearest + 3) % len(self.track)]
        error = math.atan2(target_y - y, target_x - x) - pose["heading_rad"]
        error = math.atan2(math.sin(error), math.cos(error))
        steering = max(-1.0, min(1.0, -1.65 * error))
        target_speed = 26.0 - min(abs(error) * 25.0, 11.0)
        throttle = max(0.0, min(0.55, (target_speed - pose["speed"]) * 0.09))
        action = [steering, 0.0, 0.9] if stop else [steering, throttle, 0.0]
        _, _, terminated, truncated, _ = self.env.step(self.array(action, dtype=self.dtype))
        return terminated or truncated
