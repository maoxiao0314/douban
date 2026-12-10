import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg
from psycopg import sql

from manage import import_file
from tests.support import SAMPLE, DatabaseCase


def movie_snapshot(source_id):
    """两名测试作者各自评价每部测试片，短评编号按作品区分。"""
    url = f"https://example.invalid/movie/{source_id}"
    return {
        "source_id": source_id,
        "source_url": url,
        "title": f"导入测试片 {source_id}",
        "year": 2000,
        "directors": ["测试导演"],
        "tags": ["测试类型"],
        "synopsis": "用来验证整批导入的影片。",
        "source_rating": 7.2,
        "source_rating_count": 100,
        "collected_at": "2026-01-02T08:00:00+08:00",
        "comments": [
            {
                "source_id": f"{source_id}-{stars}",
                "source_url": f"{url}/review/{stars}",
                "author_id": f"test-reader-{stars}",
                "nickname": f"测试读者{stars}",
                "stars": stars,
                "body": f"测试短评{stars}",
                "published_at": "2026-01-01T08:00:00+08:00",
            }
            for stars in (1, 5)
        ],
    }


class PostgreSQLTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.enterContext(self.conn.transaction(force_rollback=True))

    def user(self, name):
        return next(
            self.conn.execute(
                """INSERT INTO app_user (username, password_hash, nickname)
               VALUES (%s, 'test-only-hash', %s) RETURNING id""",
                (name, name),
            )
        )["id"]

    def movie(self, source_id="test"):
        return next(
            self.conn.execute(
                """INSERT INTO movie (douban_id, title, release_year, synopsis, douban_score,
                                  douban_rating_count, source_url, collected_at)
               VALUES (%s, '测试电影', 2000, '事务测试用电影', 9.9,
                       3000, 'https://example.invalid/test', now()) RETURNING id""",
                (source_id,),
            )
        )["id"]

    def assert_rejected(self, statement, params, sqlstate, *, constraint=None):
        with self.assertRaises(psycopg.IntegrityError) as result:
            with self.conn.transaction():
                self.conn.execute(statement, params)
        self.assertEqual(result.exception.sqlstate, sqlstate)
        if constraint is not None:
            self.assertEqual(result.exception.diag.constraint_name, constraint)

    def snapshot(self):
        tables = self.conn.execute(
            """SELECT tablename FROM pg_tables WHERE schemaname = current_schema()
               ORDER BY tablename"""
        )
        result = {}
        for table in tables:
            name = table["tablename"]
            query = sql.SQL("SELECT to_jsonb(t) AS row FROM {} t ORDER BY to_jsonb(t)").format(
                sql.Identifier(name)
            )
            result[name] = [r["row"] for r in self.conn.execute(query)]
        return result

    def import_snapshots(self, *movies, replace_source_reviews=False):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "movies.json"
            path.write_text(json.dumps(movies, ensure_ascii=False), encoding="utf-8")
            return import_file(self.conn, path, replace_source_reviews=replace_source_reviews)

    def test_account_origin_and_source_identity(self):
        insert = """INSERT INTO app_user (username, password_hash, registered_at, douban_user_id, nickname)
                    VALUES (%s, %s, %s, %s, '同名读者')"""
        stamp = datetime(2026, 1, 1, tzinfo=UTC)
        for fields in (
            ("local", "hash", stamp, "source"),  # 两套身份字段同时出现
            (None, None, None, None),  # 两类身份都缺失
            (None, "hash", stamp, None),
            ("local", None, stamp, None),
            ("local", "hash", None, None),
            ("local", None, None, "source"),
            (None, "hash", None, "source"),
            (None, None, stamp, "source"),
        ):
            with self.subTest(fields=fields):
                self.assert_rejected(insert, fields, "23514", constraint="account_origin")
        self.conn.execute(insert, ("local", "hash", stamp, None))
        source = (None, None, None, "source")
        self.conn.execute(insert, source)
        self.assert_rejected(insert, source, "23505")

    def test_movie_source_score_count_and_year(self):
        movie = self.movie()
        update = """UPDATE movie SET release_year = %s, douban_score = %s, douban_rating_count = %s
                    WHERE id = %s"""
        for year, score, count in (
            (999, 8, 0),
            (10000, 8, 0),
            (2000, Decimal("-0.1"), 0),
            (2000, Decimal("10.1"), 0),
            (2000, 8, -1),
        ):
            with self.subTest(year=year, score=score, count=count):
                self.assert_rejected(update, (year, score, count, movie), "23514")
        self.conn.execute(update, (1000, 0, 0, movie))
        self.conn.execute(update, (9999, 10, 1, movie))

    def test_watch_mark_status_and_primary_key(self):
        reader, other_reader = self.user("reader"), self.user("other")
        film, other_film = self.movie(), self.movie("other")
        insert = "INSERT INTO watch_mark (user_id, movie_id, status) VALUES (%s, %s, %s)"
        self.assert_rejected(insert, (reader, film, "finished"), "23514")
        self.assert_rejected(insert, (reader, film, None), "23502")
        self.conn.execute(insert, (reader, film, "wish"))
        self.assert_rejected(insert, (reader, film, "watched"), "23505")
        self.conn.execute(insert, (reader, other_film, "watching"))
        self.conn.execute(insert, (other_reader, film, "watched"))

    def test_short_review_body_source_pair_and_keys(self):
        reader, film = self.user("reader"), self.movie()
        insert = """INSERT INTO short_review (user_id, movie_id, body, douban_comment_id, source_url)
                    VALUES (%s, %s, %s, %s, %s)"""
        for body in ("", " \t\n", "字" * 1001):
            with self.subTest(length=len(body)):
                self.assert_rejected(insert, (reader, film, body, None, None), "23514")
        self.assert_rejected(insert, (reader, film, None, None, None), "23502")
        self.conn.execute(insert, (reader, film, "字" * 1000, None, None))
        self.assert_rejected(insert, (reader, film, "再次发表", None, None), "23505")

        author = next(
            self.conn.execute(
                """INSERT INTO app_user (douban_user_id, nickname, registered_at)
                   VALUES ('source', '来源作者', NULL) RETURNING id"""
            )
        )["id"]
        url = "https://example.invalid/review/1"
        for source_id, link in (("review-1", None), (None, url), (" ", url), ("review-1", " ")):
            with self.subTest(source_id=source_id, link=link):
                self.assert_rejected(insert, (author, film, "评", source_id, link), "23514")
        self.conn.execute(insert, (author, film, "评", "review-1", url))
        self.assert_rejected(insert, (author, self.movie("other"), "评", "review-1", url), "23505")

    def test_movie_director_and_tag_associations(self):
        film, other_film = self.movie(), self.movie("other")
        director = "INSERT INTO director (name) VALUES (%s) RETURNING id"
        first = next(self.conn.execute(director, ("导演甲",)))["id"]
        second = next(self.conn.execute(director, ("导演乙",)))["id"]
        credit = "INSERT INTO movie_director (movie_id, director_id, position) VALUES (%s, %s, %s)"
        self.conn.execute(credit, (film, first, 1))
        self.assert_rejected(credit, (film, first, 2), "23505")  # 同片同导演，位置不同
        self.assert_rejected(credit, (film, second, 1), "23505")  # 同片同位置，导演不同
        self.assert_rejected(credit, (film, second, 0), "23514")
        self.assert_rejected(credit, (film, -1, 2), "23503")
        self.assert_rejected(credit, (-1, first, 1), "23503")
        self.conn.execute(credit, (film, second, 2))
        self.conn.execute(credit, (other_film, first, 1))

        tag = next(self.conn.execute("INSERT INTO tag (name) VALUES ('剧情') RETURNING id"))["id"]
        link = "INSERT INTO movie_tag (movie_id, tag_id) VALUES (%s, %s)"
        self.conn.execute(link, (film, tag))
        self.assert_rejected(link, (film, tag), "23505")
        self.assert_rejected(link, (film, None), "23502")
        self.assert_rejected(link, (film, -1), "23503")
        self.assert_rejected(link, (-1, tag), "23503")
        self.conn.execute(link, (other_film, tag))

    def test_list_item_keys_and_delete_cascade_scope(self):
        owner, other_owner = self.user("owner"), self.user("other")
        create = "INSERT INTO movie_list (owner_id, name) VALUES (%s, %s) RETURNING id"
        target = next(self.conn.execute(create, (owner, "待删片单")))["id"]
        kept = next(self.conn.execute(create, (other_owner, "保留片单")))["id"]
        shared, target_only, kept_only = self.movie(), self.movie("target"), self.movie("kept")
        item = "INSERT INTO list_item (list_id, movie_id, note) VALUES (%s, %s, %s)"
        self.conn.execute(item, (target, shared, "甲的推荐语"))
        self.assert_rejected(item, (target, shared, "重复条目"), "23505")
        self.assert_rejected(item, (target, -1, ""), "23503")
        self.assert_rejected(item, (-1, shared, ""), "23503")
        self.conn.execute(item, (target, target_only, "仅在待删片单"))
        self.conn.execute(item, (kept, shared, "乙的推荐语"))
        self.conn.execute(item, (kept, kept_only, "仅在保留片单"))
        self.conn.execute(
            "INSERT INTO rating (user_id, movie_id, stars) VALUES (%s, %s, 4)",
            (other_owner, shared),
        )
        self.conn.execute(
            "INSERT INTO user_follow (follower_id, followed_id) VALUES (%s, %s)",
            (other_owner, owner),
        )

        expected = self.snapshot()
        self.conn.execute("DELETE FROM movie_list WHERE id = %s", (target,))
        expected["movie_list"] = [row for row in expected["movie_list"] if row["id"] != target]
        expected["list_item"] = [row for row in expected["list_item"] if row["list_id"] != target]
        self.assertEqual(self.snapshot(), expected)

    def test_rating_range_unique_username_and_foreign_key(self):
        user = self.user("alice")
        movie = self.movie()
        insert = "INSERT INTO rating (user_id, movie_id, stars) VALUES (%s, %s, %s)"
        for stars in (0, 6):
            with self.subTest(stars=stars):
                self.assert_rejected(insert, (user, movie, stars), "23514")
        self.assert_rejected(insert, (user, movie, None), "23502")
        self.assert_rejected(insert, (user, -1, 4), "23503")
        self.conn.execute(insert, (user, movie, 3))
        self.assert_rejected(insert, (user, movie, 5), "23505")
        self.assert_rejected(
            "INSERT INTO app_user(username, password_hash, nickname) VALUES (%s, 'hash', '甲')",
            ("alice",),
            "23505",
        )
        # SQL 数值先按目标列类型赋值，再检查星级范围。
        stored = self.conn.execute(
            "INSERT INTO rating (user_id, movie_id, stars) VALUES (%s, %s, 2.5) RETURNING stars",
            (self.user("numeric"), movie),
        ).fetchone()
        self.assertEqual(stored, {"stars": 3})

    def test_review_likes_and_follows_constraints(self):
        alice = self.user("alice")
        bob = self.user("bob")
        movie = self.movie()
        like = "INSERT INTO review_like(user_id, reviewer_id, movie_id) VALUES (%s, %s, %s)"
        follow = "INSERT INTO user_follow(follower_id, followed_id) VALUES (%s, %s)"
        self.assert_rejected(like, (alice, bob, movie), "23503")
        self.conn.execute(
            "INSERT INTO short_review(user_id, movie_id, body) VALUES (%s, %s, '短评')",
            (bob, movie),
        )
        self.conn.execute(like, (alice, bob, movie))
        self.assert_rejected(like, (alice, bob, movie), "23505")
        self.assert_rejected(like, (bob, bob, movie), "23514")
        self.assert_rejected(follow, (alice, -1), "23503")
        self.conn.execute(follow, (alice, bob))
        self.assert_rejected(follow, (alice, bob), "23505")
        self.assert_rejected(follow, (alice, alice), "23514")
        self.conn.execute(
            "DELETE FROM short_review WHERE user_id = %s AND movie_id = %s", (bob, movie)
        )
        self.assertEqual(next(self.conn.execute("SELECT count(*) FROM review_like"))["count"], 0)

    def test_statistics_for_empty_insert_update_delete(self):
        movie = self.movie()

        def assert_stats(average, distribution):
            row = next(self.conn.execute("SELECT * FROM movie_stats WHERE movie_id = %s", (movie,)))
            self.assertEqual(row["avg_stars"], average)
            self.assertEqual(row["rating_count"], sum(distribution))
            self.assertEqual([row[f"star_{n}"] for n in range(1, 6)], distribution)

        assert_stats(None, [0, 0, 0, 0, 0])
        users = [self.user(f"reader{n}") for n in range(1, 6)]
        for n, user in enumerate(users, 1):
            self.conn.execute(
                "INSERT INTO rating(user_id, movie_id, stars) VALUES (%s, %s, %s)", (user, movie, n)
            )
        assert_stats(Decimal("3"), [1, 1, 1, 1, 1])
        self.conn.execute(
            "UPDATE rating SET stars = 5 WHERE user_id = %s AND movie_id = %s", (users[0], movie)
        )
        assert_stats(Decimal("3.8"), [0, 1, 1, 1, 2])
        self.conn.execute(
            "DELETE FROM rating WHERE user_id = %s AND movie_id = %s", (users[0], movie)
        )
        assert_stats(Decimal("3.5"), [0, 1, 1, 1, 1])
        self.conn.execute("DELETE FROM rating WHERE movie_id = %s", (movie,))
        assert_stats(None, [0, 0, 0, 0, 0])

    def test_import_matches_every_source_field(self):
        movies = json.loads(SAMPLE.read_text(encoding="utf-8"))
        comments = [c for film in movies for c in film["comments"]]
        nicknames = {c["author_id"]: c["nickname"] for c in comments}
        self.assertEqual(import_file(self.conn, SAMPLE), (len(movies), len(comments), 0))
        self.assertEqual(
            next(self.conn.execute("SELECT count(*) FROM movie"))["count"], len(movies)
        )
        self.assertEqual(
            self.conn.execute(
                """SELECT (SELECT count(*) FROM app_user) AS authors,
                          (SELECT count(*) FROM rating) AS ratings,
                          (SELECT count(*) FROM short_review) AS reviews"""
            ).fetchone(),
            {"authors": len(nicknames), "ratings": len(comments), "reviews": len(comments)},
        )
        self.assertTrue(any(len(x["directors"]) > 1 for x in movies))
        for source in movies:
            with self.subTest(title=source["title"]):
                row = next(
                    self.conn.execute(
                        "SELECT * FROM movie WHERE douban_id = %s", (source["source_id"],)
                    )
                )
                expected = {
                    "title": source["title"],
                    "release_year": source["year"],
                    "synopsis": source["synopsis"],
                    "douban_score": Decimal(str(source["source_rating"])),
                    "douban_rating_count": source["source_rating_count"],
                    "source_url": source["source_url"],
                    "collected_at": datetime.fromisoformat(source["collected_at"]),
                }
                self.assertEqual({key: row[key] for key in expected}, expected)
                movie = row["id"]
                directors = self.conn.execute(
                    """SELECT d.name FROM movie_director md JOIN director d ON d.id = md.director_id
                       WHERE md.movie_id = %s ORDER BY md.position""",
                    (movie,),
                )
                self.assertEqual([d["name"] for d in directors], source["directors"])
                tags = self.conn.execute(
                    """SELECT t.name FROM movie_tag mt JOIN tag t ON t.id = mt.tag_id
                       WHERE mt.movie_id = %s""",
                    (movie,),
                )
                self.assertCountEqual([t["name"] for t in tags], source["tags"])
                reviews = self.conn.execute(
                    """SELECT s.douban_comment_id, s.source_url, s.body, s.created_at,
                              r.stars, r.created_at AS rated_at, u.douban_user_id, u.nickname,
                              u.username, u.password_hash, u.registered_at
                       FROM short_review s JOIN rating r USING (user_id, movie_id)
                       JOIN app_user u ON u.id = s.user_id WHERE s.movie_id = %s""",
                    (movie,),
                )
                by_source_id = {r["douban_comment_id"]: r for r in reviews}
                self.assertEqual(set(by_source_id), {c["source_id"] for c in source["comments"]})
                for comment in source["comments"]:
                    review = by_source_id[comment["source_id"]]
                    posted = datetime.fromisoformat(comment["published_at"])
                    expected_review = {
                        "douban_comment_id": comment["source_id"],
                        "source_url": comment["source_url"],
                        "body": comment["body"],
                        "created_at": posted,
                        "stars": comment["stars"],
                        "rated_at": posted,
                        "douban_user_id": comment["author_id"],
                        "nickname": nicknames[comment["author_id"]],
                        "username": None,
                        "password_hash": None,
                        "registered_at": None,
                    }
                    self.assertEqual(review, expected_review)

    def test_import_skips_whole_older_and_equal_snapshots(self):
        original, other = movie_snapshot("test-a"), movie_snapshot("test-b")
        comment = original["comments"][0]
        later = (datetime.fromisoformat(original["collected_at"]) + timedelta(days=1)).isoformat()
        newest = dict(
            original,
            collected_at=later,
            title="更新片名",
            source_rating=8.3,
            directors=["新导演甲", "新导演乙"],
            tags=["新类型"],
            comments=[dict(comment, stars=2, body="更新短评", nickname="更新昵称")],
        )
        self.import_snapshots(original)
        self.import_snapshots(newest)
        current = self.snapshot()
        movie = current["movie"][0]
        self.assertEqual((movie["title"], movie["douban_score"]), ("更新片名", 8.3))
        self.assertEqual(
            {r["douban_comment_id"] for r in current["short_review"]},
            {c["source_id"] for c in original["comments"]},
        )
        directors = self.conn.execute(
            "SELECT d.name FROM movie_director md JOIN director d ON d.id = md.director_id "
            "ORDER BY md.position"
        )
        self.assertEqual([d["name"] for d in directors], newest["directors"])
        tags = self.conn.execute("SELECT name FROM movie_tag mt JOIN tag t ON t.id = mt.tag_id")
        self.assertEqual([t["name"] for t in tags], newest["tags"])
        updated = next(
            self.conn.execute(
                """SELECT stars, body, nickname FROM rating JOIN short_review USING (user_id, movie_id)
               JOIN app_user ON id = user_id WHERE douban_user_id = %s""",
                (comment["author_id"],),
            )
        )
        self.assertEqual(updated, {"stars": 2, "body": "更新短评", "nickname": "更新昵称"})

        stale = dict(
            original,
            directors=["旧导演"],
            tags=["旧类型"],
            comments=[comment, dict(comment, source_id="old-comment", author_id="old-author")],
        )
        same_in_utc = datetime.fromisoformat(later).astimezone(UTC).isoformat()
        for timestamp in (original["collected_at"], same_in_utc):
            with self.subTest(timestamp=timestamp):
                counts = self.import_snapshots(dict(stale, collected_at=timestamp))
                self.assertEqual(self.snapshot(), current)
                self.assertEqual(counts, (0, 0, 1))

        self.assertEqual(self.import_snapshots(stale, other), (1, len(other["comments"]), 1))
        self.assertEqual(next(self.conn.execute("SELECT count(*) FROM movie"))["count"], 2)

    def test_reimport_preserves_local_users_ratings_lists_likes_and_follow(self):
        first, second = movie_snapshot("test-a"), movie_snapshot("test-b")
        self.import_snapshots(first, second)
        self.assertEqual(next(self.conn.execute("SELECT count(*) FROM app_user"))["count"], 2)
        user = self.user("local")
        review = next(
            self.conn.execute(
                "SELECT user_id, movie_id FROM short_review WHERE douban_comment_id = %s",
                (first["comments"][0]["source_id"],),
            )
        )
        movie, author = review["movie_id"], review["user_id"]
        self.conn.execute(
            "INSERT INTO rating(user_id, movie_id, stars) VALUES (%s, %s, 1)", (user, movie)
        )
        self.conn.execute(
            "INSERT INTO short_review(user_id, movie_id, body) VALUES (%s, %s, '本地短评')",
            (user, movie),
        )
        self.conn.execute(
            "INSERT INTO watch_mark(user_id, movie_id, status) VALUES (%s, %s, 'wish')",
            (user, movie),
        )
        self.conn.execute(
            "INSERT INTO review_like(user_id, reviewer_id, movie_id) VALUES (%s, %s, %s)",
            (user, author, movie),
        )
        self.conn.execute(
            "INSERT INTO user_follow(follower_id, followed_id) VALUES (%s, %s)", (user, author)
        )
        listing = next(
            self.conn.execute(
                "INSERT INTO movie_list(owner_id, name) VALUES (%s, '收藏') RETURNING id", (user,)
            )
        )
        self.conn.execute(
            "INSERT INTO list_item(list_id, movie_id, note) VALUES (%s, %s, '推荐语')",
            (listing["id"], movie),
        )
        before = self.snapshot()
        self.assertEqual(self.import_snapshots(first, second), (0, 0, 2))
        self.assertEqual(self.snapshot(), before)

        newer = dict(first, collected_at="2026-01-03T08:00:00+08:00")
        self.assertEqual(self.import_snapshots(newer), (1, len(newer["comments"]), 0))
        after = self.snapshot()
        old_movie = next(m for m in before["movie"] if m["id"] == movie)
        new_movie = next(m for m in after["movie"] if m["id"] == movie)
        self.assertEqual(
            datetime.fromisoformat(new_movie["collected_at"]),
            datetime.fromisoformat(newer["collected_at"]),
        )
        old_movie["collected_at"] = new_movie["collected_at"]
        self.assertEqual(after, before)

    def test_failed_second_movie_rolls_back_entire_import(self):
        first, second = movie_snapshot("test-a"), movie_snapshot("test-b")
        self.conn.execute(
            sql.SQL("ALTER TABLE movie ADD CHECK (douban_id <> {})").format(
                sql.Literal(second["source_id"])
            )
        )
        before = self.snapshot()
        with self.assertRaises(psycopg.errors.CheckViolation):
            self.import_snapshots(first, second)
        self.assertEqual(self.snapshot(), before)

    def test_replace_removes_only_missing_source_evaluations_on_newer_movies(self):
        first, other = movie_snapshot("test-a"), movie_snapshot("test-b")
        self.import_snapshots(first, other)
        removed, kept = first["comments"]
        old = next(
            self.conn.execute(
                "SELECT user_id, movie_id FROM short_review WHERE douban_comment_id = %s",
                (removed["source_id"],),
            )
        )
        user = self.user("local")
        self.conn.execute(
            "INSERT INTO user_follow(follower_id, followed_id) VALUES (%s, %s)",
            (user, old["user_id"]),
        )
        self.conn.execute(
            "INSERT INTO short_review(user_id, movie_id, body) VALUES (%s, %s, '本地短评')",
            (user, old["movie_id"]),
        )
        self.conn.execute(
            "INSERT INTO rating(user_id, movie_id, stars) VALUES (%s, %s, 3)",
            (user, old["movie_id"]),
        )
        before = self.snapshot()
        newest = dict(first, comments=[kept], collected_at="2026-01-04T00:00:00Z")
        self.assertEqual(self.import_snapshots(newest, replace_source_reviews=True), (1, 1, 0))
        current = self.snapshot()
        for table in current:
            if table in ("short_review", "rating"):
                expected = [
                    row
                    for row in before[table]
                    if (row["user_id"], row["movie_id"]) != (old["user_id"], old["movie_id"])
                ]
                self.assertEqual(current[table], expected)
            elif table != "movie":
                self.assertEqual(current[table], before[table])
        self.assertEqual(
            self.import_snapshots(
                first, dict(newest, comments=[removed]), replace_source_reviews=True
            ),
            (0, 0, 2),
        )
        self.assertEqual(self.snapshot(), current)

    def test_replace_rolls_back_before_removing_or_reassigning_liked_review(self):
        original = movie_snapshot("test-b")
        self.import_snapshots(original)
        liked, kept = original["comments"]
        self.conn.execute(
            """INSERT INTO review_like(user_id, reviewer_id, movie_id)
               SELECT %s, user_id, movie_id FROM short_review WHERE douban_comment_id = %s""",
            (self.user("local"), liked["source_id"]),
        )
        before = self.snapshot()
        for comments in ([kept], [dict(liked, source_id="replacement"), kept]):
            newer = dict(original, comments=comments, collected_at="2026-01-04T00:00:00Z")
            with self.subTest(comments=comments):
                with self.assertRaisesRegex(ValueError, f"{liked['source_id']}.*点赞"):
                    self.import_snapshots(
                        movie_snapshot("test-a"), newer, replace_source_reviews=True
                    )
                self.assertEqual(self.snapshot(), before)
        newer = dict(
            original,
            comments=[dict(liked, body="来源更新了内容")],
            collected_at="2026-01-04T00:00:00Z",
        )
        self.assertEqual(self.import_snapshots(newer, replace_source_reviews=True), (1, 1, 0))
        current = self.snapshot()
        self.assertEqual(current["review_like"], before["review_like"])
        self.assertEqual([r["body"] for r in current["short_review"]], ["来源更新了内容"])

    def test_invalid_movie_lists_preserve_existing_import(self):
        first, second = movie_snapshot("test-a"), movie_snapshot("test-b")
        self.import_snapshots(first, second)
        before = self.snapshot()
        later = "2026-01-03T08:00:00+08:00"
        first = dict(first, title="本次未能提交的片名", collected_at=later)
        second = dict(second, collected_at=later)
        for field in ("directors", "tags", "comments"):
            for bad_value in ([], "错误类型"):
                with self.subTest(field=field, bad_value=bad_value):
                    with self.assertRaisesRegex(ValueError, f"{second['source_id']}.*{field}"):
                        self.import_snapshots(first, {**second, field: bad_value})
                    self.assertEqual(self.snapshot(), before)
