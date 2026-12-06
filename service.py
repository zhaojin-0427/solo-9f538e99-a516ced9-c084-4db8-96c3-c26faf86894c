"""业务编排：参数校验、行程创建、潮窗更正、出发/到达报到，以及视图组装。

HTML 表单路由与 JSON API 共用本层，保证两条入口行为一致。
"""

from __future__ import annotations

from typing import Any, Mapping

import scheduler as sch
import storage as db


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400, errors: list[str] | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.errors = errors or [message]


# ---- 视图组装 ---------------------------------------------------------------

def _reports_from_rows(rows: list[Any]) -> dict[str, dict[str, Any]]:
    return {
        row["key"]: {
            "actual_dep": row["actual_dep"],
            "actual_arr": row["actual_arr"],
            "status": row["status"],
        }
        for row in rows
    }


def get_trip_view(trip_id: int) -> dict[str, Any]:
    with db.db_conn() as conn:
        trip = db.fetch_trip(conn, trip_id)
        if trip is None:
            raise ServiceError("行程不存在", 404)
        crossing_rows = db.fetch_crossings(conn, trip_id)
        event_rows = db.list_events(conn, trip_id)
        params = db.trip_params(trip)
        reports = _reports_from_rows(crossing_rows)
        shore_ready = trip["shore_ready"]
        schedule = sch.build_schedule(params, reports, shore_ready=shore_ready)
        return {
            "trip": dict(trip),
            "crossings": [dict(r) for r in crossing_rows],
            "events": [dict(r) for r in event_rows],
            "schedule": schedule,
        }


def get_trip_view_safe(trip_id: int) -> dict[str, Any] | None:
    try:
        return get_trip_view(trip_id)
    except ServiceError:
        return None


def list_trip_views() -> list[dict[str, Any]]:
    with db.db_conn() as conn:
        rows = db.list_trips(conn)
        result = []
        for trip in rows:
            crossing_rows = db.fetch_crossings(conn, trip["id"])
            params = db.trip_params(trip)
            schedule = sch.build_schedule(
                params, _reports_from_rows(crossing_rows), shore_ready=trip["shore_ready"]
            )
            arrived = sum(1 for r in crossing_rows if r["status"] == "arrived")
            result.append(
                {
                    "trip": dict(trip),
                    "verdict": schedule["verdict"],
                    "banner_title": schedule["banner"]["title"],
                    "return_shore": schedule["return_shore"],
                    "arrived_count": arrived,
                    "crossing_count": len(crossing_rows),
                }
            )
        return result


# ---- 创建 -------------------------------------------------------------------

def create_trip(
    raw: Mapping[str, Any],
    *,
    team_name: str | None = None,
    shore_ready_raw: Any = None,
    depart_minute_raw: Any = None,
) -> dict[str, Any]:
    """从表单/JSON 参数创建行程；可选地同时确认第1段出发。"""
    params, errors = sch.coerce_params(raw)
    if errors:
        raise ServiceError("行程参数校验未通过", 400, errors)

    shore_ready = None
    if shore_ready_raw not in (None, ""):
        try:
            shore_ready = sch.parse_minute(shore_ready_raw, "岸边就绪分钟", allow_empty=True)
        except ValueError as exc:
            raise ServiceError(str(exc), 400) from exc

    depart_minute = None
    if depart_minute_raw not in (None, ""):
        try:
            depart_minute = sch.parse_minute(depart_minute_raw, "第1段出发分钟")
        except ValueError as exc:
            raise ServiceError(str(exc), 400) from exc
        ok, ws, we, pred_arr = sch.crossing_gate(params, "l1out", depart_minute)
        if not ok:
            d = sch.DEF_BY_KEY["l1out"]
            raise ServiceError(
                f"第1段出发 {sch.hm(depart_minute)} 无法在潮窗 {sch.hm(ws)}–{sch.hm(we)} "
                f"内走完（耗时 {params['g1']} 分钟，预计到达 {sch.hm(pred_arr)}；"
                f"最晚出发 {sch.hm(we - params['g1'])}）",
                400,
            )

    name = (team_name or "").strip() or "滩涂观测队"
    with db.db_conn() as conn:
        trip_id = db.insert_trip(conn, params, name, shore_ready)
        if depart_minute is not None:
            row = db.fetch_crossing(conn, trip_id, "l1out")
            conn.execute(
                "UPDATE crossings SET actual_dep=?, status='departed', "
                "dep_at=datetime('now','localtime') WHERE id=?",
                (depart_minute, row["id"]),
            )
            db.add_event(
                conn, trip_id, "depart",
                f"第1段 · 岸边 → 高地 确认出发：{sch.hm(depart_minute)}"
                f"（预计 {sch.hm(depart_minute + params['g1'])} 到达高地）",
            )
    return get_trip_view(trip_id)


