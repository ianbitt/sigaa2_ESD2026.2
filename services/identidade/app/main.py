"""Identidade: simula o login institucional (ver docs/contratos.md).

O nome do serviço vem da variável de ambiente SERVICE_NAME, definida no
docker-compose.yml.
"""

import os

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel

from app.tokens import CredenciaisInvalidas, emitir_token

SERVICE_NAME = os.getenv("SERVICE_NAME", "servico")

app = FastAPI(title=SERVICE_NAME)

# Expõe /metrics no formato do Prometheus (requisições, latência, erros).
Instrumentator().instrument(app).expose(app, include_in_schema=False)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness: responde 200 se o processo está de pé.

    Não há dependência externa (Postgres/Redis/RabbitMQ) neste serviço: a
    regra de login é só código, então o processo de pé já basta.
    """
    return {"status": "ok", "service": SERVICE_NAME}


class LoginRequest(BaseModel):
    usuario: str
    senha: str


@app.post("/login", response_model=None)
async def login(corpo: LoginRequest) -> dict[str, str | int] | JSONResponse:
    """Emite o JWT do login simulado. Mesmo contrato de POST /auth/login no Gateway.

    `response_model=None`: a resposta de sucesso (dict) e a de erro
    (JSONResponse) têm formatos diferentes, e o FastAPI não infere um
    response model a partir dessa união.
    """
    try:
        return emitir_token(corpo.usuario, corpo.senha)
    except CredenciaisInvalidas:
        return JSONResponse(
            status_code=401,
            content={
                "erro": "credenciais_invalidas",
                "mensagem": "Usuário ou senha inválidos.",
            },
        )
