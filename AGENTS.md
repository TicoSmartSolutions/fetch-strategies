# fetch-strategies

## Resumo

Executa a busca de débitos, de boletos e dos serviços do veículo (ex.: CRLV) nas fontes de cada estado (DETRAN, SEFAZ, bancos, WDAPI, scrapers etc.). Só executa o fetcher escolhido pelo `fetcher-orchestrator-api` e faz as tentativas de retry conforme a política que ele devolve. Não guarda estado.

Arquitetura **planejada**: o repositório ainda está vazio. A visão global está no [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md).

## Responsabilidades

Faz:

- Pede o fetcher ao orquestrador e executa a consulta, a geração do boleto ou a busca do serviço do veículo.
- Faz o retry, respeitando o rate limit, o timeout e a política recebidos.
- Normaliza a resposta para o formato único de débito e aplica as regras da UF.
- Publica o resultado de cada fetcher e o resultado final.

Não faz:

- Escolha do fetcher, circuit breaker ou definição da política de retry (ficam no orquestrador).
- Gravação em banco de dados ou em arquivo. As respostas brutas vão no evento de resultado para a API dona (`debts-search-api` na consulta, `payments-api` no boleto e `vehicle-service-api` nos serviços do veículo), que grava o arquivo JSON no GCS (pasta local no ambiente local).
- Cálculo de juros por atraso (fica na `debts-search-api`, que é dona da consulta e calcula na data de cada resposta).
- Chamadas a outros executores.

## Passos da consulta

Iguais para todas as UFs (Template Method `StateWorkflow`):

1. Completar os dados da placa, se a UF exigir RENAVAM, chassi ou documento (`data-enrichment`).
2. Pedir o fetcher ao orquestrador (`debt-search`).
3. Consultar, com captcha e proxy residencial se for scraper, e com retry conforme a política.
4. Se falhar, publicar o resultado e pedir o próximo fetcher, até acabar a lista ou o prazo da consulta.
5. Normalizar para o formato único de débito: tipo, valor original, vencimento, o fetcher que encontrou o débito (o boleto precisa vir da mesma família) e, se a fonte informar, o valor atualizado com a data em que ela calculou e o código de barras (ex.: SC). Quando a liquidação é pelo RENAVAM, sem boleto (ex.: Banco do Brasil em MS), o débito vem marcado assim.
6. Juntar as multas federais (DNIT) em paralelo, nas UFs que usam.
7. Aplicar as regras da UF: débitos exclusivos, dependências e débitos ocultos.
8. Trazer as restrições do veículo e publicar o resultado.

O enriquecimento e o DNIT rodam em paralelo com a consulta da UF quando não dependem dela.

## Boleto

O boleto segue os mesmos passos, com a categoria `bills`, a mesma família de fetcher da consulta (que vem no pedido da `payments-api`; na taxa de um serviço do veículo, a família informada pela `vehicle-service-api`) e uma reconsulta quente (sem cache) para confirmar que o débito continua em aberto. Há exceções: em SC o código de barras já vem na consulta, e no Banco do Brasil em MS a liquidação é pelo RENAVAM, sem boleto. Nesses casos, a `payments-api` não pede o boleto (passo 5 da consulta).

## Serviços do veículo

Busca os serviços da `vehicle-service-api` (ex.: CRLV), porque as fontes são as mesmas da consulta. Cada serviço tem sua categoria no orquestrador (ex.: `crlv`) e segue os mesmos passos: completar os dados da placa se a UF exigir, pedir o fetcher, buscar com retry e fallback e publicar o resultado em `vehicle.service.completed`. Só recebe o pedido depois que o pagamento do serviço foi confirmado na `payments-api`.

## Provedores do teste técnico

O teste usa dois provedores que devolvem os mesmos débitos em formatos diferentes. Cada um é um Adapter para o formato único de débito.

| Provedor | Formato | Campos de origem | Vira |
|---|---|---|---|
| Provedor A | JSON | `vehicle`, `debts[].type`, `amount`, `due_date` | `placa`, `tipo`, `valor_original`, `vencimento` |
| Provedor B | XML | `plate`, `debts/debt/category`, `value`, `expiration` | `placa`, `tipo`, `valor_original`, `vencimento` |

- Os dois são fetchers da categoria `debt-search` no orquestrador. Se um falhar, o orquestrador devolve o outro (fallback) e este serviço executa.
- Cada provedor pode **simular falha** por configuração: demora acima do timeout ou indisponibilidade. Serve para testar e demonstrar o retry e o fallback.
- Todo retry, fallback e erro gera log estruturado.

## Rate limit

