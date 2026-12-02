# 纸坊耐折次数复测管理系统

纸坊复核耐折次数时换一台检测台复测，避免原读数影响复测结果。Flask + SQLite 网页应用，
支持制样员发片/补发/撤回、两个检测台隔离填报，并在制样页内置**调湿箱**：
已发未测原片可批量入箱调湿、批量取出，按开箱规则计时，检测台提交时核对调湿资格。

## 一、角色与账号

| 角色 | 账号 | 密码 | 权限 |
| --- | --- | --- | --- |
| 制样员 | `prep` | `prep123` | 按纸批发片、调湿箱入箱/取出/参数配置、对已测原片补发复测片、撤回补片、查看全部台账 |
| 检测台A | `benchA` | `a12345` | 只看/只填分派给 A 台的片 |
| 检测台B | `benchB` | `b12345` | 只看/只填分派给 B 台的片 |

演示密码为明文存储于 SQLite（见“余项与改进”）。

## 二、业务规则与实现对应

### 2.1 复测链（原有功能）

| 需求 | 实现位置 |
| --- | --- |
| 制样员按纸批编号发片，自动编号（原片 `P0001`…） | `app.py::create_pieces` |
| 两个检测台各自只能查看分给自己的片号和读数 | `bench_home` 查询带 `bench_no` 过滤；页面不显示别台片号 |
| 检测台只给自己的片填折断次数，越权/重复/负数/非整数均拒绝 | `app.py::report_reading` |
| 已测原片可补发一张**同批**新片，贴新号（`P0001-R1`、`-R2`…）交**另一台**复测 | `app.py::issue_recheck`，目标台自动取另一台 |
| 补片测完或撤回前不能再补发（同一复测链同时只允许一个 active 请求） | 发补片前查 `recheck_requests` active；写操作均在 `BEGIN IMMEDIATE` 事务内 |
| 等待结果时制样页仍列原读数并标“待复核”，其他片照常填报 | 原片状态 `rechecking` 但读数保留；检测台列表不受影响 |
| 先撤回补片：原读数恢复有效，补片号**永久作废**，迟报退回 | `app.py::withdraw_recheck`；补片置 `void`，编号不再重用；作废片填报返回“迟报退回” |
| 补片先填报：改用新读数，原记录保留供比对，撤回请求退回 | 填报补片时请求置 `superseded`；对其撤回返回“撤回请求退回” |
| 所有复测请求留痕（active / withdrawn / superseded） | `recheck_requests` 表 + 制样页“复测请求记录”表 |

片号状态机：`pending 待制片 → tested 已测`；原片在等待复测期间为 `rechecking 待复核`；
作废补片为 `void 已作废`（不可恢复、编号不重用）。

### 2.2 调湿箱（本次新增）

调湿箱只接收**已发未测的原片**（`pieces.piece_type='orig'` 且 `status='pending'`）；
补片与已测出读数的原片不能入箱。时间戳一律用 epoch 秒落库，重启/重建容器后沿用原计时。

