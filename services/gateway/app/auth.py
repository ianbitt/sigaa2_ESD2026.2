"""Validação do JWT emitido pela Identidade (ver docs/contratos.md: Autenticação).

O Gateway é o único serviço que valida o token. Os serviços internos confiam
nos headers X-Usuario-Id e X-Usuario-Role que ele repassa.
"""

from dataclasses import dataclass

import jwt

EMISSOR = "identidade"
ROLES_VALIDAS = {"aluno", "coordenacao"}


class ErroGateway(Exception):
    """Erro que vira resposta no formato do contrato: {"erro", "mensagem"}."""

    def __init__(
        self,
        status: int,
        erro: str,
        mensagem: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(mensagem)
        self.status = status
        self.erro = erro
        self.mensagem = mensagem
        self.headers = headers


@dataclass(frozen=True)
class Usuario:
    id: str
    role: str


def _token_invalido(mensagem: str) -> ErroGateway:
    return ErroGateway(401, "token_invalido", mensagem)


def autenticar(authorization: str | None, segredo: str) -> Usuario:
    """Extrai e valida o token do header `Authorization: Bearer <token>`."""
    if not authorization:
        raise _token_invalido("Token ausente.")

    esquema, _, token = authorization.partition(" ")
    if esquema.lower() != "bearer" or not token:
        raise _token_invalido("Use o header Authorization: Bearer <token>.")

    try:
        claims = jwt.decode(
            token,
            segredo,
            algorithms=["HS256"],
            issuer=EMISSOR,
            options={"require": ["exp", "iss", "sub", "role"]},
        )
    except jwt.ExpiredSignatureError as erro:
        raise _token_invalido("Token expirado.") from erro
    except jwt.PyJWTError as erro:
        raise _token_invalido("Token inválido.") from erro

    if claims["role"] not in ROLES_VALIDAS:
        raise _token_invalido("Token inválido.")

    return Usuario(id=claims["sub"], role=claims["role"])


def exigir_role(usuario: Usuario, *roles: str) -> None:
    if usuario.role not in roles:
        raise ErroGateway(403, "sem_permissao", "Seu perfil não tem acesso a esta rota.")
