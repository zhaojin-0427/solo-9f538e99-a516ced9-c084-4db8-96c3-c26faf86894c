"""交付物完整性校验：Docker Compose / Dockerfile / 依赖 / 关键文件。"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_compose_file_is_valid_and_serves_app():
    compose_path = ROOT / "docker-compose.yml"
    assert compose_path.exists()
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    assert "services" in data and "tidal-release" in data["services"]
    svc = data["services"]["tidal-release"]
    assert svc["build"]["context"] == "."
    assert "8000:8000" in svc["ports"]
    assert svc["environment"]["TIDAL_DB"] == "/app/data/trips.db"
    assert "./data:/app/data" in svc["volumes"]
    assert svc.get("healthcheck")


def test_dockerfile_runs_gunicorn_app():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in text
    assert "requirements.txt" in text
    assert "gunicorn" in text
    assert "app:app" in text
    assert "EXPOSE 8000" in text


def test_requirements_pin_flask():
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "Flask==" in req
    assert "gunicorn==" in req


def test_key_files_present():
    for name in [
        "app.py", "scheduler.py", "storage.py", "service.py",
        "templates/base.html", "templates/index.html", "templates/trip.html",
        "static/style.css", "static/app.js", "README.md",
        "scripts/selftest.sh",
    ]:
        assert (ROOT / name).exists(), f"缺少交付文件 {name}"
