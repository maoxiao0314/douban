"""为新豆瓣建库、建立表结构、导入豆瓣样本。"""

import argparse
import json
from pathlib import Path
from typing import LiteralString, cast

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import DictRow, dict_row

from core import database_dsn

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "data" / "movies.json"


def initialize_schema(conn: psycopg.Connection[DictRow]):
    # 固定的项目 DDL 文件，所有用户提供的数据另行绑定为参数。
    ddl = cast(LiteralString, (ROOT / "schema.sql").read_text(encoding="utf-8"))
    conn.execute(ddl)


def prune_source_reviews(conn: psycopg.Connection[DictRow], movie_id: int, movie):
    comments = movie["comments"]
    by_author = {c["author_id"]: c["source_id"] for c in comments}
    if len(by_author) != len(comments) or len(set(by_author.values())) != len(comments):
        raise ValueError(f"豆瓣条目 {movie['source_id']} 的来源作者或短评编号重复")

    # 先锁住旧短评，再用单独的语句读点赞，看到加锁前已经提交的并发点赞。
    replaced = conn.execute(
        """SELECT s.user_id FROM short_review s JOIN app_user u ON u.id = s.user_id
           WHERE s.movie_id = %s AND u.douban_user_id IS NOT NULL
             AND NOT EXISTS (
                 SELECT 1 FROM unnest(%s::text[], %s::text[]) AS incoming(author, comment)
                 WHERE incoming.author = u.douban_user_id AND incoming.comment = s.douban_comment_id
             ) FOR UPDATE OF s""",
        (movie_id, list(by_author), list(by_author.values())),
    ).fetchall()
    if replaced:
        owners = [r["user_id"] for r in replaced]
        liked = conn.execute(
            """SELECT s.douban_comment_id FROM review_like l
               JOIN short_review s ON (s.user_id, s.movie_id) = (l.reviewer_id, l.movie_id)
               WHERE l.movie_id = %s AND l.reviewer_id = ANY(%s) LIMIT 1""",
            (movie_id, owners),
        ).fetchone()
        if liked:
            raise ValueError(
                f"豆瓣条目 {movie['source_id']} 的旧短评 {liked['douban_comment_id']} 已有点赞，"
                "整批导入已取消"
            )
        conn.execute(
            "DELETE FROM short_review WHERE movie_id = %s AND user_id = ANY(%s)",
            (movie_id, owners),
        )
    conn.execute(
        """DELETE FROM rating r USING app_user u WHERE u.id = r.user_id AND r.movie_id = %s
           AND u.douban_user_id IS NOT NULL AND NOT (u.douban_user_id = ANY(%s::text[]))""",
        (movie_id, list(by_author)),
    )