def create_demo(scenario: str) -> dict[str, Any]:
    if scenario not in sch.DEMO_SCENARIOS:
        raise ServiceError(f"未知演示情景：{scenario}", 404)
    preset = sch.DEMO_SCENARIOS[scenario]
    params, errors = sch.coerce_params(preset["params"])
    if errors:  # 演示数据本身必须合法
        raise ServiceError("演示参数错误：" + "；".join(errors), 500)
    with db.db_conn() as conn:
        trip_id = db.insert_trip(conn, params, preset["team_name"], preset.get("shore_ready"))
        db.seed_crossing_reports(conn, trip_id, preset.get("seed"))
        db.add_event(conn, trip_id, "demo", f"载入演示情景：{preset['title']}（队伍已过第一段栈道）")
    return get_trip_view(trip_id)


# ---- 潮窗 / 参数更正 ---------------------------------------------------------

def correct_parameters(trip_id: int, raw: Mapping[str, Any]) -> dict[str, Any]:
    params, errors = sch.coerce_params(raw)
    if errors:
        raise ServiceError("潮窗/参数更正未通过校验", 400, errors)

    with db.db_conn() as conn:
        trip = db.fetch_trip(conn, trip_id)
        if trip is None:
            raise ServiceError("行程不存在", 404)
        old = db.trip_params(trip)

        diffs: list[str] = []
        for key in sch.PARAM_KEYS:
            if int(old[key]) != int(params[key]):
                label = sch.PARAM_LABELS[key]
                if key in ("w1s", "w1e", "w2s", "w2e"):
                    diffs.append(f"{label} {sch.hm(old[key])}→{sch.hm(params[key])}")
                else:
                    diffs.append(f"{label.replace('（分钟）', '')} {old[key]}→{params[key]}分")

        rows = db.fetch_crossings(conn, trip_id)
        pending = [r for r in rows if r["status"] == "pending"]
        active = [r for r in rows if r["status"] in ("departed", "arrived")]
        pending_labels = "、".join(sch.DEF_BY_KEY[r["key"]]["short"] for r in pending) or "无"
        active_labels = "、".join(
            f"{sch.DEF_BY_KEY[r['key']]['short']}（{r['status'] == 'arrived' and '已到达' or '已出发'}）"
            for r in active
        ) or "无"

        conn.execute(
            """
            UPDATE trips SET w1s=?, w1e=?, g1=?, r1=?,
                             w2s=?, w2e=?, g2=?, r2=?, stay_c=?,
                             params_rev=params_rev+1
             WHERE id=?
            """,
            (
                params["w1s"], params["w1e"], params["g1"], params["r1"],
                params["w2s"], params["w2e"], params["g2"], params["r2"],
                params["stay"], trip_id,
            ),
        )
        rev = int(trip["params_rev"]) + 1
        db.add_event(
            conn, trip_id, "params_corrected",
            f"参数更正为 v{rev}：{'; '.join(diffs) if diffs else '数值未变（重新计算）'}。"
            f"已作废尚未出发路段的旧建议：{pending_labels}；"
            f"已出发/已到达记录保留：{active_labels}，并按实到时刻与新潮窗重算。",
        )
    return get_trip_view(trip_id)


