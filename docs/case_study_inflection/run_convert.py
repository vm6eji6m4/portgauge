import os
import subprocess
import sys

tag = sys.argv[1]
extra = sys.argv[2:]
ROOT = os.environ["PORTGAUGE_ROOT"]   # checkout of this repo
CASE = os.environ["CASE_DIR"]         # the case directory (portgauge.toml, src/, graph/ ...)
env = dict(os.environ, PYTHONPATH=ROOT, PYTHONIOENCODING="utf-8")
with open(os.path.join(CASE, "..", f"convert_{tag}.log"), "w", encoding="utf-8") as f:
    p = subprocess.run([sys.executable, "-X", "utf8", "-m", "portgauge", "convert", "--batch", "--adapter", "cmd:neon", "--yes", *extra],
                       cwd=CASE, env=env, stdout=f, stderr=subprocess.STDOUT)
    f.write(f"\nEXIT {p.returncode}\n")
