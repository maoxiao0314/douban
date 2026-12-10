# 新豆瓣 · 电影评分与片单

数据库课程大作业二。访客可以按片名和类型找电影，查看星级分布、短评、高分榜与公开片单。注册后可以标记观影状态、打分、写短评、给短评点赞、创建片单，并查看关注的人的最新评价。

系统用 Flask 渲染 HTML，所有业务记录由 PostgreSQL 保存。仓库收录 **50 部豆瓣电影，每部 20 条真实带星短评**，涉及 48 位导演、19 种类型和 634 位来源作者。首次启动可直接从文件导入全部 1,000 条短评及个人星级。[采集来源与清洗规则](data/README.md)

## 本地运行

需要 uv、Python 3.12 或以上，以及能连接的 PostgreSQL。课程环境已用 Docker PostgreSQL 18.6 验证，镜像提供建表所用的 `pg_trgm` 扩展。以下命令在仓库根目录执行。

**1. 安装环境并连接现有容器。** 本机课程仓库位于 Docker Compose 目录的 `work/` 下，直接加载该目录已有的账号和端口。

```sh
uv sync --locked
set -a
. ../../.env
set +a
export PGDATABASE=douban_lab2
```

换一台机器时，跳过加载 `../../.env` 的三行，按实际连接设置 `PGHOST`、`PGPORT`、`PGUSER`、`PGPASSWORD`、`PGDATABASE`。也可设置带库名的 `DATABASE_URL`，它优先于上述变量。默认地址为 `127.0.0.1:5432`，默认目标库为 `douban_lab2`。执行建库的账号需要有 `CREATEDB` 权限。

**2. 首次建库、建表、导入。**

```sh
uv run --locked python manage.py create-db
uv run --locked python manage.py init
uv run --locked python manage.py import-data
```

`init` 在新库执行根目录的 `schema.sql`，只需一次。空库首次导入样本会显示 50 部电影、1,000 条短评及其星级，重导会显示导入 0 部、跳过 50 部。

已有旧样本的库，若需与仓库归档对应，在首次导入新文件时执行 `uv run --locked python manage.py import-data --replace-source-reviews`。普通导入保留先前窗口独有的来源评价，显式替换只在条目的采集时间更新时清理退出窗口的来源评价。若会影响已获赞的旧评，整批回滚。两种方式都保留本地用户的业务记录及作者关注关系。[导入规则](docs/数据库设计.md#采集时间与导入事务)

**3. 启动网站。** 此后重开终端只需载入上述连接配置并执行这一行。

```sh
uv run --locked flask --app app run --host 127.0.0.1 --port 5050
```

在浏览器打开 [本地电影目录](http://127.0.0.1:5050/)，按 `Ctrl+C` 停止。每次启动默认生成新的会话签名密钥，重启后重新登录即可；需要跨重启保留登录时，可通过环境变量 `SECRET_KEY` 指定自己的固定密钥。

## 演示

1. 搜索“肖申克”进入详情。豆瓣快照为 9.7/10。归档的 20 位作者中，2 位打 4 星，18 位打 5 星，本站显示 4.90/5。《小时代》在同批样本里五档都有票，本站均分为 2.40/5。
2. 在刚导入的样本上注册并登录，给《肖申克的救赎》标记“看过”，选择 3 星并点“保存评分”。该片变为 21 人、均分 4.81。另写短评并保存，评分人数和均分仍为 21 人、4.81。撤回评分后，均分恢复到 4.90，短评仍可在详情和个人页查看。
3. 在“片单”中创建列表，添加两部电影并写推荐语。另用一个浏览器会话注册第二个账号，可浏览片单、点赞，并在“我的关注”中找到第一位用户，查看其动态和粉丝变化。

## 测试与课程材料

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check
uv run --locked python -m unittest discover -s tests -v
```

测试在同一 PostgreSQL 实例里创建临时数据库，结束后自动删除。运行测试的账号同样需要建库权限。

| 材料 | 内容 |
| --- | --- |
| [数据库设计](docs/数据库设计.md) · [schema.sql](schema.sql) | ER 图、逐字段字典、约束与索引、统计与动态视图 |
| [数据库设计审查](docs/数据库设计审查.md) · [AI 使用日志](docs/AI使用日志.md) | 学生的设计判断、三阶段提示、实现分工及实测结果 |
| [采集脚本](scripts/collect.py) · [清洗后的数据](data/movies.json) · [导入程序](manage.py) | 公开来源、清洗与署名、事务导入 |
| [测试记录](docs/测试记录.md) | 测试步骤、输入、预期和实际结果 |
| [项目完成报告 PDF](docs/项目完成报告.pdf) · [Markdown 版](docs/项目完成报告.md) | 阶段性提交件，最终统一整理。当前评分与短评接口见[数据库设计](docs/数据库设计.md#本站评分与短评的写入) |
| [课程原题](docs/大作业二：豆瓣系统开发.pdf) | 原始功能、技术、评分与提交要求 |
