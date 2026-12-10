from flask import Blueprint, abort, g, redirect, render_template, request, url_for
from psycopg.errors import ForeignKeyViolation

from core import db, login_required

bp = Blueprint("community", __name__)


def owned_list(list_id):
    row = (
        db()
        .execute("SELECT owner_id FROM movie_list WHERE id = %s FOR UPDATE", (list_id,))
        .fetchone()
    )
    if row is None:
        abort(404, description="片单不存在")
    if row["owner_id"] != g.user["id"]:
        abort(403, description="只有创建者可以修改片单")


def insert_once(query, params, missing, duplicate):
    # 外键和唯一键负责处理其他请求同时删除目标或重复添加的情况。
    try:
        result = db().execute(query, params)
    except ForeignKeyViolation:
        abort(404, description=missing)
    if result.rowcount == 0:
        abort(409, description=duplicate)


@bp.get("/lists")
def lists():
    conn = db()
    rows = conn.execute("""
        SELECT l.id, l.name, l.description, l.created_at, l.owner_id, u.nickname,
               count(i.movie_id) AS movie_count
        FROM movie_list l JOIN app_user u ON u.id = l.owner_id
        LEFT JOIN list_item i ON i.list_id = l.id
        GROUP BY l.id, u.id
        ORDER BY l.created_at DESC, l.id DESC
    """).fetchall()
    return render_template("lists.html", lists=rows)


@bp.post("/lists")
@login_required
def create_list():
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    if not 1 <= len(name) <= 100 or len(description) > 1000:
        abort(400, description="片单名称须为 1 至 100 字，简介最多 1000 字")
    row = next(
        db().execute(
            "INSERT INTO movie_list (owner_id, name, description) VALUES (%s, %s, %s) RETURNING id",
            (g.user["id"], name, description),
        )
    )
    return redirect(url_for(".list_detail", list_id=row["id"]), code=303)


@bp.get("/lists/<int:list_id>")
def list_detail(list_id):
    conn = db()
    movie_list = conn.execute(
        """
        SELECT l.id, l.owner_id, l.name, l.description, l.created_at, u.nickname
        FROM movie_list l JOIN app_user u ON u.id = l.owner_id WHERE l.id = %s
        """,
        (list_id,),
    ).fetchone()
    if movie_list is None:
        abort(404, description="片单不存在")
    items = conn.execute(
        """
        SELECT m.id, m.title, m.release_year, i.note
        FROM list_item i JOIN movie m ON m.id = i.movie_id
        WHERE i.list_id = %s ORDER BY i.added_at, m.id
        """,
        (list_id,),
    ).fetchall()
    is_owner = g.user is not None and g.user["id"] == movie_list["owner_id"]
    choices = []
    if is_owner:
        choices = conn.execute(
            """
            SELECT m.id, m.title, m.release_year FROM movie m
            WHERE NOT EXISTS (
                SELECT 1 FROM list_item i WHERE i.list_id = %s AND i.movie_id = m.id
            ) ORDER BY m.title, m.id
            """,
            (list_id,),
        ).fetchall()
    return render_template(
        "list.html",
        movie_list=movie_list,
        items=items,
        is_owner=is_owner,
        choices=choices,
    )


@bp.post("/lists/<int:list_id>/items")
@login_required
def add_item(list_id):
    owned_list(list_id)
    movie_id = request.form.get("movie_id", type=int)
    note = request.form.get("note", "").strip()
    if movie_id is None or not 1 <= movie_id <= 2**63 - 1:
        abort(400, description="请选择有效的电影")
    if len(note) > 1000:
        abort(400, description="推荐语最多 1000 字")
    insert_once(
        """
        INSERT INTO list_item (list_id, movie_id, note) VALUES (%s, %s, %s)
        ON CONFLICT (list_id, movie_id) DO NOTHING
        """,
        (list_id, movie_id, note),
        "电影不存在",
        "这部电影已在片单中",
    )
    return redirect(url_for(".list_detail", list_id=list_id), code=303)


@bp.post("/lists/<int:list_id>/items/<int:movie_id>/remove")
@login_required
def remove_item(list_id, movie_id):
    owned_list(list_id)
    result = db().execute(
        "DELETE FROM list_item WHERE list_id = %s AND movie_id = %s",
        (list_id, movie_id),
    )
    if result.rowcount == 0:
        abort(404, description="片单中没有这部电影")
    return redirect(url_for(".list_detail", list_id=list_id), code=303)


