> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 城市观测站异常简报推荐

城市观测值班编辑在系统中处理订阅班次里的观测异常简报候选。以事故簇去重复述。保留临近交班的紧急简报并限制同站点曝光占比。系统给出兼顾预警时效与片区覆盖的交班阅读列表。

## 启动

```sh
docker compose up -d --build
docker compose exec -T app stationbrief status
docker compose exec -T app stationbrief demo
docker compose exec -T app pytest -q
```

本机接口 [API 文档](http://localhost:18207/docs)。服务使用一个本地 SQLite 数据库，Docker 卷 `desk-state` 保存发布和业务回执。`demo` 使用临时库执行开库、提交、变更、复查和切换五步，打印 JSON。演示数据的业务时钟为 2030 年 6 月 5 日。

## 操作

```sh
docker compose exec -T app stationbrief brief-watch --from sample_data/first-bulletin-request.json --groups bulletin-desk
docker compose exec -T app stationbrief history
docker compose exec -T app stationbrief publish --from sample_data/bulletin-change-notice.json
docker compose exec -T app stationbrief switch --generation 1 --cursor 2
```

目录更正后凭原交班回执续办：把上一次 `brief-watch` 输出里的 `receipt` 传给下一次查询，请求体加 `"conversation": "<回执号>"`，或本地 CLI 加 `--conversation <回执号>`。返回的清单会跳过本班次已签的简报，并把风险升级的已签简报重新列为 `relisted`。

```sh
docker compose exec -T app stationbrief brief-watch --from sample_data/first-bulletin-request.json --groups bulletin-desk
docker compose exec -T app stationbrief brief-watch --from next-request.json --groups bulletin-desk --conversation <上一次的 receipt>
```

`publish` 接受 `--from -` 读取标准输入。退出码 2 表示业务字段无法验证，3 表示游标或幂等标记冲突，4 表示输入文件或状态库不可用。JSON 回执的主列表为 `watch_briefing`。在已有数据的库中发布时，应先读取 `status` 并更新变更单里的 `expected_cursor`。

本地 Python 3.12 也可直接运行 `pip install -r requirements.txt`、`pip install --no-deps -e .`、`stationbrief seed` 和 `stationbrief demo`。默认数据库路径 `state/stationbrief.sqlite`，可用环境变量 `APP_DB` 或 CLI `--db` 指定。

## HTTP 入口

`POST /bulletin/brief-watch` 接收查询。读取当期回执用 `GET /bulletin/receipts/{identity}?scope=embankment-desk`。写操作 `POST /bulletin/publications` 和 `POST /bulletin/edition-switch` 需要值班凭据。设置 `.env` 的 `APP_OPERATOR_TOKEN` 及授权组 `APP_OPERATOR_GROUPS` 后重建服务，传 `Authorization: Bearer <值班凭据>`。预览样例所需业务授权组为 `bulletin-desk`。

匿名查询使用 `public` 主体，只读取公开资料。`APP_READERS_JSON` 可配置令牌到 `subject` 和 `groups` 的映射。权限由服务端映射解析。值班端可固定 `at` 回放业务，普通查询由服务端取当前时间。本地 CLI 由持有数据库文件权限的操作者使用。
