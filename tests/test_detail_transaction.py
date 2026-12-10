from unittest.mock import patch

import psycopg
from flask import session

from app import app
from core import db
from tests.support import DatabaseCase


class DetailTransactionTests(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        previous = {key: app.config[key] for key in ("DATABASE", "TESTING")}
        cls.addClassCleanup(app.config.update, previous)
        app.config.update(DATABASE=cls.test_dsn, TESTING=True)
        movie = cls.conn.execute(
            """INSERT INTO movie (douban_id, title, release_year, synopsis, douban_score,
                                  douban_rating_count, source_url, collected_at)
               VALUES ('fixture', '并发测试', 2025, '简介', 8, 1, 'test', now()) RETURNING id"""
        ).fetchone()
        user = cls.conn.execute(
            """INSERT INTO app_user (username, password_hash, nickname)
               VALUES ('reader', 'test', '读者') RETURNING id"""
        ).fetchone()
        assert movie and user
        cls.movie_id, cls.user_id = movie["id"], user["id"]
        cls.detail = f"/movies/{cls.movie_id}"

    def test_detail_uses_one_snapshot_across_concurrent_commit(self):
        writer = self.conn
        params = (self.user_id, self.movie_id)
        writer.execute("INSERT INTO rating (user_id, movie_id, stars) VALUES (%s, %s, 2)", params)
        writer.execute(
            "INSERT INTO short_review (user_id, movie_id, body) VALUES (%s, %s, '初版短评')", params
        )
        client = app.test_client()
        with client.session_transaction() as login:
            login["user_id"] = self.user_id
        execute = psycopg.Connection.execute
        writes = []

        def commit_between_reads(reader, query, *args, **kwargs):
            result = execute(reader, query, *args, **kwargs)
            if "FROM movie_stats" in str(query):
                self.assertNotEqual(reader.info.backend_pid, writer.info.backend_pid)
                with writer.transaction():
                    writer.execute(
                        "UPDATE rating SET stars = 5 WHERE (user_id, movie_id) = (%s, %s)", params
                    )
                    writer.execute(
                        """UPDATE short_review SET body = '新版短评'
                           WHERE (user_id, movie_id) = (%s, %s)""",
                        params,
                    )
                writes.append(True)
            return result

        with patch.object(psycopg.Connection, "execute", commit_between_reads):
            first = client.get(self.detail)
        self.assertEqual(writes, [True])
        second = client.get(self.detail)
        for response, stars, body in [(first, 2, "初版短评"), (second, 5, "新版短评")]:
            self.assertEqual(response.status_code, 200)
            page = response.get_data(as_text=True)
            self.assertIn(f'<strong class="large-score">{stars}.00</strong>', page)
            self.assertRegex(page, rf"读者</a>\s+· {stars} 星")
            self.assertIn(f'<p class="user-text">{body}</p>', page)

    def test_request_transaction_modes(self):
        for path, method, signed_in, expected in [
            (self.detail, "GET", False, ("repeatable read", "on")),
            (self.detail, "GET", True, ("repeatable read", "on")),
            (self.detail, "HEAD", True, ("repeatable read", "on")),
            ("/", "GET", False, ("read committed", "off")),
            (self.detail + "/mark", "POST", True, ("read committed", "off")),
        ]:
            with self.subTest(path=path, method=method, signed_in=signed_in):
                with app.test_request_context(path, method=method, data={"csrf_token": "test"}):
                    session["csrf_token"] = "test"
                    if signed_in:
                        session["user_id"] = self.user_id
                    app.preprocess_request()
                    mode = (
                        db()
                        .execute(
                            """SELECT current_setting('transaction_isolation') AS isolation,
                                  current_setting('transaction_read_only') AS read_only"""
                        )
                        .fetchone()
                    )
                    assert mode
                    self.assertEqual((mode["isolation"], mode["read_only"]), expected)
