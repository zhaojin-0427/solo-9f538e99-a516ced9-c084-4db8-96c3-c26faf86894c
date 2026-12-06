"""滩涂观测队单队放行 —— 纯调度逻辑（不依赖 Flask / SQLite，便于单测）。

时间约定：
* 所有时刻都是“同一天”的整数分钟，0 = 00:00，1440 = 24:00。
* 路线固定：岸边(A) → 高地(B) → 观察点(C)，共 4 次过段：
  l1out  A→B（第1段去程，潮窗 W1，耗时 g1）
  l2out  B→C（第2段去程，潮窗 W2，耗时 g2）
  l2back C→B（第2段返程，潮窗 W2，耗时 r2）
  l1back B→A（第1段返程，潮窗 W1，耗时 r1）
* 每段一个当日潮窗 [ws, we]，同一次过段的 [出发, 到达] 必须完整落在该窗口内。
* 只允许在岸边(A)和高地(B)等潮；观察点(C)只有固定停留 stay，不等待潮窗。
"""

from __future__ import annotations

import re
from typing import Any, Mapping

# ---- 常量与参数规格 ---------------------------------------------------------

MIN_MINUTE = 0
MAX_MINUTE = 1440

# (键, 中文名, 最小值, 最大值, 表单默认值)
PARAM_SPEC: list[tuple[str, str, int, int, int]] = [
    ("w1s", "第1段潮窗开始（岸边↔高地）", 0, 1440, 360),
    ("w1e", "第1段潮窗结束（岸边↔高地）", 0, 1440, 600),
    ("g1", "第1段去程耗时：岸边 → 高地（分钟）", 1, 600, 30),
    ("r1", "第1段返程耗时：高地 → 岸边（分钟）", 1, 600, 30),
    ("w2s", "第2段潮窗开始（高地↔观察点）", 0, 1440, 360),
    ("w2e", "第2段潮窗结束（高地↔观察点）", 0, 1440, 570),
    ("g2", "第2段去程耗时：高地 → 观察点（分钟）", 1, 600, 20),
    ("r2", "第2段返程耗时：观察点 → 高地（分钟）", 1, 600, 20),
    ("stay", "观察点固定停留时长（分钟）", 0, 600, 20),
]
PARAM_KEYS = [item[0] for item in PARAM_SPEC]
PARAM_DEFAULTS = {key: default for key, _label, _lo, _hi, default in PARAM_SPEC}
PARAM_LABELS = {key: label for key, label, _lo, _hi, _d in PARAM_SPEC}

# 过段定义（顺序即行程顺序）
CROSSING_DEFS: list[dict[str, Any]] = [
    {
        "key": "l1out",
        "seq": 1,
        "leg": 1,
        "direction": "out",
        "title": "第1段 · 岸边 → 高地",
        "short": "段1 去程",
        "origin": "岸边",
        "destination": "高地",
        "win_start": "w1s",
        "win_end": "w1e",
        "duration": "g1",
        "wait_allowed": True,   # 出发前可在岸边等潮
    },
    {
        "key": "l2out",
        "seq": 2,
        "leg": 2,
        "direction": "out",
        "title": "第2段 · 高地 → 观察点",
        "short": "段2 去程",
        "origin": "高地",
        "destination": "观察点",
        "win_start": "w2s",
        "win_end": "w2e",
        "duration": "g2",
        "wait_allowed": True,   # 出发前可在高地等潮
    },
    {
        "key": "l2back",
        "seq": 3,
        "leg": 2,
        "direction": "back",
        "title": "第2段 · 观察点 → 高地",
        "short": "段2 返程",
        "origin": "观察点",
        "destination": "高地",
        "win_start": "w2s",
        "win_end": "w2e",
        "duration": "r2",
        "wait_allowed": False,  # 观察点不等潮，停留结束即须出发
    },
    {
        "key": "l1back",
        "seq": 4,
        "leg": 1,
        "direction": "back",
        "title": "第1段 · 高地 → 岸边",
        "short": "段1 返程",
        "origin": "高地",
        "destination": "岸边",
        "win_start": "w1s",
        "win_end": "w1e",
        "duration": "r1",
        "wait_allowed": True,   # 回到高地后可等第1段潮窗
    },
]
DEF_BY_KEY = {d["key"]: d for d in CROSSING_DEFS}
CROSSING_KEYS = [d["key"] for d in CROSSING_DEFS]

