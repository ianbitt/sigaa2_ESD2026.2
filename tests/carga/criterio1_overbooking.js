// Critério de sucesso 1 (issue #19): 5.000 alunos distintos em 1 minuto disputando 200 vagas
// da mesma turma, tudo pelo Gateway. O k6 só gera a carga e mede as respostas HTTP; quem
// prova que não houve overbooking nem duplicata é tests/carga/verificar_criterio1.sql,
// rodado no banco depois que a fila matriculas.pedidos esvaziar.
//
// Variáveis de ambiente (todas opcionais):
//   GATEWAY_URL  padrão http://gateway:8000 (k6 na rede do Compose; do host, http://localhost:8000)
//   TURMA_ID     padrão CARGA-<timestamp>; use um id novo a cada execução e passe o mesmo ao SQL
//   ALUNOS       padrão 5000
//   VAGAS        padrão 200
//   DURACAO      padrão 1m
//   MODO         constante (padrão: taxa fixa de ALUNOS por DURACAO) ou pico (VUS alunos
//                simultâneos, o mais rápido possível, até completar ALUNOS)
//   VUS          padrão 100, só no MODO=pico
//
// Os ids de aluno nunca terminam em 9: pela regra simulada da Base Acadêmica, esses alunos
// não são elegíveis e receberiam 422, o que tiraria concorrentes da disputa pelas vagas.

import exec from 'k6/execution';
import http from 'k6/http';
import { check, fail } from 'k6';
import { Counter } from 'k6/metrics';

const GATEWAY_URL = __ENV.GATEWAY_URL || 'http://gateway:8000';
const TURMA_ID = __ENV.TURMA_ID || `CARGA-${Date.now()}`;
const ALUNOS = parseInt(__ENV.ALUNOS || '5000', 10);
const VAGAS = parseInt(__ENV.VAGAS || '200', 10);
const DURACAO = __ENV.DURACAO || '1m';
const SENHA = '123456';
const JSON_HEADERS = { 'Content-Type': 'application/json' };

const pedidosAceitos = new Counter('pedidos_aceitos_202');
const pedidosInelegiveis = new Counter('pedidos_inelegiveis_422');
const pedidosRejeitados = new Counter('pedidos_rejeitados_outros');
const loginsFalhos = new Counter('logins_falhos');

const CENARIOS = {
  // Taxa de chegada constante: ALUNOS iterações espalhadas em DURACAO, cada uma um aluno novo.
  constante: {
    executor: 'constant-arrival-rate',
    rate: ALUNOS,
    timeUnit: DURACAO,
    duration: DURACAO,
    preAllocatedVUs: 300,
    maxVUs: 2000,
  },
  // Pico: VUS alunos ao mesmo tempo, o mais rápido possível, até completar ALUNOS (limite DURACAO).
  pico: {
    executor: 'shared-iterations',
    vus: parseInt(__ENV.VUS || '100', 10),
    iterations: ALUNOS,
    maxDuration: DURACAO,
  },
};
const MODO = __ENV.MODO || 'constante';
if (!(MODO in CENARIOS)) {
  throw new Error(`MODO deve ser ${Object.keys(CENARIOS).join(' ou ')}, não ${MODO}`);
}

export const options = {
  scenarios: { criterio1: CENARIOS[MODO] },
  // Sem limiares que derrubem o k6: a aprovação do critério vem do SQL, não do HTTP.
  // Os limiares abaixo só fazem as métricas por rota aparecerem no resumo.
  thresholds: {
    'http_req_duration{name:POST /matriculas}': ['p(95)>=0'],
    'http_req_duration{name:POST /auth/login}': ['p(95)>=0'],
    'http_req_failed{name:POST /matriculas}': ['rate>=0'],
  },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
};

// Índice da iteração -> número sem o dígito final 9: 0..8, 10..18, 20..28, ...
function numeroAluno(indice) {
  return Math.floor(indice / 9) * 10 + (indice % 9);
}

function login(usuario) {
  const resposta = http.post(
    `${GATEWAY_URL}/auth/login`,
    JSON.stringify({ usuario, senha: SENHA }),
    { headers: JSON_HEADERS, tags: { name: 'POST /auth/login' } },
  );
  if (resposta.status !== 200) {
    return null;
  }
  return resposta.json('access_token');
}

export function setup() {
  const token = login('coord');
  if (!token) {
    fail('login da coordenação falhou');
  }
  const resposta = http.post(
    `${GATEWAY_URL}/turmas`,
    JSON.stringify({ turma_id: TURMA_ID, nome: 'Turma do teste de carga', capacidade: VAGAS }),
    {
      headers: { ...JSON_HEADERS, Authorization: `Bearer ${token}` },
      tags: { name: 'POST /turmas' },
    },
  );
  if (resposta.status !== 201) {
    fail(`abertura da turma ${TURMA_ID} falhou: ${resposta.status} ${resposta.body}`);
  }
  // Prefixo numérico por execução: alunos de execuções diferentes não se repetem.
  const prefixo = `${Date.now() % 1000000}`;
  console.log(`turma ${TURMA_ID} aberta com ${VAGAS} vagas; alunos aluno${prefixo}NNNNNN`);
  return { prefixo };
}

export default function (dados) {
  const indice = exec.scenario.iterationInTest;
  // O constant-arrival-rate às vezes inicia uma iteração a mais no último instante.
  if (indice >= ALUNOS) {
    return;
  }
  const aluno = `aluno${dados.prefixo}${String(numeroAluno(indice)).padStart(6, '0')}`;

  const token = login(aluno);
  if (!check(token, { 'login do aluno 200': (t) => t !== null })) {
    loginsFalhos.add(1);
    return;
  }

  const resposta = http.post(`${GATEWAY_URL}/matriculas`, JSON.stringify({ turma_id: TURMA_ID }), {
    headers: {
      ...JSON_HEADERS,
      Authorization: `Bearer ${token}`,
      'Idempotency-Key': crypto.randomUUID(),
    },
    tags: { name: 'POST /matriculas' },
  });
  check(resposta, { 'POST /matriculas 202': (r) => r.status === 202 });

  if (resposta.status === 202) {
    pedidosAceitos.add(1);
  } else if (resposta.status === 422) {
    pedidosInelegiveis.add(1);
  } else {
    pedidosRejeitados.add(1, { status: String(resposta.status) });
  }
}
