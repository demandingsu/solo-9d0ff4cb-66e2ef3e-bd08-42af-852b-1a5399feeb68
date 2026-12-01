"""端到端自测：填报与撤回交错场景。

用法（-I 隔离模式会忽略 PYTHONPATH，依赖路径用 ZHIFANG_PYLIB 显式传入）：
    ZHIFANG_PYLIB=/tmp/pylibs python3 -I tests/selftest.py

断言失败即抛 AssertionError 并以非零码退出。
"""
import os
import sys
import tempfile

# 隔离模式下显式加入第三方库目录与项目根目录
_extra_libs = os.environ.get("ZHIFANG_PYLIB")
if _extra_libs:
    sys.path.insert(0, _extra_libs)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.db import init_db  # noqa: E402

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


def row(db, sql, args=()):
    return db.execute(sql, args).fetchone()


def rows(db, sql, args=()):
    return db.execute(sql, args).fetchall()


def main():
    tmpdir = tempfile.mkdtemp(prefix="zhifang-selftest-")
    db_path = os.path.join(tmpdir, "test.d")
    app = create_app(database=db_path)
    init_db(app)

    c = app.test_client()
    with app.app_context():
        from app.db import get_db

        def login(u, p):
            return c.post("/login", data={"username": u, "password": p},
                          follow_redirects=True)

        def logout():
            return c.post("/logout", follow_redirects=True)

        print("== 1. 登录与角色隔离 ==")
        r = c.get("/prep", follow_redirects=False)
        check("未登录访问制样页被重定向到登录", r.status_code == 302 and "/login" in r.headers["Location"])
        check("错误密码被拒", "用户名或密码错误" in login("prep", "wrong").data.decode())
        login("prep", "prep123")
        r = c.get("/bench")
        check("制样员访问检测台页面 403", r.status_code == 403)
        logout()
        login("benchA", "a12345")
        r = c.get("/prep")
        check("检测台访问制样页 403", r.status_code == 403)
        logout()

        print("== 2. 制样员按纸批发片，检测台各看各的 ==")
        login("prep", "prep123")
        r = c.post("/prep/pieces",
                   data={"batch_no": "Z-001", "bench_no": "A", "count": "2"},
                   follow_redirects=True)
        check("发片 2 张成功", "已按纸批 Z-001 发片 2 张" in r.data.decode())
        c.post("/prep/pieces", data={"batch_no": "Z-002", "bench_no": "B", "count": "1"})
        db = get_db()
        p1, p2, p3 = rows(db, "SELECT * FROM pieces ORDER BY id")
        check("原片编号 P0001/P0002/P0003",
              [p1["code"], p2["code"], p3["code"]] == ["P0001", "P0002", "P0003"])
        check("分派台 A/A/B", [p1["bench_no"], p2["bench_no"], p3["bench_no"]] == ["A", "A", "B"])
        logout()

        login("benchA", "a12345")
        html = c.get("/bench").data.decode()
        check("A 台只见 A 的两张片", "P0001" in html and "P0002" in html and "P0003" not in html)
        logout()
        login("benchB", "b12345")
        html = c.get("/bench").data.decode()
        check("B 台只见 B 的一张片", "P0003" in html and "P0001" not in html)
        logout()

        print("== 3. 检测台填报与输入校验 ==")
        login("benchA", "a12345")
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "-5"}, follow_redirects=True)
        check("负数读数被拒", "折断次数不能为负数" in r.data.decode())
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "abc"}, follow_redirects=True)
        check("非整数读数被拒", "折断次数必须是非负整数" in r.data.decode())
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "120"}, follow_redirects=True)
        check("P0001 填报 120 成功", "折断次数 120 已记录" in r.data.decode())
        r = c.post(f"/bench/report/{p1['id']}", data={"reading": "121"}, follow_redirects=True)
        check("重复填报被拒", "已填报过读数" in r.data.decode())
        check("库中读数仍为 120", row(db, "SELECT reading FROM pieces WHERE id=?", (p1["id"],))["reading"] == 120)
        # B 台试图报 A 台的片
        logout()
        login("benchB", "b12345")
        r = c.post(f"/bench/report/{p2['id']}", data={"reading": "99"}, follow_redirects=True)
        check("B 台不能报 A 台的片", "不分派给本台" in r.data.decode())
        check("越权填报未落库", row(db, "SELECT reading FROM pieces WHERE id=?", (p2["id"],))["reading"] is None)
        logout()

        print("== 4. 补发复测片：换台、待复核、禁止重复补发 ==")
        login("prep", "prep123")
        # 未测的 P0002 不能补发
        r = c.post(f"/prep/recheck/{p2['id']}", follow_redirects=True)
        check("待制片不能补发", "只有已测出读数的原片才能补发" in r.data.decode())
        r = c.post(f"/prep/recheck/{p1['id']}", follow_redirects=True)
        check("补发 P0001-R1 成功", "P0001-R1" in r.data.decode() and "改交检测台B" in r.data.decode())
        r1 = row(db, "SELECT * FROM pieces WHERE code='P0001-R1'")
        check("补片同批且换台 B", r1["batch_no"] == "Z-001" and r1["bench_no"] == "B"
              and r1["piece_type"] == "recheck")
        check("原片状态变为待复核", row(db, "SELECT status FROM pieces WHERE id=?", (p1["id"],))["status"] == "rechecking")
        req = row(db, "SELECT * FROM recheck_requests WHERE recheck_piece_id=?", (r1["id"],))
        check("复测请求 active", req["status"] == "active")
        html = c.get("/prep").data.decode()
        check("等待期制样页仍列原读数并标待复核", "待复核" in html and "原读数 120 暂存" in html)
        r = c.post(f"/prep/recheck/{p1['id']}", follow_redirects=True)
        check("测完/撤回前再次补发被拒", "不能再补发" in r.data.decode())
        check("没有产生第二张补片", row(db, "SELECT COUNT(*) c FROM pieces WHERE root_id=?", (p1["id"],))["c"] == 2)

        print("== 5. 等待期其他片照常填报；B 台只看到补片看不到 A 的原片 ==")
        login("benchA", "a12345")
        r = c.post(f"/bench/report/{p2['id']}", data={"reading": "205"}, follow_redirects=True)
        check("等待期 P0002 照常填报 205", "205" in r.data.decode())
        html = c.get("/bench").data.decode()
        check("A 台看不到 R1 补片", "P0001-R1" not in html)
        logout()
        login("benchB", "b12345")
        html = c.get("/bench").data.decode()
        check("B 台能看到 R1 待制片", "P0001-R1" in html)
        logout()

        print("== 6. 撤回补片：原读数恢复、补片号永久作废、迟报退回 ==")
        login("prep", "prep123")
        r = c.post(f"/prep/withdraw/{req['id']}", follow_redirects=True)
        check("撤回成功", "原读数恢复有效，补片号永久作废" in r.data.decode())
        check("R1 状态 void", row(db, "SELECT status FROM pieces WHERE id=?", (r1["id"],))["status"] == "void")
        orig_after = row(db, "SELECT status, reading FROM pieces WHERE id=?", (p1["id"],))
        check("原片回到 tested 且读数 120 不变",
              orig_after["status"] == "tested" and orig_after["reading"] == 120)
        check("请求标记 withdrawn", row(db, "SELECT status FROM recheck_requests WHERE id=?", (req["id"],))["status"] == "withdrawn")
        logout()
        login("benchB", "b12345")
        html = c.get("/bench").data.decode()
        check("作废补片从 B 台列表消失", "P0001-R1" not in html)
        r = c.post(f"/bench/report/{r1['id']}", data={"reading": "130"}, follow_redirects=True)
        check("作废片迟报被退回", "已作废（补片撤回），迟报退回" in r.data.decode())
        check("迟报不落库", row(db, "SELECT reading FROM pieces WHERE id=?", (r1["id"],))["reading"] is None)
        logout()

        print("== 7. 再次补发：新号 R2，R1 号不重用 ==")
        login("prep", "prep123")
        c.post(f"/prep/recheck/{p1['id']}", follow_redirects=True)
        r2 = row(db, "SELECT * FROM pieces WHERE root_id=? AND seq=2", (p1["id"],))
        check("新补片号 P0001-R2（R1 永久作废不重用）", r2 is not None and r2["code"] == "P0001-R2")
        check("R2 仍换台 B", r2["bench_no"] == "B")
        logout()

        print("== 8. 补片先填报：新读数生效、原记录保留、撤回被退回 ==")
        login("benchB", "b12345")
        r = c.post(f"/bench/report/{r2['id']}", data={"reading": "140"}, follow_redirects=True)
        check("R2 填报 140 成功并提示新读数生效", "新读数 140 已生效" in r.data.decode())
        logout()
        login("prep", "prep123")
        req2 = row(db, "SELECT * FROM recheck_requests WHERE recheck_piece_id=?", (r2["id"],))
        check("请求自动转为 superseded", req2["status"] == "superseded")
        check("原片读数 120 保留供比对",
              row(db, "SELECT reading FROM pieces WHERE id=?", (p1["id"],))["reading"] == 120)
        check("补片读数 140 已记录",
              row(db, "SELECT reading FROM pieces WHERE id=?", (r2["id"],))["reading"] == 140)
        r = c.post(f"/prep/withdraw/{req2['id']}", follow_redirects=True)
        check("补片已报后撤回请求退回", "撤回请求退回" in r.data.decode())
        check("退回后数据不变：R2 仍 tested/140",
              row(db, "SELECT status, reading FROM pieces WHERE id=?", (r2["id"],))["status"] == "tested"
              and row(db, "SELECT reading FROM pieces WHERE id=?", (r2["id"],))["reading"] == 140)
        html = c.get("/prep").data.decode()
        check("制样页同时展示原记录 120 与新读数 140", "120" in html and "140" in html and "仅供比对" in html)

        print("== 9. 两条复测链并行 + 二次撤回恢复上一有效读数 ==")
        # P0002 也发起复测，与 P0001 链互不影响
        c.post(f"/prep/recheck/{p2['id']}", follow_redirects=True)
        r_p2 = row(db, "SELECT * FROM pieces WHERE code='P0002-R1'")
        check("另一条链可同时有 active 复测（限同链唯一）", r_p2 is not None and r_p2["bench_no"] == "B")
        # P0001 在 R2 已取代后，可再发 R3，再撤回：R2 的 140 仍是最近有效读数
        c.post(f"/prep/recheck/{p1['id']}", follow_redirects=True)
        r3 = row(db, "SELECT * FROM pieces WHERE root_id=? AND seq=3", (p1["id"],))
        check("第三次补发得到 P0001-R3", r3 is not None and r3["code"] == "P0001-R3")
        req3 = row(db, "SELECT id FROM recheck_requests WHERE recheck_piece_id=?", (r3["id"],))
        c.post(f"/prep/withdraw/{req3['id']}", follow_redirects=True)
        check("R3 撤回后作废", row(db, "SELECT status FROM pieces WHERE id=?", (r3["id"],))["status"] == "void")
        check("历史读数全保留：120 原片 / 140 R2 / R3 空",
              row(db, "SELECT reading FROM pieces WHERE id=?", (p1["id"],))["reading"] == 120
              and row(db, "SELECT reading FROM pieces WHERE id=?", (r2["id"],))["reading"] == 140
              and row(db, "SELECT reading FROM pieces WHERE id=?", (r3["id"],))["reading"] is None)
        chain = rows(db, "SELECT code, status FROM pieces WHERE root_id=? ORDER BY seq", (p1["id"],))
        check("链上片号顺序 P0001/P0001-R1/R2/R3 状态正确",
              [(x["code"], x["status"]) for x in chain] == [
                  ("P0001", "tested"), ("P0001-R1", "void"),
                  ("P0001-R2", "tested"), ("P0001-R3", "void")])

        print("== 10. 并发约束：同链同时只允许一个 active 请求 ==")
        # R(P0002) 仍 active，此时再发被拒
        r = c.post(f"/prep/recheck/{p2['id']}", follow_redirects=True)
        check("P0002 链 active 期间补发被拒", "不能再补发" in r.data.decode())

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    if FAIL:
        sys.exit(1)
    print("全部自测通过。")


if __name__ == "__main__":
    main()
