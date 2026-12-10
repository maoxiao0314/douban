"""通过真实表单、独立 Cookie 会话与 PostgreSQL 核对用户能看到的结果。"""

import json
import re

from app import app
from manage import import_file
from tests.support import SAMPLE, DatabaseCase


class WebTests(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        old_config = {key: app.config[key] for key in ("DATABASE", "TESTING")}
        cls.addClassCleanup(app.config.update, old_config)
        app.config.update(DATABASE=cls.test_dsn, TESTING=True)
        import_file(cls.conn, SAMPLE)
        cls.movies = {
            row["title"]: row["id"] for row in cls.conn.execute("SELECT id, title FROM movie")
        }

    def setUp(self):
        self.guest = app.test_client()
        self.movie = self.movies["肖申克的救赎"]
        self.detail = f"/movies/{self.movie}"
        # HTTP 请求各自提交。移除本用例新建账号会级联还原导入后的评分及社区记录。
        self.addCleanup(self.conn.execute, "DELETE FROM app_user WHERE username IS NOT NULL")

    def page(self, client, path, **query):
        response = client.get(path, query_string=query)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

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
               VALUES (%s, %s, 2000, '榜单测试片', 0, 0, 'https://example.invalid/', now())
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
        self.post(self.guest, "/login", 401, username="1289463", password="lab-test-pass")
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

    def test_public_browse_search_tags_and_sources(self):
        for title in self.movies:
            self.assertIn(title, self.page(self.guest, "/"))
        result = self.page(self.guest, "/", q="肖申克")
        self.assertIn("肖申克的救赎", result)
        self.assertNotIn("千与千寻", result)
        animation = self.page(self.guest, "/", tag="动画")
        self.assertIn("千与千寻", animation)
        self.assertIn("飞屋环游记", animation)
        self.assertNotIn("霸王别姬", animation)
        self.assertNotIn("肖申克的救赎", self.page(self.guest, "/", q="肖申克", tag="动画"))
        self.assertNotIn("楚门的世界", self.page(self.guest, "/", q="没有这部电影"))
        source = next(
            m
            for m in json.loads(SAMPLE.read_text(encoding="utf-8"))
            if m["title"] == "肖申克的救赎"
        )
        detail = self.page(self.guest, self.detail)
        for part in (
            source["title"],
            str(source["year"]),
            *source["directors"],
            *source["tags"],
            source["synopsis"],
            str(source["source_rating"]),
            source["source_url"],
        ):
            self.assertIn(part, detail)
        for comment in source["comments"]:
            self.assertIn(comment["nickname"], detail)
            self.assertIn(comment["body"], detail)
        self.assertEqual(self.guest.get("/movies/999999").status_code, 404)

    def test_tag_filter_follows_current_movie_links(self):
        name = "筛选回归类型"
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
        self.assertIn("肖申克的救赎", page)
        self.assertNotIn("千与千寻", page)

    def test_marks_change_and_clear_on_personal_page(self):
        client, uid = self.member("marks")
        profile = f"/users/{uid}"
        for value, label in (("wish", "想看"), ("watching", "在看"), ("watched", "看过")):
            self.post(client, self.detail + "/mark", status=value)
            page = self.page(client, profile)
            self.assertIn("肖申克的救赎", page)
            self.assertIn(label, page)
        self.post(client, self.detail + "/mark", 400, status="不支持的状态")
        self.assertEqual(
            self.conn.execute(
                "SELECT status FROM watch_mark WHERE user_id = %s", (uid,)
            ).fetchone(),
            {"status": "watched"},
        )
        self.post(client, self.detail + "/mark", status="")
        self.assertNotIn("肖申克的救赎", self.page(client, profile))

    def test_rating_review_edit_independently_and_only_own(self):
        alice, uid = self.member("feedback")
        bob, _ = self.member("second")
        path = self.detail + "/feedback"
        self.post(alice, path, stars="2", body="一次发表两项")
        self.post(bob, path, stars="3", body="另一位读者的短评")
        self.post(alice, path, stars="", body="修改后的短评")
        self.post(alice, path, stars="4", body="")
        for invalid in (
            {"stars": "6", "body": "无效"},
            {"stars": "2", "body": "字" * 1001},
            {"stars": "", "body": ""},
        ):
            self.post(alice, path, 400, **invalid)
        row = self.conn.execute(
            "SELECT stars, body FROM activity WHERE (user_id, movie_id) = (%s,%s)",
            (uid, self.movie),
        ).fetchone()
        self.assertEqual(row, {"stars": 4, "body": "修改后的短评"})
        self.assertIn("修改后的短评", self.page(alice, f"/users/{uid}"))
        self.post(alice, self.detail + "/rating/delete")
        row = self.conn.execute(
            "SELECT stars, body FROM activity WHERE (user_id, movie_id) = (%s,%s)",
            (uid, self.movie),
        ).fetchone()
        self.assertEqual(row, {"stars": None, "body": "修改后的短评"})
        self.post(alice, self.detail + "/review/delete")
        visible = self.page(self.guest, self.detail)
        self.assertNotIn("修改后的短评", visible)
        self.assertIn("另一位读者的短评", visible)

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
            self.post(first_voter, f"/movies/{movie}/feedback", stars="5")
            self.post(second_voter, f"/movies/{movie}/feedback", stars=stars)

        def ranks_first(first, second):
            page = self.page(self.guest, "/ranking")
            self.assertLess(page.index(first), page.index(second))

        ranks_first("榜单甲片", "榜单乙片")
        self.post(client, target + "/feedback", stars="1")
        ranks_first("榜单乙片", "榜单甲片")
        rated = self.page(self.guest, target)
        self.assertIn("3.67", rated)
        self.assertIn("3 人评分", rated)
        self.assertEqual(re.findall(r"<td>(\d+) 人</td>", rated), ["1", "0", "0", "0", "2"])
        self.post(client, target + "/feedback", stars="5")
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
        other_movie = self.movies["千与千寻"]
        for movie, note in ((self.movie, "看希望"), (other_movie, "看成长")):
            self.post(owner, listing + "/items", movie_id=movie, note=note)
        detail = self.page(self.guest, listing)
        for part in ("周末双片", "两部电影一起看", "肖申克的救赎", "千与千寻", "看希望", "看成长"):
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
        self.post(author, self.detail + "/feedback", body="等待点赞的短评")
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
        self.post(writer, self.detail + "/feedback", stars="3", body="关注动态中的真实记录")
        self.post(writer, f"/movies/{self.movies['千与千寻']}/feedback", body="更新的一条短评")
        self.post(writer, f"/movies/{self.movies['霸王别姬']}/feedback", stars="2")
        self.post(follower, self.detail + "/feedback", body="自己的动态不应在关注流出现")
        self.assertNotIn("关注动态中的真实记录", self.page(follower, "/social"))
        self.post(follower, f"/users/{follower_id}/follow", 400)
        self.post(follower, f"/users/{writer_id}/follow")
        self.post(follower, f"/users/{writer_id}/follow", 409)
        feed = self.page(follower, "/social")
        for part in (
            "影友writer",
            "我关注的人（1）",
            "关注动态中的真实记录",
            "肖申克的救赎",
            "3 星",
            "2 星",
        ):
            self.assertIn(part, feed)
        self.assertNotIn("自己的动态不应在关注流出现", feed)
        self.assertLess(feed.index("霸王别姬"), feed.index("更新的一条短评"))
        self.assertLess(feed.index("更新的一条短评"), feed.index("关注动态中的真实记录"))
        followers = self.page(writer, "/social")
        self.assertIn("我的粉丝（1）", followers)
        self.assertIn("影友reader", followers)
        self.post(follower, f"/users/{writer_id}/unfollow")
        self.assertNotIn("关注动态中的真实记录", self.page(follower, "/social"))
        self.assertIn("我的粉丝（0）", self.page(writer, "/social"))

    def test_form_token_required(self):
        client, uid = self.member("csrf")
        result = client.post(self.detail + "/feedback", data={"stars": "4"})
        self.assertEqual(result.status_code, 400)
        self.assertIsNone(
            self.conn.execute("SELECT 1 FROM rating WHERE user_id = %s", (uid,)).fetchone()
        )
