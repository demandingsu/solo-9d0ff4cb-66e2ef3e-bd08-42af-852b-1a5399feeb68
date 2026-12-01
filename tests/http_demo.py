"""HTTP 端到端演示：对运行中的站点走完整业务流（标准库 urllib）。

用法：
    python3 -I tests/http_demo.py [base_url]
"""
import http.cookiejar
import sys
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

cj = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def get(path):
    return opener.open(BASE + path, timeout=10).read().decode()


def post(path, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + path, data=body, method="POST")
    return opener.open(req, timeout=10).read().decode()


def expect(name, cond, html):
    mark = "PASS" if cond else "FAIL"
    print(f"  [{mark}] {name}")
    if not cond:
        # 打印 flash 区辅助排查
        i = html.find("flashes")
        print("   ...", html[i:i + 220].replace("\n", " ") if i >= 0 else html[:220])
    return cond


def main():
    ok = True
    print("健康检查:", opener.open(BASE + "/healthz", timeout=10).read().decode())

    print("== prep 登录并发片 Z-100 两张给 A 台 ==")
    post("/login", {"username": "prep", "password": "prep123"})
    html = post("/prep/pieces", {"batch_no": "Z-100", "bench_no": "A", "count": "2"})
    ok &= expect("发片成功且出现 P0001/P0002", "P0001" in html and "P0002" in html, html)
    post("/logout", {})

    print("== A 台登录填报 P0001=120, P0002=300 ==")
    post("/login", {"username": "benchA", "password": "a12345"})
    html = get("/bench")
    ok &= expect("A 台只见本台片号", "P0001" in html and "P0002" in html, html)
    post("/bench/report/1", {"reading": "120"})
    html = post("/bench/report/2", {"reading": "300"})
    ok &= expect("两张均已锁定填报", html.count("已锁定") >= 2, html)
    post("/logout", {})

    print("== 制样员对两片各补发一张，均换 B 台 ==")
    post("/login", {"username": "prep", "password": "prep123"})
    html = post("/prep/recheck/1", {})
    ok &= expect("P0001-R1 补发交 B 台", "P0001-R1" in html and "改交检测台B" in html, html)
    html = post("/prep/recheck/2", {})
    ok &= expect("P0002-R1 补发交 B 台", "P0002-R1" in html, html)
    html = get("/prep")
    ok &= expect("原片列原读数并标待复核", html.count("待复核") >= 2 and "原读数 120 暂存" in html, html)
    post("/logout", {})

    print("== B 台：先报 P0001-R1=140（取代分支）；P0002-R1 暂不报（撤回分支） ==")
    post("/login", {"username": "benchB", "password": "b12345"})
    html = get("/bench")
    ok &= expect("B 台只见两张补片，不见 A 台原片",
                 "P0001-R1" in html and "P0002-R1" in html and "P0001<" not in html, html)
    html = post("/bench/report/3", {"reading": "140"})
    ok &= expect("补片新读数 140 生效", "新读数 140 已生效" in html, html)
    post("/logout", {})

    print("== 制样员：对 P0001 撤回被退回；撤回 P0002 的补片 ==")
    post("/login", {"username": "prep", "password": "prep123"})
    # P0001-R1 的请求 id=1，P0002-R1 的请求 id=2
    html = post("/prep/withdraw/1", {})
    ok &= expect("已报补片的撤回请求退回", "撤回请求退回" in html, html)
    html = post("/prep/withdraw/2", {})
    ok &= expect("P0002 补片撤回、原读数恢复", "原读数恢复有效，补片号永久作废" in html, html)
    html = get("/prep")
    ok &= expect("页面同时保留 120 原记录与 140 新读数，且标注仅供比对",
                 "120" in html and "140" in html and "仅供比对" in html, html)
    ok &= expect("P0002-R1 显示永久作废", "永久作废，迟报退回" in html, html)
    post("/logout", {})

    print("== B 台对已作废的 P0002-R1 迟报，被退回 ==")
    post("/login", {"username": "benchB", "password": "b12345"})
    html = post("/bench/report/4", {"reading": "330"})
    ok &= expect("迟报退回", "迟报退回" in html, html)
    post("/logout", {})

    print("\nHTTP 演示", "全部通过" if ok else "存在失败项")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
