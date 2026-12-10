import os
import secrets

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from community import bp as community
from core import database_dsn, db, init_request, login_required

app = Flask(__name__)
app.config.update(
    DATABASE=database_dsn(),
    SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
)
init_request(app)
app.register_blueprint(community)
MARKS = {"wish": "想看", "watching": "在看", "watched": "看过"}


@app.context_processor
def template_labels():
    return {"marks": MARKS}


@app.errorhandler(HTTPException)
def error_page(error):
    return render_template("error.html", error=error), error.code


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("account.html", registering=True)
    username = request.form.get("username", "").strip()
    nickname = request.form.get("nickname", "").strip()
    password = request.form.get("password", "")
    if not 1 <= len(username) <= 40 or not 1 <= len(nickname) <= 80:
        abort(400, "用户名须为 1 至 40 字，昵称须为 1 至 80 字。")
    if not 8 <= len(password) <= 128:
        abort(400, "密码须为 8 至 128 个字符。")
    result = db().execute(
        """INSERT INTO app_user (username, nickname, password_hash) VALUES (%s, %s, %s)
           ON CONFLICT (username) DO NOTHING""",
        (username, nickname, generate_password_hash(password)),
    )
    if result.rowcount == 0:
        abort(409, "这个用户名已被注册。")
    flash("注册成功，请用新账号登录。")
    return redirect(url_for("login"), code=303)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("account.html", registering=False)
    username = request.form.get("username", "").strip()
    user = (
        db()
        .execute("SELECT id, password_hash FROM app_user WHERE username = %s", (username,))
        .fetchone()
    )
    if user is None or not check_password_hash(
        user["password_hash"], request.form.get("password", "")
    ):
        abort(401, "用户名或密码不正确。")
    session.clear()
    session["user_id"] = user["id"]
    return redirect(url_for("catalogue"), code=303)


