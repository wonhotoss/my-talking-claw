import pytest
from fastapi.testclient import TestClient

from app import server


client = TestClient(server.app)


def test_get_health() -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_a_drawn_face_set_is_served_under_api_face(tmp_path) -> None:
    (tmp_path / "parts.json").write_text('{"parts": {}}', encoding="utf-8")
    (tmp_path / "eyes_open.png").write_bytes(b"\x89PNG fake")
    target = server.FastAPI()
    server.mount_face(target, tmp_path)
    face_client = TestClient(target)

    assert face_client.get("/api/face/parts.json").json() == {"parts": {}}
    assert face_client.get("/api/face/eyes_open.png").content == b"\x89PNG fake"
    assert face_client.get("/api/face/missing.png").status_code == 404


def test_a_face_dir_without_parts_json_fails_at_startup(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        server.mount_face(server.FastAPI(), tmp_path)


def test_without_face_dir_there_is_no_drawn_face() -> None:
    assert client.get("/api/face/parts.json").status_code == 404
