from fastapi.testclient import TestClient

from app.worker import app

client = TestClient(app)


def test_worker_health_responde_ok():
    resposta = client.get("/health")

    assert resposta.status_code == 200
    assert resposta.json()["status"] == "ok"