| 需求 | 规则与实现 |
| --- | --- |
| 制样页加调湿箱，勾选已发未测原片入箱 | `app/templates/prep.html` 调湿箱卡片①；`POST /prep/chamber/enter` → `app/chamber.py::enter_pieces`；勾选框列出全部未在箱的待测原片（含提前/超时片，可重新入箱） |
| 一次取出几张 | 箱内区复选框 + 全选；`POST /prep/chamber/takeout` → `chamber.py::take_out_pieces`，批量处理 |
| 入箱和取出都算开箱，留箱片从这次开箱重新计时 | 每次批量操作写一条 `chamber_openings`；开箱时刻 `T`：本批片与所有仍在箱片的 `chamber_since` 都置为 `T`，留箱片逐片写 `action='reset'` 流水 |
| 取出按开箱前连续调湿时长判定 | 取出时 `duration = T - chamber_since`（即上一次开箱以来的连续时长）；`duration >= condition_seconds` 判达标（`chamber_takeout_ok=1`），否则为**提前取出**（`ok=0`） |
| 待够时长才可在取出后的规定时间内填报 | 达标取出后 `chamber_takeout_at=T`；检测台提交时 `chamber.evaluate` 核对 `now - takeout_at <= outside_seconds` |
| 提前取出或超时的片可重新入箱 | 入箱名单包含 `early/timeout/valid_out` 的待测原片；重新入箱重置 `chamber_since` 并清掉旧取出结论 |
| 取片时一张已不在箱内 → 整次退回，各片计时照旧 | `take_out_pieces` 先校验全部选中片 `chamber_state='in'`，任一不满足抛 `ChamberError`，路由回滚事务；校验在任何写入之前，失败批次不留开箱/流水，`chamber_since` 等字段不变（自测 C11/W11 实测） |
| 检测台提交时核对资格，在箱/提前/超时都退回，仍为待测 | `report_reading` 在状态校验后调用 `chamber.evaluate`；不合格 flash“填报退回：…；该片仍为待测（读数未记录）”并回滚，`status` 保持 `pending`、`reading` 为空；检测台页面同时隐藏不合格片的填报框并显示原因（服务端强制为准） |
| 从未入箱的片照常填报 | `chamber_state='none'`（旧库迁移行默认值）资格恒合格；原有 49 项业务自测与 13 项 HTTP 演示全部不受影响 |
| 箱外有效填报无需等箱内逐张重计 | 资格逐片独立计算，无全局锁/屏障；自测 C13/W13 验证 P0005/P0004 箱外填报成功时其他片仍在箱 |
| 调湿时长和箱外时限可配置，重启沿用 | 制样页参数卡片 `POST /prep/chamber/settings`（秒；也兼容 `condition_minutes/outside_minutes` 分钟字段）；单行表 `chamber_settings`；环境变量 `CHAMBER_CONDITION_SECONDS/CHAMBER_OUTSIDE_SECONDS` 仅首次建库 seed；参数与计时均在 SQLite，重启进程/容器后保留（C13 双应用实例 + W 阶段二真实重启实测） |
| 核对实际改动 | `chamber_openings`（开箱）+ `chamber_events`（每片 enter/takeout/reset、时长、是否达标），制样页“开箱与逐片计时记录”表展示；HTTP 自测直接只读查库核对 |

调湿片资格状态（`chamber.evaluate`）：

- `none 未入箱`：可正常填报；
- `in 在箱调湿`：不可填报（即使累计时长已够，也必须先由制样员取出）；
- `early 提前取出`：开箱前连续时长不足，不可填报，可重新入箱；
- `timeout 箱外超时`：达标取出但超过箱外时限，不可填报，可重新入箱；
- `valid_out 箱外待填报`：达标且在时限内，可填报（页面显示剩余时间）。

## 三、Docker Compose 启动（交付方式）

```bash
docker compose up -d --build
# 浏览器打开 http://localhost:8000
docker compose logs -f web
docker compose down          # 停止；数据保留在命名卷 zhifang_data
docker compose down -v       # 同时清空数据库
```

- 镜像基于 `python:3.11-slim`，gunicorn 2 worker 运行 `wsgi:app`（`docker/entrypoint.sh`）；
- SQLite 数据库固定在容器内 `/data/zhifang.db`，挂载到命名卷，重建容器不丢数据；
- 首次启动自动建表、幂等迁移旧库（`pieces` 增补调湿列、新建 3 张调湿表）并写入三个演示账号；
- Compose 注入 `CHAMBER_CONDITION_SECONDS=60`、`CHAMBER_OUTSIDE_SECONDS=300` 作为首次默认值，
  之后以制样页保存的数据库配置为准；
- 自带 `/healthz` 健康检查，compose 已配置 healthcheck。

