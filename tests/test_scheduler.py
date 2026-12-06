"""调度核心单测：潮窗包含、等待规则、卡点诊断、高地折返、更正重算。"""

import scheduler as sch

DEFAULTS = dict(sch.PARAM_DEFAULTS)


def reports_from_seed(seed):
    return {
        key: {"actual_dep": v["dep"], "actual_arr": v["arr"], "status": "arrived"}
        for key, v in seed.items()
    }


def demo_view(scenario):
    preset = sch.DEMO_SCENARIOS[scenario]
    return sch.build_schedule(preset["params"], reports_from_seed(preset["seed"]))


# ---- 时间工具 ---------------------------------------------------------------

def test_hm_formatting():
    assert sch.hm(0) == "00:00"
    assert sch.hm(420) == "07:00"
    assert sch.hm(1440) == "24:00"
    assert sch.hm(None) == "--:--"


def test_parse_minute_accepts_string_and_rejects_bad():
    assert sch.parse_minute("420") == 420
    assert sch.parse_minute(600) == 600
    try:
        sch.parse_minute("7:00")
        assert False, "非纯整数应报错"
    except ValueError:
        pass
    try:
        sch.parse_minute(1500)
        assert False, "超出当天分钟范围应报错"
    except ValueError:
        pass


# ---- 默认参数的最早预览 -------------------------------------------------------

def test_default_preview_is_feasible_and_lists_return():
    view = sch.build_schedule(DEFAULTS)
    assert view["verdict"] == "await_departure"
    assert [s["state"] for s in view["steps"]] == ["suggested"] * 4
    by = view["by_key"]
    assert by["l1out"]["dep"] == 360 and by["l1out"]["arr"] == 390
    assert by["l2out"]["dep"] == 390 and by["l2out"]["arr"] == 410
    # 观察点停留 20 分钟后才走段2返程，且不在 C 等潮
    assert by["l2back"]["dep"] == 430 and by["l2back"]["arr"] == 450
    assert by["l1back"]["dep"] == 450 and by["l1back"]["arr"] == 480
    assert view["return_shore"]["minute"] == 480
    assert view["blocked"] is None


def test_wait_at_highland_for_w2_window_start():
    params = dict(DEFAULTS)
    params.update({"w2s": 420, "w2e": 600})
    seed = {"l1out": {"dep": 300, "arr": 300}}  # 05:00 就到高地
    view = sch.build_schedule(params, reports_from_seed(seed))
    l2out = view["by_key"]["l2out"]
    assert l2out["wait_min"] == 120
    assert l2out["dep"] == 420 and l2out["arr"] == 440


def test_no_tide_wait_at_observation_point():
    # 段2去程有“实际”早到记录，停留结束时刻早于 W2 开始：C 不能等潮 -> 卡住
    params = dict(DEFAULTS)
    params.update({"w2s": 500, "w2e": 700, "g2": 10, "r2": 10, "stay": 10})
    reports = {
        "l1out": {"actual_dep": 300, "actual_arr": 300, "status": "arrived"},
        "l2out": {"actual_dep": 300, "actual_arr": 310, "status": "arrived"},
    }
    view = sch.build_schedule(params, reports)
    l2back = view["by_key"]["l2back"]
    assert l2back["state"] == "blocked"
    assert l2back["dep"] == 320  # 实到 C 310 + 固定停留 10
    assert "早于潮窗开始" in l2back["issue"]


# ---- 三个演示情景的判定 -------------------------------------------------------

def test_demo_easy_is_feasible_using_actual_arrival():
    view = demo_view("easy")
    assert view["verdict"] == "feasible"
    assert view["blocked"] is None
    # 第一段实到 361 而非 360，后续全部以 361 为锚
    assert view["by_key"]["l1out"]["arr"] == 361
    assert view["by_key"]["l2out"]["dep"] == 361
    assert view["return_shore"]["minute"] == 451  # 07:31
    assert view["turnback"]["feasible"] is True
    assert view["turnback"]["dep_minute"] == 361


def test_demo_tight_blocks_l2back_and_gives_turnback():
    view = demo_view("tight")
    assert view["verdict"] == "turnback"
    assert view["blocked"]["key"] == "l2back"
    tb = view["turnback"]
    assert tb["feasible"] is True
    assert tb["ready_minute"] == 356
    assert tb["dep_minute"] == 356       # 已在 W1 内，无需等
    assert tb["arr_minute"] == 381        # 06:21 回岸
    assert tb["latest_dep_minute"] == 455  # 07:35 最晚折返
    assert "折返" in view["banner"]["title"]
    # 被上游卡住的 l1back 不编造时刻
    assert view["by_key"]["l1back"]["state"] == "locked"


def test_demo_stranded_names_l1_return_as_fatal_block():
    view = demo_view("stranded")
    assert view["verdict"] == "stranded"
    assert view["blocked"]["key"] == "l2back"   # 续观路线先卡
    assert view["turnback"]["feasible"] is False
    assert view["turnback"]["latest_dep_minute"] == 375
    assert view["turnback"]["ready_minute"] == 380
    assert "第1段返程" in view["banner"]["title"]
    assert view["banner"]["kind"] == "danger"


# ---- 潮窗更正后按新窗重算 -----------------------------------------------------

def test_window_correction_unblocks_pending_route():
    tight = sch.DEMO_SCENARIOS["tight"]
    old = sch.build_schedule(tight["params"], reports_from_seed(tight["seed"]))
    assert old["verdict"] == "turnback"

    new_params = dict(tight["params"])
    new_params["w2e"] = 470  # 放宽段2潮窗
    new = sch.build_schedule(new_params, reports_from_seed(tight["seed"]))
    assert new["verdict"] == "feasible"
    assert new["blocked"] is None
    assert new["by_key"]["l2back"]["arr"] == 450
    assert new["return_shore"]["minute"] == 475
    # 已报到的第一段实到时刻不随更正改变
    assert new["by_key"]["l1out"]["actual_arr"] == 356


def test_historical_crossing_outside_new_window_is_warned_not_rewritten():
    params = dict(sch.DEMO_SCENARIOS["easy"]["params"])
    reports = reports_from_seed(sch.DEMO_SCENARIOS["easy"]["seed"])  # l1 arr 361
    params["w1s"] = 400  # 更正后 W1 06:40 才开始，历史过段落在窗外
    view = sch.build_schedule(params, reports)
    l1 = view["by_key"]["l1out"]
    assert l1["window_ok"] is False
    assert len(view["warnings"]) == 1
    assert l1["actual_arr"] == 361  # 记录仍在
    # 下游仍按实到 361 推算
    assert view["by_key"]["l2out"]["dep"] == 361


# ---- 放行闸门 -----------------------------------------------------------------

def test_crossing_gate():
    params = DEFAULTS  # w1 360-600, g1=30
    ok, ws, we, arr = sch.crossing_gate(params, "l1out", 590)
    assert ok is False and ws == 360 and we == 600 and arr == 620
    ok2, *_ = sch.crossing_gate(params, "l1out", 360)
    assert ok2 is True
