# 滩涂观测队 · 单队放行页（Flask + SQLite + Docker Compose）

滩涂观测队过了第一段栈道（岸边 → 高地）后，需要确认“走完下一段（高地 → 观察点）并完成观测后，
能不能在潮窗内赶回岸边”。本项目是一个可保存行程、可逐段现场报到、可随潮窗更正实时重算的
**单队放行网页**。

- 路线固定：**岸边(A) → 高地(B) → 观察点(C)**，共 4 次过段：
  `l1out` 段1去程 A→B、`l2out` 段2去程 B→C、`l2back` 段2返程 C→B、`l1back` 段1返程 B→A。
- 所有时刻均为**同一天的整数分钟**（`0–1440`，如 `420 = 07:00`、`1440 = 24:00`）。
- 每段填写一个**当日潮窗** `[开始, 结束]` 与**去程/返程耗时**；观察点另填**固定停留时长**。
- 校验口径：**同一次过段的出发与到达必须完整落在该段同一个潮窗内**
  （`窗始 ≤ 出发` 且 `到达 ≤ 窗终`，到达按“出发 + 耗时”或实到时刻计）。
- **只在岸边和高地等潮**：未出发建议时刻 = `max(就绪时刻, 潮窗开始)`，并显示等待分钟；
  观察点只有固定停留，停留结束即须出发，不在 C 等潮。
- 确认出发时填写实际出发分钟，服务端立即做潮窗闸门校验，不满足则不予记录并给出最晚出发时刻。
- 页面列出每段的出发/到达时刻（实际 vs 建议/推算）、等潮时间、状态与校验说明，以及
  **预计/实际回岸时间**。
- 人在高地时，若续观路线（段2去/返 + 停留 + 段1返程）走不通，页面给出
  **可行折返时刻**（最早折返出发、回到岸边时刻、本潮窗最晚折返出发），并可一键登记段1返程出发；
  若连直接折返都赶不上潮窗，红色横幅明确指出**卡死的具体路段**（段1返程）。
- **潮窗更正即作废尚未出发的建议**：参数版本号 +1、写操作事件，时刻表按新参数与已报到实到时刻
  整体重算；**已经出发/到达的路段记录保留**（历史过段若落在新窗外只告警、不改写）。
- **同一次过段的到达只记一笔**：重复到达提交幂等，保留首次实到（HTML 与 JSON API 均如此）。
- 行程、四次过段记录、操作事件全部存入 **SQLite**；提供 HTML 页面与 JSON API。

## 快速开始（Docker Compose，交付方式）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 容器内 gunicorn 监听 `0.0.0.0:8000`，宿主机映射 `8000:8000`。
- SQLite 数据库持久化在宿主机 `./data/trips.db`（挂载到容器 `/app/data`）。
- 健康检查：`GET /healthz`（compose healthcheck 使用）。
- 停止：`docker compose down`；清除数据：删除 `./data/trips.db*` 后重新启动。
- 可用 `SECRET_KEY=xxx docker compose up -d` 覆盖 Flask 会话密钥。

## 本地直接运行（无需 Docker）