# 演示情景：均为“队已过第一段栈道、人在高地”的现场，便于直接验证折返逻辑。
DEMO_SCENARIOS: dict[str, dict[str, Any]] = {
    "easy": {
        "title": "演示A · 时间充裕（可继续观测）",
        "desc": "W1 05:00–10:00 / W2 06:00–09:30，全程可走通，给出预计回岸时刻。",
        "team_name": "滩涂观测一队（演示A·时间充裕）",
        "params": {
            "w1s": 300, "w1e": 600, "g1": 30, "r1": 30,
            "w2s": 360, "w2e": 570, "g2": 20, "r2": 20, "stay": 20,
        },
        "shore_ready": None,
        # 第一段已报到：05:30 出发，实到高地 06:01（与理论 06:00 差 1 分钟，验证按实到重算）
        "seed": {"l1out": {"dep": 330, "arr": 361}},
    },
    "tight": {
        "title": "演示B · 潮窗吃紧（应在高地折返）",
        "desc": "续观会卡在段2返程；高地直接折返可行，给出折返与回岸时刻。",
        "team_name": "滩涂观测二队（演示B·潮窗吃紧）",
        "params": {
            "w1s": 300, "w1e": 480, "g1": 25, "r1": 25,
            "w2s": 360, "w2e": 420, "g2": 20, "r2": 25, "stay": 45,
        },
        "shore_ready": None,
        "seed": {"l1out": {"dep": 330, "arr": 356}},
    },
    "stranded": {
        "title": "演示C · 折返也来不及（指出卡点）",
        "desc": "实到高地偏晚，段1返程也赶不上潮窗，明确指出卡在哪一段。",
        "team_name": "滩涂观测三队（演示C·无法赶回）",
        "params": {
            "w1s": 300, "w1e": 400, "g1": 25, "r1": 25,
            "w2s": 360, "w2e": 420, "g2": 20, "r2": 25, "stay": 45,
        },
        "shore_ready": None,
        "seed": {"l1out": {"dep": 355, "arr": 380}},
    },
}


# ---- 基础工具 ---------------------------------------------------------------

def hm(minute: int | None) -> str:
    """整数分钟 -> HH:MM；1440 显示 24:00；None 显示 '--:--'。"""
    if minute is None:
        return "--:--"
    minute = int(minute)
    return f"{minute // 60:02d}:{minute % 60:02d}"


def parse_minute(raw: Any, label: str = "分钟", *, allow_empty: bool = False) -> int | None:
    """解析单个整数分钟输入。"""
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        if allow_empty:
            return None
        raise ValueError(f"{label}不能为空")
    if isinstance(raw, bool):
        raise ValueError(f"{label}必须是整数分钟")
    if isinstance(raw, int):
        value = raw
    else:
        text = str(raw).strip()
        if not re.fullmatch(r"\d+", text):
            raise ValueError(f"{label}必须是整数分钟（如 420 表示 07:00）")
        value = int(text)
    if not (MIN_MINUTE <= value <= MAX_MINUTE):
        raise ValueError(f"{label}必须在 {MIN_MINUTE}–{MAX_MINUTE} 分钟之间（同一天）")
    return value


def coerce_params(data: Mapping[str, Any]) -> tuple[dict[str, int], list[str]]:
    """从表单 / JSON 映射解析并校验全部行程参数，返回 (params, errors)。"""
    params: dict[str, int] = {}
    errors: list[str] = []
    for key, label, lo, hi, _default in PARAM_SPEC:
        raw = data.get(key) if hasattr(data, "get") else None
        if raw is None or (isinstance(raw, str) and raw.strip() == ""):
            errors.append(f"「{label}」不能为空")
            continue
        try:
            value = parse_minute(raw, label)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        assert value is not None
        if not (lo <= value <= hi):
            errors.append(f"「{label}」需在 {lo}–{hi} 分钟之间（{hm(lo)}–{hm(hi)}）")
            continue
        params[key] = value
    if not errors:
        if params["w1e"] <= params["w1s"]:
            errors.append("第1段潮窗结束时刻必须晚于开始时刻")
        if params["w2e"] <= params["w2s"]:
            errors.append("第2段潮窗结束时刻必须晚于开始时刻")
    return params, errors


