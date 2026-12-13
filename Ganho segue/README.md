# Ganho Segue — Dashboard Grafana e Metodologia de Cálculo

Este diretório reúne o dashboard do Grafana (`Segue v1`) e a documentação completa de como os indicadores de **incursões**, **defesas**, **falhas** e **ganho em garrafas** são calculados e calibrados para a **Linha 514** (regime nominal de **52.000 CPH**).

- **Dashboard:** `dashboard_segue_v1.json` (Título no Grafana: `Segue v1`, UID: `segue-v1-l514`)

---

## 1. Fonte de Dados e Sinais Utilizados

As consultas Flux lêem do bucket `Segue`, measurement `"514"`:

| Tipo | Field | Filtro / Tag | Papel no Cálculo |
|---|---|---|---|
| Buffer Antes (B2) | `accumulation_percentage` | `buffer_name_generic = "eci_to_filler"` (`dsp_to_lle`) | Detecta risco de falta na entrada da enchedora |
| Buffer Pós (B3) | `accumulation_percentage` | `buffer_name_generic = "filler_to_pasteurizer"` (`lle_to_pz`) | Detecta risco de acúmulo na saída da enchedora |
| Buffer Jusante (B4) | `accumulation_percentage` | `buffer_name_generic = "post_pasteurizer"` (`pz_to_hor`) | Filtra bloqueio externo após o pasteurizador |
| Velocidade Enchedora | `speed_actual_cph` | `machine_name_local = "LLE"` | Detecta parada/rastejo (`<= 10.400 CPH`, 20% da nominal) |
| Velocidade Montante | `speed_actual_cph` | `machine_name_local = "DSP"` | Filtra falta externa quando `DSP <= 1.000 CPH` |
| Velocidade Jusante | `speed_actual_cph` | `machine_name_local = "PZ"` | Filtra parada externa do pasteurizador (`PZ <= 1.000 CPH`) |
| Status Enchedora | `state` | `machine_name_local = "LLE"` | Separa parada por falta/acúmulo de parada própria |

### Códigos de Status (`state` da LLE)
- **`128` (Rodando):** operação normal.
- **`8` (Falta):** parada por falta de garrafa na entrada (conta como falha na zona B2).
- **`16` (Acúmulo):** parada por acúmulo na saída (conta como falha na zona B3).
- **`1` (Stopped) / `1024` (Falha própria):** parada mecânica ou operacional da própria máquina — **descartada** do cálculo por não ser evitável pelo controle de buffer.

---

## 2. Lógica de Episódios com Histerese

Para reproduzir exatamente o comportamento das regras configuradas no Segue (evitando que oscilações rápidas do sensor em cima do limite inflem a contagem):

1. **Zona Crítica de Falta (B2 — `dsp_to_lle`):**
   - **Abre episódio (Start):** quando `dsp_to_lle < 26,8%` (desde que não haja bloqueio externo).
   - **Fecha episódio (Clear):** somente quando `dsp_to_lle > 31,8%` (histerese de `5%`).
2. **Zona Crítica de Acúmulo (B3 — `lle_to_pz`):**
   - **Abre episódio (Start):** quando `lle_to_pz > 88,0%` (desde que não haja bloqueio externo).
   - **Fecha episódio (Clear):** somente quando `lle_to_pz < 83,0%` (histerese de `5%`).
3. **Filtros de Isolamento (Descartes):**
   - Se durante o episódio ocorrer `DSP <= 1.000 CPH` (na zona B2), `PZ <= 1.000 CPH`, `pz_to_hor >= 78,99%` ou `state` da `LLE` igual a `1` ou `1024`, o episódio é marcado como **externo/próprio** e descartado ao fechar.
4. **Classificação ao Fechar o Episódio:**
   - **Falha:** se durante o episódio ocorreu `state == 8` (em B2), `state == 16` (em B3) ou `LLE <= 10.400 CPH` sem ser parada própria.
   - **Defesa (Segue Livrou):** se o episódio entrou na zona crítica e saiu pelo gatilho de liberação (*Clear*) sem falhar.

---

## 3. Fórmulas dos Cards do Dashboard

