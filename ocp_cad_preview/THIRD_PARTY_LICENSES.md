# Third-party components of OCP CAD Preview

The plugin itself is MIT licensed (the repository's `LICENSE`). It ships the
components below unchanged, each under its own license; the full license texts are
next to them. This file is written by `tools/bump_cad_viewer.py` — do not edit it.

## Python — `backend/_vendor/` (the backend's tessellation)

| Component | Version | License | License text |
|---|---|---|---|
| [ocp-tessellate](https://pypi.org/project/ocp-tessellate/3.7.0/) | 3.7.0 | Apache-2.0 | `backend/_vendor/licenses/ocp-tessellate/LICENSE` |
| [webcolors](https://pypi.org/project/webcolors/25.10.0/) | 25.10.0 | BSD-3-Clause | `backend/_vendor/licenses/webcolors/LICENSE` |
| [cachetools](https://pypi.org/project/cachetools/7.3.5/) | 7.3.5 | MIT | `backend/_vendor/licenses/cachetools/LICENSE` |
| [imagesize](https://pypi.org/project/imagesize/2.0.1/) | 2.0.1 | MIT | `backend/_vendor/licenses/imagesize/LICENSE.rst` |
| [typing-extensions](https://pypi.org/project/typing-extensions/4.16.0/) | 4.16.0 | PSF-2.0 | `backend/_vendor/licenses/typing-extensions/LICENSE` |

Not shipped — taken from the project's Python environment: CadQuery /
build123d themselves and cadquery-ocp, cadquery-ocp-novtk, nanocct, numpy, ocp.

## JavaScript — `web/vendor/three-cad-viewer/` (the 3D view)

(not vendored yet: `tools/bump_cad_viewer.py --tcv X.Y.Z`)
