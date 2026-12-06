# yangyang-grant-alert-digest

订阅推荐与撤回。服务接收公益拨款公告订阅相关操作，输出可更正和撤回的个性化公告清单。业务规则、数据对象及变化见 [业务说明](DOMAIN.md)。

## 目录结构

```text
├── service/              可通过命令行或 HTTP 调用的 Python 服务
│   ├── __main__.py       python -m service 的启动入口
│   ├── application.py    分派业务动作，在事务中处理幂等回执和审计记录
│   ├── storage.py        管理 SQLite 连接、建表和事务
│   ├── http_api.py       接收 HTTP 请求并返回业务动作的执行结果
│   └── domain/           公益拨款公告订阅的业务规则与数据操作
│       ├── ranking.py    对符合订阅条件的拨款公告排序，核对已推送公告的变更
│       ├── trial.py      试发比较：两榜抽签轮流选榜、收藏均摊计票、赢家驱动发单
│       └── workflow.py   将业务动作名称映射到对应的处理函数
├── fixtures/             存放场景回放所需的 JSON 数据
│   ├── demo.json         按执行顺序列出演示动作、输入和预期结果
│   └── trial-demo.json   试发清单两榜比较、收藏计票与赢家发单的回放
├── tests/                验证业务规则、HTTP 接口和场景回放
├── docs/                 HTTP 接口与运行维护说明
├── DOMAIN.md             说明业务背景、规则和边界条件
├── Dockerfile            构建 Python 服务镜像
└── compose.yaml          配置服务端口、数据库卷和健康检查
```

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 serve
```

使用 Python 3.11.2。CLI、HTTP 服务和测试仅依赖标准库。已有 pytest 的环境可直接执行 `pytest -q`。

## 试发排序比较

`start_trial` 对同一批合格新公告冻结“现有排序”和“截止日优先”两榜，抽签定先手后轮流从榜首挑选未入选公告，得到完整试发顺序；`record_favorite` 每收藏一次计一票，按两种先手情形完整演练并把票均摊给当时挑中该公告的榜。普通清单（`preview_digest` / `deliver_digest`）按得票多的榜排序，平票沿用现有排序；补票与发单并发以先提交为准，翻盘后未发的预览用新赢家，已送达清单重试不改顺序。规则、动作别名与回放见 [试发比较说明](docs/TRIAL.md) 和 `fixtures/trial-demo.json`。

## 容器

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
docker compose down
```

Compose 默认绑定本机端口 19415，命名卷保留数据库。查看 [HTTP 接口](docs/API.md)、[运维说明](docs/OPERATIONS.md)与[业务演示](docs/SCENARIO.md)。
