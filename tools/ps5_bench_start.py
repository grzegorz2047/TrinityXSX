"""State machine for a single verified TrinityXSX test ticket. No PIN required."""
from __future__ import annotations

import time


class Busy(RuntimeError):
    pass


def start(ticket_ready, inspect, action, *, sleep=time.sleep):
    """The owner holds the console lease. action journals each request before sending it."""
    if not ticket_ready():
        return "taken"
    state = action("idle")
    if state == "RUNNING":
        first = inspect()
        if not first["menu"] or first["pending"] or not first["job"]:
            raise Busy("TrinityXSX is in use")
        sleep(3)
        if not ticket_ready():
            return "taken"
        if first != inspect():
            raise Busy("Menu state changed")
        if action("menu") != "REOPEN":
            raise Busy("Menu restart was not confirmed")
        for _ in range(10):
            sleep(2)
            if not ticket_ready():
                return "taken"
            state = action("idle")
            if state != "RUNNING":
                break
    if state != "READY":
        raise Busy("Console not idle: " + state)
    if not ticket_ready():
        return "taken"
    now = inspect()
    if now["menu"] or now["pending"] or not now["job"]:
        raise Busy("Console state changed")
    if not ticket_ready():
        return "taken"
    return action("start")
