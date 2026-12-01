"""Emissão do JWT do login simulado (ver docs/contratos.md: Autenticação).

Não há banco de usuários: qualquer `aluno<dígitos>` ou `coord`, com a senha
`123456`, é aceito. A regra fica no código (não num banco) para permitir
simular milhares de alunos nos testes de carga sem precisar de cadastro.
"""

import os
import re
import time

import jwt

SENHA_VALIDA = "123456"
EMISSOR = "identidade"
EXPIRACAO_SEGUNDOS = 60 * 60

_PADRAO_ALUNO = re.compile(r"^aluno\d+$")


class CredenciaisInvalidas(Exception):
    """Usuário ou senha não batem com a regra simulada do contrato."""


def _role(usuario: str) -> str:
    if usuario == "coord":
        return "coordenacao"
    if _PADRAO_ALUNO.match(usuario):
        return "aluno"
    raise CredenciaisInvalidas


def emitir_token(usuario: str, senha: str) -> dict[str, str | int]:
    """Valida usuário/senha e emite o JWT.

    Levanta `CredenciaisInvalidas` se a senha ou o formato do usuário não
    baterem com a regra simulada.
    """
    if senha != SENHA_VALIDA:
        raise CredenciaisInvalidas

    role = _role(usuario)

    agora = int(time.time())
    payload = {
        "sub": usuario,
        "role": role,
        "iss": EMISSOR,
        "iat": agora,
        "exp": agora + EXPIRACAO_SEGUNDOS,
    }
    # Lido a cada chamada (não em import) para refletir o valor atual do ambiente nos testes.
    segredo = os.getenv("JWT_SECRET", "dev-secret-troque-em-producao")
    token = jwt.encode(payload, segredo, algorithm="HS256")

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": EXPIRACAO_SEGUNDOS,
    }
