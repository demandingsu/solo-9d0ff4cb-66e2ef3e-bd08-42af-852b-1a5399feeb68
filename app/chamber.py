"""调湿箱业务规则与计时（与需求逐条对应）。

规则要点：
  1. 只有“已发未测的原片”（pieces.piece_type='orig' 且 status='pending'）可入箱；
     提前取出 / 超时的片可重新入箱；补片与已测原片不进箱。
  2. 一次批量入箱或批量取出都算一次开箱（chamber_openings 留痕）。
  3. 开箱时刻 T：
       - 入箱的片：chamber_since = T，连续调湿从 T 起算；
       - 留在箱内的片：chamber_since 也重置为 T（“从这次开箱重新计时”），并写 reset 流水；
       - 取出的片：按“开箱前的连续调湿时长” T - chamber_since 判定，
         达标（>= condition_seconds）置 chamber_takeout_ok=1，
         否则为提前取出（ok=0）。
  4. 达标取出的片，仅在取出后 outside_seconds 内允许检测台填报；
     超期即“已超时”，与提前取出一样被检测台退回，可重新入箱。
  5. 取片批次中若有任一张已不在箱内（state != 'in' 或不存在），
     抛 ChamberError；路由在事务中回滚，整批不执行，各片计时照旧。
  6. 从未入箱（chamber_state='none'）的片资格恒为合格，照常填报；
     箱外有效片与箱内片各自独立计时，互不等待。

时间戳统一用 epoch 秒（REAL）落 SQLite，进程/容器重启后沿用原计时。
测试可 monkeypatch ``app.chamber.now_ts`` 注入可控时钟。
"""
from __future__ import annotations

import os
import time
from typing import Any, Mapping, Sequence

DEFAULT_CONDITION_SECONDS = 60      # 调湿所需连续时长（演示默认 1 分钟）
DEFAULT_OUTSIDE_SECONDS = 300        # 达标取出后箱外填报时限（演示默认 5 分钟）
MAX_SETTING_SECONDS = 7 * 24 * 3600   # 配置上限 7 天，防止误填超大值


class ChamberError(Exception):
    """调湿箱业务校验失败；调用方应回滚整个事务并把消息 flash 给制样员。"""


def now_ts() -> float:
    """当前时刻（epoch 秒）。测试可替换本函数。"""
    return time.time()


def human_duration(seconds: float | int | None) -> str:
    """把秒数格式化为中文时长，用于页面与提示。"""
    if seconds is None:
        return "—"
    total = int(max(0, round(float(seconds))))
    if total < 60:
        return f"{total} 秒"
    minutes, rem_sec = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} 分钟 {rem_sec} 秒" if rem_sec else f"{minutes} 分钟"
    hours, rem_min = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {rem_min} 分" if rem_min else f"{hours} 小时"
    days, rem_hour = divmod(hours, 24)
    return f"{days} 天 {rem_hour} 小时" if rem_hour else f"{days} 天"


def default_settings() -> dict[str, int]:
    """环境变量可在首次建库时覆盖默认参数（容器部署用）。"""
    return {
        "condition_seconds": int(
            os.environ.get("CHAMBER_CONDITION_SECONDS", DEFAULT_CONDITION_SECONDS)
        ),
        "outside_seconds": int(
            os.environ.get("CHAMBER_OUTSIDE_SECONDS", DEFAULT_OUTSIDE_SECONDS)
        ),
    }


def get_settings(conn) -> dict[str, int]:
    """读取调湿参数；单行表不存在时回退默认/环境值。"""
    row = conn.execute(
        "SELECT condition_seconds, outside_seconds FROM chamber_settings WHERE id = 1"
    ).fetchone()
    if row is None:
        return default_settings()
    return {
        "condition_seconds": int(row["condition_seconds"]),
        "outside_seconds": int(row["outside_seconds"]),
    }


def upsert_settings(conn, condition_seconds: int, outside_seconds: int) -> None:
    conn.execute(
        """
        INSERT INTO chamber_settings (id, condition_seconds, outside_seconds, updated_at)
        VALUES (1, ?, ?, datetime('now', 'localtime'))
        ON CONFLICT(id) DO UPDATE SET
            condition_seconds = excluded.condition_seconds,
            outside_seconds   = excluded.outside_seconds,
            updated_at         = datetime('now', 'localtime')
        """,
        (int(condition_seconds), int(outside_seconds)),
    )