- **Incursões Críticas:** total de episódios válidos (não externos) que abriram e fecharam no período.
  - `incursoes = defesas + falhas`
- **Taxa de Sobrevivência (%):** percentual de incursões em que a linha não parou por falta/acúmulo.
  - `taxa_sobrevivencia_pct = (defesas / incursoes) * 100`
- **Ganho por Paradas Evitadas (garrafas):**
  - `ganho_paradas_gf = defesas * taxa_risco * custo_parada_gf`
  - Com as constantes calibradas: `ganho_paradas_gf = defesas * 0,0698 * 724,4` (aproximadamente `50,6 gf` por defesa).

---

## 4. Como Achar / Recalibrar as Duas Constantes

As constantes foram calibradas sobre o histórico da **Linha 514** (`Otimizador_CMA/dados_completos_fabrica.csv`), isolando o **regime de 52.000 CPH** (para não misturar com períodos de outro SKU a 76.500 CPH) e considerando apenas **paradas curtas abaixo de 10 minutos**:

### A. Probabilidade de Falha (`taxa_risco`)
Mede a probabilidade histórica de uma incursão na zona crítica virar uma parada real quando o controle não consegue segurar:

1. Identifique todas as incursões válidas na zona crítica (`B2 < 26,8% -> > 31,8%` e `B3 > 88,0% -> < 83,0%`), descartando bloqueios externos (`DSP`/`PZ` parados e `B4 >= 78,99%`) e paradas com duração maior ou igual a `10 min`.
2. Conte quantas incursões falharam (`falhas_validas`) e o total de incursões válidas (`incursoes_validas`).
3. Calcule:
   - `taxa_risco = falhas_validas / incursoes_validas`
   - **Valor calibrado (Linha 514 — 52k CPH):** `42 / 602 = 0,0698` (**`6,98%`**).

### B. Custo Médio da Parada (`custo_parada_gf`)
Mede quantas garrafas são perdidas, em média, a cada parada evitável (incluindo o tempo parado e a perda na rampa de retomada até 85% da velocidade nominal):

1. Para cada parada evitável (`< 10 min`, descartando paradas externas/próprias), integre a perda em garrafas a cada intervalo `dt_s`:
   - `gf_perdida = max(0, (vel_nominal - v_atual) * (dt_s / 3600))`
2. Some todas as garrafas perdidas (`gf_evitaveis_total`) e divida pelo número de paradas evitáveis (`eventos_evitaveis`):
   - `custo_parada_gf = gf_evitaveis_total / eventos_evitaveis`
   - **Valor calibrado (Linha 514 — 52k CPH):** `490.443 gf / 677 eventos = 724,4 gf/parada`.

> **Quando recalibrar:** sempre que houver mudança permanente de velocidade nominal (outro SKU principal), alteração nos gatilhos de buffer no Segue ou após longos períodos com o controle desligado (Modo Sombra). Para linhas com o Medidor V4 embarcado, também é possível usar `Controle_Velocidade_4/calibrar_medidor_v4.py`.

---

## 5. Como Importar o Dashboard no Grafana

1. No Grafana, acesse **Dashboards -> Import** (ou **Dashboard settings -> JSON Model**).
2. Carregue ou cole o conteúdo de `dashboard_segue_v1.json`.
3. Todas as variáveis do dashboard (inclusive `datasource`, `bucket`, `linha`, máquinas e limiares) ficam ocultas na barra principal (`hide: 2`) e podem ser ajustadas em **Dashboard settings -> Variables**. Em `datasource`, utilize o datasource **Flux** do Segue (caso haja mais de um datasource InfluxDB no Grafana, filtre pelo **Instance name filter**, ex.: `/Segue/i`).
4. Salve e selecione o período desejado (ex.: `Last 7 days` ou `Last 30 days`).
   - *Desempenho:* o painel `10` executa a consulta base com passo de `1m` e compartilha o resultado com os demais cards via `-- Dashboard --`; a tabela diária (`id: 18`) executa apenas 1 passagem em `1m` usando as constantes configuradas (`taxa_risco * custo_parada_gf`).
