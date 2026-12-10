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
from urllib.robotparser import RobotFileParser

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


def site_rules():
    url = SITE + "/robots.txt"
    rules = RobotFileParser(url)
    with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as response:
        if response.headers.get_content_type() != "text/plain":
            raise RuntimeError("未取得移动站 robots.txt，采集已停止")
        rules.parse(response.read().decode("utf-8").splitlines())
    return rules


def read_json(url, subject_url, rules):
    if not rules.can_fetch(USER_AGENT, url):
        raise PermissionError(f"robots.txt 禁止访问，采集已停止：{url}")
    time.sleep(max(2, rules.crawl_delay(USER_AGENT) or 0))
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": subject_url,
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        if response.headers.get_content_type() != "application/json":
            raise RuntimeError(f"未收到公开 JSON，采集已停止：{url}")
        payload = json.load(response)
        if not isinstance(payload, dict) or "error" in payload or payload.get("code"):
            raise RuntimeError(f"来源未返回预期条目，采集已停止：{url}")
        return payload


def clean(text):
    return " ".join(text.split()) if isinstance(text, str) else ""


def excerpt(text, limit):
    text = clean(text)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def identifier(value):
    return str(value).strip() if type(value) in (int, str) else ""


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


def collect(subject_id, rules):
    subject_url = f"{SITE}/movie/subject/{subject_id}/"
    api = f"{SITE}/rexxar/api/v2/movie/{subject_id}"
    movie = read_json(api, subject_url, rules)
    rating = movie.get("rating")
    if (
        identifier(movie.get("id")) != subject_id
        or not isinstance(rating, dict)
        or rating.get("max") != 10
    ):
        raise ValueError(f"条目编号或十分制量表缺失：{subject_id}")
    year = identifier(movie.get("year"))
    score, voters = rating.get("value"), rating.get("count")
    if not re.fullmatch(r"[1-9][0-9]{3}", year):
        raise ValueError(f"条目 {subject_id} 缺少四位上映年份")
    if (
        type(score) not in (int, float)
        or not 0 <= score <= 10
        or type(voters) is not int
        or voters < 0
    ):
        raise ValueError(f"条目 {subject_id} 缺少有效豆瓣综合分或人数")
    credits, genres = movie.get("directors"), movie.get("genres")
    if not isinstance(credits, list) or not isinstance(genres, list):
        raise ValueError(f"条目 {subject_id} 缺少导演或类型列表")
    directors = [clean(d.get("name")) for d in credits if isinstance(d, dict)]
    tags = [clean(tag) for tag in genres]
    result = {
        "source_id": subject_id,
        "source_url": subject_url,
        "title": clean(movie.get("title")),
        "year": int(year),
        "directors": list(dict.fromkeys(filter(None, directors))),
        "tags": list(dict.fromkeys(filter(None, tags))),
        "synopsis": excerpt(movie.get("intro"), 80),
        "source_rating": score,
        "source_rating_count": voters,
    }
    if not all((result["title"], result["directors"], result["tags"], result["synopsis"])):
        raise ValueError(f"条目缺少必需内容：{subject_id}")
    entries = read_json(f"{api}/interests?count={WINDOW_SIZE}", subject_url, rules).get("interests")
    if not isinstance(entries, list):
        raise ValueError(f"条目 {subject_id} 未返回短评列表")
    comments = sample_comments(entries, subject_id)
    if len(comments) < COMMENTS_PER_MOVIE:
        raise ValueError(
            f"条目 {subject_id} 的首个窗口仅有 {len(comments)} 条合格带星短评，"
            f"需要 {COMMENTS_PER_MOVIE} 条"
        )
    result["collected_at"] = datetime.now(CHINA_TIME).isoformat(timespec="seconds")
    result["comments"] = comments
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", default=SAMPLE, help="豆瓣电影的数字条目 ID")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "movies.json")
    args = parser.parse_args()
    if any(not re.fullmatch(r"[0-9]+", sid) for sid in args.ids):
        parser.error("条目 ID 必须为数字")

    movies = []
    requested = list(dict.fromkeys(args.ids))
    try:
        rules = site_rules()
        for subject_id in requested:
            try:
                movie = collect(subject_id, rules)
            except HTTPError as error:
                if error.code not in (404, 410):
                    raise
                print(f"跳过条目 {subject_id}：HTTP {error.code}")
                continue
            movies.append(movie)
            print(f"{movie['title']}（{subject_id}），短评 {len(movie['comments'])} 条", flush=True)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"停止采集，原输出文件已保留。{error}\n")
    if len(movies) != len(requested):
        parser.exit(1, f"仅取得 {len(movies)}/{len(requested)} 部电影，原输出文件已保留。\n")
    # 完成这批请求后才替换输出，遇到访问限制时保留原有样本。
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(movies, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)


if __name__ == "__main__":
    main()
