"""读取豆瓣移动站访客可见的电影详情及短评，生成可离线导入的 JSON。"""

import argparse
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = (
    "1292052",
    "1291546",
    "1291561",
    "2129039",
    "1292064",
    "1294371",
    "1293839",
    "1292226",
    "1291560",
    "1307914",
    "1432146",
    "20376577",
    "26581837",
    "26266893",
    "35267208",
    "1291841",
    "1292063",
    "1292722",
    "1292720",
    "1295644",
    "1292001",
    "1292223",
    "1292849",
    "1292213",
    "1299398",
    "1302425",
    "1291543",
    "1293172",
    "1293182",
    "1295124",
    "1291583",
    "1297359",
    "1301753",
    "1780330",
    "3541415",
    "1889243",
    "2131459",
    "3742360",
    "1862151",
    "11529526",
    "26752088",
    "26794435",
    "25864085",
    "24735062",
    "25723907",
    "26363254",
    "25662329",
    "27605698",
    "25986180",
    "1291832",
)
COMMENTS_PER_MOVIE = 20
WINDOW_SIZE = 30
SITE = "https://m.douban.com"
USER_AGENT = "DoubanCourseSample/1.0"
CHINA_TIME = timezone(timedelta(hours=8))


def read_json(url, subject_url):
    time.sleep(2)
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": subject_url,
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def clean(text):
    return " ".join(text.split()) if isinstance(text, str) else ""


def excerpt(text, limit):
    text = clean(text)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def identifier(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return ""
    return str(value).strip()


def sample_comments(entries, subject_id):
    comments = []
    authors, review_ids = set(), set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        rating, author = entry.get("rating"), entry.get("user")
        if not isinstance(rating, dict) or not isinstance(author, dict):
            continue
        stars = rating.get("value")
        if rating.get("max") != 5 or type(stars) is not int or not 1 <= stars <= 5:
            continue
        source_id, author_id = identifier(entry.get("id")), identifier(author.get("id"))
        nickname, body = clean(author.get("name")), clean(entry.get("comment"))
        link, published = clean(entry.get("sharing_url")), clean(entry.get("create_time"))
        if not all((source_id, author_id, nickname, body, link, published)):
            continue
        if source_id in review_ids or author_id in authors:
            continue
        target = f"/movie/{subject_id}/interest/{source_id}"
        url = urlsplit(link)
        if url.scheme != "https" or url.hostname not in ("www.douban.com", "m.douban.com"):
            continue
        if url.path.rstrip("/") != target and target not in parse_qs(url.query).get("uri", []):
            continue
        try:
            posted = datetime.fromisoformat(published)
        except ValueError:
            continue
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=CHINA_TIME)
        comments.append(
            {
                "source_id": source_id,
                "source_url": link,
                "author_id": author_id,
                "nickname": nickname,
                "stars": stars,
                "body": excerpt(body, 36),
                "published_at": posted.isoformat(timespec="seconds"),
            }
        )
        authors.add(author_id)
        review_ids.add(source_id)
        if len(comments) == COMMENTS_PER_MOVIE:
            break
    return comments


def collect(subject_id):
    subject_url = f"{SITE}/movie/subject/{subject_id}/"
    api = f"{SITE}/rexxar/api/v2/movie/{subject_id}"
    movie = read_json(api, subject_url)
    rating = movie.get("rating") or {}
    year = identifier(movie.get("year"))
    if not re.fullmatch(r"[1-9][0-9]{3}", year):
        raise ValueError(f"条目 {subject_id} 缺少四位上映年份")
    directors = [clean(d.get("name")) for d in movie.get("directors", []) if isinstance(d, dict)]
    tags = [clean(tag) for tag in movie.get("genres", [])]
    result = {
        "source_id": subject_id,
        "source_url": subject_url,
        "title": clean(movie.get("title")),
        "year": int(year),
        "directors": list(dict.fromkeys(filter(None, directors))),
        "tags": list(dict.fromkeys(filter(None, tags))),
        "synopsis": excerpt(movie.get("intro"), 80),
        "source_rating": rating.get("value"),
        "source_rating_count": rating.get("count"),
    }
    if not all((result["title"], result["directors"], result["tags"], result["synopsis"])):
        raise ValueError(f"条目 {subject_id} 缺少必要内容")
    if (
        rating.get("max") != 10
        or type(result["source_rating"]) not in (int, float)
        or type(result["source_rating_count"]) is not int
    ):
        raise ValueError(f"条目 {subject_id} 缺少有效评分")
    entries = read_json(f"{api}/interests?count={WINDOW_SIZE}", subject_url).get("interests", [])
    comments = sample_comments(entries, subject_id)
    if len(comments) < COMMENTS_PER_MOVIE:
        raise ValueError(f"条目 {subject_id} 仅取得 {len(comments)} 条合格带星短评")
    result["collected_at"] = datetime.now(CHINA_TIME).isoformat(timespec="seconds")
    result["comments"] = comments
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", default=SAMPLE, help="豆瓣电影的数字条目 ID")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "movies.json")
    args = parser.parse_args()
    movies = []
    try:
        for subject_id in dict.fromkeys(args.ids):
            try:
                movie = collect(subject_id)
            except HTTPError as error:
                if error.code not in (404, 410):
                    raise
                print(f"跳过条目 {subject_id}：HTTP {error.code}")
                continue
            movies.append(movie)
            print(f"{movie['title']}（{subject_id}），短评 {len(movie['comments'])} 条", flush=True)
    except (OSError, ValueError) as error:
        parser.exit(1, f"停止采集：{error}\n")
    args.output.write_text(
        json.dumps(movies, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
