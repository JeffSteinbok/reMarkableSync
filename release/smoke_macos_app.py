"""Exercise the installed watch loop in a logged-in macOS desktop session."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

executable = Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as test_home:
    home = Path(test_home)
    data_dir = home / "Library/Application Support/remarkablesync"
    data_dir.mkdir(parents=True, exist_ok=True)
    config_path = data_dir / "config.json"
    log_path = data_dir / "logs/remarkablesync.log"
    config = {"watch_interval": 1, "sync_actions": ["backup"]}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    env = {**os.environ, "HOME": str(home)}
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)

    with subprocess.Popen([executable], cwd="/", env=env) as app:
        try:
            deadline = time.monotonic() + 10
            while not log_path.exists():
                if app.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("The installed app did not start watch mode")
                time.sleep(0.1)

            # Change the interval during the initial delay. This forces a native
            # menu refresh from the watch worker without connecting to a tablet.
            config["watch_interval"] = 0
            pending = config_path.with_suffix(".tmp")
            pending.write_text(json.dumps(config), encoding="utf-8")
            pending.replace(config_path)
            try:
                status = app.wait(timeout=8)
            except subprocess.TimeoutExpired:
                for line in log_path.read_text(encoding="utf-8").splitlines():
                    if "Status icon disabled" in line:
                        raise RuntimeError(f"The app fell back to watch mode without a tray: {line}")
                print("Configured macOS app survived the watch menu refresh")
            else:
                raise RuntimeError(f"The installed app exited during watch mode ({status})")
        finally:
            if app.poll() is None:
                app.terminate()
                try:
                    app.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    app.kill()
