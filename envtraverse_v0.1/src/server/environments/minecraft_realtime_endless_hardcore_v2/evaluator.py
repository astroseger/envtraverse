"""Evaluate a single life using the v2 task rules and trusted server telemetry."""
from ..minecraft_realtime_v2.evaluator import TaskEvaluator


class AttemptEvaluator(TaskEvaluator):
    def observe(self, state, events=(), *, fresh=True):
        # Every world starts from scratch. Even a death during startup counts.
        self._dead = (state.get("counters", {}).get("deaths", 0) > 0
                      or (state.get("player") or {}).get("alive") is False)
        return super().observe(state, events, fresh=fresh)

    def _events(self, events):
        # Events are published ahead of snapshots. Process v2 integrity checks
        # first, then give death precedence over scoring in this observation.
        for event in events:
            if event.get("seq", 0) > self.last_event_seq and event.get("type") == "death":
                self._dead = True
            super()._events((event,))
            if self.terminal:
                return
        if self._dead:
            self._finish("failed", "death")