def import_movie(conn: psycopg.Connection[DictRow], movie, *, replace_source_reviews=False):
    row = conn.execute(
        """INSERT INTO movie
               (douban_id, title, release_year, synopsis, douban_score, douban_rating_count,
                source_url, collected_at)
           VALUES (%(source_id)s, %(title)s, %(year)s, %(synopsis)s, %(source_rating)s,
                   %(source_rating_count)s, %(source_url)s, %(collected_at)s)
           ON CONFLICT (douban_id) DO UPDATE SET title = EXCLUDED.title,
               release_year = EXCLUDED.release_year, synopsis = EXCLUDED.synopsis,
               douban_score = EXCLUDED.douban_score, douban_rating_count = EXCLUDED.douban_rating_count,
               source_url = EXCLUDED.source_url, collected_at = EXCLUDED.collected_at
           WHERE movie.collected_at < EXCLUDED.collected_at
           RETURNING id""",
        movie,
    ).fetchone()
    if row is None:
        return False
    for field in ("directors", "tags", "comments"):
        values = movie.get(field)
        if not isinstance(values, list) or not values:
            raise ValueError(f"豆瓣条目 {movie['source_id']} 的 {field} 必须是非空列表")
    movie_id = row["id"]
    if replace_source_reviews:
        prune_source_reviews(conn, movie_id, movie)

    # 以本次条目列出的导演（含署名顺序）和类型为准。
    conn.execute("DELETE FROM movie_director WHERE movie_id = %s", (movie_id,))
    for position, name in enumerate(movie["directors"], 1):
        director = next(
            conn.execute(
                """INSERT INTO director (name) VALUES (%s)
               ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""",
                (name,),
            )
        )
        conn.execute(
            "INSERT INTO movie_director (movie_id, director_id, position) VALUES (%s, %s, %s)",
            (movie_id, director["id"], position),
        )
    conn.execute("DELETE FROM movie_tag WHERE movie_id = %s", (movie_id,))
    for name in movie["tags"]:
        tag = next(
            conn.execute(
                """INSERT INTO tag (name) VALUES (%s)
               ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING id""",
                (name,),
            )
        )
        conn.execute(
            "INSERT INTO movie_tag (movie_id, tag_id) VALUES (%s, %s)", (movie_id, tag["id"])
        )

    for comment in movie["comments"]:
        author = next(
            conn.execute(
                """INSERT INTO app_user (douban_user_id, nickname, registered_at) VALUES (%s, %s, NULL)
               ON CONFLICT (douban_user_id) DO UPDATE SET nickname = EXCLUDED.nickname RETURNING id""",
                (comment["author_id"], comment["nickname"]),
            )
        )
        owner = (author["id"], movie_id)
        conn.execute(
            """INSERT INTO rating (user_id, movie_id, stars, created_at) VALUES (%s, %s, %s, %s)
               ON CONFLICT (user_id, movie_id) DO UPDATE SET
                   stars = EXCLUDED.stars, created_at = EXCLUDED.created_at""",
            (*owner, comment["stars"], comment["published_at"]),
        )
        conn.execute(
            """INSERT INTO short_review (user_id, movie_id, body, created_at, douban_comment_id, source_url)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (user_id, movie_id) DO UPDATE SET body = EXCLUDED.body,
                   created_at = EXCLUDED.created_at, douban_comment_id = EXCLUDED.douban_comment_id,
                   source_url = EXCLUDED.source_url""",
            (
                *owner,
                comment["body"],
                comment["published_at"],
                comment["source_id"],
                comment["source_url"],
            ),
        )
    return True


def import_file(conn: psycopg.Connection[DictRow], path: Path, *, replace_source_reviews=False):
    movies = json.loads(Path(path).read_text(encoding="utf-8"))
    applied = comments = 0
    with conn.transaction():
        for movie in movies:
            if import_movie(conn, movie, replace_source_reviews=replace_source_reviews):
                applied += 1
                comments += len(movie["comments"])
    return applied, comments, len(movies) - applied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("create-db", help="创建作业专用数据库")
    commands.add_parser("init", help="在新库中执行 schema.sql")
    loader = commands.add_parser("import-data", help="导入清洗后的电影和短评，可重复执行")
    loader.add_argument("file", type=Path, nargs="?", default=SAMPLE)
    loader.add_argument(
        "--replace-source-reviews",
        action="store_true",
        help="对更新的电影仅保留本次来源评价；替换涉及已获赞旧短评时整批回滚",
    )
    args = parser.parse_args()
    dsn = database_dsn()
    if args.action == "create-db":
        name = conninfo_to_dict(dsn).get("dbname")
        if not isinstance(name, str) or not name:
            parser.error("请在连接配置中指定要创建的数据库名称。")
        with psycopg.connect(dsn, dbname="postgres", autocommit=True) as conn:
            if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                print(f"数据库已存在：{name}")
            else:
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                print(f"已创建数据库：{name}")
    else:
        with psycopg.Connection[DictRow].connect(
            dsn, autocommit=True, row_factory=dict_row
        ) as conn:
            if args.action == "init":
                initialize_schema(conn)
                print(f"已在 {conn.info.dbname} 建立表、约束、索引和视图")
            else:
                movies, comments, skipped = import_file(
                    conn, args.file, replace_source_reviews=args.replace_source_reviews
                )
                print(f"{conn.info.dbname} 已导入 {movies} 部电影、{comments} 条样本短评及其星级")
                if skipped:
                    print(f"已跳过 {skipped} 部电影的旧快照或同一时刻的快照")


if __name__ == "__main__":
    main()