O orquestrador devolve o rate limit do fetcher, configurado por fetcher e UF, que vale para todos os pods que atendem a UF juntos. Cada UF fica em um só deploy, então cada pod divide o limite pelo número de pods do seu deploy e controla a sua parte em memória (token bucket). Se a parte do pod acabar, ele pede ao orquestrador o próximo fetcher da lista.

## Comunicação

| Tipo | Com quem | O quê |
|---|---|---|
| Consome | Pub/Sub | `debts.search.requested`, `bills.requested` e `vehicle.service.requested`, uma assinatura por UF |
| Publica | Pub/Sub | `debts.search.completed`, `bills.completed`, `vehicle.service.completed` e `fetcher.results` |
| HTTP (chama) | `fetcher-orchestrator-api` | Seleção do fetcher e da política |
| HTTP (chama) | Fontes externas | DETRAN, SEFAZ, bancos, WDAPI, captcha e enrichment |

## Estrutura

```text
fetch-strategies/
├── core/
│   ├── contracts/      # DebtQuery, BillIssuer, VehicleServiceFetcher, Enricher, CaptchaSolver
│   ├── domain/         # Debt normalizado e regras reutilizáveis
│   ├── workflow/       # StateWorkflow (Template Method) da consulta, do boleto e dos serviços do veículo
│   ├── resilience/     # Decorators: timeout, retry com backoff, rate limit, proxy
│   └── observability/  # Decorators: trace, métricas, log estruturado
├── providers/          # Adapters usados por várias UFs
│   ├── wdapi/  bradesco/  banco_do_brasil/  rendimento/  autoradar/  dnit/ ...
│   ├── enrichment/     # senatran, datacube, infocar, checktudo, ...
│   └── captcha/        # anticaptcha, capsolver, capmonster, twocaptcha, captchaai
├── states/
│   ├── sp/
│   │   ├── fetchers/   # Adapters só de SP (Daycoval, PagueVeloz, SpiderSP, ...)
│   │   ├── rules       # Regras de SP montadas com core/domain
│   │   └── workflow    # Só os passos que mudam em SP
│   ├── mg/  pr/  rj/  ...
│   └── registry        # UF → workflow (Factory)
└── worker              # Consome as filas das UFs configuradas no deploy
```

Cada UF só descreve o que é dela: suas fontes, seus passos diferentes e suas regras.

## Padrões

| Problema | Padrão | Onde |
|---|---|---|
| Cada fonte devolve um formato diferente | **Adapter** para o formato único de débito | `providers/`, `states/*/fetchers/` |
| Há fonte que só consulta (ex.: AutoRadar), fonte que consulta e emite boleto e fonte que emite o CRLV | **Interfaces separadas**: `DebtQuery`, `BillIssuer`, `VehicleServiceFetcher`; cada fetcher implementa só o que faz | `core/contracts/` |
| O boleto precisa vir da mesma família de fetcher da consulta | **Abstract Factory**: cada família cria sua consulta e seu boleto compatíveis | `providers/`, `states/*/fetchers/` |
| Os passos são iguais e só alguns mudam por UF | **Template Method** | `core/workflow/`, `states/*/workflow` |
| Escolher o código da UF | **Factory** com registro | `states/registry` |
| Regras parecidas em muitas UFs (ex.: IPVA à vista × parcelado do mesmo ano aparece em quase todas) | **Composite** de regras reutilizáveis; cada UF monta a sua lista | `core/domain/`, `states/*/rules` |
| Timeout, retry, rate limit, proxy, captcha, log, métrica e trace em toda chamada | **Decorator** | `core/resilience/`, `core/observability/` |
| Requisição de scraper com sessão, cabeçalhos e captcha | **Builder** | `providers/`, `states/*/fetchers/` |

## Deploy

Uma imagem só. Cada deploy recebe a lista de UFs que atende e assina só as filas delas. UFs de muito volume (ex.: SP, MG, PR, RJ) têm deploy próprio e as demais ficam agrupadas. Assim, uma UF com problema não derruba as outras (bulkhead) e cada deploy escala pelo tamanho da sua fila.

## Observabilidade

- Todo span e log leva `trace_id`, `protocol_id`, `uf`, `fetcher` e `attempt`.
- Métricas por UF e fetcher: sucesso, tempo de resposta, tentativas e uso de captcha.

## A validar

Nenhum ponto em aberto no momento.

## Relacionados

- [AGENTS.md do mcp](https://github.com/TicoSmartSolutions/mcp/blob/main/AGENTS.md): visão global, eventos e padrões comuns.
- [fetcher-orchestrator-api](https://github.com/TicoSmartSolutions/fetcher-orchestrator-api/blob/main/AGENTS.md): escolha do fetcher e da política.
- [debitos-veiculares.md](https://github.com/TicoSmartSolutions/mcp/blob/main/docs/debitos-veiculares.md): fontes, boletos e regras de cada UF.