@app.post("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("catalogue"), code=303)


@app.get("/")
def catalogue():
    keyword = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip()
    literal = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    movies = (
        db()
        .execute(
            """SELECT m.id, m.title, m.release_year, round(s.avg_stars, 2) AS display_stars, s.rating_count,
                  ARRAY(SELECT t.name FROM movie_tag mt JOIN tag t ON t.id = mt.tag_id
                        WHERE mt.movie_id = m.id ORDER BY t.name) AS tags
           FROM movie m JOIN movie_stats s ON s.movie_id = m.id
           WHERE m.title ILIKE %s
             AND (%s = '' OR EXISTS (SELECT 1 FROM movie_tag mt JOIN tag t ON t.id = mt.tag_id
                                     WHERE mt.movie_id = m.id AND t.name = %s))
           ORDER BY m.release_year DESC, m.id""",
            (f"%{literal}%", tag, tag),
        )
        .fetchall()
    )
    tags = (
        db()
        .execute(
            """SELECT t.name FROM tag t
           WHERE EXISTS (SELECT 1 FROM movie_tag mt WHERE mt.tag_id = t.id)
           ORDER BY t.name"""
        )
        .fetchall()
    )
    return render_template("catalogue.html", movies=movies, tags=tags, keyword=keyword, tag=tag)


@app.get("/ranking")
def ranking():
    movies = (
        db()
        .execute(
            """SELECT m.id, m.title, m.release_year, round(s.avg_stars, 2) AS display_stars, s.rating_count
           FROM movie_stats s JOIN movie m ON m.id = s.movie_id
           WHERE s.rating_count > 0
           ORDER BY s.avg_stars DESC, s.rating_count DESC, m.id"""
        )
        .fetchall()
    )
    return render_template("ranking.html", movies=movies)


def existing_movie(movie_id):
    movie = db().execute("SELECT * FROM movie WHERE id = %s", (movie_id,)).fetchone()
    if movie is None:
        abort(404, "电影不存在。")
    return movie


@app.get("/movies/<int:movie_id>")
def movie_detail(movie_id):
    movie = existing_movie(movie_id)
    conn = db()
    directors = conn.execute(
        """SELECT d.name FROM movie_director md JOIN director d ON d.id = md.director_id
           WHERE md.movie_id = %s ORDER BY md.position""",
        (movie_id,),
    ).fetchall()
    tags = conn.execute(
        """SELECT t.name FROM movie_tag mt JOIN tag t ON t.id = mt.tag_id
           WHERE mt.movie_id = %s ORDER BY t.name""",
        (movie_id,),
    ).fetchall()
    stats = conn.execute(
        "SELECT s.*, round(s.avg_stars, 2) AS display_stars FROM movie_stats s WHERE movie_id = %s",
        (movie_id,),
    ).fetchone()
    viewer = g.user["id"] if g.user else None
    reviews = conn.execute(
        """SELECT r.user_id, r.body, r.created_at, r.source_url, u.nickname, s.stars,
                  count(l.user_id) AS likes, bool_or(l.user_id = %s) AS liked
           FROM short_review r JOIN app_user u ON u.id = r.user_id
           LEFT JOIN rating s ON (s.user_id, s.movie_id) = (r.user_id, r.movie_id)
           LEFT JOIN review_like l ON (l.reviewer_id, l.movie_id) = (r.user_id, r.movie_id)
           WHERE r.movie_id = %s
           GROUP BY r.user_id, r.movie_id, u.id, s.stars
           ORDER BY r.created_at DESC, r.user_id""",
        (viewer, movie_id),
    ).fetchall()
    own = mark = None
    if viewer is not None:
        own = conn.execute(
            "SELECT stars, body FROM activity WHERE user_id = %s AND movie_id = %s",
            (viewer, movie_id),
        ).fetchone()
        mark = conn.execute(
            "SELECT status FROM watch_mark WHERE user_id = %s AND movie_id = %s",
            (viewer, movie_id),
        ).fetchone()
    return render_template(
        "movie.html",
        movie=movie,
        directors=directors,
        tags=tags,
        stats=stats,
        reviews=reviews,
        own=own,
        mark=mark,
    )


@app.post("/movies/<int:movie_id>/mark")
@login_required
def set_mark(movie_id):
    existing_movie(movie_id)
    status = request.form.get("status")
    key = (g.user["id"], movie_id)
    if status == "":
        db().execute("DELETE FROM watch_mark WHERE user_id = %s AND movie_id = %s", key)
    elif status in MARKS:
        db().execute(
            """INSERT INTO watch_mark (user_id, movie_id, status) VALUES (%s, %s, %s)
               ON CONFLICT (user_id, movie_id) DO UPDATE SET status = EXCLUDED.status,
                   updated_at = CURRENT_TIMESTAMP""",
            (*key, status),
        )
    else:
        abort(400, "请选择有效的观看状态。")
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@app.post("/movies/<int:movie_id>/rating")
@login_required
def save_rating(movie_id):
    existing_movie(movie_id)
    stars = request.form.get("stars", "").strip()
    if stars not in {"1", "2", "3", "4", "5"}:
        abort(400, "评分须为 1 至 5 星整数。")
    db().execute(
        """INSERT INTO rating (user_id, movie_id, stars) VALUES (%s, %s, %s)
           ON CONFLICT (user_id, movie_id) DO UPDATE SET stars = EXCLUDED.stars""",
        (g.user["id"], movie_id, int(stars)),
    )
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@app.post("/movies/<int:movie_id>/rating/delete")
@login_required
def delete_rating(movie_id):
    result = db().execute(
        "DELETE FROM rating WHERE user_id = %s AND movie_id = %s", (g.user["id"], movie_id)
    )
    if result.rowcount == 0:
        abort(404, "你还没有给这部电影打分。")
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@app.post("/movies/<int:movie_id>/review")
@login_required
def save_review(movie_id):
    existing_movie(movie_id)
    body = request.form.get("body", "").strip()
    if not 1 <= len(body) <= 1000:
        abort(400, "短评须为 1 至 1000 个字符。")
    db().execute(
        """INSERT INTO short_review (user_id, movie_id, body) VALUES (%s, %s, %s)
           ON CONFLICT (user_id, movie_id) DO UPDATE SET body = EXCLUDED.body""",
        (g.user["id"], movie_id, body),
    )
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@app.post("/movies/<int:movie_id>/review/delete")
@login_required
def delete_review(movie_id):
    result = db().execute(
        "DELETE FROM short_review WHERE user_id = %s AND movie_id = %s", (g.user["id"], movie_id)
    )
    if result.rowcount == 0:
        abort(404, "你还没有为这部电影写短评。")
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@app.get("/users/<int:user_id>")
def profile(user_id):
    conn = db()
    person = conn.execute(
        "SELECT id, username, nickname, registered_at FROM app_user WHERE id = %s", (user_id,)
    ).fetchone()
    if person is None:
        abort(404, "用户不存在。")
    posts = conn.execute(
        """SELECT a.*, m.title FROM activity a JOIN movie m ON m.id = a.movie_id
           WHERE user_id = %s ORDER BY published_at DESC, movie_id""",
        (user_id,),
    ).fetchall()
    lists = conn.execute(
        "SELECT id, name, description FROM movie_list WHERE owner_id = %s ORDER BY created_at DESC, id",
        (user_id,),
    ).fetchall()
    own = g.user is not None and g.user["id"] == user_id
    marked = []
    following = False
    if own:
        marked = conn.execute(
            """SELECT m.id, m.title, w.status FROM watch_mark w JOIN movie m ON m.id = w.movie_id
               WHERE w.user_id = %s ORDER BY w.updated_at DESC, m.id""",
            (user_id,),
        ).fetchall()
    elif g.user:
        following = (
            conn.execute(
                "SELECT 1 FROM user_follow WHERE follower_id = %s AND followed_id = %s",
                (g.user["id"], user_id),
            ).fetchone()
            is not None
        )
    return render_template(
        "profile.html",
        person=person,
        posts=posts,
        lists=lists,
        own=own,
        marked=marked,
        following=following,
    )
