# fetch-strategies

## Resumo

Executa a busca de débitos e de boletos nos provedores. Só executa o fetcher escolhido pelo `fetcher-orchestrator-api` e faz as tentativas de retry conforme a política que ele devolve. Não guarda estado.

Na primeira entrega, os provedores são os dois simulados do teste técnico (Provedor A em JSON e Provedor B em XML). As fontes reais de cada estado (DETRAN, SEFAZ, bancos, WDAPI, scrapers) são melhoria futura (ver [Melhorias futuras](https://github.com/TicoSmartSolutions/mcp/blob/main/README.md#melhorias-futuras)).

O ponto de entrada é o `worker.py` (`python -m worker`), a raiz de composição: ele só liga as peças por injeção de dependência. Detalhes de mensagens, variáveis e execução estão no [README](README.md). A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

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

O orquestrador devolve o rate limit do fetcher, que vale para todos os pods deste serviço juntos. Cada pod divide o limite pelo número de pods (arredondando para baixo, no mínimo 1) e controla a sua parte em memória, com uma **janela deslizante de 60 segundos** por fetcher, sem contador compartilhado. A chamada só é aceita se a janela dos últimos 60 s tiver menos chamadas que a parte do pod; assim, em qualquer intervalo de 60 s o pod nunca passa da sua parte, nem depois de ficar parado (não há "balde cheio" para gastar de uma vez). Se a parte do pod acabar, ele pede ao orquestrador o próximo fetcher da lista.

**Categorias com limites diferentes:** a cota do parceiro é por provedor, então a janela é **uma por fetcher** e conta as chamadas de todas as categorias (consulta de débitos e boleto). O orquestrador pode configurar um limite diferente por categoria e fetcher, e recarregá-lo sem reiniciar. Cada chamada é aceita contra o **limite da sua própria categoria**, mas a contagem nunca é zerada: trocar ou alternar limites não libera chamadas extras. Ex.: com 10 chamadas de consulta (limite 120) na janela, uma chamada de boleto (limite 8) é recusada até a janela esvaziar abaixo de 8; já a consulta, com limite 120, continua sendo aceita.

**Número de pods:** cada pod lê da variável `FETCH_STRATEGIES_REPLICAS` (padrão `1`) na subida. No Docker Compose é `1`, então o pod fica com o limite inteiro. Quem aumentar as réplicas (ex.: `docker compose up --scale`) precisa ajustar a variável junto.

Exemplo: o Provedor A aceita **120 chamadas por minuto** e há **4 pods**.

1. Cada pod fica com `120 / 4 = 30` chamadas por minuto.
2. A janela de cada pod guarda o instante de cada chamada aceita nos últimos 60 segundos.
3. Cada chamada ao Provedor A ocupa uma vaga da janela, inclusive os retries.
4. Num pico, o pod 1 aceita 30 chamadas em 20 segundos. Na 31ª consulta, ele não espera nem chama o Provedor A: pede o próximo fetcher ao orquestrador (ex.: Provedor B).
5. Cada vaga volta 60 segundos depois da chamada que a ocupou: aos 60 s a primeira chamada sai da janela e o pod volta a usar o Provedor A.

Somados, os 4 pods nunca passam de 120 chamadas em qualquer intervalo de 60 segundos.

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
└── worker.py           # Consome as filas de consulta e de boleto (raiz de composição)
```

## Worker

- Duas filas: `fetch-strategies.debts.search.requested` e `fetch-strategies.bills.requested`. Cada uma tem um consumidor (`DebtSearchConsumer` e `BillConsumer`) que valida a mensagem, monta o pedido, roda o workflow e publica o `completed`.
- **Toda mensagem válida gera um `completed`**, inclusive nas falhas (`FAILED`, com as respostas brutas já recebidas). Mensagem fora do contrato e falha ao publicar devolvem a mensagem à fila, e depois do limite de entregas ela vai para a DLQ.
- A consulta e o boleto compartilham o registro de famílias e as janelas de rate limit do pod, porque a cota do provedor é uma só.
- Sem estado e sem banco: a idempotência vem do `event_id` do `completed`, derivado do `event_id` do pedido, que o consumidor (`debts-search-api` ou `payments-api`) descarta quando repetido.
- O `traceparent` da mensagem recebida vale para os logs, as chamadas HTTP e os eventos publicados.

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
