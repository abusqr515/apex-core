"""قاطع دائرة ضد الحلقات اللانهائية: بعد N فشل متتالي بيفتح، وبعد تبريد بيجرب نص فتح."""
import time


class CircuitOpen(Exception):
    pass


class CircuitBreaker:
    def __init__(self, max_failures=3, cooldown_seconds=900, clock=None):
        self.max_failures = int(max_failures)
        self.cooldown = int(cooldown_seconds)
        self._clock = clock or time.time
        self.failures = 0
        self.opened_at = None
        self.trips = 0

    @property
    def state(self):
        if self.opened_at is None:
            return "closed"
        return "half_open" if self._clock() - self.opened_at >= self.cooldown else "open"

    def allow(self):
        return self.state != "open"

    def guard(self):
        if not self.allow():
            raise CircuitOpen("الدائرة مفتوحة بعد %d فشل" % self.failures)

    def record_success(self):
        self.failures = 0
        self.opened_at = None

    def record_failure(self):
        self.failures += 1
        if self.failures >= self.max_failures and self.opened_at is None:
            self.opened_at = self._clock()
            self.trips += 1
        return self.state

    def snapshot(self):
        return {"state": self.state, "failures": self.failures, "trips": self.trips,
                "opened_for_s": int(self._clock() - self.opened_at) if self.opened_at else 0}
