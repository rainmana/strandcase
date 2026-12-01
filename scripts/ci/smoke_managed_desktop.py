#!/usr/bin/env python3
"""Open the installed Foundry workspace in Tauri and close its actual GTK window."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

import gi
from Xlib import X, Xatom, display, error, protocol

from smoke_foundry_workspace import descendants, require, require_ports_free, still_exists

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib


PORTS = (3000, 8081, 15061, 18083, 16969, 16970, 18333, 8097, 8098,
         8099, 8100, 8101, 8102, 8103, 50068)
SERVICES = {"mysqld", "versitygw", "strandcase", "foundry", "node"}


def foundry_heading():
    # The local owner's first workspace has no ontology. Foundry renders its
    # onboarding page after client-side navigation and loading the owner.
    pending = [Atspi.get_desktop(0)]
    while pending:
        item = pending.pop()
        try:
            if item.get_role() == Atspi.Role.HEADING:
                if item.get_name() == "Get started" or item.get_text(0, -1) == "Get started":
                    return True
            for index in range(item.get_child_count()):
                child = item.get_child_at_index(index)
                if child is not None:
                    pending.append(child)
        except GLib.Error:
            # WebKit replaces accessibility objects during client navigation.
            continue
    return False


def close_window(pid):
    # GTK advertises ICCCM WM_DELETE_WINDOW even on a bare Xvfb server. Send the
    # same request as its window manager, only to this test process's window.
    conn = display.Display()
    try:
        owner = conn.intern_atom("_NET_WM_PID")
        protocols = conn.intern_atom("WM_PROTOCOLS")
        delete = conn.intern_atom("WM_DELETE_WINDOW")
        pending = [conn.screen().root]
        while pending:
            window = pending.pop()
            try:
                prop = window.get_full_property(owner, Xatom.CARDINAL)
                if (prop is not None and list(prop.value) == [pid]
                        and window.get_attributes().map_state == X.IsViewable):
                    if delete in (window.get_wm_protocols() or []):
                        event = protocol.event.ClientMessage(
                            window=window, client_type=protocols,
                            data=(32, [delete, X.CurrentTime, 0, 0, 0]),
                        )
                        window.send_event(event, event_mask=0)
                        conn.sync()
                        return
                pending.extend(window.query_tree().children)
            except error.BadWindow:
                continue
        raise RuntimeError("Foundry window did not advertise WM_DELETE_WINDOW")
    finally:
        conn.close()


def run(binary):
    require_ports_free(PORTS)
    Atspi.init()
    try:
        with tempfile.TemporaryDirectory(prefix="strandcase-menu-") as temp:
            data = Path(temp) / "data"
            env = {**os.environ, "XDG_DATA_HOME": str(data),
                   "XDG_CACHE_HOME": str(Path(temp) / "cache"),
                   "XDG_CONFIG_HOME": str(Path(temp) / "config")}
            with subprocess.Popen([binary, "desktop"], env=env, start_new_session=True) as proc:
                tracked = {}
                try:
                    deadline = time.monotonic() + 240
                    while time.monotonic() < deadline:
                        require(proc.poll() is None, "Managed Foundry desktop exited before rendering")
                        context = GLib.MainContext.default()
                        while context.pending():
                            context.iteration(False)
                        if foundry_heading():
                            break
                        time.sleep(0.25)
                    else:
                        raise TimeoutError("Foundry onboarding heading did not appear in its native window")
                    root = data / "strandcase/workspace"
                    require((root / "secrets/site-token").is_file(), "Menu launch did not use XDG_DATA_HOME")
                    running = {}
                    for pid, identity in descendants(proc.pid).items():
                        try:
                            name = Path(f"/proc/{pid}/exe").resolve(strict=True).name
                        except FileNotFoundError:
                            continue
                        if name in SERVICES:
                            running[name] = pid
                            tracked[pid] = identity
                    require(set(running) == SERVICES, "Menu launch is missing a managed native service")
                    close_window(proc.pid)
                    require(proc.wait(timeout=120) == 0, "Window close returned an error")
                    require(not any(still_exists(pid, key) for pid, key in tracked.items()),
                            "A managed service survived a normal window close")
                    require_ports_free(PORTS)
                    print("Rendered Foundry onboarding and closed its GTK window; all five services stopped.")
                finally:
                    if proc.poll() is None:
                        proc.send_signal(signal.SIGTERM)
                        try:
                            proc.wait(timeout=120)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
    finally:
        Atspi.exit()


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(strict=True))
