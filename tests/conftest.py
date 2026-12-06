"""pytest 公共夹具：每个用例使用独立临时 SQLite 数据库。

注意：在导入 app 之前先给 TIDAL_DB 一个仓库外的默认值，
避免 import app 时模块级 create_app() 在仓库 data/ 下建库。
"""

import os
import tempfile

os.environ.setdefault(
    "TIDAL_DB", os.path.join(tempfile.mkdtemp(prefix="tidal-pytest-"), "trips.db")
)

import pytest  # noqa: E402


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TIDAL_DB", str(tmp_path / "test-trips.db"))
    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client
