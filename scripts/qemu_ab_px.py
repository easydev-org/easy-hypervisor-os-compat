#!/usr/bin/env python3
"""qemu_ab_px.py <ppm> — print nonblack pixel count of a PPM frame."""
import sys
from PIL import Image
import numpy as np

im = Image.open(sys.argv[1]).convert("RGB")
a = np.asarray(im)
print(int((a.sum(2) > 30).sum()))
