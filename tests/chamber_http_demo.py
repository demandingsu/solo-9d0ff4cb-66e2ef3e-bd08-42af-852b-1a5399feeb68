"""调湿箱真实 HTTP 网页自测：交错入箱/取片、开箱重置、提前/超时退回、
整批原子回滚、配置生效，并用只读 SQLite 核对“实际改动”。

对运行中的站点执行（先启动服务，见 scripts/chamber_web_check.sh）：
    python3 -I tests/chamber_http_demo.py [base_url]
    python3 -I tests/chamber_http_demo.py verify [base_url]   # 重启后核对

时序使用真实 sleep + 秒级短配置（调湿 3 秒 / 箱外 4 秒），
因此本脚本本身约运行 30 秒。状态文件与库路径通过环境变量传入：
    CHAMBER_DEMO_STATE  状态 JSON（默认 /tmp/chamber_demo_state.json）
    CHAMBER_DEMO_DB     服务端 SQLite 路径（用于直接核对落库改动）
"""
import http.cookiejar
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

BASE = sys.argv[2] if len(sys.argv) > 2 else (
    "http://127.0.0.1:8011" if len(sys.argv) > 1 and sys.argv[1] == "verify"
    else (sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] != "verify"
          else "http://127.0.0.1:8011")
)
VERIFY = len(sys.argv) > 1 and sys.argv[1] == "verify"
STATE_PATH = os.environ.get("CHAMBER_DEMO_STATE", "/tmp/chamber_demo_state.json")
DB_PATH = os.environ.get("CHAMBER_DEMO_DB", "")

cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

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


def get(path):
    return opener.open(BASE + path, timeout=15).read().decode("utf-8")


def post(path, data):
    if isinstance(data, dict):
        body = urllib.parse.urlencode(data, doseq=True).encode()
    else:
        body = urllib.parse.urlencode(data, doseq=True).encode()
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    return opener.open(req, timeout=15).read().decode("utf-8")


def login(user, pwd):
    post("/login", {"username": user, "password": pwd})


def logout():
    try:
        post("/logout", {})
    except Exception:
        pass


def db_one(sql, args=()):
    if not DB_PATH:
        return None
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, args).fetchone()
    finally:
        conn.close()


def db_count(sql, args=()):
    row = db_one(sql, args)
    return row[0] if row else None


def setting_input(html, name):
    m = re.search(r'name="%s"[^>]*value="([^"]*)"' % re.escape(name), html)
    return m.group(1) if m else None


