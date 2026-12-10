"""通过真实表单、独立 Cookie 会话与 PostgreSQL 核对用户能看到的结果。"""

import json
import re
from decimal import ROUND_HALF_UP, Decimal
from html import unescape

from app import app
from manage import import_file
from tests.support import SAMPLE, DatabaseCase


class WebDatabaseCase(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        old_config = {key: app.config[key] for key in ("DATABASE", "TESTING")}
        cls.addClassCleanup(app.config.update, old_config)
        app.config.update(DATABASE=cls.test_dsn, TESTING=True)

    def page(self, client, path, **query):
        response = client.get(path, query_string=query)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)


class ArchiveWebTests(WebDatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sources = json.loads(SAMPLE.read_text(encoding="utf-8"))
        import_file(cls.conn, SAMPLE)
        ids = {m["douban_id"]: m["id"] for m in cls.conn.execute("SELECT id, douban_id FROM movie")}
        cls.movies = {ids[m["source_id"]]: m for m in sources}

    def test_archive_catalogue_search_and_tags(self):
        client = app.test_client()
        tags = {tag for m in self.movies.values() for tag in m["tags"]}
        options = re.findall(r'<option value="([^"]+)"', self.page(client, "/"))
        self.assertCountEqual([unescape(value) for value in options], tags)
        keyword = next(iter(self.movies.values()))["title"][:2]
        for tag in ["", *sorted(tags)]:
            for q in ("", keyword):
                with self.subTest(q=q, tag=tag):
                    page = self.page(client, "/", q=q, tag=tag)
                    links = re.findall(r'class="film-title" href="/movies/(\d+)">([^<]*)</a>', page)
                    expected = [
                        (movie_id, m["title"])
                        for movie_id, m in self.movies.items()
                        if q.casefold() in m["title"].casefold() and (not tag or tag in m["tags"])
                    ]
                    self.assertCountEqual(
                        [(int(i), unescape(title)) for i, title in links], expected
                    )
        self.assertIn("没有找到匹配的电影", self.page(client, "/", q="没有这部电影"))

    def test_archive_details_and_ranking(self):
        client = app.test_client()
        nicknames = {
            c["author_id"]: c["nickname"] for m in self.movies.values() for c in m["comments"]
        }
        scores = []
        for movie_id, source in self.movies.items():
            with self.subTest(movie=source["title"]):
                detail = unescape(self.page(client, f"/movies/{movie_id}"))
                stars = [c["stars"] for c in source["comments"]]
                mean = Decimal(sum(stars)) / len(stars)
                display = mean.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
                scores.append((mean, len(stars), movie_id, str(display)))
                for part in (
                    source["title"],
                    str(source["year"]),
                    " / ".join(source["directors"]),
                    *source["tags"],
                    source["synopsis"],
                    source["source_url"],
                    f"豆瓣评分 {source['source_rating']:.1f} / 10（{source['source_rating_count']} 人）",
                    f'<strong class="large-score">{display}</strong>',
                    f"{len(stars)} 人评分",
                ):
                    self.assertIn(part, detail)
                self.assertEqual(
                    [int(n) for n in re.findall(r"<td>(\d+) 人</td>", detail)],
                    [stars.count(i) for i in range(1, 6)],
                )
                for comment in source["comments"]:
                    self.assertIn(nicknames[comment["author_id"]], detail)
                    self.assertIn(comment["body"], detail)
                    self.assertIn(comment["source_url"], detail)
        ranking = re.findall(
            r'<a href="/movies/(\d+)">[^<]*</a></td>\s*<td>([\d.]+)</td><td>(\d+)</td>',
            self.page(client, "/ranking"),
        )
        scores.sort(key=lambda row: (-row[0], -row[1], row[2]))
        self.assertEqual(ranking, [(str(i), display, str(n)) for _, n, i, display in scores])
        self.assertEqual(client.get(f"/movies/{max(self.movies) + 1}").status_code, 404)


class WebTests(WebDatabaseCase):
    def setUp(self):
        self.guest = app.test_client()
        self.movie = self.fixture_movie("web-a", "业务甲片")
        self.detail = f"/movies/{self.movie}"
        # HTTP 请求各自提交，删除本用例账号会级联清理其评分及社区记录。
        self.addCleanup(self.conn.execute, "DELETE FROM app_user WHERE username IS NOT NULL")

    def post(self, client, path, expected=303, **fields):
        # 登录前取登录表单，登录后任一含退出按钮的页面都携带本会话的令牌。
        form = client.get("/login", follow_redirects=True).get_data(as_text=True)
        hidden = re.search(r'name="csrf_token"\s+value="([^"]+)"', form)
        assert hidden is not None, "页面缺少 CSRF 表单字段"
        response = client.post(path, data={"csrf_token": hidden[1], **fields})
        self.assertEqual(response.status_code, expected, response.get_data(as_text=True))
        return response

    def member(self, name):
        client = app.test_client()
        fields = {"username": name, "password": "lab-test-pass"}
        self.post(client, "/register", nickname="影友" + name, **fields)
        self.post(client, "/login", **fields)
        row = self.conn.execute("SELECT id FROM app_user WHERE username = %s", (name,)).fetchone()
        assert row is not None, "注册后应能查询到账号"
        return client, row["id"]

    def fixture_movie(self, identifier, title):
        movie = next(
            self.conn.execute(
                """INSERT INTO movie (douban_id, title, release_year, synopsis, douban_score,
                                  douban_rating_count, source_url, collected_at)
               VALUES (%s, %s, 2000, '业务测试片', 0, 0, 'https://example.invalid/', now())
               RETURNING id""",
                (identifier, title),
            )
        )["id"]
        self.addCleanup(self.conn.execute, "DELETE FROM movie WHERE id = %s", (movie,))
        return movie

    def test_account_registration_login_logout(self):
        credentials = {"username": "reader", "password": "lab-test-pass"}
        self.post(
            self.guest, "/register", 400, username="reader", password="short", nickname="小读"
        )
        self.assertEqual(
            self.post(self.guest, "/register", nickname="小读", **credentials).location, "/login"
        )
        self.post(self.guest, "/register", 409, nickname="重名用户", **credentials)
        self.post(self.guest, "/login", 401, username="reader", password="wrong")
        source_id = "test-source-author"
        self.conn.execute(
            "INSERT INTO app_user (douban_user_id, nickname, registered_at) VALUES (%s, '来源读者', NULL)",
            (source_id,),
        )
        self.addCleanup(
            self.conn.execute, "DELETE FROM app_user WHERE douban_user_id = %s", (source_id,)
        )
        self.post(self.guest, "/login", 401, username=source_id, password="lab-test-pass")
        self.post(self.guest, "/login", **credentials)
        self.assertIn("小读", self.page(self.guest, "/social"))
        account = self.conn.execute(
            "SELECT password_hash, nickname, registered_at FROM app_user WHERE username = 'reader'"
        ).fetchone()
        assert account is not None
        self.assertNotEqual(account["password_hash"], credentials["password"])
        self.assertEqual(account["nickname"], "小读")
        self.assertIsNotNone(account["registered_at"])
        self.post(self.guest, "/logout")
        self.assertEqual(self.guest.get("/social").location, "/login")
        self.assertEqual(
            self.post(self.guest, self.detail + "/mark", status="wish").location, "/login"
        )

    def test_search_treats_like_metacharacters_as_literal_text(self):
        percent = self.fixture_movie("search-percent", "雨%夜")
        underscore = self.fixture_movie("search-underscore", "雨_夜")
        slash = self.fixture_movie("search-slash", r"雨\夜")
        combined = self.fixture_movie("search-combined", r"雨\%_夜")
        for keyword, expected in (
            ("%", [percent, combined]),
            ("_", [underscore, combined]),
            ("\\", [slash, combined]),
            ("雨\\", [slash, combined]),
            (r"\%_", [combined]),
        ):
            with self.subTest(keyword=keyword):
                page = self.page(self.guest, "/", q=keyword)
                links = re.findall(r'class="film-title" href="/movies/(\d+)"', page)
                self.assertCountEqual([int(movie_id) for movie_id in links], expected)

    def test_tag_filter_follows_current_movie_links(self):
        name = "筛选回归类型"
        self.fixture_movie("web-b", "业务乙片")
        self.assertIn("业务乙片", self.page(self.guest, "/"))
        tag = next(self.conn.execute("INSERT INTO tag (name) VALUES (%s) RETURNING id", (name,)))
        self.addCleanup(self.conn.execute, "DELETE FROM tag WHERE id = %s", (tag["id"],))
        link = (self.movie, tag["id"])
        insert_link = "INSERT INTO movie_tag (movie_id, tag_id) VALUES (%s, %s)"
        option = f'<option value="{name}"'

        self.conn.execute(insert_link, link)
        self.assertIn(option, self.page(self.guest, "/", q="没有这部电影"))
        self.conn.execute("DELETE FROM movie_tag WHERE (movie_id, tag_id) = (%s, %s)", link)
        self.assertNotIn(option, self.page(self.guest, "/"))
        self.assertEqual(
            self.conn.execute("SELECT id FROM tag WHERE name = %s", (name,)).fetchone(), tag
        )
        self.conn.execute(insert_link, link)
        page = self.page(self.guest, "/", tag=name)
        self.assertIn(option, page)
        self.assertIn("业务甲片", page)
        self.assertNotIn("业务乙片", page)

    def test_marks_change_and_clear_on_personal_page(self):
        client, uid = self.member("marks")
        profile = f"/users/{uid}"
        for value, label in (("wish", "想看"), ("watching", "在看"), ("watched", "看过")):
            self.post(client, self.detail + "/mark", status=value)
            page = self.page(client, profile)
            self.assertIn("业务甲片", page)
            self.assertIn(label, page)
        self.post(client, self.detail + "/mark", 400, status="不支持的状态")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM watch_mark WHERE user_id = %s", (uid,)
            ).fetchone(),
            {"status": "watched"},
        )
        self.post(client, self.detail + "/mark", status="")
        self.assertNotIn("业务甲片", self.page(client, profile))

    def test_rating_and_review_lifecycles(self):
        author, uid = self.member("author")
        voter, voter_id = self.member("voter")
        key = (uid, self.movie)
        rating, review = self.detail + "/rating", self.detail + "/review"
        rating_timestamp = "SELECT created_at FROM rating WHERE user_id = %s AND movie_id = %s"

        def stats():
            return next(
                self.conn.execute("SELECT * FROM movie_stats WHERE movie_id = %s", (self.movie,))
            )

        def likes():
            return self.conn.execute(
                """SELECT reviewer_id, user_id, created_at FROM review_like
                   WHERE movie_id = %s ORDER BY reviewer_id, user_id""",
                (self.movie,),
            ).fetchall()

        def assert_activity(stars, body, published_at):
            rows = self.conn.execute(
                "SELECT stars, body, published_at FROM activity WHERE user_id = %s AND movie_id = %s",
                key,
            ).fetchall()
            self.assertEqual(rows, [{"stars": stars, "body": body, "published_at": published_at}])

        original_stats = stats()
        self.post(author, review, body="初次短评", stars="1")
        review_time = next(
            self.conn.execute(
                "SELECT created_at FROM short_review WHERE user_id = %s AND movie_id = %s", key
            )
        )["created_at"]
        assert_activity(None, "初次短评", review_time)
        self.assertEqual(stats(), original_stats)
        self.post(voter, review, body="另一条有赞的短评")
        self.post(author, f"{self.detail}/reviews/{voter_id}/like")
        other_likes = likes()
        self.assertEqual(len(other_likes), 1)
        self.post(voter, f"{self.detail}/reviews/{uid}/like")
        both_likes = likes()
        self.assertEqual(len(both_likes), 2)

        self.post(author, rating, stars="2", body="随请求带来的旧短评")
        rating_time = next(self.conn.execute(rating_timestamp, key))["created_at"]
        self.post(author, rating, stars="4")
        self.post(author, rating, stars="4")
        assert_activity(4, "初次短评", rating_time)
        self.assertEqual(likes(), both_likes)
        rated_stats = stats()
        self.assertEqual(rated_stats["rating_count"], original_stats["rating_count"] + 1)
        self.assertEqual(rated_stats["star_4"], original_stats["star_4"] + 1)

        self.post(author, review, body="修改后的短评", stars="1")
        assert_activity(4, "修改后的短评", rating_time)
        self.assertEqual(stats(), rated_stats)
        self.assertEqual(likes(), both_likes)
        self.assertIn("修改后的短评", self.page(author, f"/users/{uid}"))

        self.post(author, rating + "/delete")
        assert_activity(None, "修改后的短评", review_time)
        self.assertEqual(stats(), original_stats)
        self.assertEqual(likes(), both_likes)

        self.post(author, rating, stars="4")
        new_rating_time = next(self.conn.execute(rating_timestamp, key))["created_at"]
        self.post(author, review + "/delete")
        assert_activity(4, None, new_rating_time)
        self.assertEqual(stats(), rated_stats)
        self.assertEqual(likes(), other_likes)
        self.assertNotIn("修改后的短评", self.page(self.guest, self.detail))

    def test_rating_and_review_validation_and_ownership(self):
        author, uid = self.member("author")
        other, _ = self.member("other")
        rating, review = self.detail + "/rating", self.detail + "/review"
        operations = [
            (rating, {"stars": "2"}),
            (review, {"body": "作者的短评"}),
            (rating + "/delete", {}),
            (review + "/delete", {}),
        ]
        for path, fields in operations:
            self.assertEqual(self.post(self.guest, path, **fields).location, "/login")

        self.post(author, rating, stars="2")
        self.post(author, review + "/delete", 404)
        self.post(author, review, body="作者的短评")
        for stars in ("", "0", "6", "2.5"):
            self.post(author, rating, 400, stars=stars)
        for body in ("  ", "字" * 1001):
            self.post(author, review, 400, body=body)
        self.post(author, self.detail + "/feedback", 404, stars="5", body="旧表单")
        self.post(other, rating + "/delete", 404)
        self.post(other, review + "/delete", 404)
        self.post(other, rating, stars="5")
        self.post(other, review, body="另一位读者的短评")
        self.post(other, rating + "/delete")
        self.post(other, review + "/delete")
        rows = self.conn.execute(
            """SELECT a.user_id, a.stars, a.body FROM activity a JOIN app_user u ON u.id = a.user_id
               WHERE a.movie_id = %s AND u.username IS NOT NULL""",
            (self.movie,),
        ).fetchall()
        self.assertEqual(rows, [{"user_id": uid, "stars": 2, "body": "作者的短评"}])

    def test_stale_forms_preserve_both_edits(self):
        def edited_form(page, field, value):
            forms = re.findall(r'<form\b[^>]*action="([^"]+)"[^>]*>(.*?)</form>', page, re.S)
            action, form = next(
                (url, markup) for url, markup in forms if f'name="{field}"' in markup
            )
            token = re.search(r'name="csrf_token"\s+value="([^"]+)"', form)
            assert token is not None
            fields = {"csrf_token": token[1]}
            selected = re.search(r'<option value="(\d+)" selected', form)
            if selected:
                fields["stars"] = selected[1]
            textarea = re.search(r'<textarea\b[^>]*name="body"[^>]*>(.*?)</textarea>', form, re.S)
            if textarea:
                fields["body"] = unescape(textarea[1])
            self.assertEqual(fields[field], {"stars": "2", "body": "初版短评"}[field])
            fields[field] = value
            return action, fields

        for first_field in ("stars", "body"):
            with self.subTest(first_field=first_field):
                client, uid = self.member("tabs_" + first_field)
                key = (uid, self.movie)
                self.conn.execute(
                    "INSERT INTO rating (user_id, movie_id, stars) VALUES (%s,%s,2)", key
                )
                self.conn.execute(
                    "INSERT INTO short_review (user_id, movie_id, body) VALUES (%s,%s,'初版短评')",
                    key,
                )
                rating = edited_form(self.page(client, self.detail), "stars", "5")
                review = edited_form(self.page(client, self.detail), "body", "新版短评")
                for action, fields in (
                    (rating, review) if first_field == "stars" else (review, rating)
                ):
                    self.assertEqual(client.post(action, data=fields).status_code, 303)
                row = self.conn.execute(
                    "SELECT stars, body FROM activity WHERE (user_id, movie_id) = (%s,%s)", key
                ).fetchone()
                self.assertEqual(row, {"stars": 5, "body": "新版短评"})
                self.assertNotEqual(rating[0], review[0])
                self.assertEqual(set(rating[1]), {"csrf_token", "stars"})
                self.assertEqual(set(review[1]), {"csrf_token", "body"})

    def test_average_display_and_unrounded_ranking(self):
        first = self.fixture_movie("round-a", "均分甲片")
        second = self.fixture_movie("round-b", "均分乙片")
        voters = [
            row["id"]
            for row in self.conn.execute(
                """INSERT INTO app_user (username, password_hash, nickname)
                   SELECT 'round-' || n, 'test-hash', '评分读者' || n
                   FROM generate_series(1, 24) n RETURNING id"""
            )
        ]

        def rate(movie, users, stars):
            self.conn.execute(
                """INSERT INTO rating (movie_id, user_id, stars)
                   SELECT %s, user_id, stars FROM unnest(%s::bigint[], %s::smallint[])
                   AS votes(user_id, stars)""",
                (movie, users, stars),
            )

        rate(first, voters[:8], [4] * 7 + [5])
        catalogue = self.page(self.guest, "/", q="均分甲片")
        self.assertIn("<strong>4.13</strong>", catalogue)
        detail = self.page(self.guest, f"/movies/{first}")
        self.assertIn('<strong class="large-score">4.13</strong>', detail)
        ranking = self.page(self.guest, "/ranking")
        self.assertRegex(ranking, r"均分甲片</a></td>\s*<td>4\.13</td><td>8</td>")

        # 95/23 > 99/24，但两片均显示 4.13；按展示分再按人数会把甲片排在前面。
        rate(first, voters[8:], [4] * 14 + [5] * 2)
        rate(second, voters[:23], [4] * 20 + [5] * 3)
        ranking = self.page(self.guest, "/ranking")
        self.assertRegex(ranking, r"均分乙片</a></td>\s*<td>4\.13</td><td>23</td>")
        self.assertRegex(ranking, r"均分甲片</a></td>\s*<td>4\.13</td><td>24</td>")
        self.assertLess(ranking.index("均分乙片"), ranking.index("均分甲片"))

    def test_ranking_changes_after_rate_edit_delete(self):
        client, _ = self.member("rank")
        first_voter, _ = self.member("rank_first")
        second_voter, _ = self.member("rank_second")

        first = self.fixture_movie("rank-a", "榜单甲片")
        second = self.fixture_movie("rank-b", "榜单乙片")
        target = f"/movies/{first}"
        for movie, stars in ((first, "5"), (second, "4")):
            self.post(first_voter, f"/movies/{movie}/rating", stars="5")
            self.post(second_voter, f"/movies/{movie}/rating", stars=stars)

        def ranks_first(first, second):
            page = self.page(self.guest, "/ranking")
            self.assertLess(page.index(first), page.index(second))

        ranks_first("榜单甲片", "榜单乙片")
        self.post(client, target + "/rating", stars="1")
        ranks_first("榜单乙片", "榜单甲片")
        rated = self.page(self.guest, target)
        self.assertIn("3.67", rated)
        self.assertIn("3 人评分", rated)
        self.assertEqual(re.findall(r"<td>(\d+) 人</td>", rated), ["1", "0", "0", "0", "2"])
        self.post(client, target + "/rating", stars="5")
        ranks_first("榜单甲片", "榜单乙片")
        self.post(client, target + "/rating/delete")
        self.assertEqual(
            self.conn.execute(
                "SELECT rating_count FROM movie_stats WHERE movie_id = %s",
                (first,),
            ).fetchone(),
            {"rating_count": 2},
        )

    def test_list_public_recommendations_and_owner_permissions(self):
        owner, owner_id = self.member("owner")
        other, _ = self.member("other")
        listing = self.post(owner, "/lists", name="周末双片", description="两部电影一起看").location
        assert listing is not None
        other_movie = self.fixture_movie("web-b", "业务乙片")
        for movie, note in ((self.movie, "看希望"), (other_movie, "看成长")):
            self.post(owner, listing + "/items", movie_id=movie, note=note)
        detail = self.page(self.guest, listing)
        for part in ("周末双片", "两部电影一起看", "业务甲片", "业务乙片", "看希望", "看成长"):
            self.assertIn(part, detail)
        self.assertIn("周末双片", self.page(other, "/lists"))
        self.assertIn("周末双片", self.page(owner, f"/users/{owner_id}"))
        self.post(owner, listing + "/items", 409, movie_id=other_movie, note="重复")
        self.post(other, listing + "/items", 403, movie_id=other_movie)
        self.post(other, f"{listing}/items/{self.movie}/remove", 403)
        self.post(other, listing + "/delete", 403)
        self.post(owner, f"{listing}/items/{self.movie}/remove")
        self.assertNotIn("看希望", self.page(self.guest, listing))
        self.assertIn("看成长", self.page(self.guest, listing))
        self.post(owner, listing + "/delete")
        self.assertEqual(self.guest.get(listing).status_code, 404)

    def test_review_like_count_and_cancel(self):
        author, author_id = self.member("author")
        voter, _ = self.member("voter")
        self.post(author, self.detail + "/review", body="等待点赞的短评")
        vote = f"{self.detail}/reviews/{author_id}"
        self.post(author, vote + "/like", 400)
        self.post(voter, vote + "/like")
        self.post(voter, vote + "/like", 409)
        detail = self.page(voter, self.detail)
        self.assertIn(vote + "/unlike", detail)
        self.assertIn("1 人觉得有用", detail)
        self.post(voter, vote + "/unlike")
        self.assertIn(vote + "/like", self.page(voter, self.detail))
        self.assertEqual(
            self.conn.execute("SELECT count(*) AS n FROM review_like").fetchone(), {"n": 0}
        )

    def test_follow_fans_and_recent_activity(self):
        follower, follower_id = self.member("reader")
        writer, writer_id = self.member("writer")
        self.assertIn("影友writer", self.page(follower, "/social"))
        self.post(writer, self.detail + "/rating", stars="3")
        body = "关注动态中的真实记录\n第二行短评"
        self.post(writer, self.detail + "/review", body=body)
        second = self.fixture_movie("web-b", "业务乙片")
        third = self.fixture_movie("web-c", "业务丙片")
        self.post(writer, f"/movies/{second}/review", body="更新的一条短评")
        self.post(writer, f"/movies/{third}/rating", stars="2")
        self.post(follower, self.detail + "/review", body="自己的动态不应在关注流出现")
        self.assertNotIn("关注动态中的真实记录", self.page(follower, "/social"))
        self.post(follower, f"/users/{follower_id}/follow", 400)
        missing_id = max(follower_id, writer_id) + 1
        missing = self.post(follower, f"/users/{missing_id}/follow", 404)
        self.assertIn("用户不存在", missing.get_data(as_text=True))
        self.post(follower, f"/users/{writer_id}/follow")
        self.post(follower, f"/users/{writer_id}/follow", 409)
        feed = self.page(follower, "/social")
        for part in (
            "影友writer",
            "我关注的人（1）",
            f'<p class="user-text">{body}</p>',
            "业务甲片",
            "3 星",
            "2 星",
        ):
            self.assertIn(part, feed)
        self.assertNotIn("自己的动态不应在关注流出现", feed)
        self.assertLess(feed.index("业务丙片"), feed.index("更新的一条短评"))
        self.assertLess(feed.index("更新的一条短评"), feed.index("关注动态中的真实记录"))
        followers = self.page(writer, "/social")
        self.assertIn("我的粉丝（1）", followers)
        self.assertIn("影友reader", followers)
        self.post(follower, f"/users/{writer_id}/unfollow")
        self.assertNotIn("关注动态中的真实记录", self.page(follower, "/social"))
        self.assertIn("我的粉丝（0）", self.page(writer, "/social"))

    def test_form_token_required(self):
        client, uid = self.member("csrf")
        for path, fields in (("/rating", {"stars": "4"}), ("/review", {"body": "无令牌短评"})):
            result = client.post(self.detail + path, data=fields)
            self.assertEqual(result.status_code, 400)
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM activity WHERE user_id = %s", (uid,)).fetchone()
        )