@bp.post("/lists/<int:list_id>/delete")
@login_required
def delete_list(list_id):
    owned_list(list_id)
    db().execute("DELETE FROM movie_list WHERE id = %s", (list_id,))
    return redirect(url_for(".lists"), code=303)


@bp.post("/movies/<int:movie_id>/reviews/<int:reviewer_id>/like")
@login_required
def like(movie_id, reviewer_id):
    if g.user["id"] == reviewer_id:
        abort(400, description="不能给自己的短评点赞")
    if movie_id > 2**63 - 1 or reviewer_id > 2**63 - 1:
        abort(404, description="短评不存在")
    insert_once(
        """
        INSERT INTO review_like (user_id, reviewer_id, movie_id) VALUES (%s, %s, %s)
        ON CONFLICT (user_id, reviewer_id, movie_id) DO NOTHING
        """,
        (g.user["id"], reviewer_id, movie_id),
        "短评不存在",
        "已经给这条短评点过赞",
    )
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@bp.post("/movies/<int:movie_id>/reviews/<int:reviewer_id>/unlike")
@login_required
def unlike(movie_id, reviewer_id):
    result = db().execute(
        """
        DELETE FROM review_like WHERE user_id = %s AND reviewer_id = %s AND movie_id = %s
        """,
        (g.user["id"], reviewer_id, movie_id),
    )
    if result.rowcount == 0:
        abort(404, description="没有这条点赞记录")
    return redirect(url_for("movie_detail", movie_id=movie_id), code=303)


@bp.post("/users/<int:user_id>/follow")
@login_required
def follow(user_id):
    if user_id == g.user["id"]:
        abort(400, description="不能关注自己")
    if user_id > 2**63 - 1:
        abort(404, description="用户不存在")
    insert_once(
        """
        INSERT INTO user_follow (follower_id, followed_id) VALUES (%s, %s)
        ON CONFLICT (follower_id, followed_id) DO NOTHING
        """,
        (g.user["id"], user_id),
        "用户不存在",
        "已经关注了这位用户",
    )
    return redirect(url_for("profile", user_id=user_id), code=303)


@bp.post("/users/<int:user_id>/unfollow")
@login_required
def unfollow(user_id):
    result = db().execute(
        """
        DELETE FROM user_follow WHERE follower_id = %s AND followed_id = %s
        """,
        (g.user["id"], user_id),
    )
    if result.rowcount == 0:
        abort(404, description="没有这条关注记录")
    return redirect(url_for("profile", user_id=user_id), code=303)


@bp.get("/social")
@login_required
def social():
    conn = db()
    params = (g.user["id"],)
    following = conn.execute(
        """
        SELECT u.id, u.nickname FROM user_follow f JOIN app_user u ON u.id = f.followed_id
        WHERE f.follower_id = %s ORDER BY f.created_at DESC, u.id
        """,
        params,
    ).fetchall()
    followers = conn.execute(
        """
        SELECT u.id, u.nickname FROM user_follow f JOIN app_user u ON u.id = f.follower_id
        WHERE f.followed_id = %s ORDER BY f.created_at DESC, u.id
        """,
        params,
    ).fetchall()
    people = conn.execute(
        """
        SELECT id, nickname FROM app_user u WHERE u.username IS NOT NULL AND u.id <> %s
        AND NOT EXISTS (
            SELECT 1 FROM user_follow f WHERE f.follower_id = %s AND f.followed_id = u.id
        ) ORDER BY u.nickname, u.id
        """,
        (g.user["id"], g.user["id"]),
    ).fetchall()
    feed = conn.execute(
        """
        SELECT a.*, u.nickname, m.title FROM user_follow f
        JOIN activity a ON a.user_id = f.followed_id
        JOIN app_user u ON u.id = a.user_id JOIN movie m ON m.id = a.movie_id
        WHERE f.follower_id = %s
        ORDER BY a.published_at DESC, a.user_id, a.movie_id LIMIT 50
        """,
        params,
    ).fetchall()
    return render_template(
        "social.html",
        following=following,
        followers=followers,
        people=people,
        feed=feed,
    )
