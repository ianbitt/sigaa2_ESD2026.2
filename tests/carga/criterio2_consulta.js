// Critério de sucesso 2 (issue #14): p99 da consulta de vagas abaixo de 200 ms sob a carga do
// critério 1 (5.000 alunos em 1 minuto pedindo matrícula numa turma de 200 vagas), tudo pelo
// Gateway, com as proteções do contrato ligadas.
//
// Dois cenários rodam ao mesmo tempo, cada um com ALUNOS alunos distintos espalhados em DURACAO:
//   pedidos    POST /matriculas, como no critério 1: a escrita que muda as vagas e gera os
//              eventos que atualizam o read model e o cache da Consulta
//   consultas  GET /turmas e GET /turmas/{turma_id}, um aluno olhando as vagas
// O critério é o limiar do k6: p99 de cada rota de consulta abaixo de LIMIAR_P99_MS e 99% das
// consultas com 200 (uma recusa rápida não pode passar por consulta rápida).
//
// Os tokens são assinados aqui com JWT_SECRET (HS256, os mesmos claims da Identidade), para a
// carga não passar pelo login: o que se mede é a consulta, não a Identidade.
//
// Variáveis de ambiente (todas opcionais):
//   GATEWAY_URL    padrão http://gateway:8000 (k6 na rede do Compose; do host, http://localhost:8000)
//   JWT_SECRET     padrão dev-secret-troque-em-producao (o do docker-compose.yml)
//   TURMA_ID       padrão C2-<timestamp>; precisa ser novo a cada execução
//   ALUNOS         padrão 5000 (em cada cenário)
//   VAGAS          padrão 200
//   DURACAO        padrão 1m
//   LIMIAR_P99_MS  padrão 200

import exec from 'k6/execution';
import http from 'k6/http';
import { check, fail, sleep } from 'k6';
import { hmac } from 'k6/crypto';
import encoding from 'k6/encoding';
import { Counter } from 'k6/metrics';

const GATEWAY_URL = __ENV.GATEWAY_URL || 'http://gateway:8000';
const JWT_SECRET = __ENV.JWT_SECRET || 'dev-secret-troque-em-producao';
const ALUNOS = parseInt(__ENV.ALUNOS || '5000', 10);
const VAGAS = parseInt(__ENV.VAGAS || '200', 10);
const DURACAO = __ENV.DURACAO || '1m';
const LIMIAR_P99_MS = parseInt(__ENV.LIMIAR_P99_MS || '200', 10);
const JSON_HEADERS = { 'Content-Type': 'application/json' };

const pedidosAceitos = new Counter('pedidos_aceitos_202');
const pedidosOutros = new Counter('pedidos_outras_respostas');

function cenario(funcao) {
  return {
    executor: 'constant-arrival-rate',
    rate: ALUNOS,
    timeUnit: DURACAO,
    duration: DURACAO,
    preAllocatedVUs: 100,
    maxVUs: 1000,
    exec: funcao,
  };
}

export const options = {
  scenarios: { pedidos: cenario('pedir'), consultas: cenario('consultar') },
  thresholds: {
    'http_req_duration{name:GET /turmas/{turma_id}}': [`p(99)<${LIMIAR_P99_MS}`],
    'http_req_duration{name:GET /turmas}': [`p(99)<${LIMIAR_P99_MS}`],
    'checks{scenario:consultas}': ['rate>=0.99'],
    // Sem limiar de verdade: só fazem as métricas do pedido aparecerem no resumo.
    'http_req_duration{name:POST /matriculas}': ['p(95)>=0'],
    'http_req_failed{name:POST /matriculas}': ['rate>=0'],
  },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
};

const CABECALHO_JWT = encoding.b64encode(JSON.stringify({ alg: 'HS256', typ: 'JWT' }), 'rawurl');

function token(sub, role) {
  const claims = { sub, role, iss: 'identidade', exp: Math.floor(Date.now() / 1000) + 3600 };
  const dados = `${CABECALHO_JWT}.${encoding.b64encode(JSON.stringify(claims), 'rawurl')}`;
  return `${dados}.${hmac('sha256', JWT_SECRET, dados, 'base64rawurl')}`;
}

// Índice da iteração -> número sem o dígito final 9: 0..8, 10..18, 20..28, ...
// Pela regra simulada da Base Acadêmica, alunos terminados em 9 recebem 422.
function numeroAluno(indice) {
  return Math.floor(indice / 9) * 10 + (indice % 9);
}

function aluno(dados, cenarioDigito) {
  const indice = exec.scenario.iterationInTest;
  // O constant-arrival-rate às vezes inicia uma iteração a mais no último instante.
  if (indice >= ALUNOS) {
    return null;
  }
  const numero = String(numeroAluno(indice)).padStart(6, '0');
  return `aluno${dados.prefixo}${cenarioDigito}${numero}`;
}

export function setup() {
  const turmaId = __ENV.TURMA_ID || `C2-${Date.now()}`;
  const coordenacao = { ...JSON_HEADERS, Authorization: `Bearer ${token('coord', 'coordenacao')}` };
  const resposta = http.post(
    `${GATEWAY_URL}/turmas`,
    JSON.stringify({ turma_id: turmaId, nome: 'Turma do critério 2', capacidade: VAGAS }),
    { headers: coordenacao, tags: { name: 'setup' } },
  );
  if (resposta.status !== 201) {
    fail(`abertura da turma ${turmaId} falhou: ${resposta.status} ${resposta.body}`);
  }
  // A turma chega à Consulta por evento (outbox, RabbitMQ); sem esperar, as primeiras
  // consultas dariam 404 e entrariam na conta.
  for (let tentativa = 0; tentativa < 60; tentativa++) {
    const turma = http.get(`${GATEWAY_URL}/turmas/${turmaId}`, {
      headers: coordenacao,
      tags: { name: 'setup' },
    });
    if (turma.status === 200) {
      // Prefixo numérico por execução: alunos de execuções diferentes não se repetem.
      const prefixo = `${Date.now() % 1000000}`;
      console.log(`turma ${turmaId} aberta com ${VAGAS} vagas; alunos aluno${prefixo}*`);
      return { turmaId, prefixo };
    }
    sleep(0.5);
  }
  fail(`a turma ${turmaId} não apareceu na Consulta em 30 s`);
}

export function pedir(dados) {
  const id = aluno(dados, '1');
  if (id === null) {
    return;
  }
  const resposta = http.post(
    `${GATEWAY_URL}/matriculas`,
    JSON.stringify({ turma_id: dados.turmaId }),
    {
      headers: {
        ...JSON_HEADERS,
        Authorization: `Bearer ${token(id, 'aluno')}`,
        'Idempotency-Key': crypto.randomUUID(),
      },
      tags: { name: 'POST /matriculas' },
    },
  );
  if (resposta.status === 202) {
    pedidosAceitos.add(1);
  } else {
    pedidosOutros.add(1, { status: String(resposta.status) });
  }
}

export function consultar(dados) {
  const id = aluno(dados, '2');
  if (id === null) {
    return;
  }
  const headers = { Authorization: `Bearer ${token(id, 'aluno')}` };
  const lista = http.get(`${GATEWAY_URL}/turmas`, { headers, tags: { name: 'GET /turmas' } });
  const turma = http.get(`${GATEWAY_URL}/turmas/${dados.turmaId}`, {
    headers,
    tags: { name: 'GET /turmas/{turma_id}' },
  });
  check(lista, { 'GET /turmas 200': (r) => r.status === 200 });
  check(turma, { 'GET /turmas/{turma_id} 200': (r) => r.status === 200 });
}
