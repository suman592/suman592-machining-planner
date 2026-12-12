# Third-party software in Machining Planner

## OpenCAMLib (3D finishing: drop-cutter, waterline)

- Copyright © Anders Wallin and the OpenCAMLib contributors.
- Licence: GNU Lesser General Public License v2.1 (full text in `LGPL-2.1.txt` next to this file).
- Source code: https://github.com/aewallin/opencamlib (the PyPI package `opencamlib` 2023.1.11 is used unmodified).
- How it is used: as a separately installed Python extension module (`opencamlib`), loaded at run time.
  You may replace it with your own build of OpenCAMLib that has the same interface: install it into the
  application's Python (`python\Lib\site-packages\opencamlib` in the Windows app) and restart the app.
- No changes have been made to OpenCAMLib. Machining Planner works without it (3D finishing then falls back to a
  2.5D approximation).

Other dependencies (OpenCascade via cadquery-ocp, FastAPI, numpy, pyclipper, …) are listed in `pyproject.toml`
with their own licences.