需要 Python 3.11+：

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py                 # 开发服务器 http://127.0.0.1:8000
# 或使用与容器一致的启动方式：
gunicorn -w 1 --threads 8 -b 0.0.0.0:8000 app:app
```

数据库路径可用环境变量 `TIDAL_DB` 覆盖（默认 `<仓库>/data/trips.db`）。

## 页面使用流程

1. **首页 `/`**：填写队伍名（可选）、两段潮窗与四个耗时、观察点停留，点“创建行程并生成放行计划”；
   也可使用三个一键演示情景（队伍已过第一段栈道、人在高地）：
   - **演示A 时间充裕**：全程可行，绿色放行，预计回岸 `07:31`；
   - **演示B 潮窗吃紧**：续观卡在段2返程，琥珀色提示在高地 `05:56` 折返、`06:21` 回岸
     （最晚折返 `07:35`）；
   - **演示C 折返也来不及**：实到高地 `06:20` 已晚于段1返程最晚出发 `06:15`，红色指出
     “无法赶回岸边，卡点在第1段返程（高地→岸边）”。
2. **行程页 `/trips/<id>`**：
   - 顶部横幅给出放行结论与回岸时间、高地决策锚点；
   - “各段出发/到达时刻”表展示建议/实际时刻、等潮与卡点原因；
   - “高地折返方案”卡给出折返时刻并可一键登记；
   - “现场报到”每张路段卡可记录**实际出发**与**实际到达**（分钟，输入框旁实时显示 HH:MM）；
   - “潮窗/参数更正”表单保存后立即重算；
   - “操作记录”列出创建、出发、到达、更正、演示预置等事件。
3. 首页下方列出所有已保存行程及其判定与报到进度。

页面为服务端渲染 + 标准表单（PRG 模式），即使禁用 JavaScript 也能完整操作；
`static/app.js` 只做分钟→时刻的即时提示。

## JSON API（便于联调 / 自测）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/healthz` | 健康检查 |
| `GET` | `/api/trips` | 行程列表（含判定摘要） |
| `POST` | `/api/trips` | 用 JSON 参数创建行程（可带 `team_name`、`shore_ready`、`depart_minute`） |
| `POST` | `/api/trips/demo` | `{"scenario":"easy\|tight\|stranded"}` 载入演示情景 |
| `GET` | `/api/trips/<id>` | 行程 + 过段记录 + 事件 + 完整时刻表 |
| `GET` | `/api/trips/<id>/schedule` | 仅调度结果（横幅、steps、turnback、blocked 等） |
| `POST` | `/api/trips/<id>/parameters` | 更正潮窗/耗时/停留，触发作废重算 |
| `POST` | `/api/trips/<id>/crossings/<key>/depart` | `{"minute":420}` 确认出发（带潮窗闸门） |
| `POST` | `/api/trips/<id>/crossings/<key>/arrive` | `{"minute":435}` 报到到达（幂等） |

`key` 取值：`l1out` / `l2out` / `l2back` / `l1back`。

示例（演示B → 更正潮窗 → 查询）：

```bash
curl -X POST localhost:8000/api/trips/demo -H 'Content-Type: application/json' -d '{"scenario":"tight"}'
curl localhost:8000/api/trips/1/schedule
curl -X POST localhost:8000/api/trips/1/parameters -H 'Content-Type: application/json' \
  -d '{"w1s":300,"w1e":480,"g1":25,"r1":25,"w2s":360,"w2e":470,"g2":20,"r2":25,"stay":45}'
```

## 目录结构

```
.
├── app.py              # Flask 应用工厂、HTML 路由、JSON API、/healthz
├── scheduler.py        # 纯调度核心：参数校验、潮窗包含、排程、卡点与折返诊断、演示情景
├── service.py          # 业务编排：创建/更正/报到/幂等/视图组装（HTML 与 API 共用）
├── storage.py          # SQLite 连接、建表、CRUD 与事件写入
├── requirements.txt    # Flask 3.1.3 + gunicorn 23.0.0
├── Dockerfile          # python:3.12-slim + gunicorn，EXPOSE 8000
├── docker-compose.yml  # 单服务、端口、数据卷、健康检查
├── templates/          # base / index / trip / 404（中文服务端渲染）
├── static/             # style.css、app.js（仅 HH:MM 提示）
├── tests/              # pytest：调度单测 + Flask 端到端 + 交付物校验（29 项）
├── scripts/
│   ├── selftest.sh     # 跑 pytest
│   └── smoke.sh        # 对运行中的服务做 8 组 curl 端到端冒烟
└── data/               # SQLite 数据目录（挂载卷；库文件不入库）
```

## 自测结果（本次交付实测）

实测环境：Linux x86_64，Python 3.11.2，Flask 3.1.3，gunicorn 23.0.0，pytest 9.2.0，PyYAML。

