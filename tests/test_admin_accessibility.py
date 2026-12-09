from conftest import create_user, login_as


def test_users_table_has_caption_and_column_headers(app):
    admin = create_user(app, "root", role="admin")
    html = login_as(app.test_client(), admin).get("/admin/users").data
    assert b"<caption" in html
    assert html.count(b'<th scope="col">') == 5


def test_row_buttons_name_the_user_they_act_on(app):
    admin = create_user(app, "root", role="admin")
    create_user(app, "alice")
    html = login_as(app.test_client(), admin).get("/admin/users").data
    assert b'aria-label="Save role for alice@example.com"' in html
    assert b'aria-label="Deactivate alice@example.com"' in html


def test_admin_todo_buttons_name_the_todo(app):
    admin = create_user(app, "root", role="admin")
    alice = create_user(app, "alice")
    login_as(app.test_client(), alice).post("/todos", data={"title": "Buy milk", "priority": "3"})
    html = login_as(app.test_client(), admin).get(f"/admin/users/{alice}").data
    assert b'aria-label="Complete: Buy milk"' in html
    assert b'aria-label="Delete: Buy milk"' in html
