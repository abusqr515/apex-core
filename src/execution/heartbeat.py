"""النبضة الدورية: فحص الأصول، تسجيل الدروس، وتنبيه المالك فقط عند وجود مشكلة (مفيش تقارير فاضية)."""
import threading
import time


class Heartbeat:
    def __init__(self, checks, store=None, notifier=None, interval_minutes=60,
                 skill_synth=None, sleeper=None, clock=None):
        self.checks = checks          # دالة بترجع dict فيه ok لكل أصل
        self.store = store
        self.notifier = notifier
        self.interval = int(interval_minutes * 60)
        self.skills = skill_synth
        self._sleep = sleeper or time.sleep
        self._clock = clock or time.time
        self._stop = threading.Event()
        self.ticks = 0
        self.alerts = 0

    def tick(self, idle=True):
        self.ticks += 1
        state = self.checks()
        problems = [k for k, v in state.items() if isinstance(v, dict) and not v.get("ok")]
        if problems:
            msg = "APEX-OS: أصول واقفة: " + "، ".join(problems)
            if self.notifier is not None:
                try:
                    self.notifier(msg)
                    self.alerts += 1
                except Exception:  # noqa: BLE001
                    pass
            if self.store is not None:
                try:
                    self.store.add_lesson("أصل واقف: " + "، ".join(problems), {"at": time.time()})
                except Exception:  # noqa: BLE001
                    pass
        return {"ticks": self.ticks, "ok": not problems, "problems": problems, "state": state}

    def run_forever(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass
            self._sleep(self.interval)

    def start(self):
        t = threading.Thread(target=self.run_forever, name="apex-heartbeat", daemon=True)
        t.start()
        return t

    def stop(self):
        self._stop.set()
