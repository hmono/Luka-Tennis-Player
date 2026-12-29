# Spike — fonte ITF para rankings ATP

Status: **go** (aprovado em 2026-09-24)  
Escopo: substitui a Fase A da `docs/ATP_RANKING_SOURCE_RECOVERY_SPEC.md`

## Evidência

Probe read-only em `ubuntu-latest`, Playwright + Chromium, mesmo método de
acesso de `scripts/update_career.py`. Endpoint
`/tennis/api/PlayerApi/GetPlayerOverview?circuitCode=MT&matchTypeCode={S|D}&playerId=800625103`.

| Campo | Singles | Doubles |
|---|---|---|
| Nome | `ATP Singles Ranking` | `ATP Doubles Ranking` |
| Rank | 2205 | 1460 |
| Data oficial | 21 September 2026 | 21 September 2026 |
| Career high | 1827 (01 December 2025) | 1407 (22 June 2026) |
| Pontos | ausente | ausente |

Runs: 36003388449 e 36003657264 (GitHub Actions, 2026-09-24).
Payloads: 406 bytes (S) e 241 bytes (D). Cópia sanitizada em
`tests/ranking_alerts/test_itf_source.py`.

O texto renderizado do DOM exibiu valores intermediários (2200/378/1823)
durante a animação de contagem. Somente a API é fonte; o DOM nunca é lido.

## Gates (spec §5)

| # | Gate | Resultado |
|---|---|---|
| 1 | Identidade ↔ ATP `B0UF` | Crosswalk versionado `ITF_PLAYER_ID = 800625103` em `itf_source.py`; título da página validado a cada coleta |
| 2 | Singles e doubles individual | OK |
| 3 | Posição e pontos | Rank OK; pontos não publicados → `points: null` (decisão D1) |
| 4 | Data oficial | OK, publicação de segunda-feira |
| 5 | Cobertura >2000 | OK (2205) |
| 6 | Não classificado | Ausência de entrada ATP → `unavailable` (corrigido em 15/12); apenas null explícito e datado → `unranked`; resposta malformada → falha |
| 7 | Duas publicações | Pendente; primeira coleta agendada sem alerta (decisão D4a) |
| 8 | Runner GitHub | OK |
| 9 | Auth/custo/quota | Nenhum; mesmo risco de ToS já aceito para `career.json` |
| 10 | Payload estável | OK |

## Decisões (2026-09-24)

- D1: `points` passa a ser opcional em todo o domínio; nunca inferido, nunca 0.
- D2: acesso via Playwright com UA de navegador, exceção explícita para ITF,
  já praticada por `update_career.py`. A cláusula da spec permanece para ATP.
- D3: baseline de career high preenchido com os valores ITF acima.
- D4: schedule ativado imediatamente; primeiro snapshot não gera alerta.
- D5: caminho ATP PDF e runner macOS removidos.

## Digest semanal (decisões 2026-09-24, segunda rodada)

- D1: toda nova publicação gera um `weekly_digest`, com ou sem mudança
  ("sem alteração" explícito). Mesma publicação recoletada: silêncio.
- D2: canal mantido em CallMeBot WhatsApp, um destinatário.
- D3: conteúdo mínimo (rank singles/doubles, delta, data) + career high.
  Pontos omitidos (ITF não publica).
- `ranking_correction` preservado para revisão de publicação já entregue.
- Limitação: silêncio na terça significa "sem publicação nova" ou job
  vermelho no GitHub; não há alerta de falha via WhatsApp.

## Correção de 15/12/2026

A consulta de produção recebeu duplas #1078 (14/12), mas rejeitou a navegação
para o novo domínio oficial `www.world.tennis`. O parser também bloqueava ambas
as modalidades quando a fonte omitia a entrada ATP de simples. Isso mantinha
o último snapshot em 26/10, inclusive sua antiga variação e recorde.

A qualificação sem envio [49534953611](https://github.com/hmono/Luka-Tennis-Player/actions/runs/49534953611)
confirmou a identidade do atleta, HTTP 200 e os campos públicos em 15/12 às
12:00 UTC: simples contém somente World Tennis #331 (14/12), além do recorde
ATP #1827 (01/12/2025); duplas contém ATP #1078 (14/12) e recorde #1061
(30/11). World Tennis #331 não é uma posição ATP e não é convertido para uma.
O teste dessa primeira execução ainda falhou na ausência de simples, como
esperado antes da correção de cobertura.

- Somente os dois hosts oficiais, HTTPS, caminho exato e identidade validada
  são aceitos. A coleta passa a usar o domínio atual.
- Ausência ATP é persistida como `availability: unavailable`, com rank e
  pontos nulos. Não significa saída do ranking. A data geral do snapshot
  representa a edição ATP comprovada; a modalidade indisponível não recebe
  confirmação de ranking nessa data. Datas ATP conflitantes continuam inválidas.
- O campo novo é omitido nos dados confirmados, preservando hashes e recibos
  antigos. Deltas não atravessam um intervalo de informação indisponível.
- A âncora original de recordes permanece. `updates` inclui evidências novas,
  aplicadas somente a partir da data do recorde, preservando backfills anteriores.
- Erros de consulta e registros com mais de 14 dias recebem aviso no início do
  resumo, posições históricas e nenhuma variação reapresentada como atual.

A correção não modifica snapshots nem recibos de envio em produção. A próxima
coleta após publicação da versão registra a nova edição pelos mecanismos já
existentes de persistência e deduplicação.

## Simples em 28/12/2026

O [teste de leitura do perfil de Luka](https://github.com/hmono/Luka-Tennis-Player/actions/runs/52608531692)
em 29/12/2026 às 20h36 UTC confirmou o atleta B0UF / 800625103. O perfil
omitiu ATP simples e retornou ITF World Tennis de simples #379 e ATP de
duplas #1.096, ambos de 28/12. O teste fez zero chamadas ao provedor de
mensagens e zero gravações de dados.

A conferência independente dos relatórios alfabéticos completos da ATP com
data de ranking de 28/12/2026 encontrou o seguinte.

- Na [lista de simples](https://www.protennislive.com/posting/ramr/singles_entry_alpha.pdf),
  página 5 de 47, Boitan é seguido por Bolangi. A busca em todas as páginas
  também confirmou a ausência de Bojicic Ono, Luka (BRA).
- Na [lista de duplas](https://www.protennislive.com/posting/ramr/doubles_entry_alpha.pdf),
  página 6 de 56, Bojicic Ono, Luka (BRA) consta em #1.096, com 34 pontos.

Esses links apontam para relatórios substituídos a cada publicação. O acesso
automático ao PDF pelo GitHub retornou HTTP 403. O monitor continua usando
o perfil oficial da ITF. A revisão de fonte `itf-atp-report` registra a
verificação de simples apenas nessa edição, sem alterar a versão original
nem os eventos de envio. Outra omissão na mesma data preserva a conferência.
Uma posição explícita prevalece. Em edições seguintes, a ausência de um
campo ATP não confirma por si só a saída do ranking.

Quando faltar a posição ATP de simples, os dois avisos mostram, em linha
própria, a posição ITF World Tennis se houver uma única posição inteira
positiva da mesma edição. O campo opcional `world_tennis_singles_rank`
pertence à edição e fica separado dos campos ATP. Não afeta pontos, recordes,
variações nem entradas e saídas do ranking ATP. O resumo semanal preserva
o recorde de simples mesmo se a posição atual não estiver confirmada.
