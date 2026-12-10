"""读取豆瓣移动站访客可见的电影详情及短评，生成可离线导入的 JSON。"""

import argparse
import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ("1292052", "1291546", "1291561", "2129039", "1292064")
CHINA_TIME = timezone(timedelta(hours=8))


def read_json(url, subject_url):
    request = Request(
        url,
        headers={
            "User-Agent": "DoubanCourseSample/1.0",
            "Referer": subject_url,
            "Accept": "application/json",
        },
    )
    with urlopen(request, timeout=20) as response:
        if response.headers.get_content_type() != "application/json":
            raise ValueError(f"未收到公开 JSON，请保留现有样本：{url}")
        return json.load(response)


def clean(text):
    return " ".join(text.split())


def excerpt(text, limit):
    text = clean(text)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def collect(subject_id):
    subject_url = f"https://m.douban.com/movie/subject/{subject_id}/"
    api = f"https://m.douban.com/rexxar/api/v2/movie/{subject_id}"
    movie = read_json(api, subject_url)
    if movie["id"] != subject_id or movie["rating"]["max"] != 10:
        raise ValueError(f"条目编号或评分量表与预期不符：{subject_id}")
    time.sleep(1)
    entries = read_json(api + "/interests?count=5", subject_url)["interests"]

    comments = []
    seen = set()
    for entry in entries:
        rating = entry.get("rating")
        body = clean(entry.get("comment") or "")
        author = entry["user"]
        if not body or not rating or rating["max"] != 5:
            continue
        if rating["value"] not in range(1, 6) or author["id"] in seen:
            continue
        posted = datetime.fromisoformat(entry["create_time"])
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=CHINA_TIME)
        comments.append(
            {
                "source_id": str(entry["id"]),
                "source_url": entry["sharing_url"],
                "author_id": str(author["id"]),
                "nickname": clean(author["name"]),
                "stars": int(rating["value"]),
                "body": excerpt(body, 24),
                "published_at": posted.isoformat(timespec="seconds"),
            }
        )
        seen.add(author["id"])
        if len(comments) == 2:
            break

    if len(comments) < 2:
        raise ValueError(
            f"条目 {subject_id} 仅有 {len(comments)} 条合格短评，需要 2 条；保留原样本"
        )
    result = {
        "source_id": subject_id,
        "source_url": subject_url,
        "title": clean(movie["title"]),
        "year": int(movie["year"]),
        "directors": list(dict.fromkeys(clean(d["name"]) for d in movie["directors"])),
        "tags": list(dict.fromkeys(clean(tag) for tag in movie["genres"])),
        "synopsis": excerpt(movie["intro"], 54),
        "source_rating": movie["rating"]["value"],
        "source_rating_count": movie["rating"]["count"],
        "collected_at": datetime.now(CHINA_TIME).isoformat(timespec="seconds"),
        "comments": comments,
    }
    if not all((result["title"], result["directors"], result["tags"], result["synopsis"])):
        raise ValueError(f"条目缺少必需内容：{subject_id}")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", default=SAMPLE, help="豆瓣电影的数字条目 ID")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "movies.json")
    args = parser.parse_args()
    if any(not re.fullmatch(r"[0-9]+", sid) for sid in args.ids):
        parser.error("条目 ID 必须为数字")

    movies = []
    for subject_id in dict.fromkeys(args.ids):
        if movies:
            time.sleep(1)
        movie = collect(subject_id)
        movies.append(movie)
        print(f"{movie['title']}（{subject_id}），短评 {len(movie['comments'])} 条")
    # 所有条目采集成功后才替换旧样本，中途访问失败不破坏离线数据。
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(movies, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)


if __name__ == "__main__":
    main()
