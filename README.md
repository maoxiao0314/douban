# 新豆瓣 · 电影评分与片单

数据库课程大作业二。访客可以按片名和类型找电影、查看短评和高分榜、浏览公开片单。注册后可以标记观影状态、分别保存评分和短评、给短评点赞、创建片单，以及查看关注用户的动态。

项目用 Flask 渲染页面，用 SQL 直接读写 PostgreSQL 的 13 张业务表和两个普通视图。仓库附带 50 部电影，每部有 20 条真实带星短评。详情页分别展示豆瓣的十分制综合分和本站按个人星级计算的五星均分。首次运行可直接导入归档。[数据来源与采集说明](data/README.md)

## 本地运行

需要 Python 3.12 或以上、uv 和正在运行的 PostgreSQL。服务端须提供 `pg_trgm` 扩展，用于片名搜索。本次验证使用 Python 3.12.16 和 PostgreSQL 18.6。下面的命令适用于 Bash 或 Zsh，请从仓库根目录执行。

### 1. 安装依赖

```sh
uv sync --locked
```

uv 按 `uv.lock` 创建 `.venv` 并安装应用与检查工具。后续命令通过 `uv run` 使用这个环境。

### 2. 配置 PostgreSQL 连接

将主机、端口和账号换成本机实际值。`PGDATABASE` 填本次作业专用库名，首次安装时选一个新名称。使用密码认证时，在 `read` 后输入密码并回车，终端会隐藏输入。

```sh
unset DATABASE_URL
export PGHOST=127.0.0.1
export PGPORT=5432
export PGUSER=postgres
export PGDATABASE=douban_course
IFS= read -rs PGPASSWORD && export PGPASSWORD
```

若已使用 PostgreSQL 的密码文件，可省略最后一行。也可以只设置含目标库名的 `DATABASE_URL`。程序优先读取它，设置后将使用该连接串。自行建库或运行自动化测试的账号需要能连接 `postgres` 库并有 `CREATEDB` 权限。若管理员已准备好空库，可直接用库所有者或具备建表、启用 `pg_trgm` 权限的账号初始化。

### 3. 首次建库、建表、导入样本

```sh
uv run --locked python manage.py create-db
uv run --locked python manage.py init
uv run --locked python manage.py import-data
```

`create-db` 使用第 2 步的库名，同名库已存在时会提示。`init` 在**空库**执行 `schema.sql`，只需一次。已有作业表的库直接进入日常启动，需要更新样本时按下文选择导入方式。`import-data` 默认读取仓库的 `data/movies.json`，空库首次导入应显示 50 部电影、1,000 条短评及其星级。

### 4. 日常启动

每次新开终端，先设置第 2 步的连接，再运行一条命令即可。

```sh
uv run --locked flask --app app run --host 127.0.0.1 --port 5050
```

在浏览器打开 [http://127.0.0.1:5050/](http://127.0.0.1:5050/)，用 `Ctrl+C` 停止。端口已占用时可更换 `--port` 并访问对应地址。默认会话密钥在每次启动时生成，重启后需要重新登录。可通过环境变量 `SECRET_KEY` 设置固定密钥以保留登录。

### 已有数据时如何导入

下面两条命令是两种选择。示例使用随仓库提供的文件，导入新采集文件时将路径换成该文件。

| 目的 | 命令 | 对已有来源评价的影响 |
| --- | --- | --- |
| 普通更新 | `uv run --locked python manage.py import-data data/movies.json` | 新增或更新文件中列出的评价，保留本次未列出的来源评价。 |
| 让某部电影的来源评价与新采集窗口一致 | `uv run --locked python manage.py import-data --replace-source-reviews data/movies.json` | 对文件中获准更新的电影，移除窗口外的来源短评与对应评分。若替换会移除或换号一条已获赞的旧评，整批回滚。 |

两种导入都按**每部电影的采集时间**判断。时间相同或更早就整部跳过，因此对同一份较新文件要在首次导入时选定方式。重导仓库归档应显示导入 0 部、跳过 50 部。本地账号的评分、短评、观影状态、片单、点赞和关注关系均受保护，导入失败会回滚整个文件。[导入事务与用户关联](docs/数据库设计.md#采集时间与导入事务)

### 个人课程 Docker 环境（可选）

本课程仓库放在 Docker Compose 目录的 `work/` 下。使用这一布局时，可在新终端用以下命令代替第 2 步。这里的 `../../.env` 属于外部 Compose 项目，通过 `POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_PORT` 提供实例连接信息。首行清除可能覆盖这些值的旧连接设置。加载后可直接执行第 4 步访问已初始化的课程库。

```sh
unset DATABASE_URL PGHOST PGPORT PGUSER PGPASSWORD
set -a
. ../../.env
set +a
export PGDATABASE=douban_lab2
```

## 测试与检查

配置好 PostgreSQL 连接后，在仓库根目录运行以下命令。四个数据库测试类会在同一实例各自创建随机命名的 `douban_test_…` 临时库，用完自动删除。测试自行建表并读取样本，可以在首次导入作业数据之前运行。

```sh
uv run --locked python -m unittest discover -s tests -v
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check
```

## 演示

1. 搜索“肖申克”进入详情。豆瓣快照为 9.7/10，20 位样本作者中有 2 位打 4 星、18 位打 5 星，本站显示 4.90/5。《小时代》的样本五档都有票，本站均分为 2.40/5。
2. 注册登录后给《肖申克的救赎》标记“看过”，保存 3 星评分。刚导入的样本会从 20 人变为 21 人，均分为 4.81。另写短评再撤回自己的评分，均分恢复为 4.90，短评仍可查看。
3. 在“片单”中创建列表，添加电影及推荐语。用另一个浏览器会话注册第二个账号，可以浏览片单、给第一位用户的短评点赞，并在“我的关注”中找到并关注对方。

## 课程材料

| 材料 | 内容 |
| --- | --- |
| [数据库设计](docs/数据库设计.md) · [建表 SQL](schema.sql) | 13 张表的 ER 图与字段字典，包含拆表、索引、评分统计、导入及事务的设计依据 |
| [数据说明](data/README.md) · [清洗后的样本](data/movies.json) | 选片、采集日期、来源字段、清洗规则及 1,000 份个人星级的分布 |
| [采集脚本](scripts/collect.py) · [导入程序](manage.py) | 从公开电影及短评窗口生成归档，再按采集时间写入 PostgreSQL |
| [测试记录](docs/测试记录.md) | 37 项自动化用例的输入、预期与实际输出，以及独立连接和浏览器实测 |
| [AI 使用日志](docs/AI使用日志.md) | 学生确认的设计、ChatGPT 的参与范围、Codex 提示原文和可追溯的实现改动 |
| [课程原题](docs/大作业二：豆瓣系统开发.pdf) | 功能、技术、评分与提交要求 |

以下截图取自连接 PostgreSQL 的本地网站。片单和推荐语由临时账号通过网站表单创建。

- 《小时代》的 20 份个人评分覆盖五档，登录后的评分和短评各有保存按钮。[电影详情](docs/截图/电影详情.png)
- 目录选“科幻”有 11 部，再输入“流浪地球”得到两部作品。[目录筛选](docs/截图/目录筛选.png)
- 访客可查看片单中的两部电影和对应推荐语。[公开片单](docs/截图/公开片单.png)
