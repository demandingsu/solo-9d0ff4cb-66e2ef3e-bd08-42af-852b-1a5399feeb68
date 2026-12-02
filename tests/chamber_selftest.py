"""调湿箱业务自测：确定性时钟覆盖交错入箱/取片、开箱重置、资格退回、
整批原子回滚、配置生效与重启沿用计时。

用法（与 selftest.py 一致）：
    ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/chamber_selftest.py

断言失败即抛 AssertionError 并以非零码退出。
"""
import os
import sys
import tempfile

_extra_libs = os.environ.get("ZHIFANG_PYLIB")
if _extra_libs:
    sys.path.insert(0, _extra_libs)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
import app.chamber as chamber  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def main():
    tmpdir = tempfile.mkdtemp(prefix="zhifang-chamber-")
    db_path = os.path.join(tmpdir, "chamber.d")

    # ---- 可控时钟：所有计时判定都走 chamber.now_ts ----
    clock = {"t": 1_000_000.0}
    chamber.now_ts = lambda: clock["t"]  # type: ignore[assignment]

    app = create_app(database=db_path)
    c = app.test_client()

    with app.app_context():
        from app.db import get_db

        db = get_db()

        def q1(sql, args=()):
            return db.execute(sql, args).fetchone()

        def qall(sql, args=()):
            return db.execute(sql, args).fetchall()

        def login(client, u, p):
            return client.post("/login", data={"username": u, "password": p},
                               follow_redirects=True)

        def logout(client):
            return client.post("/logout", follow_redirects=True)

        def enter(client, *ids):
            return client.post(
                "/prep/chamber/enter",
                data={"piece_ids": [str(i) for i in ids]},
                follow_redirects=True,
            ).data.decode()

        def takeout(client, *ids):
            return client.post(
                "/prep/chamber/takeout",
                data={"piece_ids": [str(i) for i in ids]},
                follow_redirects=True,
            ).data.decode()

        def set_settings(client, cond, win, **extra):
            data = {"condition_seconds": str(cond), "outside_seconds": str(win)}
            data.update({k: str(v) for k, v in extra.items()})
            return client.post("/prep/chamber/settings", data=data,
                               follow_redirects=True).data.decode()

        def advance(seconds):
            clock["t"] += seconds

        print("== C1. 调湿参数可配置、校验与分钟兼容 ==")
        login(c, "prep", "prep123")
        html = c.get("/prep").data.decode()
        check("制样页出现调湿箱区块", "调湿箱" in html and "勾选入箱" in html
              and "取出勾选片" in html)
        check("参数表单默认值存在", 'name="condition_seconds"' in html
              and 'name="outside_seconds"' in html)
        r = set_settings(c, "abc", 200)
        check("非整数秒配置被拒", "必须是整数秒" in r)
        check("非法配置未落库（默认 60/300）",
              q1("SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1")
              is not None
              and q1("SELECT condition_seconds FROM chamber_settings WHERE id=1")["condition_seconds"] == 60)
        r = set_settings(c, -5, 200)
        check("负时长配置被拒", "须在 0~" in r)
        r = set_settings(c, 100, 200)
        check("合法配置保存成功并提示重启沿用",
              "调湿参数已保存" in r and "重启后沿用" in r)
        row = q1("SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1")
        check("库中参数为 100/200 秒", row["condition_seconds"] == 100
              and row["outside_seconds"] == 200)
        html = c.get("/prep").data.decode()
        check("表单回显新参数", 'value="100"' in html and 'value="200"' in html)
        # 兼容以分钟提交
        r = c.post("/prep/chamber/settings",
                   data={"condition_minutes": "2", "outside_minutes": "3"},
                   follow_redirects=True).data.decode()
        check("分钟字段兼容（2分/3分 → 120/180 秒）", "调湿参数已保存" in r)
        row = q1("SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1")
        check("分钟换算落库 120/180", row["condition_seconds"] == 120
              and row["outside_seconds"] == 180)
        set_settings(c, 100, 200)

        print("== C2. 发片：4+3 张给 A，1 张给 B；一张 A 片先测 ==")
        c.post("/prep/pieces", data={"batch_no": "ZC1", "bench_no": "A", "count": "4"})
        c.post("/prep/pieces", data={"batch_no": "ZC2", "bench_no": "A", "count": "3"})
        c.post("/prep/pieces", data={"batch_no": "ZC3", "bench_no": "B", "count": "1"})
        pieces = qall("SELECT * FROM pieces ORDER BY id")
        check("共 8 张原片 P0001..P0008",
              [p["code"] for p in pieces] == [f"P{i:04d}" for i in range(1, 9)])
        p1, p2, p3, p4, p5, p6, p7, p8 = pieces
        logout(c)
        login(c, "benchA", "a12345")
        r = c.post(f"/bench/report/{p4['id']}", data={"reading": "500"},
                   follow_redirects=True).data.decode()
        check("P0004 未入箱直接填报 500 成功", "折断次数 500 已记录" in r)
        logout(c)
        login(c, "prep", "prep123")

        print("== C3. 首次入箱 [P0001,P0002]，留痕 ==")
        clock["t"] = 1_000_000.0
        r = enter(c, p1["id"], p2["id"])
        check("入箱提示成功并列片号", "已入箱 2 张" in r and "P0001" in r and "P0002" in r)
        a = q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (p1["id"],))
        b = q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (p2["id"],))
        check("P0001/P0002 在箱且起点=T0",
              a["chamber_state"] == "in" and a["chamber_since"] == 1_000_000.0
              and b["chamber_state"] == "in" and b["chamber_since"] == 1_000_000.0)
        op = q1("SELECT * FROM chamber_openings ORDER BY id DESC LIMIT 1")
        check("记录一次 enter 开箱（2 片）", op["kind"] == "enter" and op["piece_count"] == 2)
        evs = qall("SELECT action, piece_id FROM chamber_events WHERE opening_id=?", (op["id"],))
        check("逐片 enter 流水 2 条",
              sorted((e["action"], e["piece_id"]) for e in evs)
              == [("enter", p1["id"]), ("enter", p2["id"])])
        html = c.get("/prep").data.decode()
        check("网页箱内区列出 P0001/P0002", "箱内在调湿片" in html
              and 'name="piece_ids" value="1"' in html and 'value="2"' in html)

        print("== C4. 非法入箱整批拒绝（已测原片 / 重复在箱），无改动 ==")
        before = q1("SELECT COUNT(*) c FROM chamber_openings")["c"]
        r = enter(c, p4["id"])
        check("已测原片不能入箱", "不是“已发未测”" in r and "整批退回" in r)
        r = enter(c, p1["id"])
        check("已在箱片重复入箱被拒", "已在调湿箱内" in r and "整批退回" in r)
        check("拒绝后没有新增开箱记录", q1("SELECT COUNT(*) c FROM chamber_openings")["c"] == before)
        check("P0004 仍从未入箱", q1("SELECT chamber_state FROM pieces WHERE id=?", (p4["id"],))["chamber_state"] == "none")

        print("== C5. 再入 P0003：入箱也算开箱，留箱 P0001/P0002 重新计时 ==")
        advance(100)  # T=1000100
        r = enter(c, p3["id"])
        check("入箱 P0003 成功", "已入箱 1 张" in r and "重置 2 张" in r)
        for pid in (p1["id"], p2["id"], p3["id"]):
            row = q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (pid,))
            check(f"P{pid:04d} 起点统一重置到 T1=1000100（在箱）",
                  row["chamber_state"] == "in" and row["chamber_since"] == 1_000_100.0)
        op2 = q1("SELECT * FROM chamber_openings ORDER BY id DESC LIMIT 1")
        check("第二次开箱为 enter", op2["kind"] == "enter" and op2["piece_count"] == 1)
        resets = qall("SELECT piece_id FROM chamber_events WHERE opening_id=? AND action='reset'",
                      (op2["id"],))
        check("留箱片 P0001/P0002 各写一条 reset 流水",
              sorted(e["piece_id"] for e in resets) == sorted([p1["id"], p2["id"]]))

        print("== C6. 提前取出 P0001（开箱前仅 50 秒 < 100），留箱片再次重置 ==")
        advance(50)  # T=1000150
        r = takeout(c, p1["id"])
        check("取片提示含提前取出与实际时长",
              "提前取出 1 张：P0001" in r and "50 秒" in r and "不足调湿时长" in r)
        row = q1("SELECT * FROM pieces WHERE id=?", (p1["id"],))
        check("P0001 状态 out / 未达标 / 连续 50 秒 / 取出时刻 T2",
              row["chamber_state"] == "out" and row["chamber_takeout_ok"] == 0
              and abs(row["chamber_takeout_dur"] - 50.0) < 1e-6
              and row["chamber_takeout_at"] == 1_000_150.0)
        for pid in (p2["id"], p3["id"]):
            row = q1("SELECT chamber_since FROM pieces WHERE id=?", (pid,))
            check(f"留箱 P{pid:04d} 计时重置到 T2=1000150", row["chamber_since"] == 1_000_150.0)
        op3 = q1("SELECT * FROM chamber_openings ORDER BY id DESC LIMIT 1")
        ev = q1("SELECT * FROM chamber_events WHERE opening_id=? AND piece_id=?",
                (op3["id"], p1["id"]))
        check("取出流水记录 duration=50 qualified=0",
              ev["action"] == "takeout" and abs(ev["duration"] - 50.0) < 1e-6
              and ev["qualified"] == 0)

        print("== C7. 检测台提交核对：提前取出片退回且仍待测，页面隐藏填报框 ==")
        logout(c)
        login(c, "benchA", "a12345")
        html = c.get("/bench").data.decode()
        check("A 台页面显示 P0001 提前取出", "P0001" in html and "提前取出" in html)
        check("提前取出片不渲染填报表单", f'action="/bench/report/{p1["id"]}"' not in html)
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "111"},
                   follow_redirects=True).data.decode()
        check("提交被退回：提前取出 + 仍为待测",
              "填报退回" in r and "提前取出" in r and "仍为待测" in r)
        row = q1("SELECT status, reading FROM pieces WHERE id=?", (p1["id"],))
        check("退回后 P0001 仍 pending 且无读数",
              row["status"] == "pending" and row["reading"] is None)
        logout(c)
        login(c, "prep", "prep123")

        print("== C8. 够时长批量取出 P0002/P0003（连续 110 秒 ≥ 100） ==")
        advance(110)  # T=1000260，P0002/P0003 自 T2 起 110 秒
        r = takeout(c, p2["id"], p3["id"])
        check("提示达标 2 张并给出箱外时限",
              "达标 2 张：P0002、P0003" in r and "箱外时限" in r and "3 分钟 20 秒" in r)
        for pid in (p2["id"], p3["id"]):
            row = q1("SELECT chamber_state, chamber_takeout_ok, chamber_takeout_at,"
                     " chamber_takeout_dur FROM pieces WHERE id=?", (pid,))
            check(f"P{pid:04d} 达标取出 ok=1 @T3 dur=110",
                  row["chamber_state"] == "out" and row["chamber_takeout_ok"] == 1
                  and row["chamber_takeout_at"] == 1_000_260.0
                  and abs(row["chamber_takeout_dur"] - 110.0) < 1e-6)
        check("箱内已空", q1("SELECT COUNT(*) c FROM pieces WHERE chamber_state='in'")["c"] == 0)

        print("== C9. 箱外时限内 P0002 填报成功；P0003 超时限被退回 ==")
        advance(10)  # T=1000270，P0002 取出后 10 秒 ≤ 200
        logout(c)
        login(c, "benchA", "a12345")
        r = c.post(f"/bench/report/{p2['id']}", data={"reading": "222"},
                   follow_redirects=True).data.decode()
        check("时限内 P0002 填报 222 成功", "P0002 折断次数 222 已记录" in r)
        row = q1("SELECT status, reading, tested_by FROM pieces WHERE id=?", (p2["id"],))
        check("P0002 落库 tested/222/检测台A",
              row["status"] == "tested" and row["reading"] == 222
              and row["tested_by"] == 2)  # users: prep=1, benchA=2, benchB=3
        advance(191)  # T=1000461，P0003 取出后 201 秒 > 200
        r = c.post(f"/bench/report/{p3['id']}", data={"reading": "303"},
                   follow_redirects=True).data.decode()
        check("超箱外时限 P0003 被退回（超时）",
              "填报退回" in r and "超时" in r and "超过箱外填报时限" in r)
        row = q1("SELECT status, reading FROM pieces WHERE id=?", (p3["id"],))
        check("P0003 仍 pending 无读数", row["status"] == "pending" and row["reading"] is None)
        logout(c)
        login(c, "prep", "prep123")

        print("== C10. 提前片 P0001 重新入箱 → 达标取出 → 超时再退回 ==")
        advance(39)  # T=1000500
        r = enter(c, p1["id"])
        check("提前取出片可重新入箱", "已入箱 1 张：P0001" in r)
        check("P0001 重新在箱且起点更新",
              q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (p1["id"],))
              ["chamber_since"] == 1_000_500.0)
        advance(101)  # T=1000601，连续 101 ≥ 100
        r = takeout(c, p1["id"])
        check("重新调湿后达标取出", "达标 1 张：P0001" in r)
        advance(201)  # T=1000802，箱外 201 > 200
        logout(c)
        login(c, "benchA", "a12345")
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "112"},
                   follow_redirects=True).data.decode()
        check("二次取出后超时填报被退回", "超时" in r and "填报退回" in r)
        check("P0001 仍待测", q1("SELECT status, reading FROM pieces WHERE id=?", (p1["id"],))
              ["status"] == "pending")
        logout(c)
        login(c, "prep", "prep123")

        print("== C11. 取片原子性：混有不在箱片 → 整批退回，各片计时照旧 ==")
        clock["t"] = 1_000_900.0
        r = enter(c, p5["id"], p6["id"])
        check("P0005/P0006 入箱", "已入箱 2 张" in r)
        openings_before = q1("SELECT COUNT(*) c FROM chamber_openings")["c"]
        max_op_before = q1("SELECT MAX(id) m FROM chamber_openings")["m"]
        advance(50)  # T=1000950
        r = takeout(c, p5["id"], p3["id"])  # p5 在箱，p3 已取出（超时态）
        check("混合批次整批退回提示",
              "取片整批退回" in r and "P0003 已不在调湿箱内" in r and "各片计时照旧" in r)
        check("退回后开箱记录数不变",
              q1("SELECT COUNT(*) c FROM chamber_openings")["c"] == openings_before)
        check("退回后最大开箱 id 不变（失败批次未留开箱）",
              q1("SELECT MAX(id) m FROM chamber_openings")["m"] == max_op_before)
        row5 = q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (p5["id"],))
        row6 = q1("SELECT chamber_state, chamber_since FROM pieces WHERE id=?", (p6["id"],))
        check("P0005 仍在箱且起点仍是入箱时刻 T=1000900（计时照旧）",
              row5["chamber_state"] == "in" and row5["chamber_since"] == 1_000_900.0)
        check("P0006 同样未被失败开箱重置",
              row6["chamber_state"] == "in" and row6["chamber_since"] == 1_000_900.0)
        row3 = q1("SELECT chamber_state, chamber_takeout_at FROM pieces WHERE id=?", (p3["id"],))
        check("P0003 保持超时取出态与原取出时刻",
              row3["chamber_state"] == "out" and row3["chamber_takeout_at"] == 1_000_260.0)
        ev_count_p5 = q1("SELECT COUNT(*) c FROM chamber_events WHERE piece_id=?", (p5["id"],))["c"]
        check("P0005 流水仍只有 1 条入箱（失败批次无流水）", ev_count_p5 == 1)
        r = takeout(c, p5["id"], 999999)
        check("含不存在片号整批退回", "不存在" in r and "整批退回" in r)
        r = c.post("/prep/chamber/takeout", data={}, follow_redirects=True).data.decode()
        check("空勾选取片被提示先勾选", "请先勾选要取出的在箱片" in r)
        check("空勾选后 P0005 计时仍不变",
              q1("SELECT chamber_since FROM pieces WHERE id=?", (p5["id"],))
              ["chamber_since"] == 1_000_900.0)

        print("== C12. 在箱片提交退回；从未入箱片与补片照常填报 ==")
        clock["t"] = 1_000_960.0
        logout(c)
        login(c, "benchA", "a12345")
        r = c.post(f"/bench/report/{p5['id']}", data={"reading": "505"},
                   follow_redirects=True).data.decode()
        check("在箱 P0005 提交被退回（在箱）", "填报退回" in r and "仍在调湿箱内" in r)
        check("P0005 仍 pending 无读数",
              q1("SELECT status, reading FROM pieces WHERE id=?", (p5["id"],))
              ["reading"] is None)
        logout(c)
        login(c, "benchB", "b12345")
        r = c.post(f"/bench/report/{p8['id']}", data={"reading": "888"},
                   follow_redirects=True).data.decode()
        check("从未入箱的 B 台原片 P0008 照常填报 888", "P0008 折断次数 888 已记录" in r)
        logout(c)
        login(c, "prep", "prep123")
        r = c.post(f"/prep/recheck/{p4['id']}", follow_redirects=True).data.decode()
        check("P0004 补发 P0004-R1 交 B 台", "P0004-R1" in r and "改交检测台B" in r)
        r1 = q1("SELECT * FROM pieces WHERE code='P0004-R1'")
        logout(c)
        login(c, "benchB", "b12345")
        r = c.post(f"/bench/report/{r1['id']}", data={"reading": "555"},
                   follow_redirects=True).data.decode()
        check("补片从未入箱，填报 555 不受调湿限制", "新读数 555 已生效" in r)
        logout(c)
        login(c, "prep", "prep123")
        r = enter(c, r1["id"])
        check("补片不能入调湿箱", "是补片而非原片" in r)

        print("== C13. 改配置（50/80）后重启应用：参数与原计时沿用 ==")
        r = set_settings(c, 50, 80)
        check("配置改为 50/80 秒", "调湿参数已保存" in r)
        logout(c)

        # 模拟进程/容器重启：同一数据库文件新建应用（新连接、新模板环境）
        app2 = create_app(database=db_path)
        c2 = app2.test_client()
        with app2.app_context():
            from app.db import get_db as get_db2

            db2 = get_db2()
            row = db2.execute(
                "SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1"
            ).fetchone()
            check("重启后参数仍为 50/80",
                  row["condition_seconds"] == 50 and row["outside_seconds"] == 80)
            check("重启后 P0005/P0006 仍在箱且原起点 1000900 沿用",
                  db2.execute("SELECT chamber_state, chamber_since FROM pieces WHERE id=?",
                              (p5["id"],)).fetchone()["chamber_since"] == 1_000_900.0
                  and db2.execute("SELECT chamber_state FROM pieces WHERE id=?",
                                  (p6["id"],)).fetchone()["chamber_state"] == "in")
            check("重启后历史开箱/流水仍在（7 次开箱）",
                  db2.execute("SELECT COUNT(*) c FROM chamber_openings").fetchone()["c"] == 7)

            clock["t"] = 1_002_100.0  # 距 P0005 入箱已 1200 秒，按新配置 50 秒达标
            login(c2, "prep", "prep123")
            html = c2.get("/prep").data.decode()
            check("重启后制样页正常渲染且回显新参数",
                  "调湿箱" in html and 'value="50"' in html and 'value="80"' in html)
            r = takeout(c2, p5["id"])
            check("重启后按沿用的原计时+新配置判定 P0005 达标取出",
                  "达标 1 张：P0005" in r)
            row5 = db2.execute("SELECT * FROM pieces WHERE id=?", (p5["id"],)).fetchone()
            check("P0005 取出时刻=新时钟、连续 1200 秒、ok=1",
                  row5["chamber_takeout_at"] == 1_002_100.0
                  and abs(row5["chamber_takeout_dur"] - 1200.0) < 1e-6
                  and row5["chamber_takeout_ok"] == 1)
            row6 = db2.execute("SELECT chamber_since FROM pieces WHERE id=?",
                               (p6["id"],)).fetchone()
            check("P0005 取出这一开箱使留箱 P0006 重置到 1002100",
                  row6["chamber_since"] == 1_002_100.0)

            clock["t"] = 1_002_150.0  # P0005 箱外 50 秒 ≤ 新时限 80；P0006 仍在箱
            logout(c2)
            login(c2, "benchA", "a12345")
            r = c2.post(f"/bench/report/{p5['id']}", data={"reading": "610"},
                        follow_redirects=True).data.decode()
            check("箱外有效填报成功，无需等待仍在箱的 P0006 重计",
                  "P0005 折断次数 610 已记录" in r)
            check("P0006 此时仍在箱（两片区互不等待）",
                  db2.execute("SELECT chamber_state FROM pieces WHERE id=?",
                               (p6["id"],)).fetchone()["chamber_state"] == "in")
            clock["t"] = 1_002_200.0
            r = c2.post(f"/bench/report/{p6['id']}", data={"reading": "620"},
                        follow_redirects=True).data.decode()
            check("在箱 P0006 即使累计够时长也必须先取出，提交被退回",
                  "填报退回" in r and "仍在调湿箱内" in r)
            check("P0006 仍 pending 无读数",
                  db2.execute("SELECT reading FROM pieces WHERE id=?",
                               (p6["id"],)).fetchone()["reading"] is None)
            html = c2.get("/bench").data.decode()
            check("检测台页面显示 P0006 在箱阻断原因",
                  "P0006" in html and "在箱调湿" in html and "请制样员先取出" in html)

        print("== C14. 权限：检测台不能操作调湿箱 ==")
        r = c2.post("/prep/chamber/enter", data={"piece_ids": str(p6["id"])})
        check("检测台 POST 入箱返回 403", r.status_code == 403)
        r = c2.post("/prep/chamber/takeout", data={"piece_ids": str(p6["id"])})
        check("检测台 POST 取片返回 403", r.status_code == 403)
        r = c2.post("/prep/chamber/settings", data={"condition_seconds": "1",
                                                     "outside_seconds": "1"})
        check("检测台改参数返回 403", r.status_code == 403)

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    if FAIL:
        sys.exit(1)
    print("调湿箱全部自测通过。")


if __name__ == "__main__":
    main()
