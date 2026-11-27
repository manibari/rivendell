"""Check literal Next.js app-router links against pages and route handlers.

Usage: python3 dead-links.py <frontend/src>
Template expressions filling a whole dynamic segment are checked. Expressions
inside a segment, such as `${a}-${b}`, are skipped because they are ambiguous.
"""

import os
import re
import sys
from pathlib import Path

STARTS = r'(?:href=\{?["`]|href:\s*["`]|router\.(?:push|replace)\(["`]|redirect\(["`])'
LINK = re.compile(STARTS + r'(/(?:[^"`?#$]|\$\{[^}]*\})*)')
TEMPLATE = re.compile(r"\$\{[^}]*\}")


def app_routes(src):
    app = Path(src) / "app"
    routes = set()
    for root, _, files in os.walk(app):
        if "page.tsx" in files or "route.ts" in files:
            relative = Path(root).relative_to(app)
            parts = [part for part in relative.parts if not (part.startswith("(") and part.endswith(")"))]
            routes.add("/" + "/".join(parts))
    return routes


def dynamic_inside_segment(path):
    replaced = TEMPLATE.sub("*", path)
    return any("*" in segment and segment != "*" for segment in replaced.split("/"))


def matches(path, routes):
    path = TEMPLATE.sub("*", path).rstrip("/") or "/"
    if path.startswith(("/api/", "/_next")):
        return True
    parts = path.split("/")
    for route in routes:
        route_parts = route.split("/")
        if len(route_parts) != len(parts):
            continue
        if all(a == b or (a.startswith("[") and a.endswith("]") and b == "*") for a, b in zip(route_parts, parts)):
            return True
    return False


def find_dead_links(src):
    src = Path(src)
    routes = app_routes(src)
    dead = {}
    for root, dirs, files in os.walk(src):
        dirs[:] = [directory for directory in dirs if directory != "node_modules"]
        for filename in files:
            if not filename.endswith((".tsx", ".ts")) or filename.endswith(".test.ts"):
                continue
            file = Path(root) / filename
            source = file.read_text(encoding="utf-8")
            for found in LINK.finditer(source):
                path = found.group(1)
                if dynamic_inside_segment(path) or matches(path, routes):
                    continue
                location = f"{file.relative_to(src)}:{source.count(chr(10), 0, found.start()) + 1}"
                dead.setdefault(path, []).append(location)
    return routes, dead


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        raise SystemExit("usage: python3 dead-links.py <frontend/src>")
    routes, dead = find_dead_links(argv[0])
    for path, locations in sorted(dead.items()):
        print(path, "|", len(locations), "|", ", ".join(locations[:4]))
    print("routes:", len(routes), "dead targets:", len(dead))
    return 1 if dead else 0


if __name__ == "__main__":
    raise SystemExit(main())
