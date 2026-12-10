import os
import secrets
from functools import wraps

import psycopg
from flask import abort, current_app, g, redirect, request, session, url_for
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row


def database_dsn():
    """接受标准 PG 环境变量，也能直接使用课程 Docker 的变量。"""
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    return make_conninfo(
        host=os.getenv("PGHOST", "127.0.0.1"),
        port=os.getenv("PGPORT") or os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.getenv("PGDATABASE", "douban_lab2"),
        user=os.getenv("PGUSER") or os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("PGPASSWORD") or os.getenv("POSTGRES_PASSWORD"),
    )


def db() -> psycopg.Connection[DictRow]:
    if "db" not in g:
        g.db = psycopg.Connection[DictRow].connect(
            current_app.config["DATABASE"], row_factory=dict_row
        )
    return g.db


def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(24)
    return session["csrf_token"]


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login"), code=303)
        return view(*args, **kwargs)

    return wrapped


def init_request(app):
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def load_user():
        # 已登录时，下面的账号查询就会取得详情页的事务快照。
        if request.endpoint == "movie_detail" and request.method in {"GET", "HEAD"}:
            db().execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        g.user = None
        if request.method == "POST":
            expected = session.get("csrf_token", "")
            supplied = request.form.get("csrf_token", "")
            if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
                abort(400, "表单已失效，请刷新页面后再提交。")
        if "user_id" in session:
            g.user = (
                db()
                .execute(
                    "SELECT id, username, nickname FROM app_user WHERE id = %s AND username IS NOT NULL",
                    (session["user_id"],),
                )
                .fetchone()
            )
            if g.user is None:
                session.clear()

    @app.after_request
    def finish_transaction(response):
        if "db" in g:
            if response.status_code < 400:
                g.db.commit()
            else:
                g.db.rollback()
        return response

    @app.teardown_appcontext
    def close_database(error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()
