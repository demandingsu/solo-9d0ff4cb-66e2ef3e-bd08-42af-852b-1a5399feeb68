# 纸坊耐折次数复测管理系统

纸坊复核耐折次数时换一台检测台复测，避免原读数影响复测结果。Flask + SQLite 网页应用，
支持制样员发片/补发/撤回，两个检测台隔离填报。

## 一、角色与账号

| 角色 | 账号 | 密码 | 权限 |
| --- | --- | --- | --- |
| 制样员 | `prep` | `prep123` | 按纸批发片、对已测原片补发复测片、撤回补片、查看全部台账 |
| 检测台A | `benchA` | `a12345` | 只看/只填分派给 A 台的片 |
| 检测台B | `benchB` | `b12345` | 只看/只填分派给 B 台的片 |

演示密码为明文存储于 SQLite（见“余项与改进”）。

## 二、业务规则与实现对应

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

## 三、Docker Compose 启动（交付方式）

```bash
docker compose up -d --build
# 浏览器打开 http://localhost:8000
docker compose logs -f web
docker compose down          # 停止；数据保留在命名卷 zhifang_data
docker compose down -v       # 同时清空数据库
```

- 镜像基于 `python:3.11-slim`，gunicorn 2 worker 运行 `wsgi:app`；
- SQLite 数据库固定在容器内 `/data/zhifang.db`，挂载到命名卷，重建容器不丢数据；
- 首次启动自动建表并写入三个演示账号（幂等）；
- 自带 `/healthz` 健康检查，compose 已配置 healthcheck。

## 四、无 Docker 环境的本地运行（本次自测方式）

本机沙箱没有 Docker，用系统 Python 3.11 + 用户目录下的 Flask 等效验证：

```bash
# 依赖装在独立目录（不污染系统环境）
python3 -m pip install --target=/tmp/pylibs -r requirements.txt

# 启动（与容器同一入口 wsgi:app，仅换 Flask 开发服务器）
DATABASE_PATH=/workspace/data/demo.db ZHIFANG_PYLIB=/tmp/pylibs \
  python3 -I scripts/run_local.py
# 打开 http://127.0.0.1:8000
```

## 五、自测与实测

两套自动化测试，均使用标准库 + Flask test client / urllib，无需外部服务：

```bash
# 1) 业务规则自测（49 项断言，含填报与撤回交错、越权、迟报、多链并行）
ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/selftest.py

# 2) 真实 HTTP 端到端演示（先按上一节启动服务）
python3 -I tests/http_demo.py
```

本次交付前实测结果：

- `selftest.py`：**49 通过 / 0 失败**（10 个场景组）；
- `http_demo.py`：**13 项检查全部通过**，覆盖发片 → A 台填报 → 两片补发换 B 台 →
  B 台先报一张（取代分支）/ 另一张制样员撤回（撤回分支）→ 撤回被退回 / 迟报被退回；
- 演示库终态：`P0001-R1` tested/140（请求 superseded，原片 120 保留比对），
  `P0002-R1` void（请求 withdrawn，原读数 300 恢复有效）。

开发过程中自测实际发现并修复的 3 个应用缺陷：

1. 待复核期间再次补发时报错文案不正确（校验顺序问题）——已调整为先判 active 请求；
2. 对已填报补片点撤回命中通用“已结束”提示——已改为需求要求的“撤回请求退回”；
3. “原记录，仅供比对”标签因模板只查 active 请求而永不显示——已增加每链最近请求查询。

## 六、目录结构

```
app/
  app.py          # 路由与全部业务规则（事务、状态机、权限）
  db.py           # SQLite 连接、建表、初始账号
  schema.sql      # 表结构（users / pieces / recheck_requests）
  templates/      # 登录、制样台、检测台、错误页
  static/style.css
wsgi.py           # gunicorn 入口
Dockerfile
docker-compose.yml
docker/entrypoint.sh
tests/selftest.py     # Flask test client 49 项断言
tests/http_demo.py    # 真实 HTTP 端到端演示
scripts/run_local.py  # 无 Docker 时的本地启动包装
```

## 七、余项与改进

1. **密码明文**：演示账号明文存库，正式使用应换 `werkzeug.security` 哈希 + 会话加固；
2. **无 CSRF 防护**：表单 POST 未带 CSRF token，生产环境应接入 Flask-WTF；
3. **Docker 未在本机实跑**：沙箱无 docker 命令，compose/Dockerfile 已做静态核对，
   应用本身通过同一 `wsgi:app` 入口在本机完成等效实测，建议在有 Docker 的机器上
   执行一次 `docker compose up -d --build` 做最终确认；
4. 并发写依赖 SQLite 单库事务（`BEGIN IMMEDIATE` + WAL + busy_timeout），适合演示和小规模使用；
5. 未做分页/筛选，试片量很大时台账页需要补分页。
