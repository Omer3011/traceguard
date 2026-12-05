"""How a generator touches the page: fast (plain Playwright) or humanised (hard mode).

The humanised actor is the adversary for hard mode: it moves the mouse along
curved paths whose duration roughly follows Fitts' law, types with log-normal
key intervals and occasional typos, and pauses to "read". It is deliberately
good, so the detector has to look past simple timing tells.
"""

from __future__ import annotations

import math
import random


class FastActor:
    """What a typical script or agent framework does: direct DOM actions, no mouse path."""

    name = "fast"

    def __init__(self, page, rng: random.Random):
        self.page, self.rng = page, rng

    def click(self, selector: str) -> None:
        self.page.locator(selector).first.click()

    def fill(self, selector: str, text: str) -> None:
        self.page.locator(selector).first.fill(text)

    def select(self, selector: str, value: str | None = None, label: str | None = None) -> None:
        loc = self.page.locator(selector).first
        loc.select_option(value=value) if value else loc.select_option(label=label)

    def think(self, lo: float = 0.0, hi: float = 0.1) -> None:
        self.page.wait_for_timeout(int(self.rng.uniform(lo, hi) * 1000))


class TypingActor(FastActor):
    """Types key by key at a fixed-ish rate (Playwright press_sequentially), like some agent frameworks."""

    name = "typing"

    def fill(self, selector: str, text: str) -> None:
        loc = self.page.locator(selector).first
        loc.click()
        loc.press_sequentially(text, delay=self.rng.randint(30, 90))


class HumanisedActor(FastActor):
    name = "humanised"

    def __init__(self, page, rng: random.Random):
        super().__init__(page, rng)
        vw = page.viewport_size or {"width": 1280, "height": 800}
        self.x, self.y = rng.uniform(0, vw["width"]), rng.uniform(0, vw["height"])

    # -- mouse -----------------------------------------------------------
    def _move_to(self, tx: float, ty: float, target_w: float) -> None:
        dist = math.hypot(tx - self.x, ty - self.y)
        # Fitts-style duration with noise: a + b * log2(D / W + 1)
        duration = (0.12 + 0.11 * math.log2(dist / max(target_w, 8) + 1)) * self.rng.lognormvariate(0, 0.25)
        steps = max(8, int(duration * 60))
        # cubic Bezier with two random control points bowing off the straight line
        sx, sy = self.x, self.y
        nx, ny = (ty - sy), -(tx - sx)
        norm = math.hypot(nx, ny) or 1
        bow = self.rng.uniform(-0.25, 0.25) * dist
        c1 = (sx + (tx - sx) * 0.3 + nx / norm * bow, sy + (ty - sy) * 0.3 + ny / norm * bow)
        c2 = (sx + (tx - sx) * 0.7 + nx / norm * bow * 0.5, sy + (ty - sy) * 0.7 + ny / norm * bow * 0.5)
        for i in range(1, steps + 1):
            t = i / steps
            t = t * t * (3 - 2 * t)  # ease in/out
            x = (1 - t) ** 3 * sx + 3 * (1 - t) ** 2 * t * c1[0] + 3 * (1 - t) * t ** 2 * c2[0] + t ** 3 * tx
            y = (1 - t) ** 3 * sy + 3 * (1 - t) ** 2 * t * c1[1] + 3 * (1 - t) * t ** 2 * c2[1] + t ** 3 * ty
            self.page.mouse.move(x + self.rng.gauss(0, 0.6), y + self.rng.gauss(0, 0.6))
            self.page.wait_for_timeout(int(duration * 1000 / steps))
        self.x, self.y = tx, ty

    def click(self, selector: str) -> None:
        loc = self.page.locator(selector).first
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        if not box:
            loc.click()
            return
        tx = box["x"] + box["width"] * min(max(self.rng.gauss(0.5, 0.15), 0.1), 0.9)
        ty = box["y"] + box["height"] * min(max(self.rng.gauss(0.5, 0.15), 0.1), 0.9)
        self._move_to(tx, ty, min(box["width"], box["height"]))
        self.page.wait_for_timeout(self.rng.randint(40, 160))
        self.page.mouse.down()
        self.page.wait_for_timeout(self.rng.randint(55, 130))
        self.page.mouse.up()

    # -- keyboard --------------------------------------------------------
    def fill(self, selector: str, text: str) -> None:
        self.click(selector)
        self.page.keyboard.press("Control+A")
        self.page.keyboard.press("Backspace")
        for ch in text:
            if ch.isalpha() and self.rng.random() < 0.04:  # occasional typo, then correct it
                self.page.keyboard.type(self.rng.choice("asdfghjkl"))
                self.page.wait_for_timeout(int(self.rng.lognormvariate(math.log(180), 0.4)))
                self.page.keyboard.press("Backspace")
            self.page.keyboard.type(ch)
            self.page.wait_for_timeout(int(self.rng.lognormvariate(math.log(140), 0.45)))

    def select(self, selector: str, value: str | None = None, label: str | None = None) -> None:
        self.click(selector)
        self.page.wait_for_timeout(self.rng.randint(300, 900))
        super().select(selector, value, label)

    def think(self, lo: float = 0.6, hi: float = 2.5) -> None:
        self.page.wait_for_timeout(int(self.rng.uniform(lo, hi) * 1000))


ACTORS = {"fast": FastActor, "typing": TypingActor, "humanised": HumanisedActor}


# --------------------------------------------------------------------------
# Pacing: a pause before every decision, drawn from a chosen distribution.
# This removes the easiest tell in the data (bots act in milliseconds, CPU LLM
# agents pause 5-40 s), so detection has to rely on how actions are executed.
# --------------------------------------------------------------------------
PACES = {
    # name: (median seconds, log-sd, extra seconds per 1,000 chars of page text)
    "none": None,
    "human": (1.6, 0.7, 0.4),   # a person reading and deciding
    "llm": (6.0, 0.6, 2.5),     # a slow, locally hosted model: longer on text-heavy pages
}


class Paced:
    """Wraps any actor; sleeps before each click / fill / select."""

    def __init__(self, inner, pace: str, rng: random.Random):
        self.inner, self.rng = inner, rng
        self.median, self.sd, self.per_kchar = PACES[pace]
        self.name = f"{inner.name}+pace-{pace}"
        self.page = inner.page

    def _pause(self) -> None:
        try:
            chars = self.page.evaluate("(document.querySelector('main') || document.body).innerText.length")
        except Exception:
            chars = 0
        sec = self.rng.lognormvariate(math.log(self.median), self.sd) + self.per_kchar * chars / 1000
        self.page.wait_for_timeout(int(min(sec, 60) * 1000))

    def click(self, selector: str) -> None:
        self._pause()
        self.inner.click(selector)

    def fill(self, selector: str, text: str) -> None:
        self._pause()
        self.inner.fill(selector, text)

    def select(self, selector: str, value: str | None = None, label: str | None = None) -> None:
        self._pause()
        self.inner.select(selector, value, label)

    def think(self, lo: float = 0.0, hi: float = 0.1) -> None:
        self.inner.think(lo, hi)


def make_actor(name: str, page, rng: random.Random, pace: str = "none"):
    a = ACTORS[name](page, rng)
    return a if pace == "none" else Paced(a, pace, rng)
