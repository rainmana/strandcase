"""Verify the embedded Foundry sample renders in a native Tauri window on Linux."""

from pathlib import Path
import subprocess
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib


def page_is_visible():
    pending = [Atspi.get_desktop(0)]
    while pending:
        item = pending.pop()
        try:
            if item.get_name() == "Acme billing":
                return True
            if item.get_role() == Atspi.Role.HEADING and item.get_text(0, -1) == "Acme billing":
                return True
            for index in range(item.get_child_count()):
                child = item.get_child_at_index(index)
                if child is not None:
                    pending.append(child)
        except GLib.Error:
            # A process may replace an accessibility object as the view loads.
            continue
    return False


def main(binary):
    Atspi.init()
    process = subprocess.Popen([Path(binary).resolve()])
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Desktop app exited with status {process.returncode}")
            context = GLib.MainContext.default()
            while context.pending():
                context.iteration(False)
            if page_is_visible():
                print("Found the Acme billing sample in the native desktop window")
                return
            time.sleep(0.3)
        raise TimeoutError("The sample did not appear in the desktop accessibility tree")
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        Atspi.exit()


if __name__ == "__main__":
    main(sys.argv[1])
