"""Flask 路由 / 服务层端到端测试（测试客户端 + 临时 SQLite）。"""

import json

import scheduler as sch
import storage as db


DEFAULT_FORM = {k: str(v) for k, v in sch.PARAM_DEFAULTS.items()}


def create_trip(client, **overrides):
    data = dict(DEFAULT_FORM)
    data["team_name"] = "测试队"
    data.update({k: str(v) for k, v in overrides.items()})
    return client.post("/trips", data=data)


# ---- 基础页面 ----------------------------------------------------------------

def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True


def test_index_renders_form_and_demo_buttons(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "滩涂观测队 · 单队放行页" in body
    assert 'name="w1s"' in body and 'name="stay"' in body
    assert 'value="360"' in body  # 默认 W1 开始
    for key in sch.DEMO_SCENARIOS:
        assert f'name="scenario" value="{key}"' in body


def test_unknown_trip_404(client):
    resp = client.get("/trips/999")
    assert resp.status_code == 404
    assert "不存在" in resp.get_data(as_text=True)


# ---- 完整 happy path：四次过段逐笔报到 ------------------------------------------

def test_full_happy_flow_with_reports(client):
    resp = create_trip(client)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/trips/1")

    page = client.get("/trips/1")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "放行单 #1" in body
    assert "预计回岸" in body
    assert "08:00" in body  # 默认参数最早预览回岸 480 分钟

    # 1) 确认第1段出发 06:00（360）
    r = client.post("/trips/1/crossings/l1out/depart", data={"minute": "360"})
    assert r.status_code == 302

    # 2) 报到第1段到达高地 06:30（390）
    r = client.post("/trips/1/crossings/l1out/arrive", data={"minute": "390"})
    assert r.status_code == 302

    # 3) 第2段去程 06:30 出发 -> 06:50 到观察点
    assert client.post("/trips/1/crossings/l2out/depart", data={"minute": "390"}).status_code == 302
    assert client.post("/trips/1/crossings/l2out/arrive", data={"minute": "410"}).status_code == 302

    # 4) 停留 20 分钟，07:10（430）段2返程 -> 07:30（450）到高地
    assert client.post("/trips/1/crossings/l2back/depart", data={"minute": "430"}).status_code == 302
    assert client.post("/trips/1/crossings/l2back/arrive", data={"minute": "450"}).status_code == 302

    # 5) 段1返程 07:30（450）-> 08:00（480）回岸
    assert client.post("/trips/1/crossings/l1back/depart", data={"minute": "450"}).status_code == 302
    r = client.post("/trips/1/crossings/l1back/arrive", data={"minute": "480"})
    assert r.status_code == 302

    body = client.get("/trips/1").get_data(as_text=True)
    assert "全队已安全回到岸边" in body
    assert "08:00" in body
    # 行程闭环后不再显示“按折返时刻登记段1返程”的操作按钮
    assert "登记第1段返程出发" not in body

    api = client.get("/api/trips/1").get_json()
    assert api["schedule"]["complete"] is True
    assert api["schedule"]["return_shore"] == {"minute": 480, "kind": "actual", "key": "l1back"}


# ---- 到达幂等：同一次过段只记一笔 ------------------------------------------------

def test_arrival_is_idempotent_single_entry(client):
    create_trip(client)
    client.post("/trips/1/crossings/l1out/depart", data={"minute": "360"})
    client.post("/trips/1/crossings/l1out/arrive", data={"minute": "390"})

    # 重复报到一个不同的到达时刻，必须保留第一笔
    resp = client.post(
        "/trips/1/crossings/l1out/arrive", data={"minute": "500"}, follow_redirects=True
    )
    assert "只记一笔" in resp.get_data(as_text=True)

    view = client.get("/api/trips/1").get_json()
    l1 = view["schedule"]["by_key"]["l1out"]
    assert l1["actual_arr"] == 390
    assert l1["actual_dep"] == 360

    with db.db_conn() as conn:
        rows = db.fetch_crossings(conn, 1)
        assert len(rows) == 4
        l1_row = db.fetch_crossing(conn, 1, "l1out")
        assert l1_row["actual_arr"] == 390 and l1_row["status"] == "arrived"


# ---- 出发闸门：不在同一潮窗内不予记录 --------------------------------------------

def test_departure_outside_window_rejected(client):
    create_trip(client)  # W1 360-600, g1=30
    resp = client.post(
        "/trips/1/crossings/l1out/depart", data={"minute": "590"}, follow_redirects=True
    )
    body = resp.get_data(as_text=True)
    assert "不在潮窗" in body and "09:30" in body  # 最晚出发 600-30=570 = 09:30
    view = client.get("/api/trips/1").get_json()
    assert view["schedule"]["by_key"]["l1out"]["actual_dep"] is None

    api = client.post(
        "/api/trips/1/crossings/l1out/depart", json={"minute": 590}
    )
    assert api.status_code == 400
    assert "error" in api.get_json()


def test_invalid_params_return_400_and_errors(client):
    resp = client.post("/trips", data={**DEFAULT_FORM, "w1e": "100", "w1s": "300"})
    assert resp.status_code == 400
    assert "结束时刻必须晚于开始" in resp.get_data(as_text=True)


# ---- 演示情景与折返判定 ----------------------------------------------------------

def test_demo_tight_renders_turnback_times(client):
    resp = client.post("/trips/demo", data={"scenario": "tight"})
    assert resp.status_code == 302
    body = client.get("/trips/1").get_data(as_text=True)
    for text in ["建议在高地折返", "05:56", "06:21", "07:35", "高地折返方案"]:
        assert text in body
    # 决策窗口内提供一键按折返时刻登记段1返程出发
    assert "按 05:56 登记第1段返程出发" in body


def test_demo_stranded_points_at_l1_return(client):
    client.post("/trips/demo", data={"scenario": "stranded"})
    body = client.get("/trips/1").get_data(as_text=True)
    assert "无法赶回岸边" in body
    assert "第1段返程" in body
    assert "折返也来不及" in body  # 侧栏失败框


def test_demo_easy_green(client):
    client.post("/trips/demo", data={"scenario": "easy"})
    view = client.get("/api/trips/1/schedule").get_json()
    assert view["verdict"] == "feasible"
    assert view["return_shore"]["minute"] == 451


# ---- 潮窗更正：作废未出发建议、保留已报到记录、按新窗重算 --------------------------

def test_window_correction_recomputes_and_keeps_reports(client):
    client.post("/trips/demo", data={"scenario": "tight"})
    before = client.get("/api/trips/1/schedule").get_json()
    assert before["verdict"] == "turnback"

    form = {k: str(v) for k, v in sch.DEMO_SCENARIOS["tight"]["params"].items()}
    form["w2e"] = "470"  # 放宽段2潮窗
    resp = client.post("/trips/1/parameters", data=form)
    assert resp.status_code == 302

    after = client.get("/api/trips/1/schedule").get_json()
    assert after["verdict"] == "feasible"
    assert after["blocked"] is None
    # 第一段实到 356 保留
    assert after["by_key"]["l1out"]["actual_arr"] == 356

    detail = client.get("/api/trips/1").get_json()
    assert detail["trip"]["params_rev"] == 2
    kinds = [e["kind"] for e in detail["events"]]
    assert "params_corrected" in kinds
    msg = [e["message"] for e in detail["events"] if e["kind"] == "params_corrected"][0]
    assert "作废" in msg and "保留" in msg


def test_parameter_correction_validation_error_renders_400(client):
    client.post("/trips/demo", data={"scenario": "easy"})
    form = {k: str(v) for k, v in sch.DEMO_SCENARIOS["easy"]["params"].items()}
    form["w1s"] = "900"
    form["w1e"] = "100"  # 窗反了
    resp = client.post("/trips/1/parameters", data=form)
    assert resp.status_code == 400
    assert "结束时刻必须晚于开始" in resp.get_data(as_text=True)


# ---- JSON API 创建 ---------------------------------------------------------------

def test_json_api_create_and_schedule(client):
    payload = {"team_name": "API队", **sch.PARAM_DEFAULTS}
    resp = client.post("/api/trips", json=payload)
    assert resp.status_code == 201
    trip_id = resp.get_json()["trip"]["id"]
    sched = client.get(f"/api/trips/{trip_id}/schedule").get_json()
    assert sched["verdict"] == "await_departure"

    api = client.post(
        f"/api/trips/{trip_id}/crossings/l1out/arrive", json={"minute": 400}
    )  # 未登记出发也允许报到到达（事实优先）
    assert api.status_code == 200
    assert api.get_json()["newly_recorded"] is True


def test_trip_listing_page_shows_saved_trips(client):
    create_trip(client)
    resp = client.get("/")
    assert "已保存行程（SQLite）" in resp.get_data(as_text=True)
    assert "测试队" in resp.get_data(as_text=True)