# ---- 现场报到 ---------------------------------------------------------------

def record_departure(trip_id: int, key: str, minute_raw: Any) -> dict[str, Any]:
    if key not in sch.DEF_BY_KEY:
        raise ServiceError("未知路段", 404)
    d = sch.DEF_BY_KEY[key]
    try:
        minute = sch.parse_minute(minute_raw, f"{d['title']} 出发分钟")
    except ValueError as exc:
        raise ServiceError(str(exc), 400) from exc
    assert minute is not None

    with db.db_conn() as conn:
        trip = db.fetch_trip(conn, trip_id)
        if trip is None:
            raise ServiceError("行程不存在", 404)
        row = db.fetch_crossing(conn, trip_id, key)
        if row is None:
            raise ServiceError("过段记录不存在", 404)
        if row["status"] == "arrived":
            raise ServiceError(
                f"{sch.DEF_BY_KEY[key]['title']} 已报到到达（{sch.hm(row['actual_arr'])}），"
                "出发时刻随到达记录锁定，不能再改",
                409,
            )
        params = db.trip_params(trip)
        ok, ws, we, pred_arr = sch.crossing_gate(params, key, minute)
        if not ok:
            d = sch.DEF_BY_KEY[key]
            raise ServiceError(
                f"{d['title']}：出发 {sch.hm(minute)} 后预计 {sch.hm(pred_arr)} 到达，"
                f"不在潮窗 {sch.hm(ws)}–{sch.hm(we)} 内（最晚出发 {sch.hm(we - params[d['duration']])}），"
                "不予放行；请更正出发分钟或潮窗",
                400,
            )
        conn.execute(
            "UPDATE crossings SET actual_dep=?, status='departed', "
            "dep_at=datetime('now','localtime') WHERE id=?",
            (minute, row["id"]),
        )
        db.add_event(
            conn, trip_id, "depart",
            f"{d['title']} 确认出发：{sch.hm(minute)}"
            f"（按耗时预计 {sch.hm(minute + params[d['duration']])} 到达{d['destination']}）",
        )
    return get_trip_view(trip_id)


def record_arrival(
    trip_id: int, key: str, minute_raw: Any
) -> tuple[dict[str, Any], bool]:
    """记录到达；同一过段已有到达记录时幂等返回，绝不覆盖第一笔。

    返回 (view, newly_recorded)。
    """
    if key not in sch.DEF_BY_KEY:
        raise ServiceError("未知路段", 404)
    try:
        minute = sch.parse_minute(minute_raw, f"{sch.DEF_BY_KEY[key]['title']} 到达分钟")
    except ValueError as exc:
        raise ServiceError(str(exc), 400) from exc
    assert minute is not None

    with db.db_conn() as conn:
        trip = db.fetch_trip(conn, trip_id)
        if trip is None:
            raise ServiceError("行程不存在", 404)
        row = db.fetch_crossing(conn, trip_id, key)
        if row is None:
            raise ServiceError("过段记录不存在", 404)

        if row["status"] == "arrived" and row["actual_arr"] is not None:
            # 同一次过段的到达只记一笔：保留首次实到，幂等成功。
            return get_trip_view(trip_id), False

        conn.execute(
            "UPDATE crossings SET actual_arr=?, status='arrived', "
            "arr_at=datetime('now','localtime') WHERE id=?",
            (minute, row["id"]),
        )
        d = sch.DEF_BY_KEY[key]
        db.add_event(
            conn, trip_id, "arrive",
            f"{d['title']} 报到到达{d['destination']}：实到 {sch.hm(minute)}"
            + (f"（出发 {sch.hm(row['actual_dep'])}）" if row["actual_dep"] is not None else "（未单独登记出发）"),
        )
    return get_trip_view(trip_id), True
