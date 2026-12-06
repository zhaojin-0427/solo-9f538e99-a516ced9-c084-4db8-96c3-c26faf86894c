"""Flask 单队放行页 —— 路由与应用工厂。

运行：
    python app.py                 # 本地演示（默认 0.0.0.0:8000）
    gunicorn -w 1 -b 0.0.0.0:8000 app:app
Docker Compose 见 docker-compose.yml。
"""

from __future__ import annotations

import os
from typing import Any

from flask import Flask, flash, jsonify, redirect, render_template, request, url_for

import scheduler as sch
import service
import storage as db


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "tidal-demo-dev-secret-key")
    app.config["JSON_AS_ASCII"] = False

    db.init_db()

    @app.template_filter("hm")
    def hm_filter(minute: Any) -> str:
        return sch.hm(minute)

    # ------------------------------------------------------------------ 页面

    @app.get("/healthz")
    def healthz() -> Any:
        return jsonify({"ok": True, "service": "tidal-release"})

    @app.get("/")
    def index() -> Any:
        trips = service.list_trip_views()
        return render_template(
            "index.html",
            trips=trips,
            defaults=sch.PARAM_DEFAULTS,
            param_labels=sch.PARAM_LABELS,
            param_spec=sch.PARAM_SPEC,
            scenarios=sch.DEMO_SCENARIOS,
        )

    @app.post("/trips")
    def create_trip_page() -> Any:
        try:
            view = service.create_trip(
                request.form,
                team_name=request.form.get("team_name"),
                shore_ready_raw=request.form.get("shore_ready"),
                depart_minute_raw=request.form.get("depart_minute"),
            )
        except service.ServiceError as exc:
            for msg in exc.errors:
                flash(msg, "error")
            return render_template(
                "index.html",
                trips=service.list_trip_views(),
                defaults=sch.PARAM_DEFAULTS,
                param_labels=sch.PARAM_LABELS,
                param_spec=sch.PARAM_SPEC,
                scenarios=sch.DEMO_SCENARIOS,
                form_values=request.form,
            ), 400
        flash(f"行程 #{view['trip']['id']} 已创建，放行计划已生成。", "success")
        return redirect(url_for("trip_detail", trip_id=view["trip"]["id"]))

    @app.post("/trips/demo")
    def create_demo_page() -> Any:
        scenario = request.form.get("scenario", "easy")
        try:
            view = service.create_demo(scenario)
        except service.ServiceError as exc:
            flash(exc.message, "error")
            return redirect(url_for("index"))
        flash(f"已载入演示情景：{sch.DEMO_SCENARIOS[scenario]['title']}", "success")
        return redirect(url_for("trip_detail", trip_id=view["trip"]["id"]))

    @app.get("/trips/<int:trip_id>")
    def trip_detail(trip_id: int) -> Any:
        try:
            view = service.get_trip_view(trip_id)
        except service.ServiceError:
            return render_template("404.html"), 404
        return render_template(
            "trip.html",
            view=view,
            trip=view["trip"],
            schedule=view["schedule"],
            crossings=view["crossings"],
            events=view["events"],
            param_spec=sch.PARAM_SPEC,
            param_labels=sch.PARAM_LABELS,
            param_form=None,
            param_errors=[],
        )

    @app.post("/trips/<int:trip_id>/parameters")
    def correct_parameters_page(trip_id: int) -> Any:
        try:
            view = service.correct_parameters(trip_id, request.form)
        except service.ServiceError as exc:
            for msg in exc.errors:
                flash(msg, "error")
            error_view = service.get_trip_view_safe(trip_id)
            if error_view is None:
                flash("行程不存在或已被删除。", "error")
                return redirect(url_for("index")), 404
            return render_template(
                "trip.html",
                view=error_view,
                trip=error_view["trip"],
                schedule=error_view["schedule"],
                crossings=error_view["crossings"],
                events=error_view["events"],
                param_spec=sch.PARAM_SPEC,
                param_labels=sch.PARAM_LABELS,
                param_form=request.form,
                param_errors=exc.errors,
            ), 400
        flash("潮窗/参数已更正：尚未出发的建议已作废并按新数据重算，已报到记录保留。", "success")
        return redirect(url_for("trip_detail", trip_id=trip_id) + "#schedule")

    @app.post("/trips/<int:trip_id>/crossings/<key>/depart")
    def depart_page(trip_id: int, key: str) -> Any:
        try:
            service.record_departure(trip_id, key, request.form.get("minute"))
        except service.ServiceError as exc:
            flash(exc.message, "error")
        else:
            flash(f"已记录 {sch.DEF_BY_KEY[key]['title']} 的出发时刻。", "success")
        return redirect(url_for("trip_detail", trip_id=trip_id) + "#reports")

    @app.post("/trips/<int:trip_id>/crossings/<key>/arrive")
    def arrive_page(trip_id: int, key: str) -> Any:
        try:
            _view, newly = service.record_arrival(trip_id, key, request.form.get("minute"))
        except service.ServiceError as exc:
            flash(exc.message, "error")
        else:
            if newly:
                flash(f"{sch.DEF_BY_KEY[key]['title']} 到达已记账。", "success")
            else:
                flash(
                    f"{sch.DEF_BY_KEY[key]['title']} 的到达此前已记过一笔，"
                    "按“同一次过段到达只记一笔”规则未重复入账。",
                    "info",
                )
        return redirect(url_for("trip_detail", trip_id=trip_id) + "#reports")

    # ------------------------------------------------------------------ JSON API

    @app.get("/api/trips")
    def api_list_trips() -> Any:
        return jsonify({"trips": service.list_trip_views()})

    @app.get("/api/trips/<int:trip_id>")
    def api_trip_detail(trip_id: int) -> Any:
        try:
            return jsonify(service.get_trip_view(trip_id))
        except service.ServiceError as exc:
            return jsonify({"error": exc.message}), exc.status

    @app.get("/api/trips/<int:trip_id>/schedule")
    def api_schedule(trip_id: int) -> Any:
        try:
            return jsonify(service.get_trip_view(trip_id)["schedule"])
        except service.ServiceError as exc:
            return jsonify({"error": exc.message}), exc.status

    @app.post("/api/trips")
    def api_create_trip() -> Any:
        data = request.get_json(silent=True) or request.form
        try:
            view = service.create_trip(
                data,
                team_name=data.get("team_name"),
                shore_ready_raw=data.get("shore_ready"),
                depart_minute_raw=data.get("depart_minute"),
            )
            return jsonify(view), 201
        except service.ServiceError as exc:
            return jsonify({"error": exc.message, "errors": exc.errors}), exc.status

    @app.post("/api/trips/demo")
    def api_demo() -> Any:
        data = request.get_json(silent=True) or {}
        scenario = data.get("scenario", request.form.get("scenario", "easy"))
        try:
            return jsonify(service.create_demo(scenario)), 201
        except service.ServiceError as exc:
            return jsonify({"error": exc.message}), exc.status

    @app.post("/api/trips/<int:trip_id>/parameters")
    def api_parameters(trip_id: int) -> Any:
        data = request.get_json(silent=True) or request.form
        try:
            return jsonify(service.correct_parameters(trip_id, data))
        except service.ServiceError as exc:
            return jsonify({"error": exc.message, "errors": exc.errors}), exc.status

    @app.post("/api/trips/<int:trip_id>/crossings/<key>/depart")
    def api_depart(trip_id: int, key: str) -> Any:
        data = request.get_json(silent=True) or request.form
        try:
            view = service.record_departure(trip_id, key, data.get("minute"))
            return jsonify(view)
        except service.ServiceError as exc:
            return jsonify({"error": exc.message}), exc.status

    @app.post("/api/trips/<int:trip_id>/crossings/<key>/arrive")
    def api_arrive(trip_id: int, key: str) -> Any:
        data = request.get_json(silent=True) or request.form
        try:
            view, newly = service.record_arrival(trip_id, key, data.get("minute"))
            return jsonify({"view": view, "newly_recorded": newly})
        except service.ServiceError as exc:
            return jsonify({"error": exc.message}), exc.status

    @app.errorhandler(404)
    def not_found(_err: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"error": "not found"}), 404
        return render_template("404.html"), 404

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    app.run(host="0.0.0.0", port=port, debug=False)
