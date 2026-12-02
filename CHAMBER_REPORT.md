# 调湿箱功能交付报告

- 任务：在制样页新增调湿箱，支持已发未测原片批量入箱/批量取出、开箱重置计时、
  按连续调湿时长与箱外时限判定填报资格、原子整批退回、检测台提交核对、
  参数可配置且重启沿用；Docker Compose 启动并在网页自测交错取片与超时。
- 交付日期：2026-12-02
- 代码位置：`app/chamber.py`（新）、`app/app.py`、`app/db.py`、`app/schema.sql`、
  `app/templates/prep.html`、`app/templates/bench.html`、`app/static/style.css`、
  `docker-compose.yml`、`tests/chamber_selftest.py`（新）、
  `tests/chamber_http_demo.py`（新）、`scripts/chamber_web_check.sh`（新）、`README.md`。

## 一、完成内容（逐条对照需求）

1. **制样页调湿箱卡片**（`prep.html`）：
   - 上部为参数配置表单（调湿时长秒、箱外时限秒、保存），回显当前值与中文时长；
   - 左栏“① 勾选已发未测原片入箱”：表格列出全部 `orig + pending` 且当前不在箱的片，
     每行复选框、片号/纸批/检测台、实时状态徽章（未入箱/提前取出/箱外超时/箱外待填报）
     与时长明细，表头全选；提前取出、超时的片同样出现在此栏，勾选即重新入箱；
   - 右栏“② 箱内在调湿片”：复选框批量取出，每行有服务器起点驱动的秒级计时文本与
     进度条（前端 JS 每秒刷新，仅展示），全选；
   - 下部“开箱与逐片计时记录”：最近 20 次开箱及其每片 `入箱/取出(达标·时长·提前)/留箱重置`
     流水徽章。
2. **计时模型与规则**（`app/chamber.py`，时间戳为 epoch 秒 REAL 落库）：
   - `pieces` 新增 `chamber_state(none/in/out)`、`chamber_since`（当前连续在箱区间起点）、
     `chamber_takeout_at`、`chamber_takeout_dur`、`chamber_takeout_ok`；
   - 每次批量入箱/取出写 `chamber_openings`（kind=enter/takeout、时刻、片数）；
   - 入箱：本批片 `state=in, since=T`；**所有留箱旧片 `since` 也重置为 T** 并写 `reset` 事件；
   - 取出：先校验名单全部在箱；通过后每片按 `T - since` 的**开箱前连续时长**判定
     `duration >= condition_seconds` → 达标取出（ok=1），否则提前取出（ok=0），
     置 `state=out` 与取出时刻/时长；未取出的留箱片同样重置 `since=T` 并写 reset；
   - 资格判定 `evaluate()`：`none` 合格；`in` 退回（须先取出，即使时长已够）；
     `out+ok=0` 提前退回；`out+ok=1` 且 `now-takeout_at > outside_seconds` 超时退回；
     时限内 `valid_out` 合格并给出剩余秒数。
3. **原子整批退回**：取片时任一片不存在或 `chamber_state != 'in'`，在任何 INSERT/UPDATE
   之前抛 `ChamberError`，路由 `BEGIN IMMEDIATE` 事务回滚；失败批次不产生开箱/流水，
   各片 `chamber_since` 等计时字段原样保留。并发下由 SQLite 写锁 + 事务保证跨 worker 安全。
4. **检测台提交核对**（`report_reading`）：在越权/作废/重复填报校验之后、写读数之前
   调用 `chamber.evaluate`；不合格即回滚并 flash
   “`片号` 填报退回：<原因>；该片仍为待测（读数未记录）”，片保持 `pending`、读数为空。
   `bench.html` 对不合格片不渲染填报框，改为红色阻断说明（服务端校验为准，直接 POST 同样退回）；
   合格片照常显示表单。从未入箱片（含全部补片）资格恒合格，原有填报/复测流程零改动。
5. **可配置与持久化**：
   - 新表 `chamber_settings` 单行（id=1），制样页可改两个秒级参数，校验 0~7 天与整数；
     路由同时兼容 `condition_minutes/outside_minutes` 分钟字段；保存后对后续开箱判定与
     检测台核对立即生效；
   - 环境变量 `CHAMBER_CONDITION_SECONDS/CHAMBER_OUTSIDE_SECONDS`（compose 已注入
     默认 60/300）仅在首次建库 seed；
   - 所有计时与配置在 SQLite，进程重启、gunicorn 多 worker、容器重建挂卷均沿用；
   - `db.py::_migrate` 对旧库幂等 `ALTER TABLE ADD COLUMN` 并建 3 张新表、seed 参数，
     多 worker 首启用 `INSERT OR IGNORE` 防账号/参数竞态。
6. **测试与自测**：
   - `tests/chamber_selftest.py`：82 项断言、14 组场景，monkeypatch 时钟做确定性
     交错/超时/重启模拟（同一库新建 `create_app` 实例）；
   - `tests/chamber_http_demo.py`：对真实运行站点走网页表单 + 真实 sleep（参数设 3s/4s），
     覆盖交错取片、提前、达标窗口、超时、混批原子回滚、重入循环、落库核对，
     并带 `verify` 模式供重启后核对；
   - `scripts/chamber_web_check.sh`：用与容器相同的 `gunicorn --workers 2 wsgi:app`
     起全新临时库 → 跑 full → 杀进程同库重启 → 跑 verify → 收尾，输出全程留痕。
7. **文档**：`README.md` 新增 2.2 调湿箱规则映射、更新启动/自测/目录/余项；本报告。

## 二、实测结果（均为本会话真实执行，2026-12-02）