> 本开发沙箱**没有 docker 命令、没有守护进程且禁止用户命名空间**，无法在此实际执行
> `docker compose up`；已对 `docker-compose.yml`/`Dockerfile` 做 YAML 与构建上下文静态核对，
> 并用与容器完全相同的入口 `gunicorn --workers 2 wsgi:app` 在本机完成全部网页实测
> （见第五节）。建议在有 Docker 的机器上执行一次 `docker compose up -d --build` 做最终确认。

## 四、无 Docker 环境的本地运行（本次自测方式）

本机沙箱无 Docker、系统 Python 无 pip/Flask，先把依赖装到独立目录（不污染系统环境）：

```bash
python3 /tmp/get-pip.py --user --break-system-packages   # 或任意可用 pip
HOME=/tmp/fakehome python3 -m pip install --target=/tmp/pylibs -r requirements.txt

# 启动（与容器同一入口 wsgi:app；也可用 scripts/run_local.py 的 Flask 开发服务器）
DATABASE_PATH=/workspace/data/demo.db ZHIFANG_PYLIB=/tmp/pylibs \
  python3 -I scripts/run_local.py
# 打开 http://127.0.0.1:8000
```

调湿箱网页自测使用秒级短参数（脚本会通过网页把参数设为 3 秒/4 秒），无需长时间等待。

## 五、自测与实测

三套自动化测试，均使用标准库 + Flask test client / urllib，无需外部服务：

```bash
# 1) 原有业务规则自测（49 项断言，含填报与撤回交错、越权、迟报、多链并行）
ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/selftest.py

# 2) 调湿箱确定性业务自测（82 项断言，可控时钟；14 个场景组 C1~C14）
ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/chamber_selftest.py

# 3) 调湿箱真实 HTTP 网页自测编排：gunicorn(2 worker) 起全新临时库 →
#    交错入箱/取片/超时/原子回滚（真实 sleep 约 30 秒，44 项检查）→
#    杀进程同库重启 → verify 模式核对重启沿用（8 项检查）
ZHIFANG_PYLIB=/tmp/pylibs bash scripts/chamber_web_check.sh

# 4) 原有真实 HTTP 端到端演示（需先按第四节启动服务；本次另用全新库 + gunicorn 复跑）
python3 -I tests/http_demo.py http://127.0.0.1:8000
```

本次交付前实测结果（2026-12-02，沙箱 Python 3.11.2 + Flask 3.1.3 + gunicorn 23.0.0）：

- `tests/selftest.py`：**49 通过 / 0 失败**（10 个场景组，改造后回归无破坏）；
- `tests/chamber_selftest.py`：**82 通过 / 0 失败**（C1 参数配置/校验/分钟兼容；
  C2 发片；C3 首次入箱留痕；C4 非法入箱拒绝；C5 入箱开箱重置留箱片；
  C6 提前取出+留箱重置；C7 检测台退回提前片且隐藏表单；C8 达标批量取出；
  C9 时限内填报成功/超时退回；C10 提前片重入→达标→超时；
  C11 混批原子回滚、计时照旧、无开箱留痕；C12 在箱退回/从未入箱与补片照常；
  C13 改配置 + 新建应用实例模拟重启，参数与原计时沿用、箱外填报不等箱内；
  C14 检测台操作调湿箱 403）；
- `scripts/chamber_web_check.sh`（真实 gunicorn 双 worker + 真实 HTTP + 真实 sleep +
  只读 SQLite 核对 + 真实进程重启）：阶段一 **44/44 通过**，重启后阶段二 **8/8 通过**；
  终态库核对：`P0002 tested/202`、`P0004 tested/404`（提前取出→重入→达标→填报）、
  `P0005 tested/505`（从未入箱），`P0001/P0003` 仍 `pending/NULL`（分别因提前/超时被退回）；
  9 次开箱、流水 `enter=6 / takeout 达标4+提前2 / reset=5`，失败的整批退回未留开箱；