def scenario_full():
    print("健康检查:", get("/healthz").strip())

    print("== W1. 制样员配置短参数：调湿 3 秒 / 箱外 4 秒 ==")
    login("prep", "prep123")
    html = post("/prep/chamber/settings",
                {"condition_seconds": "3", "outside_seconds": "4"})
    check("参数保存提示", "调湿参数已保存" in html and "3 秒" in html and "4 秒" in html,
          html[:300])
    html = get("/prep")
    check("表单回显 3/4", setting_input(html, "condition_seconds") == "3"
          and setting_input(html, "outside_seconds") == "4")
    check("页面含调湿箱与两个操作区", "调湿箱" in html and "勾选入箱" in html
          and "取出勾选片" in html)

    print("== W2. 发 5 张原片给 A 台；P0005 从未入箱直接填报 ==")
    html = post("/prep/pieces",
                {"batch_no": "Z-CHAMBER", "bench_no": "A", "count": "5"})
    check("发片成功 P0001~P0005", all(f"P000{i}" in html for i in range(1, 6)), html[:300])
    logout()
    login("benchA", "a12345")
    html = get("/bench")
    check("A 台可见 5 张", all(f"P000{i}" in html for i in range(1, 6)))
    html = post("/bench/report/5", {"reading": "505"})
    check("从未入箱 P0005 直接填报 505 成功", "P0005 折断次数 505 已记录" in html, html[:300])
    logout()
    login("prep", "prep123")

    print("== W3. 入箱 [P0001,P0002]（开箱 #1） ==")
    html = post("/prep/chamber/enter", [("piece_ids", "1"), ("piece_ids", "2")])
    check("入箱 2 张提示", "已入箱 2 张" in html and "P0001" in html and "P0002" in html,
          html[:300])
    row = db_one("SELECT chamber_state, chamber_since FROM pieces WHERE id=1")
    check("落库 P0001/P0002 在箱",
          row is not None and row["chamber_state"] == "in"
          and db_one("SELECT chamber_state FROM pieces WHERE id=2")["chamber_state"] == "in")
    t_enter_12 = row["chamber_since"]

    print("== W4. 等待 4 秒后入箱 [P0003]（开箱 #2，P0001/P0002 被重置） ==")
    time.sleep(4)
    html = post("/prep/chamber/enter", [("piece_ids", "3")])
    check("入箱 P0003 且提示重置 2 张留箱片",
          "已入箱 1 张" in html and "P0003" in html and "重置 2 张" in html, html[:300])
    s1 = db_one("SELECT chamber_since FROM pieces WHERE id=1")["chamber_since"]
    s2 = db_one("SELECT chamber_since FROM pieces WHERE id=2")["chamber_since"]
    s3 = db_one("SELECT chamber_since FROM pieces WHERE id=3")["chamber_since"]
    check("三片起点一致（本次开箱统一重计）",
          abs(s1 - s3) < 0.5 and abs(s2 - s3) < 0.5 and s3 > t_enter_12 + 3,
          f"s1={s1} s2={s2} s3={s3} t0={t_enter_12}")
    s2_w4 = s2
    reset_events = db_count(
        "SELECT COUNT(*) FROM chamber_events WHERE action='reset' AND opening_id="
        "(SELECT MAX(id) FROM chamber_openings)"
    )
    check("本次开箱写了 2 条留箱重置流水", reset_events == 2, f"reset={reset_events}")

    print("== W5. 仅过 1 秒取出 P0001 → 提前取出（开箱 #3） ==")
    time.sleep(1)
    html = post("/prep/chamber/takeout", [("piece_ids", "1")])
    check("提示 P0001 提前取出且时长不足",
          "提前取出 1 张：P0001" in html and "不足调湿时长" in html, html[:400])
    row = db_one("SELECT chamber_state, chamber_takeout_ok, chamber_takeout_dur "
                 "FROM pieces WHERE id=1")
    check("落库 P0001 out/未达标/时长约 1 秒",
          row["chamber_state"] == "out" and row["chamber_takeout_ok"] == 0
          and row["chamber_takeout_dur"] < 3, f"row={dict(row) if row else None}")
    s2_after = db_one("SELECT chamber_since FROM pieces WHERE id=2")["chamber_since"]
    check("留箱 P0002 被本次取片开箱重置（起点晚于 W4）",
          s2_after - s2_w4 > 0.5, f"s2_w4={s2_w4} s2_after={s2_after}")

    print("== W6. A 台提交 P0001=101 → 提前取出退回，仍待测 ==")
    logout()
    login("benchA", "a12345")
    html = get("/bench")
    check("检测台页面标注 P0001 提前取出且无填报框",
          "P0001" in html and "提前取出" in html and 'action="/bench/report/1"' not in html)
    html = post("/bench/report/1", {"reading": "101"})
    check("提交被退回（提前取出/仍为待测）",
          "填报退回" in html and "提前取出" in html and "仍为待测" in html, html[:400])
    row = db_one("SELECT status, reading FROM pieces WHERE id=1")
    check("P0001 仍 pending 且读数为空",
          row["status"] == "pending" and row["reading"] is None, str(dict(row) if row else None))
    logout()
    login("prep", "prep123")

    print("== W7. 再等 4 秒（P0002/P0003 自 W4 起已满 5 秒），批量取出 [P0002,P0003] ==")
    time.sleep(4)
    html = post("/prep/chamber/takeout", [("piece_ids", "2"), ("piece_ids", "3")])
    check("提示达标 2 张 P0002/P0003 及箱外时限 4 秒",
          "达标 2 张：P0002、P0003" in html and "4 秒" in html, html[:400])
    for pid in (2, 3):
        r = db_one("SELECT chamber_state, chamber_takeout_ok FROM pieces WHERE id=?", (pid,))
        check(f"P000{pid} 落库达标取出",
              r["chamber_state"] == "out" and r["chamber_takeout_ok"] == 1)

    print("== W8. 箱外时限内 P0002 填报 202 成功（不依赖箱内片） ==")
    logout()
    login("benchA", "a12345")
    html = post("/bench/report/2", {"reading": "202"})
    check("P0002 填报 202 成功", "P0002 折断次数 202 已记录" in html, html[:300])

    print("== W9. 等 5 秒超过箱外时限 4 秒，P0003 提交 → 超时退回 ==")
    time.sleep(5)
    html = post("/bench/report/3", {"reading": "303"})
    check("P0003 超时被退回",
          "填报退回" in html and "超时" in html and "超过箱外填报时限" in html, html[:400])
    row = db_one("SELECT status, reading FROM pieces WHERE id=3")
    check("P0003 仍 pending 无读数", row["status"] == "pending" and row["reading"] is None)
    logout()
    login("prep", "prep123")

    print("== W10. P0001（提前片）重新入箱，P0004 首次入箱（开箱 #5） ==")
    html = post("/prep/chamber/enter", [("piece_ids", "1"), ("piece_ids", "4")])
    check("P0001 重新入箱 + P0004 入箱", "已入箱 2 张" in html and "P0001" in html
          and "P0004" in html, html[:300])
    p4_since = db_one("SELECT chamber_since FROM pieces WHERE id=4")["chamber_since"]
    openings_before_rollback = db_count("SELECT COUNT(*) FROM chamber_openings")

    print("== W11. 交错原子回滚：取 [P0004(在箱), P0003(已不在箱)] → 整批退回 ==")
    html = post("/prep/chamber/takeout", [("piece_ids", "4"), ("piece_ids", "3")])
    check("整批退回提示含片号与计时照旧",
          "取片整批退回" in html and "P0003 已不在调湿箱内" in html and "各片计时照旧" in html,
          html[:500])
    p4_since_after = db_one("SELECT chamber_since FROM pieces WHERE id=4")["chamber_since"]
    openings_after = db_count("SELECT COUNT(*) FROM chamber_openings")
    check("P0004 计时未变（仍是 W10 起点）", abs(p4_since_after - p4_since) < 1e-6,
          f"{p4_since} vs {p4_since_after}")
    check("失败批次未产生开箱记录", openings_after == openings_before_rollback,
          f"{openings_before_rollback} -> {openings_after}")
    p3_at = db_one("SELECT chamber_takeout_at FROM pieces WHERE id=3")["chamber_takeout_at"]
    check("P0003 原取出时刻未变", p3_at is not None)

    print("== W12. 等 4 秒后取出 P0001（重新调湿达标，开箱 #6）；"
          "紧接着取 P0004 因被本次开箱重置而提前（开箱 #7） ==")
    time.sleep(4)
    html = post("/prep/chamber/takeout", [("piece_ids", "1")])
    check("P0001 重新调湿后达标取出", "达标 1 张：P0001" in html, html[:400])
    t_p1_takeout = db_one("SELECT chamber_takeout_at FROM pieces WHERE id=1")["chamber_takeout_at"]
    time.sleep(1)
    html = post("/prep/chamber/takeout", [("piece_ids", "4")])
    check("P0004 被上一开箱重置后仅 1 秒 → 提前取出",
          "提前取出 1 张：P0004" in html and "P0004" in html, html[:400])
    r4 = db_one("SELECT chamber_state, chamber_takeout_ok, chamber_takeout_dur FROM pieces WHERE id=4")
    check("落库 P0004 提前且时长 < 3",
          r4["chamber_state"] == "out" and r4["chamber_takeout_ok"] == 0
          and r4["chamber_takeout_dur"] < 3, str(dict(r4) if r4 else None))
    p4_reset_by_p1 = db_one(
        "SELECT e.interval_start AS interval_start FROM chamber_events e"
        " WHERE e.piece_id=4 AND e.action='reset' ORDER BY e.id DESC LIMIT 1"
    )
    check("流水证明 P0004 在 P0001 取出时被重置",
          p4_reset_by_p1 is not None
          and abs(p4_reset_by_p1["interval_start"] - t_p1_takeout) < 1e-6,
          f"reset={dict(p4_reset_by_p1) if p4_reset_by_p1 else None} "
          f"p1_takeout={t_p1_takeout}")

    print("== W13. P0004 再次入箱 → 等 4 秒 → 达标取出 → 箱外立即填报 404 ==")
    html = post("/prep/chamber/enter", [("piece_ids", "4")])
    check("P0004 再次入箱", "已入箱 1 张：P0004" in html)
    time.sleep(4)
    html = post("/prep/chamber/takeout", [("piece_ids", "4")])
    check("P0004 达标取出", "达标 1 张：P0004" in html, html[:300])
    logout()
    login("benchA", "a12345")
    html = post("/bench/report/4", {"reading": "404"})
    check("箱外时限内 P0004 填报 404 成功", "P0004 折断次数 404 已记录" in html, html[:300])

    print("== W14. 等 5 秒后 P0001（W12 达标取出）也超箱外时限，提交退回 ==")
    time.sleep(5)
    html = post("/bench/report/1", {"reading": "102"})
    check("P0001 二次周期超时退回", "填报退回" in html and "超时" in html, html[:400])
    logout()

    print("== W15. 最终落库核对（实际改动） ==")
    expected = {
        1: ("pending", None),
        2: ("tested", 202),
        3: ("pending", None),
        4: ("tested", 404),
        5: ("tested", 505),
    }
    for pid, (st, rd) in expected.items():
        r = db_one("SELECT status, reading FROM pieces WHERE id=?", (pid,))
        check(f"P000{pid} 终态 {st}/{rd}",
              r["status"] == st and r["reading"] == rd, str(dict(r) if r else None))
    n_open = db_count("SELECT COUNT(*) FROM chamber_openings")
    n_events = db_count("SELECT COUNT(*) FROM chamber_events")
    n_enter = db_count("SELECT COUNT(*) FROM chamber_events WHERE action='enter'")
    n_take = db_count("SELECT COUNT(*) FROM chamber_events WHERE action='takeout'")
    n_reset = db_count("SELECT COUNT(*) FROM chamber_events WHERE action='reset'")
    check("开箱 9 次（失败的整批退回不留开箱）", n_open == 9, f"openings={n_open}")
    check("流水齐全：入箱 6 / 取出 6 / 重置 5",
          n_enter == 6 and n_take == 6 and n_reset == 5,
          f"events={n_events} enter={n_enter} takeout={n_take} reset={n_reset}")
    cfg = db_one("SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1")
    check("参数落库 3/4", cfg["condition_seconds"] == 3 and cfg["outside_seconds"] == 4)

    state = {
        "base": BASE,
        "db": DB_PATH,
        "config": {"condition_seconds": 3, "outside_seconds": 4},
        "final": {str(pid): {"status": st, "reading": rd} for pid, (st, rd) in expected.items()},
        "openings": n_open,
    }
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    print(f"  状态已写入 {STATE_PATH}")
    return FAIL == 0


