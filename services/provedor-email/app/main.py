"""Provedor simulado, com armazenamento idempotente em memória."""

import asyncio
import os
import random
from typing import Literal

from fastapi import FastAPI, HTTPException
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import BaseModel, Field

SERVICE_NAME = os.getenv("SERVICE_NAME", "provedor-email")


class Email(BaseModel):
    para: str = Field(min_length=1)
    assunto: str
    corpo: str
    chave_idempotencia: str = Field(min_length=1)


class Modo(BaseModel):
    modo: Literal["normal", "fora"] = "normal"
    taxa_falha: float = Field(default=0, ge=0, le=1)
    latencia_ms: int = Field(default=0, ge=0)


def criar_app():
    app = FastAPI(title=SERVICE_NAME)
    emails: dict[str, Email] = {}
    modo = Modo()
    Instrumentator().instrument(app).expose(app, include_in_schema=False)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": SERVICE_NAME}

    @app.post("/admin/modo")
    async def configurar(novo: Modo):
        nonlocal modo
        modo = novo
        return modo

    @app.post("/emails", status_code=202)
    async def enviar(email: Email):
        if modo.latencia_ms:
            await asyncio.sleep(modo.latencia_ms / 1000)
        if modo.modo == "fora" or random.random() < modo.taxa_falha:
            raise HTTPException(503, "Provedor indisponível")
        # Sem await entre consulta e gravação: duplicatas concorrentes são atômicas.
        return emails.setdefault(email.chave_idempotencia, email)

    @app.get("/emails")
    async def listar(para: str):
        return [email for email in emails.values() if email.para == para]

    return app


app = criar_app()