- `tests/http_demo.py` 对改造后代码 + 全新库 + gunicorn 复跑：**13/13 全部通过**；
- 旧版 `data/demo.db`（13 列旧 `pieces`、无调湿表）副本迁移验证：自动补齐 5 列与
  3 张表、seed 参数 60/300，原有 4 条片数据与读数完好，`/prep`、`/bench` 均 200；
- 并发迁移压测：4 个进程同时对同一旧库副本执行 `create_app`（模拟 gunicorn 多 worker
  首启），4/4 成功，表结构齐全、账号无重复、旧数据完好；
- `docker-compose.yml` YAML 解析通过，`Dockerfile` 全部 `COPY` 源路径存在，
  entrypoint 入口与本地实测命令一致。

开发过程中自测实际发现并修复的问题：

1. 新版 Werkzeug 测试客户端不接受 `data=[(k,v),...]`，改用 `data={"piece_ids": [...]}`
   多值映射（仅测试脚本）；
2. 提前取出报错文案与需求关键词“已发未测”引号边界不一致，已调整为包含
   “当前状态不是‘已发未测’”；
3. HTTP 演示初稿的事件计数/重置查询有误（漏算一次重入、误用列名），已按真实规则修正，
   最终落库计数与脚本断言完全一致。

## 六、目录结构

```
app/
  app.py          # 路由与全部业务规则（事务、状态机、权限、调湿箱路由与提交核对）
  chamber.py      # 【新】调湿箱计时/资格判定/入箱取出原子操作/开箱流水
  db.py           # SQLite 连接、建表、旧库幂等迁移、初始账号与参数 seed
  schema.sql      # 表结构（users / pieces[含调湿列] / recheck_requests /
                  #   chamber_settings / chamber_openings / chamber_events）
  templates/      # 登录、制样台（含调湿箱卡片）、检测台（含资格提示）、错误页
  static/style.css
wsgi.py           # gunicorn 入口
Dockerfile
docker-compose.yml
docker/entrypoint.sh
tests/selftest.py          # 原有业务自测 49 项
tests/chamber_selftest.py  # 【新】调湿箱确定性自测 82 项
tests/chamber_http_demo.py # 【新】调湿箱真实 HTTP 交错/超时/重启演示（full|verify）
tests/http_demo.py         # 原有真实 HTTP 端到端演示 13 项
scripts/run_local.py       # 无 Docker 时的本地启动包装
scripts/chamber_web_check.sh  # 【新】gunicorn 网页自测 + 重启核对编排
CHAMBER_REPORT.md          # 【新】本次调湿箱交付报告（完成内容/实测/未完成项）
```

## 七、余项与改进

1. **Docker 未在本沙箱实跑**：环境无 docker/podman、无 root 且 user namespace 被禁，
   Compose 仅完成静态核对；应用已用同一 `wsgi:app` + gunicorn 2 worker 等效实测，
   建议在 Docker 主机执行 `docker compose up -d --build` 做最终确认；
2. **密码明文**：演示账号明文存库，正式使用应换 `werkzeug.security` 哈希 + 会话加固；
3. **无 CSRF 防护**：表单 POST 未带 CSRF token，生产环境应接入 Flask-WTF；
4. **网页 JS 仅做展示**：箱内秒级计时/进度条/全选是前端增强，资格判定一律以服务器
   时间与事务为准；本次网页自测通过 urllib 表单 + HTML/落库断言完成，未使用无头浏览器；
5. 并发写依赖 SQLite 单库事务（`BEGIN IMMEDIATE` + WAL + busy_timeout），
   取片原子性在多 worker 下同样成立（校验在写前、整事务回滚），适合演示和小规模使用；
6. 默认调湿 60 秒 / 箱外 300 秒仅为演示与自测便利，正式纸样调湿应在制样页按工艺设定
   （秒为单位，上限 7 天）；未做分页/筛选，试片量很大时台账页需要补分页。