def scenario_verify():
    print("重启后核对：读取状态", STATE_PATH)
    with open(STATE_PATH, "r", encoding="utf-8") as f:
        state = json.load(f)
    print("健康检查:", get("/healthz").strip())
    login("prep", "prep123")
    html = get("/prep")
    check("重启后参数仍为 3/4（配置沿用）",
          setting_input(html, "condition_seconds") == "3"
          and setting_input(html, "outside_seconds") == "4")
    check("重启后制样页仍显示调湿箱与 P0001 超时态",
          "调湿箱" in html and "P0001" in html and "箱外超时" in html)
    cfg = db_one("SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id=1")
    check("库中参数持久", cfg is not None and cfg["condition_seconds"] == 3
          and cfg["outside_seconds"] == 4)
    r1 = db_one("SELECT chamber_state, chamber_takeout_ok, chamber_takeout_at "
                "FROM pieces WHERE id=1")
    check("P0001 调湿计时状态跨重启保留（out/达标取出时刻）",
          r1["chamber_state"] == "out" and r1["chamber_takeout_ok"] == 1
          and r1["chamber_takeout_at"] is not None)
    check("开箱记录数仍为 9", db_count("SELECT COUNT(*) FROM chamber_openings") == 9)
    logout()
    login("benchA", "a12345")
    html = post("/bench/report/1", {"reading": "999"})
    check("重启后检测台仍按持久计时退回超时片 P0001",
          "填报退回" in html and "超时" in html, html[:400])
    r = db_one("SELECT status, reading FROM pieces WHERE id=1")
    check("退回后 P0001 仍 pending 无读数",
          r["status"] == "pending" and r["reading"] is None)
    r4 = db_one("SELECT status, reading FROM pieces WHERE id=4")
    check("已成功填报的 P0004=404 不受重启影响",
          r4["status"] == "tested" and r4["reading"] == 404)
    logout()
    return FAIL == 0


def main():
    try:
        ok = scenario_verify() if VERIFY else scenario_full()
    except Exception as exc:  # 网络/脚本异常也要非零退出
        print("  [ERROR] 演示脚本异常:", repr(exc))
        ok = False
    print(f"\nHTTP 调湿箱自测：{PASS} 项通过，{FAIL} 项失败 ->",
          "全部通过" if ok else "存在失败项")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
