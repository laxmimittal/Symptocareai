# app/pages.py
from pathlib import Path
from flask import Blueprint, render_template

pages = Blueprint("pages", __name__)

def register_dynamic_page_routes(app):
    """Dynamically register a route for every template that doesn't already have a view."""
    # Resolve template folder
    jinja_loader = app.jinja_loader
    if hasattr(jinja_loader, "searchpath") and jinja_loader.searchpath:
        template_root = Path(jinja_loader.searchpath[0])
    else:
        template_root = Path(app.root_path) / "templates"

    # Gather templates (*.html), skipping base/partials
    html_files = []
    for p in template_root.rglob("*.html"):
        rel = p.relative_to(template_root).as_posix()
        base_names = {"base.html", "_base.html", "layout.html"}
        if p.name in base_names or p.name.startswith("_"):
            continue
        html_files.append(rel)

    for rel in sorted(set(html_files)):
        # Endpoint and route: strip ".html", keep subfolder path if any
        endpoint_name = f"page__{rel.replace('/', '__').replace('.', '_')}"
        route = "/" + rel[:-5]  # remove ".html"

        # Avoid overriding existing endpoints/routes
        if endpoint_name in app.view_functions:
            continue
        if any(rule.rule == route for rule in app.url_map.iter_rules()):
            continue

        def make_view(template_rel):
            def _view():
                return render_template(template_rel)
            _view.__name__ = f"view_{template_rel.replace('/', '_').replace('.', '_')}"
            return _view

        view_func = make_view(rel)
        app.add_url_rule(route, endpoint=endpoint_name, view_func=view_func, methods=["GET"])
