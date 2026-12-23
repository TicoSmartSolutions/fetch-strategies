# fetch-strategies

## Resumo

Executa a busca de débitos e de boletos nos provedores. Só executa o fetcher escolhido pelo `fetcher-orchestrator-api` e faz as tentativas de retry conforme a política que ele devolve. Não guarda estado.

Na primeira entrega, os provedores são os dois simulados do teste técnico (Provedor A em JSON e Provedor B em XML). As fontes reais de cada estado (DETRAN, SEFAZ, bancos, WDAPI, scrapers) são melhoria futura (ver [Melhorias futuras](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#melhorias-futuras)).

Arquitetura **planejada**: o repositório ainda está vazio. A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

## Responsabilidades

Faz:

- Pede o fetcher ao orquestrador e executa a consulta ou a geração do boleto.
- Faz o retry, respeitando o rate limit, o timeout e a política recebidos.
- Normaliza a resposta para o formato único de débito.
- Publica o resultado de cada fetcher e o resultado final.

Não faz:

- Escolha do fetcher, circuit breaker ou definição da política de retry (ficam no orquestrador).
- Gravação em banco de dados. As respostas brutas vão no evento de resultado para a API dona (`debts-search-api` na consulta e `payments-api` no boleto), que grava no PostgreSQL.
- Cálculo de juros por atraso (fica na `debts-search-api`, que é dona da consulta e calcula na data de cada resposta).
- Regras de cada estado (melhoria futura).
- Chamadas a outros executores.

## Passos da consulta

Template Method, com os mesmos passos para a consulta e o boleto:

1. Pedir o fetcher ao orquestrador (`debt-search`).
2. Consultar, com retry conforme a política.
3. Se falhar, publicar o resultado e pedir o próximo fetcher, até acabar a lista ou o prazo da consulta.
4. Normalizar para o formato único de débito: tipo, valor original, vencimento e o fetcher que encontrou o débito (o boleto precisa vir da mesma família).
5. Publicar o resultado, com as respostas brutas.

## Boleto

O boleto segue os mesmos passos, com a categoria `bills`, a mesma família de fetcher da consulta (que vem no pedido da `payments-api`) e uma reconsulta quente (sem cache) para confirmar que o débito continua em aberto. O provedor simulado devolve um código de barras fictício e pode simular, por configuração, um débito que mudou de valor ou já foi pago.

## Provedores do teste técnico

O teste usa dois provedores que devolvem os mesmos débitos em formatos diferentes. Cada um é um Adapter para o formato único de débito.

| Provedor | Formato | Campos de origem | Vira |
|---|---|---|---|
| Provedor A | JSON | `vehicle`, `debts[].type`, `amount`, `due_date` | `placa`, `tipo`, `valor_original`, `vencimento` |
| Provedor B | XML | `plate`, `debts/debt/category`, `value`, `expiration` | `placa`, `tipo`, `valor_original`, `vencimento` |

- Os dois são fetchers das categorias `debt-search` e `bills` no orquestrador. Se um falhar, o orquestrador devolve o outro (fallback) e este serviço executa.
- Os provedores **não são implementados aqui**. Eles rodam no serviço de provedores simulados (`mock-providers`), que fica no repositório [infrastructure](https://github.com/TicoSmartSolutions/infrastructure/blob/main/AGENTS.md#provedores-simulados), pasta `mocks/`. Este serviço só tem os Adapters que os chamam por HTTP (`/provider-a` e `/provider-b`), então timeout e indisponibilidade acontecem de verdade.
- Cada provedor pode **simular falha** por configuração no `.env` (ex.: `MOCK_PROVIDER_A_FAILURE=slow`): demora acima do timeout ou indisponibilidade. Serve para testar e demonstrar o retry e o fallback.
- Todo retry, fallback e erro gera log estruturado.

## Rate limit

Protege o **provedor**: garante que não passamos da cota de chamadas que ele aceita. É diferente do rate limit do `api-gateway`, que protege os nossos serviços contra excesso de pedidos dos clientes, por IP e com contador no Redis.

O orquestrador devolve o rate limit do fetcher, que vale para todos os pods deste serviço juntos. Cada pod divide o limite pelo número de pods e controla a sua parte em memória (token bucket, um "balde de fichas"), sem contador compartilhado. Se a parte do pod acabar, ele pede ao orquestrador o próximo fetcher da lista.

**Número de pods:** cada pod lê da variável `FETCH_STRATEGIES_REPLICAS` (padrão `1`) na subida. No Docker Compose é `1`, então o pod fica com o limite inteiro. Quem aumentar as réplicas (ex.: `docker compose up --scale`) precisa ajustar a variável junto.

Exemplo: o Provedor A aceita **120 chamadas por minuto** e há **4 pods**.

1. Cada pod fica com `120 / 4 = 30` chamadas por minuto.
2. O balde de cada pod cabe 30 fichas, começa cheio e ganha uma ficha a cada 2 segundos.
3. Cada chamada ao Provedor A gasta uma ficha, inclusive os retries.
4. Num pico, o pod 1 gasta as 30 fichas em 20 segundos. Na 31ª consulta, ele não espera nem chama o Provedor A: pede o próximo fetcher ao orquestrador (ex.: Provedor B).
5. Com o tempo as fichas voltam, e o pod 1 volta a usar o Provedor A.

Somados, os 4 pods nunca passam de 120 chamadas por minuto.

**Limitação:** a divisão é fixa. Se o pod 1 estiver lotado e o pod 2 parado, o pod 1 vai para o Provedor B mesmo com cota sobrando no pod 2. E, se o número de pods mudar sem a variável acompanhar, a soma pode passar do limite (mais pods) ou desperdiçar cota (menos pods). A solução para produção (rate limit compartilhado no Redis) está em [Melhorias futuras](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#infraestrutura-e-entrega).

## Comunicação

| Tipo | Com quem | O quê |
|---|---|---|
| Consome | RabbitMQ | `debts.search.requested` e `bills.requested` |
| Publica | RabbitMQ | `debts.search.completed`, `bills.completed` e `fetcher.results` |
| HTTP (chama) | `fetcher-orchestrator-api` | Seleção do fetcher e da política |
| HTTP (chama) | Provedores simulados (`mock-providers`, no `infrastructure`) | Provedor A e Provedor B |

## Estrutura

```text
fetch-strategies/
├── core/
│   ├── contracts/      # DebtQuery e BillIssuer
│   ├── domain/         # Debt normalizado
│   ├── workflow/       # Template Method da consulta e do boleto
│   ├── resilience/     # Decorators: timeout, retry com backoff e rate limit
│   └── observability/  # Decorator: log estruturado com trace_id
├── providers/
│   ├── provider_a/     # JSON: consulta e boleto (Adapter)
│   ├── provider_b/     # XML: consulta e boleto (Adapter)
│   └── registry        # Nome do fetcher → família (Factory)
└── worker              # Consome as filas de consulta e de boleto
```

## Padrões

| Problema | Padrão | Onde |
|---|---|---|
| Cada provedor devolve um formato diferente | **Adapter** para o formato único de débito | `providers/` |
| Consultar e emitir boleto são capacidades diferentes (no futuro, há fontes que só consultam) | **Interfaces separadas**: `DebtQuery` e `BillIssuer`; cada fetcher implementa só o que faz | `core/contracts/` |
| O boleto precisa vir da mesma família de fetcher da consulta | **Abstract Factory**: cada família cria sua consulta e seu boleto compatíveis | `providers/` |
| Os passos são iguais e só o provedor muda | **Template Method** | `core/workflow/` |
| Escolher o código do fetcher pelo nome | **Factory** com registro | `providers/registry` |
| Timeout, retry, rate limit e log com `trace_id` em toda chamada | **Decorator** | `core/resilience/`, `core/observability/` |

## Deploy

Uma imagem e um deploy, que escala pelo tamanho da fila. Deploys separados por grupo de UFs ficam para quando as regras por estado entrarem.

## Observabilidade

- Todo log, em JSON, leva `trace_id`, `protocol_id`, `fetcher` e `attempt`. O `trace_id` chega nos headers da mensagem e é repassado nos eventos de resultado.
- Métricas por fetcher (sucesso, tempo de resposta e tentativas) ficam para depois (ver [Melhorias futuras](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#melhorias-futuras)).

## A validar

Nenhum ponto em aberto no momento.

## Relacionados

- [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md): visão global, eventos e padrões comuns.
- [fetcher-orchestrator-api](https://github.com/TicoSmartSolutions/fetcher-orchestrator-api/blob/main/AGENTS.md): escolha do fetcher e da política.
- [debitos-veiculares.md](https://github.com/TicoSmartSolutions/mcp/blob/main/docs/debitos-veiculares.md): fontes, boletos e regras de cada UF (referência para as melhorias futuras).