def evaluate(piece, settings: Mapping[str, int], now: float | None = None) -> dict[str, Any]:
    """判定一张片当前的调湿/填报资格（检测台提交与页面展示共用）。

    返回 key:
      none        从未入箱，可正常填报
      in          在箱中，不可填报（须先取出）
      early       提前取出（连续时长不足），不可填报，可重新入箱
      timeout     达标取出但超过箱外时限，不可填报，可重新入箱
      valid_out   达标取出且在箱外时限内，可填报
    """
    now = now if now is not None else now_ts()
    condition = int(settings["condition_seconds"])
    window = int(settings["outside_seconds"])
    keys = piece.keys() if hasattr(piece, "keys") else []
    state = piece["chamber_state"] if "chamber_state" in keys else "none"

    if state == "none":
        return {
            "key": "none",
            "label": "未入箱",
            "eligible": True,
            "detail": "从未入箱，照常填报",
            "reason": "",
        }

    if state == "in":
        since = piece["chamber_since"] if "chamber_since" in keys else None
        duration = max(0.0, now - float(since)) if since is not None else 0.0
        reached = condition <= 0 or duration >= condition
        return {
            "key": "in",
            "label": "在箱调湿",
            "eligible": False,
            "duration": duration,
            "condition": condition,
            "reached": reached,
            "progress": min(1.0, duration / condition) if condition > 0 else 1.0,
            "detail": f"本次开箱后已连续调湿 {human_duration(duration)} / 需 {human_duration(condition)}",
            "reason": (
                f"{piece['code']} 仍在调湿箱内（本次开箱后已连续调湿 {human_duration(duration)}，"
                f"规定需 {human_duration(condition)}），请制样员先取出后再填报"
            ),
        }

    # state == 'out'
    takeout_ok = bool(piece["chamber_takeout_ok"]) if "chamber_takeout_ok" in keys else False
    stored_dur = piece["chamber_takeout_dur"] if "chamber_takeout_dur" in keys else None
    if not takeout_ok:
        duration = float(stored_dur) if stored_dur is not None else 0.0
        return {
            "key": "early",
            "label": "提前取出",
            "eligible": False,
            "duration": duration,
            "condition": condition,
            "detail": f"取出前连续调湿 {human_duration(duration)} / 需 {human_duration(condition)}",
            "reason": (
                f"{piece['code']} 属提前取出：开箱前连续调湿仅 {human_duration(duration)}，"
                f"不足规定的 {human_duration(condition)}，不能填报；请重新入箱调湿"
            ),
        }

    takeout_at = piece["chamber_takeout_at"] if "chamber_takeout_at" in keys else None
    elapsed = max(0.0, now - float(takeout_at)) if takeout_at is not None else 0.0
    if elapsed > window:
        return {
            "key": "timeout",
            "label": "箱外超时",
            "eligible": False,
            "outside_elapsed": elapsed,
            "outside_limit": window,
            "detail": f"取出后已 {human_duration(elapsed)}，超过箱外时限 {human_duration(window)}",
            "reason": (
                f"{piece['code']} 已超时：达标取出后经过 {human_duration(elapsed)}，"
                f"超过箱外填报时限 {human_duration(window)}，本次填报退回；请重新入箱调湿"
            ),
        }

    return {
        "key": "valid_out",
        "label": "箱外待填报",
        "eligible": True,
        "outside_elapsed": elapsed,
        "outside_limit": window,
        "outside_remaining": max(0.0, window - elapsed),
        "detail": f"调湿达标，箱外剩余 {human_duration(window - elapsed)} 内可填报",
        "reason": "",
    }


def _dedupe_ids(ids: Sequence[Any]) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for raw in ids:
        pid = int(raw)
        if pid not in seen:
            seen.add(pid)
            result.append(pid)
    return result


def _open_opening(conn, kind: str, now: float, count: int) -> int:
    cur = conn.execute(
        "INSERT INTO chamber_openings (kind, occurred_at, piece_count)"
        " VALUES (?, ?, ?)",
        (kind, float(now), count),
    )
    return int(cur.lastrowid)


def _log_event(
    conn,
    opening_id: int,
    piece_id: int,
    action: str,
    interval_start: float | None = None,
    duration: float | None = None,
    qualified: bool | None = None,
) -> None:
    conn.execute(
        "INSERT INTO chamber_events"
        " (opening_id, piece_id, action, interval_start, duration, qualified)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            opening_id,
            piece_id,
            action,
            float(interval_start) if interval_start is not None else None,
            float(duration) if duration is not None else None,
            None if qualified is None else (1 if qualified else 0),
        ),
    )


def _fetch_pieces(conn, ids: Sequence[int]):
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT * FROM pieces WHERE id IN ({placeholders})", list(ids)
    ).fetchall()
    by_id = {p["id"]: p for p in rows}
    return [by_id[i] for i in ids if i in by_id], by_id