1. **自动化测试**：`python -m pytest tests -q` → **29 passed**
   （`tests/test_scheduler.py` 11 项：时刻换算、参数解析、默认预览、高地等潮、C 点不等潮、
   三个演示情景判定、更正重算、历史窗外告警、潮窗闸门；
   `tests/test_web.py` 14 项：页面/健康检查/404、完整四次过段 happy path、到达幂等、越窗拒绝、
   校验 400、三个演示页内容与折返按钮条件、更正保留记录与版本号、JSON API、列表页；
   `tests/test_delivery.py` 4 项：Compose 结构、Dockerfile 启动命令、依赖锁定、关键文件齐全）。
2. **容器同款启动命令实测**：
   `TIDAL_DB=/tmp/selftest/trips.db gunicorn -w 1 --threads 8 -b 127.0.0.1:8000 app:app`
   启动成功，`GET /healthz` 返回 `{"ok":true}`；`static/style.css`、`static/app.js` 均 200。
3. **`scripts/smoke.sh` 8 组端到端检查全部通过**，关键实测输出：
   - 演示B 页面包含 `建议在高地折返`、`05:56`（折返出发）、`06:21`（回岸）、`07:35`（最晚折返）；
     API 判定 `verdict=turnback, blocked=l2back, turnback 356->381`。
   - 潮窗更正（W2 结束 420→470）后 `verdict=feasible`、卡点消失、第一段实到 `356` 保留、
     `params_rev=2`、事件文案含“作废”“保留”。
   - 新建行程走完四次过段后 `complete=true`，实际回岸 `480`（08:00）。
   - 对已到达段重复报到 `minute=999`：`newly_recorded=false`，首笔 `390` 未被覆盖。
   - 未出发段填 `590`（09:50，W1 终于 600/10:00、耗时 30）被 400 拒绝，提示最晚出发 `09:30`。
   - 演示C 页面/API：`verdict=stranded`，横幅“无法赶回岸边：卡点在第1段返程（高地 → 岸边）”，
     折返方案 `dep=380(06:20) arr=405(06:45) feasible=false latest=375(06:15)`。
4. `docker-compose.yml` 经 PyYAML 解析通过，服务 `tidal-release` 的构建上下文、端口、
   `TIDAL_DB`、`./data` 卷与 healthcheck 均符合预期；全部 Python 文件 `compileall` 通过。

复现方式：

```bash
pip install -r requirements.txt pytest pyyaml
bash scripts/selftest.sh                       # 29 项测试
python app.py &                                # 或 gunicorn ... app:app
BASE_URL=http://127.0.0.1:8000 bash scripts/smoke.sh
```

## 设计假设与待补事项

- **潮窗模型简化**：每个路段当天只维护一个潮窗，去程与返程两次过段都必须各自完整落入该窗口；
  若现场实际是“每段多个潮汐窗口 / 去返不同窗口”，需要把 `trips` 上的 9 个标量参数扩展为
  窗口表（`segment_windows(segment_id, direction, start, end)`），调度器已按窗口对象封装，扩展点明确。
- **Docker 镜像构建未在本沙箱实测**：当前环境没有 `docker` CLI 也没有 Docker 守护进程
  （`/var/run/docker.sock` 不存在），因此未能实际执行 `docker compose up --build`；
  已用与 Dockerfile 中完全相同的 gunicorn 命令 + 锁定版本依赖在本机完成启动与全链路冒烟，
  Compose 文件通过 YAML 校验。**待在有 Docker 的环境执行一次 `docker compose up --build` 验收。**
- 演示定位为单队、单进程：未加登录鉴权与多用户；Compose 采用单 gunicorn worker + 多线程，
  SQLite 开启 WAL 与 busy_timeout，满足演示与小规模使用；高并发需换 PostgreSQL 并加锁。
- 时间限定同一天 `0–1440` 整数分钟，不支持跨午夜潮窗；前端未做浏览器自动化截图，
  界面验证以 Flask 测试客户端、curl 内容断言与静态资源 200 为主。
- 未做删除行程/编辑已到达记录的 UI（到达按规则锁定幂等）；如需管理后台可后续补充。
