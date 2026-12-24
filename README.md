# fetch-strategies

Worker que busca os débitos e emite os boletos nos provedores. Na primeira entrega os provedores são os dois simulados (`mock-providers`: Provedor A em JSON e Provedor B em XML). Não tem API HTTP e não guarda estado. A visão de arquitetura está no [AGENTS.md](AGENTS.md).

## Mensagens

| Consome | Fila | Publica |
|---|---|---|
| `debts.search.requested` | `fetch-strategies.debts.search.requested` | `debts.search.completed` |
| `bills.requested` | `fetch-strategies.bills.requested` | `bills.completed` |

Além disso, publica `fetcher.results` a cada chamada real a um fetcher (alimenta o circuit breaker do `fetcher-orchestrator-api`).

- **Toda mensagem válida gera um `completed`**, de sucesso ou de falha. Se nenhum fetcher responder (orquestrador fora, lista esgotada ou prazo de 30 s vencido), o evento sai com `status: FAILED` e com as respostas brutas já recebidas.
- **Consulta:** `SUCCESS` leva `provider_responded_at` (instante da resposta do provedor, exigido pela `debts-search-api`) e os débitos com `fetcher` e `family`. `FAILED` não leva débitos.
- **Boleto:** o `status` é o do provedor (`ISSUED`, `AMOUNT_CHANGED` ou `ALREADY_PAID`) ou `FAILED` quando nenhum fetcher da mesma família respondeu (RN-17).
- A routing key dos eventos é o `protocol_id` e o `traceparent` da mensagem recebida segue nos eventos publicados e nos logs (`trace_id`).
- **Idempotência:** o `event_id` do `completed` é derivado do `event_id` do pedido, então uma mensagem reentregue gera o mesmo evento e o consumidor descarta a repetida.
- **Mensagem inválida** (fora do contrato) ou falha ao publicar: a exceção devolve a mensagem à fila e, depois de 5 entregas, ela vai para a `<fila>.dlq`.
- Um erro inesperado no fluxo é registrado com o stack trace e vira `FAILED`, para a API não ficar esperando até o prazo.

## Configuração

| Variável | Uso |
|---|---|
| `ORCHESTRATOR_URL` | URL do `fetcher-orchestrator-api` (obrigatória) |
| `MOCK_PROVIDERS_URL` | URL dos provedores simulados (obrigatória) |
| `FETCH_STRATEGIES_REPLICAS` | Número de pods que dividem a cota de cada provedor (padrão `1`). Cada pod aceita, em qualquer janela de 60 s, no máximo `limite / réplicas` chamadas por provedor (ex.: 120 por minuto e 4 pods: 30 por pod) |
| `MESSAGE_BROKER`, `RABBITMQ_URL` | Broker (`rabbitmq` ou `memory`) |
| `RABBITMQ_PREFETCH_COUNT` | Mensagens simultâneas por consumidor (opcional, padrão `10`) |
| `LOG_LEVEL` | Nível do log (opcional, padrão `INFO`) |

Uma variável obrigatória ausente ou inválida interrompe a subida (código de saída 1). As filas e as DLQs são criadas pelo repositório `infrastructure`; se faltar alguma, o worker falha na subida.

## Execução

```bash
python3 -m venv .venv
.venv/bin/pip install -e ../vehicle-debts-common -e '.[dev]'
ORCHESTRATOR_URL=http://localhost:8003 MOCK_PROVIDERS_URL=http://localhost:8090 \
RABBITMQ_URL=amqp://guest:guest@localhost:5672/ .venv/bin/python -m worker
```

`SIGTERM` e `SIGINT` param o consumo e esperam as mensagens em andamento terminarem.

## Docker

A biblioteca comum não é publicada, então ela entra como contexto nomeado:

```bash
docker build --build-context common=../vehicle-debts-common -t fetch-strategies .
```

A imagem roda sem root e o comando é `python -m worker`.

## Validação

```bash
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/pytest --cov=core --cov=providers --cov=worker --cov-branch --cov-report=term-missing
```

Os testes não usam rede nem Docker: o orquestrador e os parceiros são simulados com `httpx.MockTransport` e o broker é o `InMemoryMessageBus`. A cobertura de linhas e ramos é de 100%.

## Dependências travadas

`requirements.lock` fixa, com hashes, as dependências de terceiros do serviço e da `vehicle-debts-common` (mais o `setuptools`, usado no build). O Dockerfile instala com `pip install --require-hashes`. Depois de mudar o `pyproject.toml` ou as dependências da biblioteca comum, regenere com o [uv](https://docs.astral.sh/uv/):

```bash
printf 'vehicle-debts-common @ file://%s/../vehicle-debts-common\nsetuptools>=68\n' "$PWD" \
  | uv pip compile - pyproject.toml --generate-hashes --universal --python-version 3.13 \
    --no-emit-package vehicle-debts-common --custom-compile-command "see README.md" -o requirements.lock
```
