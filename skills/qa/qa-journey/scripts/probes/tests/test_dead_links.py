"""Static Next.js link calibration; no browser is required."""

import importlib.util
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "dead-links.py"
SPEC = importlib.util.spec_from_file_location("dead_links", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_dead_links_and_dynamic_exceptions(tmp_path):
    src = tmp_path / "src"
    for route in ("dashboard", "items/[id]", "api/health"):
        directory = src / "app" / route
        directory.mkdir(parents=True)
        (directory / ("route.ts" if route.startswith("api/") else "page.tsx")).write_text("export default null\n")
    links = src / "links.tsx"
    links.write_text(
        'const dead = <a href="/missing">Missing</a>;\n'
        'const live = router.push(`/items/${id}`);\n'
        'const skipped = router.replace(`/items/${a}-${b}`);\n'
        'const api = <a href="/api/health">API</a>;\n'
        'const dashboard = redirect("/dashboard");\n',
        encoding="utf-8",
    )
    routes, dead = MODULE.find_dead_links(src)
    assert len(routes) == 3
    assert dead == {"/missing": ["links.tsx:1"]}
    assert MODULE.dynamic_inside_segment("/items/${a}-${b}")
    assert MODULE.matches("/items/${id}", routes)
    assert MODULE.matches("/api/health", routes)
