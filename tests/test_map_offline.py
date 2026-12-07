"""The map must not depend on internet CDNs for its scripts (only map tiles need internet)."""
import sys
from pathlib import Path

import folium

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from components.map import VENDOR, build_map, build_overlay  # noqa: E402
from shapely.geometry import LineString  # noqa: E402


def _links(m):
    out = []

    def walk(f):
        if isinstance(f, folium.elements.JSCSSMixin):
            yield f
        for c in getattr(f, "_children", {}).values():
            yield from walk(c)

    for e in walk(m):
        out += [u for _, u in getattr(e, "default_js", [])] + [u for _, u in getattr(e, "default_css", [])]
    return out


def test_map_scripts_are_bundled():
    m = build_map(LineString([(-0.78, 6.62), (-0.72, 6.64)]))
    links = _links(m)
    assert links and all(u.startswith(VENDOR) for u in links), links
    static = ROOT / "app" / "static"
    for u in links:
        assert (static / u.removeprefix("/app/static/")).is_file(), u


def test_overlay_adds_no_external_scripts():
    fg = build_overlay(click=(6.6, -0.7), place={"name": "Nkawkaw", "lat": 6.55, "lon": -0.77})
    assert _links(fg) == []
