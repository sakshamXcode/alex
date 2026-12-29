"""Mail worker: read-only design. The route is the user's decision; until chosen it is off."""


class NotConfigured(Exception):
    """The user chose a mail route but its connector is not wired yet."""


def run_once(settings):
    route = settings.get("mail_route") or "off"
    if route == "off":
        return {"off": "Mail route not chosen"}
    if route in ("m365_connector", "graph"):
        raise NotConfigured(
            f"Mail route '{route}' is chosen but not configured: authorise the Microsoft 365 connector in "
            "claude.ai (m365_connector) or register a Graph app with IT consent (graph). Read-only, never sends.")
    raise NotConfigured(f"Unknown mail route '{route}' (use off, m365_connector or graph)")