def crossing_gate(
    params: Mapping[str, int], key: str, dep: int, arr: int | None = None
) -> tuple[bool, int, int, int]:
    """校验某次过段能否完整落在对应潮窗内。

    返回 (是否可行, 窗始, 窗终, 到达时刻[实际或按耗时推算])。
    """
    d = DEF_BY_KEY[key]
    ws = int(params[d["win_start"]])
    we = int(params[d["win_end"]])
    dur = int(params[d["duration"]])
    if arr is None:
        arr = dep + dur
    return (dep >= ws and arr <= we), ws, we, arr


# ---- 核心推算 ---------------------------------------------------------------

def _blank_step(d: dict[str, Any], params: Mapping[str, int]) -> dict[str, Any]:
    return {
        "key": d["key"],
        "seq": d["seq"],
        "title": d["title"],
        "short": d["short"],
        "origin": d["origin"],
        "destination": d["destination"],
        "window_start": int(params[d["win_start"]]),
        "window_end": int(params[d["win_end"]]),
        "duration": int(params[d["duration"]]),
        "latest_dep": int(params[d["win_end"]]) - int(params[d["duration"]]),
        # 实际报到
        "actual_dep": None,
        "actual_arr": None,
        # 推算时刻
        "dep": None,
        "arr": None,
        "dep_kind": None,   # actual / suggested
        "arr_kind": None,    # actual / predicted
        "wait_min": 0,
        "state": "suggested",  # suggested / departed / arrived / blocked / locked
        "window_ok": None,
        "issue": None,
    }


def turnback_at_highland(params: Mapping[str, int], b_time: int) -> dict[str, Any]:
    """队伍已在高地(B)时，直接放弃观测、走第1段返程回岸的可行折返安排。"""
    ws = int(params["w1s"])
    we = int(params["w1e"])
    r1 = int(params["r1"])
    dep = max(int(b_time), ws)          # 可在高地等潮
    arr = dep + r1
    latest_dep = we - r1                # 能在窗内走完的最晚出发
    feasible = dep >= ws and arr <= we
    reason = None
    if not feasible:
        reason = (
            f"当前在高地时刻 {hm(b_time)} 已晚于第1段返程最晚出发 {hm(latest_dep)}"
            f"（潮窗 {hm(ws)}–{hm(we)}，返程 {r1} 分钟），无法在本潮窗内赶回岸边"
        )
    return {
        "node": "高地",
        "ready_minute": int(b_time),
        "dep_minute": dep,
        "arr_minute": arr,
        "latest_dep_minute": latest_dep,
        "wait_minutes": dep - int(b_time),
        "feasible": feasible,
        "reason": reason,
    }