def enter_pieces(conn, raw_ids: Sequence[Any], now: float | None = None):
    """批量入箱（一次开箱）。

    成功返回 dict(opening_id, entered=[Row...], remainers=[Row...])。
    任何校验失败抛 ChamberError，且不写任何数据（路由负责回滚）。
    """
    now = now if now is not None else now_ts()
    ids = _dedupe_ids(raw_ids)
    if not ids:
        raise ChamberError("请先勾选要入箱的已发未测原片")

    ordered, by_id = _fetch_pieces(conn, ids)
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ChamberError(f"勾选的片号（id={missing[0]}）不存在，入箱整批退回")
    for p in ordered:
        if p["piece_type"] != "orig":
            raise ChamberError(
                f"{p['code']} 是补片而非原片，调湿箱只接收已发未测的原片；本次入箱整批退回"
            )
        if p["status"] != "pending":
            raise ChamberError(
                f"{p['code']} 当前状态不是“已发未测”（待制片，实际为 {p['status']}），"
                "不能入箱；本次入箱整批退回"
            )
        if p["chamber_state"] == "in":
            raise ChamberError(f"{p['code']} 已在调湿箱内，请勿重复入箱；本次入箱整批退回")

    opening_id = _open_opening(conn, "enter", now, len(ordered))
    for p in ordered:
        conn.execute(
            "UPDATE pieces SET chamber_state = 'in', chamber_since = ?,"
            " chamber_takeout_at = NULL, chamber_takeout_dur = NULL,"
            " chamber_takeout_ok = 0 WHERE id = ?",
            (float(now), p["id"]),
        )
        _log_event(conn, opening_id, p["id"], "enter", interval_start=now)

    # 留在箱内、不在本批入箱名单中的片：本次开箱同样重新计时
    placeholders = ",".join("?" * len(ids))
    remainers = conn.execute(
        f"SELECT * FROM pieces WHERE chamber_state = 'in' AND id NOT IN ({placeholders})",
        list(ids),
    ).fetchall()
    for p in remainers:
        conn.execute("UPDATE pieces SET chamber_since = ? WHERE id = ?", (float(now), p["id"]))
        _log_event(conn, opening_id, p["id"], "reset", interval_start=now)

    return {"opening_id": opening_id, "entered": ordered, "remainers": list(remainers)}


def take_out_pieces(conn, raw_ids: Sequence[Any], settings: Mapping[str, int],
                    now: float | None = None) -> dict[str, Any]:
    """批量取出（一次开箱）。

    关键原子规则：名单中只要有一张当前不在箱内，立即抛 ChamberError，
    此前不做任何写入；路由回滚后各片计时照旧。
    """
    now = now if now is not None else now_ts()
    ids = _dedupe_ids(raw_ids)
    if not ids:
        raise ChamberError("请先勾选要取出的在箱片")

    ordered, by_id = _fetch_pieces(conn, ids)
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ChamberError(
            f"取片整批退回：片号 id={missing[0]} 不存在；本批各片计时保持不变"
        )
    for p in ordered:
        if p["chamber_state"] != "in":
            info = evaluate(p, settings, now)
            raise ChamberError(
                f"取片整批退回：{p['code']} 已不在调湿箱内（当前状态：{info['label']}）；"
                "按规则整次退回，本批各片计时照旧"
            )

    opening_id = _open_opening(conn, "takeout", now, len(ordered))
    qualified: list[tuple[Any, float]] = []
    early: list[tuple[Any, float]] = []
    condition = int(settings["condition_seconds"])

    for p in ordered:
        since = p["chamber_since"]
        duration = max(0.0, now - float(since)) if since is not None else 0.0
        is_qualified = condition <= 0 or duration >= condition
        conn.execute(
            "UPDATE pieces SET chamber_state = 'out', chamber_takeout_at = ?,"
            " chamber_takeout_dur = ?, chamber_takeout_ok = ? WHERE id = ?",
            (float(now), duration, 1 if is_qualified else 0, p["id"]),
        )
        _log_event(
            conn, opening_id, p["id"], "takeout",
            interval_start=since, duration=duration, qualified=is_qualified,
        )
        (qualified if is_qualified else early).append((p, duration))

    # 未被取出、仍留在箱内的片：从本次开箱重新计时
    placeholders = ",".join("?" * len(ids))
    remainers = conn.execute(
        f"SELECT * FROM pieces WHERE chamber_state = 'in' AND id NOT IN ({placeholders})",
        list(ids),
    ).fetchall()
    for p in remainers:
        conn.execute("UPDATE pieces SET chamber_since = ? WHERE id = ?", (float(now), p["id"]))
        _log_event(conn, opening_id, p["id"], "reset", interval_start=now)

    return {
        "opening_id": opening_id,
        "taken": ordered,
        "qualified": qualified,
        "early": early,
        "remainers": list(remainers),
        "now": now,
    }


def board(conn, settings: Mapping[str, int], now: float | None = None) -> dict[str, Any]:
    """制样页调湿箱面板数据：所有“已发未测原片”及其实时资格判定。"""
    now = now if now is not None else now_ts()
    rows = conn.execute(
        "SELECT * FROM pieces WHERE piece_type = 'orig' AND status = 'pending' ORDER BY id"
    ).fetchall()
    items = [(p, evaluate(p, settings, now)) for p in rows]
    return {
        "items": items,
        "in_box": [(p, info) for p, info in items if info["key"] == "in"],
        "enterable": [(p, info) for p, info in items if info["key"] != "in"],
        "out": [(p, info) for p, info in items if info["key"] in ("valid_out", "early", "timeout")],
    }
