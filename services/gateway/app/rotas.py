"""Rotas públicas do Gateway (ver docs/contratos.md: API pública).

Cada rota autentica, checa a role e encaminha a requisição ao serviço interno.
O corpo e o status do destino voltam ao cliente sem alteração: quem valida o
corpo e decide 201/409/422 é o serviço interno, não o Gateway.
"""

import asyncio
from typing import Annotated
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Header, Request, Response

from app.auth import ErroGateway, Usuario, autenticar, exigir_role

router = APIRouter()

# Headers da resposta do destino que o cliente precisa ver. Os demais (content-length,
# server, date...) são recalculados pelo próprio Gateway.
HEADERS_DA_RESPOSTA = ("content-type", "retry-after")

AuthorizationHeader = Annotated[str | None, Header()]


def _usuario(request: Request, authorization: str | None) -> Usuario:
    return autenticar(authorization, request.app.state.jwt_secret)


def _headers_identidade(usuario: Usuario) -> dict[str, str]:
    return {"X-Usuario-Id": usuario.id, "X-Usuario-Role": usuario.role}


async def _encaminhar(
    request: Request,
    destino: str,
    metodo: str,
    caminho: str,
    headers: dict[str, str] | None = None,
) -> Response:
    cliente: httpx.AsyncClient = request.app.state.clientes[destino]
    semaforo: asyncio.Semaphore = request.app.state.semaforos[destino]
    headers = dict(headers or {})
    corpo = await request.body()
    if corpo:
        headers["Content-Type"] = request.headers.get("content-type", "application/json")

    sem_resposta = ErroGateway(
        502, "servico_indisponivel", f"O serviço {destino} não respondeu a tempo."
    )
    # A espera pela vaga no semáforo substitui a espera no pool do httpx (ver
    # criar_semaforos em app/main.py), então usa o mesmo timeout de pool.
    try:
        async with asyncio.timeout(cliente.timeout.pool):
            await semaforo.acquire()
    except TimeoutError as erro:
        raise sem_resposta from erro

    try:
        resposta = await cliente.request(metodo, caminho, content=corpo or None, headers=headers)
    except httpx.TimeoutException as erro:
        raise sem_resposta from erro
    except httpx.TransportError as erro:
        raise ErroGateway(
            502, "servico_indisponivel", f"O serviço {destino} está fora do ar."
        ) from erro
    finally:
        semaforo.release()

    return Response(
        content=resposta.content,
        status_code=resposta.status_code,
        headers={k: v for k, v in resposta.headers.items() if k.lower() in HEADERS_DA_RESPOSTA},
    )


@router.post("/auth/login")
async def login(request: Request) -> Response:
    return await _encaminhar(request, "identidade", "POST", "/login")


@router.post("/turmas")
async def abrir_turma(request: Request, authorization: AuthorizationHeader = None) -> Response:
    usuario = _usuario(request, authorization)
    exigir_role(usuario, "coordenacao")
    return await _encaminhar(request, "vagas", "POST", "/turmas", _headers_identidade(usuario))


@router.get("/turmas")
async def listar_turmas(request: Request, authorization: AuthorizationHeader = None) -> Response:
    usuario = _usuario(request, authorization)
    return await _encaminhar(request, "consulta", "GET", "/turmas", _headers_identidade(usuario))


@router.get("/turmas/{turma_id}")
async def obter_turma(
    request: Request, turma_id: str, authorization: AuthorizationHeader = None
) -> Response:
    usuario = _usuario(request, authorization)
    return await _encaminhar(
        request,
        "consulta",
        "GET",
        f"/turmas/{quote(turma_id, safe='')}",
        _headers_identidade(usuario),
    )


@router.post("/matriculas")
async def pedir_matricula(
    request: Request,
    authorization: AuthorizationHeader = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> Response:
    usuario = _usuario(request, authorization)
    exigir_role(usuario, "aluno")
    headers = _headers_identidade(usuario)
    # A Inscrição é dona da regra de idempotência (chave obrigatória, deduplicação
    # no Redis): o Gateway só repassa o header.
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return await _encaminhar(request, "inscricao", "POST", "/matriculas", headers)


@router.get("/matriculas/{pedido_id}")
async def obter_pedido(
    request: Request, pedido_id: str, authorization: AuthorizationHeader = None
) -> Response:
    usuario = _usuario(request, authorization)
    exigir_role(usuario, "aluno")
    return await _encaminhar(
        request,
        "consulta",
        "GET",
        f"/matriculas/{quote(pedido_id, safe='')}",
        _headers_identidade(usuario),
    )
