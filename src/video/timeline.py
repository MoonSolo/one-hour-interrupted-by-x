"""Timeline planning.

Two responsibilities:

* build_plan: decide which sound (and which effects) each event uses, honouring
  the "appearances per sound" limit and its per-sound overrides, and putting
  the forced special events first.
* QueueScheduler: the collision rule from the specification.  Events get a
  random timestamp; when one would overlap the previous event it is pushed to
  one second after that event ends, and so on through the queue.
"""

import os
from dataclasses import dataclass, field

GAP_SECONDS = 1.0


class PlanError(RuntimeError):
    pass


@dataclass
class Slot:
    """One event before its audio has been rendered."""

    path: str
    name: str
    effects: list = field(default_factory=list)
    forced: bool = False


def split_entries(text):
    """Split 'a=1, b=2' / 'a:2; b:3' into pairs."""
    if not text:
        return []
    for separator in (";", "\n"):
        text = text.replace(separator, ",")
    pairs = []
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, sep, value = chunk.rpartition("=")
        if not sep:
            key, sep, value = chunk.rpartition(":")
        if not sep:
            pairs.append((chunk.strip(), ""))
        else:
            pairs.append((key.strip(), value.strip()))
    return pairs


def match_sound(sounds, query):
    """Find a sound by file name, base name or unique substring."""
    if not query:
        return None
    low = query.lower()
    by_name = {os.path.basename(path).lower(): path for path in sounds}
    if low in by_name:
        return by_name[low]
    by_stem = {os.path.splitext(os.path.basename(path))[0].lower(): path for path in sounds}
    if low in by_stem:
        return by_stem[low]
    matches = [path for path in sounds if low in os.path.basename(path).lower()]
    if len(matches) == 1:
        return matches[0]
    return None


def build_limits(sounds, default_limit, overrides, reporter=None):
    """Map every sound path to the number of times it may appear."""
    default = max(0, int(default_limit))
    limits = {path: default for path in sounds}
    for key, value in overrides:
        path = match_sound(sounds, key)
        if path is None:
            if reporter:
                reporter.warn("[timeline] override ignored, unknown sound: %s" % key)
            continue
        try:
            limits[path] = max(0, int(float(value)))
        except ValueError:
            if reporter:
                reporter.warn("[timeline] override ignored, not a number: %s=%s" % (key, value))
    return limits


def parse_specials(text, sounds, reporter=None):
    """Return the forced events as a list of (path, [effects])."""
    import effects as effects_module

    specials = []
    for key, value in split_entries(text):
        path = match_sound(sounds, key)
        if path is None:
            if reporter:
                reporter.warn("[timeline] special event ignored, unknown sound: %s" % key)
            continue
        names = []
        if value:
            # "+" chains effects, so multi word names stay readable:
            #   boom.wav=low pass + delay
            for part in value.split("+"):
                part = part.strip()
                if not part:
                    continue
                name = effects_module.normalise_name(part)
                if name is None:
                    if reporter:
                        reporter.warn("[timeline] special event: unknown effect '%s' ignored" % part)
                    continue
                if name:
                    names.append(name)
        specials.append((path, names))
    return specials


def build_plan(sounds, count, limits, specials, rng, reporter=None):
    """Choose the sound of every event.

    Special events come first and are always honoured; the remaining slots are
    filled at random among the sounds that still have appearances left.
    """
    plan = []
    used = {path: 0 for path in sounds}

    for path, names in specials:
        if used.get(path, 0) >= max(1, limits.get(path, 1)):
            if reporter:
                reporter.warn(
                    "[timeline] special event for %s exceeds its appearance limit" %
                    os.path.basename(path)
                )
        used[path] = used.get(path, 0) + 1
        plan.append(Slot(path, os.path.basename(path), list(names), forced=True))

    remaining = max(0, int(count) - len(plan))
    for _ in range(remaining):
        pool = [path for path in sounds if used.get(path, 0) < limits.get(path, 0)]
        if not pool:
            if reporter:
                reporter.warn(
                    "[timeline] no sound left under the appearance limits, "
                    "%d event(s) dropped" % (remaining - (len(plan) - len(specials)))
                )
            break
        path = pool[int(rng.integers(0, len(pool)))]
        used[path] = used.get(path, 0) + 1
        plan.append(Slot(path, os.path.basename(path), None, forced=False))

    for slot in plan:
        if slot.effects is None:
            slot.effects = []

    return plan


class QueueScheduler:
    """Placement with the 1 second collision rule.

    An event keeps the timestamp it asked for unless it really collides with
    an event already placed: then it is pushed to one second after the end of
    that event, and checked again against the others.  Keeping every placed
    span (instead of only the previous end) is what lets the events spread
    over the whole video instead of piling up behind the first one.
    """

    def __init__(self, gap=GAP_SECONDS):
        self.gap = float(gap)
        self.spans = []          # sorted (start, end) of the placed events
        self.pushed = 0
        self.last_end = 0.0

    def _conflict(self, start, end):
        """End of the first span that is too close to [start, end)."""
        for other_start, other_end in self.spans:
            if start < other_end + self.gap and other_start < end + self.gap:
                return other_end
        return None

    def place(self, desired, duration):
        start = max(0.0, float(desired))
        duration = max(0.0, float(duration))
        for _ in range(len(self.spans) + 1):
            clash = self._conflict(start, start + duration)
            if clash is None:
                break
            start = clash + self.gap
            self.pushed += 1
        self.spans.append((start, start + duration))
        self.spans.sort()
        self.last_end = max(self.last_end, start + duration)
        return start
