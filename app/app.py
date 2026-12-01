"""纸坊耐折次数复测管理 —— Flask 应用。

角色：
  prep   制样员：按纸批发片、对已测原片发起补片复测、撤回补片
  bench  检测台 A/B：只看分给本台的片号，只给本台待制片填折断次数

复测规则（与需求逐条对应，见 README“业务规则”）：
  1. 已测原片可补发同批新片，新号交“另一台”复测；
  2. 补片在测完或撤回前，原片不能再次补发（同一链同时只允许一个 active 请求）；
  3. 等待期间制样页仍显示原读数并标“待复核”，其他片照常填报；
  4. 撤回补片：原读数恢复有效，补片号永久作废，此后迟报一律退回；
  5. 补片先填报：改用新读数，原记录保留供比对，撤回请求退回（自动转为已取代）。
"""
import functools
import os
import sqlite3

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from . import db

STATUS_LABELS = {
    "pending": "待制片",
    "tested": "已测",
    "void": "已作废",
    "rechecking": "待复核",
}
REQUEST_LABELS = {
    "active": "复测中",
    "withdrawn": "已撤回",
    "superseded": "已被新读数取代",
}


def create_app(database=None):
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "zhifang-demo-secret-change-me"),
        DATABASE=database or os.environ.get("DATABASE_PATH", "/data/zhifang.db"),
    )
    db.init_app(app)
    # 启动即幂等建表、补初始账号；容器卷内已有库时不会重复写入
    db.init_db(app)

    # ---------- 鉴权 ----------
    def login_required(view):
        @functools.wraps(view)
        def wrapped(*args, **kwargs):
            if g.user is None:
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)
        return wrapped

    def role_required(role):
        def deco(view):
            @functools.wraps(view)
            def wrapped(*args, **kwargs):
                if g.user is None:
                    return redirect(url_for("login", next=request.path))
                if g.user["role"] != role:
                    abort(403)
                return view(*args, **kwargs)
            return wrapped
        return deco

    @app.before_request
    def load_current_user():
        uid = session.get("user_id")
        g.user = None
        if uid:
            conn = db.get_db()
            g.user = conn.execute(
                "SELECT * FROM users WHERE id = ?", (uid,)
            ).fetchone()

    @app.route("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.route("/")
    def index():
        if g.user is None:
            return redirect(url_for("login"))
        if g.user["role"] == "prep":
            return redirect(url_for("prep_home"))
        return redirect(url_for("bench_home"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            user = db.get_db().execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
            if user is None or user["password"] != password:
                flash("用户名或密码错误", "error")
            else:
                session.clear()
                session["user_id"] = user["id"]
                flash(f"欢迎，{user['display_name']}", "ok")
                nxt = request.args.get("next")
                if nxt and nxt.startswith("/"):
                    return redirect(nxt)
                return redirect(url_for("index"))
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("已退出登录", "ok")
        return redirect(url_for("login"))

    # ---------- 制样员 ----------
    @app.route("/prep")
    @role_required("prep")
    def prep_home():
        conn = db.get_db()
        pieces = conn.execute(
            """
            SELECT p.*, u.display_name AS tester_name,
                   rq.id AS active_request_id, rq.status AS request_status,
                   rq.target_bench AS request_target
              FROM pieces p
              LEFT JOIN users u ON u.id = p.tested_by
              LEFT JOIN recheck_requests rq
                ON rq.recheck_piece_id = p.id AND rq.status = 'active'
             ORDER BY p.root_id, p.seq, p.id
            """
        ).fetchall()
        # 每个根链的有效读数（原片读数，若被取代则为补片读数）与活跃请求
        roots = {}
        for p in pieces:
            roots.setdefault(p["root_id"], []).append(p)
        active_req = {
            row["root_id"]: row
            for row in conn.execute(
                "SELECT * FROM recheck_requests WHERE status = 'active'"
            ).fetchall()
        }
        # 每个根链最近一条复测请求（含已取代/已撤回），用于展示“原记录仅供比对”
        latest_req = {
            row["root_id"]: row
            for row in conn.execute(
                """
                SELECT rq.* FROM recheck_requests rq
                 WHERE rq.id IN (SELECT MAX(id) FROM recheck_requests
                                  GROUP BY root_id)
                """
            ).fetchall()
        }
        requests_all = conn.execute(
            """
            SELECT rq.*, po.code AS orig_code, pr.code AS recheck_code,
                   pr.status AS recheck_status, pr.reading AS recheck_reading,
                   po.reading AS orig_reading
              FROM recheck_requests rq
              JOIN pieces po ON po.id = rq.orig_piece_id
              JOIN pieces pr ON pr.id = rq.recheck_piece_id
             ORDER BY rq.id
            """
        ).fetchall()
        return render_template(
            "prep.html",
            pieces=pieces,
            roots=roots,
            active_req=active_req,
            latest_req=latest_req,
            requests_all=requests_all,
            status_labels=STATUS_LABELS,
            request_labels=REQUEST_LABELS,
        )

    @app.route("/prep/pieces", methods=["POST"])
    @role_required("prep")
    def create_pieces():
        conn = db.get_db()
        batch_no = request.form.get("batch_no", "").strip()
        bench_no = request.form.get("bench_no", "")
        try:
            count = int(request.form.get("count", "1"))
        except ValueError:
            count = 0
        if not batch_no:
            flash("纸批编号不能为空", "error")
        elif bench_no not in ("A", "B"):
            flash("请选择检测台 A 或 B", "error")
        elif not 1 <= count <= 20:
            flash("发片数量须在 1~20 之间", "error")
        else:
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT COALESCE(MAX(CAST(substr(code, 2) AS INTEGER)), 0) AS m"
                    " FROM pieces WHERE piece_type = 'orig'"
                ).fetchone()
                next_no = row["m"] + 1
                for _ in range(count):
                    code = f"P{next_no:04d}"
                    cur = conn.execute(
                        "INSERT INTO pieces (code, batch_no, piece_type, bench_no,"
                        " root_id, seq, status) VALUES (?, ?, 'orig', ?, ?, 0, 'pending')",
                        (code, batch_no, bench_no, next_no),
                    )
                    conn.execute(
                        "UPDATE pieces SET root_id = id WHERE id = ?",
                        (cur.lastrowid,),
                    )
                    next_no += 1
                conn.commit()
                flash(f"已按纸批 {batch_no} 发片 {count} 张，分派检测台{bench_no}", "ok")
            except sqlite3.Error as exc:
                conn.rollback()
                flash(f"发片失败：{exc}", "error")
        return redirect(url_for("prep_home"))

    @app.route("/prep/recheck/<int:piece_id>", methods=["POST"])
    @role_required("prep")
    def issue_recheck(piece_id):
        conn = db.get_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            orig = conn.execute(
                "SELECT * FROM pieces WHERE id = ?", (piece_id,)
            ).fetchone()
            if orig is None or orig["piece_type"] != "orig":
                conn.rollback()
                flash("只能对原片发起复测", "error")
                return redirect(url_for("prep_home"))
            active = conn.execute(
                "SELECT id FROM recheck_requests WHERE root_id = ? AND status = 'active'",
                (orig["root_id"],),
            ).fetchone()
            if active is not None:
                conn.rollback()
                flash("该批片已有复测中的补片，测完或撤回前不能再补发", "error")
                return redirect(url_for("prep_home"))
            if orig["status"] != "tested":
                conn.rollback()
                flash("只有已测出读数的原片才能补发复测片", "error")
                return redirect(url_for("prep_home"))

            target_bench = "B" if orig["bench_no"] == "A" else "A"
            seq_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM pieces WHERE root_id = ?",
                (orig["root_id"],),
            ).fetchone()
            seq = seq_row["m"] + 1
            recheck_code = f"{orig['code']}-R{seq}"
            cur = conn.execute(
                "INSERT INTO pieces (code, batch_no, piece_type, bench_no, parent_id,"
                " root_id, seq, status) VALUES (?, ?, 'recheck', ?, ?, ?, ?, 'pending')",
                (
                    recheck_code,
                    orig["batch_no"],
                    target_bench,
                    orig["id"],
                    orig["root_id"],
                    seq,
                ),
            )
            recheck_id = cur.lastrowid
            conn.execute(
                "INSERT INTO recheck_requests (root_id, orig_piece_id,"
                " recheck_piece_id, target_bench) VALUES (?, ?, ?, ?)",
                (orig["root_id"], orig["id"], recheck_id, target_bench),
            )
            conn.execute(
                "UPDATE pieces SET status = 'rechecking' WHERE id = ?", (orig["id"],)
            )
            conn.commit()
            flash(
                f"已补发 {recheck_code}（同批 {orig['batch_no']}），改交检测台{target_bench} 复测；"
                f"原片 {orig['code']} 标记为待复核，原读数保留",
                "ok",
            )
        except sqlite3.Error as exc:
            conn.rollback()
            flash(f"补发失败：{exc}", "error")
        return redirect(url_for("prep_home"))

    @app.route("/prep/withdraw/<int:req_id>", methods=["POST"])
    @role_required("prep")
    def withdraw_recheck(req_id):
        conn = db.get_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            req = conn.execute(
                "SELECT * FROM recheck_requests WHERE id = ?", (req_id,)
            ).fetchone()
            if req is None:
                conn.rollback()
                flash("复测请求不存在", "error")
                return redirect(url_for("prep_home"))
            if req["status"] == "superseded":
                # 补片已先填报：新读数生效，撤回请求退回
                conn.rollback()
                flash("补片已填报新读数，撤回请求退回；新读数生效，原记录保留比对", "error")
                return redirect(url_for("prep_home"))
            if req["status"] != "active":
                conn.rollback()
                flash("该复测请求已撤回，不能重复撤回", "error")
                return redirect(url_for("prep_home"))
            recheck = conn.execute(
                "SELECT * FROM pieces WHERE id = ?", (req["recheck_piece_id"],)
            ).fetchone()
            if recheck["status"] != "pending":
                # 补片已填报：请求已/应被取代，撤回请求退回
                conn.rollback()
                flash("补片已填报新读数，撤回请求退回；新读数生效，原记录保留比对", "error")
                return redirect(url_for("prep_home"))

            conn.execute(
                "UPDATE pieces SET status = 'void' WHERE id = ?", (recheck["id"],)
            )
            conn.execute(
                "UPDATE pieces SET status = 'tested' WHERE id = ?",
                (req["orig_piece_id"],),
            )
            conn.execute(
                "UPDATE recheck_requests SET status = 'withdrawn',"
                " resolved_at = datetime('now', 'localtime') WHERE id = ?",
                (req_id,),
            )
            conn.commit()
            flash(
                f"已撤回补片 {recheck['code']}：原读数恢复有效，补片号永久作废；"
                "该补片此后迟报将被退回",
                "ok",
            )
        except sqlite3.Error as exc:
            conn.rollback()
            flash(f"撤回失败：{exc}", "error")
        return redirect(url_for("prep_home"))

    # ---------- 检测台 ----------
    @app.route("/bench")
    @role_required("bench")
    def bench_home():
        conn = db.get_db()
        pieces = conn.execute(
            """
            SELECT p.*, u.display_name AS tester_name
              FROM pieces p
              LEFT JOIN users u ON u.id = p.tested_by
             WHERE p.bench_no = ? AND p.status != 'void'
             ORDER BY p.root_id, p.seq, p.id
            """,
            (g.user["bench_no"],),
        ).fetchall()
        return render_template(
            "bench.html",
            pieces=pieces,
            status_labels=STATUS_LABELS,
            bench_no=g.user["bench_no"],
        )

    @app.route("/bench/report/<int:piece_id>", methods=["POST"])
    @role_required("bench")
    def report_reading(piece_id):
        conn = db.get_db()
        raw = request.form.get("reading", "").strip()
        try:
            reading = int(raw)
        except (TypeError, ValueError):
            flash("折断次数必须是非负整数", "error")
            return redirect(url_for("bench_home"))
        if reading < 0:
            flash("折断次数不能为负数", "error")
            return redirect(url_for("bench_home"))
        try:
            conn.execute("BEGIN IMMEDIATE")
            piece = conn.execute(
                "SELECT * FROM pieces WHERE id = ?", (piece_id,)
            ).fetchone()
            if piece is None or piece["bench_no"] != g.user["bench_no"]:
                conn.rollback()
                flash("该片号不分派给本台，不能填报", "error")
                return redirect(url_for("bench_home"))
            if piece["status"] == "void":
                conn.rollback()
                flash(f"{piece['code']} 已作废（补片撤回），迟报退回", "error")
                return redirect(url_for("bench_home"))
            if piece["status"] != "pending":
                conn.rollback()
                flash(f"{piece['code']} 已填报过读数，不能重复填报", "error")
                return redirect(url_for("bench_home"))

            conn.execute(
                "UPDATE pieces SET status = 'tested', reading = ?,"
                " tested_by = ?, tested_at = datetime('now', 'localtime')"
                " WHERE id = ?",
                (reading, g.user["id"], piece_id),
            )
            if piece["piece_type"] == "recheck":
                req = conn.execute(
                    "SELECT * FROM recheck_requests WHERE recheck_piece_id = ?"
                    " AND status = 'active'",
                    (piece_id,),
                ).fetchone()
                if req is not None:
                    conn.execute(
                        "UPDATE recheck_requests SET status = 'superseded',"
                        " resolved_at = datetime('now', 'localtime') WHERE id = ?",
                        (req["id"],),
                    )
                    # 原片读数保留不动，仅状态回到已测；有效读数以补片为准
                    conn.execute(
                        "UPDATE pieces SET status = 'tested' WHERE id = ?",
                        (req["orig_piece_id"],),
                    )
                    flash(
                        f"补片 {piece['code']} 新读数 {reading} 已生效，"
                        "原片读数保留供比对；复测撤回请求将退回",
                        "ok",
                    )
                else:
                    flash(f"{piece['code']} 读数 {reading} 已记录（该补片对应请求已结束）", "ok")
            else:
                flash(f"{piece['code']} 折断次数 {reading} 已记录", "ok")
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            flash(f"填报失败：{exc}", "error")
        return redirect(url_for("bench_home"))

    @app.errorhandler(403)
    def forbidden(exc):
        return render_template("error.html", message="无权访问该页面"), 403

    @app.errorhandler(404)
    def not_found(exc):
        return render_template("error.html", message="页面不存在"), 404

    return app