环境：Linux x86_64 沙箱，Python 3.11.2，依赖装在 `/tmp/pylibs`（Flask 3.1.3、
Werkzeug 3.1.9、gunicorn 23.0.0、PyYAML 6.0.4）；**无 docker/podman、无 root、
`unshare -Ur` 被拒（user namespace 不可用）**。

| 验证 | 命令 | 结果 |
| --- | --- | --- |
| 原有业务回归 | `ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/selftest.py` | **49 通过 / 0 失败**（改造前后均跑） |
| 调湿箱确定性自测 | `... python3 -I tests/chamber_selftest.py` | **82 通过 / 0 失败**（C1–C14） |
| 调湿箱真实网页自测+重启 | `ZHIFANG_PYLIB=/tmp/pylibs bash scripts/chamber_web_check.sh` | 脚本退出码 0；阶段一 HTTP **44/44**，重启 verify **8/8**，合计输出 52 个 PASS / 0 FAIL；gunicorn 双 worker 日志正常 |
| 原有 HTTP 端到端回归 | 全新库 + gunicorn:8012 跑 `tests/http_demo.py` | **13/13 全部通过** |
| 旧库迁移 | 复制 `/workspace/data/demo.db`（13 列旧结构）后 `create_app` | 5 个调湿列 + 3 张表补齐；settings=60/300；P0001/P0002/P0001-R1/P0002-R1 数据读数完好；`/prep`、`/bench` 均 200 且含调湿箱 |
| 并发首启迁移 | 4 个进程同时对同一份旧库副本执行 `create_app`（模拟 gunicorn 多 worker 首启竞争） | **4/4 成功**；新列/新表齐全；users 仍为 3（无重复）、settings 单行 60/300、旧 4 片完好（迁移加 `busy_timeout` + 重复列容错） |
| Compose/Dockerfile 静态核对 | PyYAML 解析 + 路径检查 | YAML 合法；端口 8000、卷 `zhifang_data`、healthcheck、`COPY app` 等引用均存在；entrypoint 为 `gunicorn --bind 0.0.0.0:8000 --workers 2 wsgi:app` |

网页自测终态库实际内容（临时库 `/tmp/zhifang-chamber-web-EE76Pf/chamber-web.db`，
参数 3s/4s，9 次开箱）：

- 开箱序列：`enter[1,2] → enter[3](重置1,2) → takeout[1](提前, dur≈1s) →
  takeout[2,3](达标, dur≈4.1s) → enter[1,4] → takeout[1](重入达标) →
  takeout[4](被上一开箱重置, 提前≈1s) → enter[4] → takeout[4](达标)`；
  中间 `takeout[4,3]` 混批（P0004 在箱、P0003 已超时出箱）**整批退回，无开箱记录**。
- 片终态：`P0001 pending/NULL`（首次提前被退、二次达标取出后超时被退、重启后 verify 再退）；
  `P0002 tested/202`（窗口内填报）；`P0003 pending/NULL`（超时退回）；
  `P0004 tested/404`（提前→重入→达标→立即填报）；`P0005 tested/505`（从未入箱直接填报）。
- 流水计数：`enter=6`、`takeout 达标=4 / 提前=2`、`reset=5`，与规则手算一致。
- 重启 verify：新 gunicorn 进程同库启动后，参数仍 3/4、9 次开箱与 P0001 的
  out/达标时刻保留；benchA 对 P0001 提交 999 仍被“超时”退回且读数未落库；
  P0004=404 不受影响。

自测中发现并修复的问题：Werkzeug 3 测试客户端多值表单须用 `{"piece_ids": [...]}`；
一处错误文案引号边界导致断言失败（已改文案包含需求原词“已发未测”）；
HTTP 演示初稿事件计数与一处 SQL 列名错误（已按真实规则修正后全绿）。

## 三、未完成项 / 限制

1. **未能在本沙箱实际执行 `docker compose up`**：环境无 docker CLI/守护进程、无 root、
   禁止 user namespace，无法构建/运行容器。已做到：compose 与 Dockerfile 静态校验通过、
   构建上下文文件齐全、并用容器同款入口 `gunicorn --workers 2 wsgi:app`（含真实进程重启）
   完成全部功能与回归实测。需在有 Docker 的机器上执行
   `docker compose up -d --build` 做最终确认（预期首启自动迁移/建表）。
2. **未做无头浏览器级交互测试**：页面上的全选与秒级计时/进度条是纯展示增强，
   核心流程全部经真实 HTTP 表单 + 服务端渲染 HTML 断言 + SQLite 落库核对覆盖；
   前端 JS 未在浏览器中逐一点击验证。
3. **沿用基线的既有改进项未处理**：演示账号明文密码、无 CSRF token、台账无分页；
   本次未扩大范围改动。
4. **默认参数偏演示化**（60 秒调湿 / 300 秒箱外）：正式工艺需在制样页按实际
   调湿制度设置（秒，上限 7 天）；compose 环境变量仅决定全新库的首次默认值。
5. 仓库内 `data/demo.db` 为基线演示终态库，本次**未就地改写**（迁移在其副本上验证通过）；
   按 README 用该库启动时应用会自动执行幂等迁移。
6. 未创建 git 提交（用户未要求）；所有改动均在工作区文件中。

## 四、复现实验命令（汇总）

```bash
# 依赖（一次性）
python3 /tmp/get-pip.py --user --break-system-packages   # 本沙箱已装到 /tmp/fakehome
HOME=/tmp/fakehome python3 -m pip install --target=/tmp/pylibs -r requirements.txt

# 全部自动化
ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/selftest.py
ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/chamber_selftest.py
ZHIFANG_PYLIB=/tmp/pylibs bash scripts/chamber_web_check.sh

# Docker 主机上的最终确认（本沙箱无法执行）
docker compose up -d --build && curl -s http://localhost:8000/healthz
```
