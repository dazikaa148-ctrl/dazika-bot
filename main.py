import os
import runpy
from pathlib import Path


def load_env():
    env = Path(".env")
    if not env.is_file():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()
runpy.run_path("bot_tiktok_video.py", run_name="__main__")
