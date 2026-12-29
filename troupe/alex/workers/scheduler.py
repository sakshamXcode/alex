"""One pass for each enabled widget when ALEX opens. Explicit refresh is another pass."""
import threading

from .. import tools_mcp
from . import mail, news, weather

WORKERS = {"weather": weather, "news": news, "mail": mail}


class Scheduler:
    def __init__(self, post=None, settings_fn=None):
        self.post = post or self._post
        self.settings_fn = settings_fn or tools_mcp.load_settings
        self._lock = threading.Lock()
        self._last_run = None

    @staticmethod
    def _post(widget, data):
        return tools_mcp.post_event("widget_update", f"{widget} updated", widget=widget, data=data)

    def run_worker(self, name, settings):
        try:
            data = WORKERS[name].run_once(settings)
        except mail.NotConfigured as exc:
            data = {"off": str(exc)}
        except Exception as exc:   # a failing worker shows its error on the widget and keeps its schedule
            data = {"ok": False, "error": f"{name} failed: {exc}"}
        self.post(name, data)
        return data

    def run_once(self, run_id=None, force=False):
        """Run each enabled worker at most once for a command id; no background polling."""
        with self._lock:
            if run_id and run_id == self._last_run and not force:
                return []
            self._last_run = run_id
        settings, ran = self.settings_fn(), []
        for name in ("weather", "news", "mail"):
            enabled = settings.get("mail_route") != "off" if name == "mail" else settings.get(name + "_enabled")
            if enabled:
                self.run_worker(name, settings)
                ran.append(name)
        return ran
