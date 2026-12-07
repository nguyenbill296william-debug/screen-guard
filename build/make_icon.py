"""Writes screenguard.ico (multi-size) from the same drawing the app uses."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from screenguard import draw_logo  # noqa: E402

out = os.path.join(os.path.dirname(__file__), "screenguard.ico")
sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
draw_logo(256).save(out, format="ICO", sizes=[(s, s) for s in sizes])
print("wrote", out)
