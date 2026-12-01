import pytest
from app import SECURITY_HEADERS
from conftest import create_user, login_as


def assert_security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, name


@pytest.mark.parametrize("path", ["/login", "/healthz", "/static/app.css", "/static/app.js",
                                  "/does-not-exist"])
def test_headers_on_public_responses(app, path):
    assert_security_headers(app.test_client().get(path))


def test_headers_on_redirect_for_anonymous_user(app):
    response = app.test_client().get("/")
    assert response.status_code == 302
    assert_security_headers(response)


def test_headers_on_todo_list(app):
    client = login_as(app.test_client(), create_user(app, "alice"))
    response = client.get("/")
    assert response.status_code == 200
    assert_security_headers(response)


def test_headers_on_admin_page(app):
    client = login_as(app.test_client(), create_user(app, "root", role="admin"))
    response = client.get("/admin/users")
    assert response.status_code == 200
    assert_security_headers(response)


def test_headers_on_forbidden_response(app):
    client = login_as(app.test_client(), create_user(app, "bob"))
    response = client.get("/admin/users")
    assert response.status_code in (403, 404)
    assert_security_headers(response)


def test_route_can_override_a_header(app):
    @app.get("/_embeddable")
    def embeddable():
        return "ok", 200, {"X-Frame-Options": "SAMEORIGIN"}

    response = app.test_client().get("/_embeddable")
    assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_templates_have_no_inline_code():
    """The strict CSP blocks inline scripts, style attributes and event handlers."""
    import pathlib
    import re
    pattern = re.compile(r"<script(?![^>]*\bsrc=)|<style|\sstyle=|\son[a-z]+=", re.I)
    templates = pathlib.Path(__file__).resolve().parent.parent / "templates"
    for template in templates.rglob("*.html"):
        assert not pattern.search(template.read_text(encoding="utf-8")), template
