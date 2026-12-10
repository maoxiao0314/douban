"""用小份来源响应验证采集规则，所有网络读取均被替换。"""

import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.robotparser import RobotFileParser

from scripts import collect


def review(review_id, author_id, stars, body="一条短评", *, movie="1"):
    return {
        "id": review_id,
        "user": {"id": author_id, "name": " 读者\n甲 "},
        "rating": {"max": 5, "value": stars} if stars is not None else None,
        "comment": body,
        "sharing_url": f"https://www.douban.com/doubanapp/dispatch?uri=/movie/{movie}/interest/{review_id}",
        "create_time": "2026-01-01 15:30:00",
    }


def review_window(movie="1", count=20):
    return [review(100 + i, 200 + i, i % 5 + 1, movie=movie) for i in range(count)]


MOVIE = {
    "id": "1",
    "title": " 测试\n电影 ",
    "year": "2000",
    "intro": "影" * 85,
    "rating": {"max": 10, "value": 9.2, "count": 123},
    "directors": [{"name": " 甲 "}, {"name": "甲"}, {"name": "乙"}],
    "genres": [" 类型 ", "类型"],
}


class CollectionTests(TestCase):
    def test_published_sample_has_fifty_movies_with_twenty_comments_each(self):
        source = Path(__file__).resolve().parents[1] / "data" / "movies.json"
        movies = json.loads(source.read_text(encoding="utf-8"))
        self.assertEqual(len(movies), 50)
        movie_ids = [movie["source_id"] for movie in movies]
        self.assertEqual(len(set(movie_ids)), 50)
        self.assertCountEqual(collect.SAMPLE, movie_ids)
        for movie in movies:
            with self.subTest(movie=movie["source_id"]):
                comments = movie["comments"]
                self.assertEqual(len(comments), 20)
                self.assertEqual(len({c["author_id"] for c in comments}), 20)
                self.assertEqual(len({c["source_id"] for c in comments}), 20)

    def test_movie_and_comments_keep_source_values_and_order(self):
        entries = [
            review(10, 20, 2, "  很\n 长 " + "字" * 40),
            review(10, 21, 5),  # 已选过的短评编号
            review(11, 20, 5),  # 已选过的同片作者
            review(12, 22, None),
            review(13, 23, 5, " \n "),
            dict(review(17, 27, 4), rating={"max": 10, "value": 4}),
            review(18, 28, 3, movie="2"),  # 分享链接属于另一部作品
            dict(review(19, 29, 2), user=None),
            review(14, 24, 1),
            review(15, 25, 4),
            *review_window(count=18),
        ]
        with patch.object(collect, "read_json", side_effect=[MOVIE, {"interests": entries}]):
            movie = collect.collect("1", RobotFileParser())
        self.assertEqual((movie["source_rating"], movie["source_rating_count"]), (9.2, 123))
        self.assertEqual((movie["title"], movie["year"]), ("测试 电影", 2000))
        self.assertEqual((movie["directors"], movie["tags"]), (["甲", "乙"], ["类型"]))
        self.assertEqual(movie["synopsis"], "影" * 80 + "…")
        comments = movie["comments"]
        self.assertEqual(
            [(c["source_id"], c["author_id"], c["stars"]) for c in comments],
            [("10", "20", 2), ("14", "24", 1), ("15", "25", 4)]
            + [(str(100 + i), str(200 + i), i % 5 + 1) for i in range(17)],
        )
        self.assertEqual(comments[0]["body"], "很 长 " + "字" * 32 + "…")
        self.assertEqual(comments[0]["nickname"], "读者 甲")
        self.assertEqual(comments[0]["source_url"], entries[0]["sharing_url"])
        self.assertEqual(comments[0]["published_at"], "2026-01-01T15:30:00+08:00")

    def test_restricted_sources_stop_and_preserve_output(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "movies.json"
            path.write_bytes(b"[]\n")
            for reason in ("robots", "403", "429", "html"):
                rules = RobotFileParser()
                path_rule = "Disallow: /rexxar/" if reason == "robots" else "Allow: /"
                rules.parse(["User-agent: *", path_rule, "Crawl-delay: 3"])
                with (
                    self.subTest(reason=reason),
                    patch.object(sys, "argv", ["collect", "1", "2", "--output", str(path)]),
                    patch.object(collect, "site_rules", return_value=rules),
                    patch.object(collect, "urlopen") as fetch,
                    patch.object(collect.time, "sleep") as sleep,
                    redirect_stderr(StringIO()),
                ):
                    if reason in ("403", "429"):
                        fetch.side_effect = HTTPError(
                            collect.SITE, int(reason), "Access restricted", Message(), None
                        )
                    response = fetch.return_value.__enter__.return_value
                    response.headers.get_content_type.return_value = "text/html"
                    with self.assertRaises(SystemExit) as error:
                        collect.main()
                    self.assertEqual(error.exception.code, 1)
                    self.assertEqual(path.read_bytes(), b"[]\n")
                    if reason == "robots":
                        fetch.assert_not_called()
                        sleep.assert_not_called()
                    else:
                        fetch.assert_called_once()
                        sleep.assert_called_once_with(3)

    def test_cli_only_replaces_output_after_all_movies_meet_quota(self):
        first = {"interests": review_window()}
        second = dict(MOVIE, id="2")
        short_window = {"interests": review_window("2", 19) + [review(900, 999, None, movie="2")]}
        missing = HTTPError(collect.SITE, 404, "Not Found", Message(), None)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "movies.json"
            args = ["collect", "1", "--output", str(path)]
            with (
                patch.object(sys, "argv", args),
                patch.object(collect, "site_rules", return_value=RobotFileParser()),
                patch.object(collect, "read_json", side_effect=[MOVIE, first]),
                redirect_stdout(StringIO()),
            ):
                collect.main()
            previous = path.read_bytes()
            movies = json.loads(previous)
            self.assertEqual([m["source_id"] for m in movies], ["1"])
            self.assertEqual(
                [c["stars"] for c in movies[0]["comments"]],
                [i % 5 + 1 for i in range(20)],
            )
            for reason, responses in [
                ("电影不存在", [MOVIE, first, missing]),
                ("仅有十九条带星短评", [MOVIE, first, second, short_window]),
            ]:
                with (
                    self.subTest(reason=reason),
                    patch.object(sys, "argv", ["collect", "1", "2", "--output", str(path)]),
                    patch.object(collect, "site_rules", return_value=RobotFileParser()),
                    patch.object(collect, "read_json", side_effect=responses),
                    redirect_stdout(StringIO()),
                    redirect_stderr(StringIO()),
                ):
                    with self.assertRaises(SystemExit) as error:
                        collect.main()
                    self.assertEqual(error.exception.code, 1)
                    self.assertEqual(path.read_bytes(), previous)