def build_schedule(
    params: Mapping[str, int],
    reports: Mapping[str, Mapping[str, Any] | None] | None = None,
    shore_ready: int | None = None,
) -> dict[str, Any]:
    """按参数 + 已报到实际时刻构建完整行程表与放行结论。

    reports: {key: {"actual_dep": int|None, "actual_arr": int|None, "status": str}}
    shore_ready: 队伍抵达岸边、可开始第1段的时刻（仅用于未确认出发前的预览）；
                 为 None 时按第1段潮窗开始做最早预览。
    """
    reports = reports or {}
    steps: list[dict[str, Any]] = []
    ready: int | None = shore_ready
    blocked_key: str | None = None
    blocked_reason: str | None = None

    for d in CROSSING_DEFS:
        key = d["key"]
        step = _blank_step(d, params)
        rep = reports.get(key) or {}
        ad = rep.get("actual_dep")
        aa = rep.get("actual_arr")
        if ad is not None:
            ad = int(ad)
        if aa is not None:
            aa = int(aa)
        step["actual_dep"] = ad
        step["actual_arr"] = aa

        if aa is not None:
            # —— 已报到到达：实到是最强锚点（允许只报到到达、未单独登记出发） ——
            if ad is not None:
                eff_dep = ad
                dep_kind = "actual"
            else:
                eff_dep = aa - step["duration"]  # 按去/返耗时反推出发
                dep_kind = "derived"
            step["dep"] = eff_dep
            step["dep_kind"] = dep_kind
            step["arr"] = aa
            step["arr_kind"] = "actual"
            step["state"] = "arrived"
            ok = eff_dep >= step["window_start"] and aa <= step["window_end"]
            step["window_ok"] = ok
            if not ok:
                step["issue"] = (
                    f"该次过段时刻 {hm(eff_dep)}–{hm(aa)} 与当前潮窗 "
                    f"{hm(step['window_start'])}–{hm(step['window_end'])} 不一致"
                    f"（潮窗可能已更正；历史记录保留，并按实到时刻继续重算）"
                )
            ready = aa
        elif ad is not None:
            # —— 已确认出发、尚未报到到达 ——
            step["dep"] = ad
            step["dep_kind"] = "actual"
            predicted_arr = ad + step["duration"]
            step["arr"] = predicted_arr
            step["arr_kind"] = "predicted"
            step["state"] = "departed"
            ok = ad >= step["window_start"] and step["arr"] <= step["window_end"]
            step["window_ok"] = ok
            if not ok:
                step["issue"] = (
                    f"已登记出发 {hm(ad)}，按耗时预计 {hm(step['arr'])} 到达，"
                    f"与当前潮窗 {hm(step['window_start'])}–{hm(step['window_end'])} 不一致"
                    f"（请尽快报到实到或更正潮窗；记录保留）"
                )
            ready = step["arr"]
        elif blocked_key is not None:
            # —— 上游已有卡点，本段建议作废/暂不排 ——
            step["state"] = "locked"
            step["issue"] = f"上游「{DEF_BY_KEY[blocked_key]['title']}」无法放行，本段暂不安排"
        else:
            # —— 尚未出发：给出建议时刻 ——
            if key == "l1out":
                origin_ready = shore_ready if shore_ready is not None else step["window_start"]
            else:
                origin_ready = ready if ready is not None else step["window_start"]

            if d["wait_allowed"]:
                dep = max(int(origin_ready), step["window_start"])
                wait_min = dep - int(origin_ready)
            else:
                # 观察点不等潮：停留结束即走，若早于窗始或晚于窗终都会卡住
                dep = int(origin_ready)
                wait_min = 0
            arr = dep + step["duration"]
            ok = dep >= step["window_start"] and arr <= step["window_end"]

            step["dep"] = dep
            step["arr"] = arr
            step["dep_kind"] = "suggested"
            step["arr_kind"] = "predicted"
            step["wait_min"] = wait_min
            step["window_ok"] = ok

            if ok:
                step["state"] = "suggested"
            else:
                step["state"] = "blocked"
                blocked_key = key
                if dep < step["window_start"]:
                    reason = (
                        f"{d['title']}：最早 {hm(dep)} 出发仍早于潮窗开始 "
                        f"{hm(step['window_start'])}，该段无法在同一潮窗内走完"
                    )
                elif arr > step["window_end"]:
                    reason = (
                        f"{d['title']}：按最早可行出发 {hm(dep)}、耗时 {step['duration']} 分钟，"
                        f"预计 {hm(arr)} 到达，晚于潮窗结束 {hm(step['window_end'])}；"
                        f"本段最晚出发为 {hm(step['latest_dep'])}"
                    )
                else:
                    reason = f"{d['title']}：无法在潮窗 {hm(step['window_start'])}–{hm(step['window_end'])} 内走完"
                step["issue"] = reason
                blocked_reason = reason
            ready = arr

        # 观察点固定停留：第2段去程到达 C 后，加上 stay 才是第2段返程的就绪时刻
        if key == "l2out" and step["arr"] is not None:
            ready = int(step["arr"]) + int(params["stay"])

        steps.append(step)

    by_key = {s["key"]: s for s in steps}
    l1 = by_key["l1out"]
    l1back = by_key["l1back"]

    # 高地 B 的实际/推算到达时刻（决策折返的锚点）
    b_time: int | None = None
    b_source: str | None = None
    if l1["actual_arr"] is not None:
        b_time = l1["actual_arr"]
        b_source = "actual_arrival"
    elif l1["actual_dep"] is not None:
        b_time = l1["actual_dep"] + int(params["g1"])
        b_source = "predicted_from_departure"

    turnback = turnback_at_highland(params, b_time) if b_time is not None else None

    blocked_step = next((s for s in steps if s["state"] == "blocked"), None)
    warnings = [s["issue"] for s in steps if s["issue"] and s["state"] in ("arrived", "departed")]

    return_shore: dict[str, Any] | None = None
    if l1back["arr"] is not None and l1back["state"] != "locked":
        return_shore = {
            "minute": l1back["arr"],
            "kind": l1back["arr_kind"],  # actual / predicted
            "key": "l1back",
        }

    complete = l1back["state"] == "arrived"

    # ---- 放行结论（页面横幅 + API 共用） ----
    if complete:
        verdict = "complete"
        banner = {
            "kind": "success",
            "title": "全队已安全回到岸边",
            "body": (
                f"第1段返程到达已记账：实际回岸 {hm(l1back['actual_arr'])}。"
                "本次行程闭环完成，四次过段均有记录。"
            ),
        }
    elif blocked_step is not None and blocked_step["key"] == "l1out":
        verdict = "blocked_shore"
        banner = {
            "kind": "danger",
            "title": "第1段（岸边 → 高地）无法在潮窗内走完",
            "body": blocked_step["issue"] or blocked_reason or "请更正第1段潮窗或出发分钟。",
        }
    elif blocked_step is not None and blocked_step["key"] in ("l2out", "l2back"):
        if turnback is not None and not turnback["feasible"]:
            verdict = "stranded"
            banner = {
                "kind": "danger",
                "title": "无法赶回岸边：卡点在第1段返程（高地 → 岸边）",
                "body": (
                    f"观测路线在「{blocked_step['title']}」先走不通；"
                    f"而高地直接折返也不可行——{turnback['reason']}。"
                    "请立即联系岸上协调或等待下一个潮窗（本演示按当日单潮窗计算）。"
                ),
            }
        elif turnback is not None:
            verdict = "turnback"
            banner = {
                "kind": "warning",
                "title": "继续观测后无法按时返岸，建议在高地折返",
                "body": (
                    f"观测路线卡点：{blocked_step['issue']} "
                    f"可行折返：{hm(turnback['dep_minute'])} 从高地出发，"
                    f"{hm(turnback['arr_minute'])} 回到岸边"
                    f"（最晚折返出发 {hm(turnback['latest_dep_minute'])}）。"
                ),
            }
        else:
            verdict = "observe_blocked"
            banner = {"kind": "warning", "title": "观测路线受阻", "body": blocked_step["issue"]}
    elif blocked_step is not None and blocked_step["key"] == "l1back":
        verdict = "blocked_return"
        banner = {
            "kind": "danger",
            "title": "返程卡在第1段（高地 → 岸边）",
            "body": blocked_step["issue"] or "请更正第1段潮窗或提前从高地出发。",
        }
    elif l1["actual_dep"] is None:
        verdict = "await_departure"
        if return_shore is not None:
            banner = {
                "kind": "info",
                "title": "参数已就绪，请确认第1段出发分钟",
                "body": (
                    f"按最早可走时刻预览：四次过段均可落在潮窗内，"
                    f"预计回岸 {hm(return_shore['minute'])}。"
                    "在「现场报到」中填写实际出发分钟后，将按实际时刻重新排程。"
                ),
            }
        else:
            banner = {
                "kind": "warning",
                "title": "当前参数下没有可行的全程安排",
                "body": "请查看时刻表中的红色卡点，或更正潮窗/耗时。",
            }
    else:
        verdict = "feasible"
        ret_text = (
            f"实际回岸 {hm(return_shore['minute'])}"
            if return_shore and return_shore["kind"] == "actual"
            else f"预计回岸 {hm(return_shore['minute']) if return_shore else '--:--'}"
        )
        extra = ""
        if b_source == "predicted_from_departure":
            extra = "（第1段到达为按耗时推算，报到实到后将自动重算）"
        banner = {
            "kind": "success",
            "title": "当前安排可行：可继续观测并按潮窗返岸",
            "body": f"全部剩余过段均可落在对应潮窗内，{ret_text}。{extra}",
        }

    return {
        "params": dict(params),
        "steps": steps,
        "by_key": by_key,
        "blocked": (
            {"key": blocked_step["key"], "title": blocked_step["title"], "reason": blocked_step["issue"]}
            if blocked_step is not None
            else None
        ),
        "turnback": turnback,
        "b_time": b_time,
        "b_source": b_source,
        "return_shore": return_shore,
        "complete": complete,
        "verdict": verdict,
        "banner": banner,
        "warnings": warnings,
    }
