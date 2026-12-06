// Critério de sucesso 3 (issue #14): sob sobrecarga, taxa de sucesso das matrículas aceitas
// ≥ 95%, com comparativo com e sem load shedding.
//
// A carga é um pico de pedidos de matrícula acima do que o sistema atende: a taxa sobe até
// TAXA pedidos por segundo em SUBIDA e fica lá por DURACAO. Cada pedido é de um aluno
// diferente, com token assinado aqui (como no critério 2), então o rate limit por aluno não
// entra na conta: o que se compara é o load shedding e o bulkhead.
//
// Como cada resposta conta:
//   recusada  o Gateway recusou para se proteger: 503 `sobrecarga` (load shedding ou bulkhead)
//             ou 429 `limite_excedido`. O aluno sabe na hora e pode tentar de novo.
//   aceita    qualquer outra resposta, ou nenhuma em TIMEOUT: o sistema tentou atender.
//   sucesso   aceita com 202.
// taxa de sucesso das aceitas = sucessos / aceitas. O limiar do k6 é o critério: ≥ 95%.
//
// Rode duas vezes, trocando o Gateway entre elas (comandos em tests/carga/README.md):
//   RODADA=com  proteções do contrato
//   RODADA=sem  LOAD_SHEDDING=0 e BULKHEAD_POR_DESTINO=100000 (nenhuma recusa por sobrecarga)
// RODADA só identifica a execução no resumo; quem liga e desliga as proteções é o Gateway.
//
// Variáveis de ambiente (todas opcionais):
//   GATEWAY_URL  padrão http://gateway:8000 (k6 na rede do Compose; do host, http://localhost:8000)
//   JWT_SECRET   padrão dev-secret-troque-em-producao (o do docker-compose.yml)
//   RODADA       padrão com
//   TURMA_ID     padrão C3-<rodada>-<timestamp>; precisa ser novo a cada execução
//   VAGAS        padrão 200
//   TAXA         padrão 600 pedidos por segundo no pico
//   SUBIDA       padrão 20s
//   DURACAO      padrão 1m (no pico)
//   TIMEOUT      padrão 10s; sem resposta nesse tempo, o pedido aceito conta como falha
//   MAX_VUS      padrão 2000

import exec from 'k6/execution';
import http from 'k6/http';
import { fail } from 'k6';
import { hmac } from 'k6/crypto';
import encoding from 'k6/encoding';
import { Counter, Rate, Trend } from 'k6/metrics';

const GATEWAY_URL = __ENV.GATEWAY_URL || 'http://gateway:8000';
const JWT_SECRET = __ENV.JWT_SECRET || 'dev-secret-troque-em-producao';
const RODADA = __ENV.RODADA || 'com';
const VAGAS = parseInt(__ENV.VAGAS || '200', 10);
const TAXA = parseInt(__ENV.TAXA || '600', 10);
const SUBIDA = __ENV.SUBIDA || '20s';
const DURACAO = __ENV.DURACAO || '1m';
const TIMEOUT = __ENV.TIMEOUT || '10s';
const JSON_HEADERS = { 'Content-Type': 'application/json' };

const sucessoDasAceitas = new Rate('sucesso_das_aceitas');
const recusadas = new Counter('recusadas_pela_protecao');
const aceitas = new Counter('aceitas');
const sucessos = new Counter('sucessos_202');
const tempoDasAceitas = new Trend('tempo_das_aceitas', true);
const tempoDasRecusadas = new Trend('tempo_das_recusadas', true);

export const options = {
  scenarios: {
    sobrecarga: {
      executor: 'ramping-arrival-rate',
      startRate: 50,
      timeUnit: '1s',
      preAllocatedVUs: 200,
      maxVUs: parseInt(__ENV.MAX_VUS || '2000', 10),
      stages: [
        { target: TAXA, duration: SUBIDA },
        { target: TAXA, duration: DURACAO },
      ],
    },
  },
  thresholds: {
    sucesso_das_aceitas: ['rate>=0.95'],
    // Sem limiar de verdade: só fazem as métricas aparecerem no resumo.
    recusadas_pela_protecao: ['count>=0'],
    tempo_das_aceitas: ['p(95)>=0'],
    // Aceitas por status (0 = sem resposta em TIMEOUT), para explicar as falhas.
    ...Object.fromEntries(
      ['202', '502', '503', '500', '0'].map((status) => [`aceitas{status:${status}}`, ['count>=0']]),
    ),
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

function recusaDeProtecao(resposta) {
  if (resposta.status !== 429 && resposta.status !== 503) {
    return false;
  }
  try {
    return ['sobrecarga', 'limite_excedido'].includes(resposta.json('erro'));
  } catch (_) {
    return false;
  }
}

export function setup() {
  const turmaId = __ENV.TURMA_ID || `C3-${RODADA}-${Date.now()}`;
  const resposta = http.post(
    `${GATEWAY_URL}/turmas`,
    JSON.stringify({ turma_id: turmaId, nome: 'Turma do critério 3', capacidade: VAGAS }),
    {
      headers: { ...JSON_HEADERS, Authorization: `Bearer ${token('coord', 'coordenacao')}` },
      tags: { name: 'setup' },
    },
  );
  if (resposta.status !== 201) {
    fail(`abertura da turma ${turmaId} falhou: ${resposta.status} ${resposta.body}`);
  }
  // Prefixo numérico por execução: alunos de execuções diferentes não se repetem.
  const prefixo = `${Date.now() % 1000000}`;
  console.log(`rodada ${RODADA}: turma ${turmaId}, ${TAXA} pedidos/s, alunos aluno${prefixo}*`);
  return { turmaId, prefixo };
}

export default function (dados) {
  const aluno = `aluno${dados.prefixo}${String(numeroAluno(exec.scenario.iterationInTest)).padStart(7, '0')}`;
  const resposta = http.post(
    `${GATEWAY_URL}/matriculas`,
    JSON.stringify({ turma_id: dados.turmaId }),
    {
      headers: {
        ...JSON_HEADERS,
        Authorization: `Bearer ${token(aluno, 'aluno')}`,
        'Idempotency-Key': crypto.randomUUID(),
      },
      tags: { name: 'POST /matriculas' },
      timeout: TIMEOUT,
      // 429 e 503 são respostas esperadas aqui; não devem contar em http_req_failed.
      responseCallback: http.expectedStatuses(202, 429, 503),
    },
  );

  if (recusaDeProtecao(resposta)) {
    recusadas.add(1);
    tempoDasRecusadas.add(resposta.timings.duration);
    return;
  }
  aceitas.add(1, { status: String(resposta.status) });
  tempoDasAceitas.add(resposta.timings.duration);
  sucessoDasAceitas.add(resposta.status === 202);
  if (resposta.status === 202) {
    sucessos.add(1);
  }
}
