"""Entry point: ``python -m looper`` opens the window; ``--cli`` runs in the terminal."""

import os
import sys


def run() -> int:
    argv = sys.argv[1:]
    want_cli = "--cli" in argv or "--list-devices" in argv or any(a.startswith("--calibrate") for a in argv)
    argv = [a for a in argv if a != "--cli"]
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

    if not want_cli:
        if not has_display:
            print("No graphical display found; using the terminal version.")
        else:
            try:
                from .ui import main as ui_main, qt_problem
            except ImportError as err:
                print(f"Window not available ({err}); using the terminal version.")
            else:
                problem = qt_problem()
                if problem:
                    print(f"Window not available: {problem}\nUsing the terminal version.")
                else:
                    return ui_main(argv)

    from .cli import main as cli_main

    return cli_main(argv)


sys.exit(run())
