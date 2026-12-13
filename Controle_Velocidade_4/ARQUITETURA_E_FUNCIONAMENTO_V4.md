# Arquitetura, Física do Processo e Cálculos do Controle de Velocidade V4

Este documento é o memorial técnico de cálculo e arquitetura do **`Controle_Velocidade_4`**. Ele descreve exatamente como o controlador V4 funciona em código (`funcao_controle_v4.py`, `otimizador_velocidade_v4.py`, `gerenciador_buffers.py` e `cliente_opc_v4.py`), incluindo suas entradas, topologias suportadas (2, 3 ou 4 buffers), regras fuzzy, proteções mecânicas e calibração CMA-ES.

---

## 1. Visão Geral: A Enchedora como Máquina Mestra

Em uma linha de envase de bebidas, a **Enchedora (Filler)** dita o ritmo de produção de toda a fábrica:

```text
[DPL] ──> ( B1 ) ──> [UIP / ECI] ──> ( B2 ) ──> [[ ENCHEDORA ]] ──> ( B3 ) ──> [Pasteurizador] ──> ( B4 ) ──> [Rotuladoras / Empacotadora]
```

### 1.1 Impacto no Produto (Qualidade da Cerveja)
* **TPO (Oxigênio Dissolvido):** Paradas bruscas ou variações rápidas de velocidade despressurizam o carrossel, rompem a barreira de gás carbônico (CO2) e permitem entrada de oxigênio no gargalo, oxidando aromas e reduzindo o prazo de validade.
* **Espumamento (Fobbing) e Perda de Volume:** Trancos mecânicos e acelerações repentinas nas estrelas de transferência agitam o líquido carbonatado, provocando transbordamento de espuma e rejeição por nível baixo.

### 1.2 Impacto Mecânico e Objetivo do Controlador
* **Suavidade mecânica:** Evitar saltos em degrau (*step changes*) que geram choque no carrossel, folgas de acionamento e quebra de garrafas nas guias.
* **Maximizar produção contínua:** Em vez de parar a máquina quando um pulmão oscila, modular suavemente a velocidade (marcha reduzida segura) e aproveitar janelas estáveis em sobrevelocidade segura (**Sprint**).
* **Retomada antecipada:** Acelerar em sincronismo assim que a máquina de saída destrava, sem esperar o esvaziamento completo das esteiras.

---

## 2. Entradas e Saídas do Controlador V4

Esta é a fronteira exata do motor de controle (`ControladorVelocidadeV4.calcular_velocidade` em `funcao_controle_v4.py`).

### 2.1 Entradas de Processo (Motor Fuzzy + Travas)

| Entrada | Origem no OPC UA (`config_opc_v4.json`) | Origem no Otimizador (`config_colunas.json`) | Papel no Controlador V4 |
| :--- | :--- | :--- | :--- |
| **`b1`** (0–100%) | Sensores de `buffers.B1` | `Col_Buffer_Antes_Entrada` | **Opcional (Feedforward Montante):** antecipa falta extrema vinda antes da UIP/ECI. Se ausente (`tem_b1 = False`), é ignorado. |
| **`b2`** (0–100%) | Sensores de `buffers.B2` | `Col_Buffer_Entrada` | **Obrigatório (Entrada Imediata):** evita parada por falta na Enchedora e controla histerese de entrada/saída do Sprint. |
| **`b3`** (0–100%) | Sensores de `buffers.B3` | `Col_Buffer_Saida` | **Obrigatório (Saída Imediata):** evita engavetamento/quebra na saída, aciona modulação leve ou profunda e trava o Sprint. |
| **`b4`** (0–100%) | Sensores de `buffers.B4` | `Col_Buffer_Pos_Saida` | **Opcional (Feedforward Jusante):** antecipa acúmulo vindo do fim de linha (ex: Rotuladoras/Empacotadora). |
| **`v_in`** (CPH) | `maquinas.tag_velocidade_montante` | `COL_V_Entrada` | Velocidade da máquina imediata a montante de B2 (ex: UIP/ECI). Pondera o feedforward de B1 e ativa o *Fast-Path* em quedas bruscas de B2. |
| **`v_atual`** (CPH) | `maquinas.tag_velocidade_atual` | `COL_V_ECH` | Velocidade real atual da Enchedora. Governa a trava de segurança do Sprint (`>= 99.5%` para entrar, `< 95%` corta). |
| **`v_out`** (CPH) | `maquinas.tag_velocidade_jusante` | `COL_V_Saida` | Velocidade da máquina imediata a jusante de B3 (ex: Pasteurizador). Pondera o déficit de escoamento de B3/B4, a modulação profunda e a tendência `dV_out/dt` de retomada. |
| **`delta_t_s`** (s) | `controle.ciclo_controle_s` (padrão 10s) | Passo temporal do CSV (`10s` padrão no extrator) | Base de tempo para derivada `dV_out/dt`, cálculo da rampa *slew-rate* e temporização mínima do Sprint. |

### 2.2 O que NÃO entra no cálculo Fuzzy (e por quê)
* **Velocidades das pontas extremas (`DPL` antes de B1 / `Rotuladoras` após B4):** o controlador **não** lê tags OPC de velocidade da máquina ante-montante nem das máquinas pós-jusante. A dinâmica dessas pontas é observada diretamente pelos níveis de **B1** e **B4** somados às velocidades imediatas `v_in` e `v_out`.
  * Nota sobre `config_colunas.json`: os campos `COL_V_Antes_Entrada` e `COL_V_Entrada_Pos_Saida` são carregados apenas como apoio histórico/extração, mas **não entram** nas equações de simulação do otimizador nem no controlador online.
* **Tags auxiliares de operação/telemetria (`config_opc_v4.json`):** `tag_segue_habilitado`, `tag_status_maquina`, `tag_trava_entrada` e `tag_velocidade_sem_controle` não alteram a decisão fuzzy; servem para bypass no CLP, telemetria InfluxDB, diagnóstico e cálculo de ganho no medidor contínuo.
* **Nomes em `identificacao_linha`:** `nome_ante_montante`, `nome_montante`, `nome_jusante` e `nome_pos_jusante` são apenas rótulos visuais para o sinótico do terminal no `cliente_opc_v4.py`. Apenas `linha`, `fabrica` e `nome_principal` (tag `maquina`) são enviados ao InfluxDB.

### 2.3 Saídas do Controlador
* **`v_final` (CPH):** setpoint suavizado por *slew-rate* e banda morta. Quando `"unidade_escrita_setpoint": "percentual"`, o `cliente_opc_v4.py` envia `(v_final / velocidade_nominal) * 100.0` ao CLP.
* **`motivo_id` (Inteiro 0–99):** código de causa-raiz mapeado em `motivos_modulacao_enum.json`.

---

## 3. Física dos Buffers e Topologias Suportadas (2, 3 ou 4 Buffers)

### 3.1 Medição Geométrica dos Buffers em Campo (`gerenciador_buffers.py`)
Em esteiras de garrafas, os sensores ópticos cobrem seções de tamanhos diferentes. No `cliente_opc_v4.py`, cada setor configurado possui comprimento, largura, tipo de contato (`contato_ativo`: `false` quando garrafa corta o feixe; `true` quando sinal 1 indica presença) e flag `habilitado`:

```text
Area_Setor (m²) = comprimento_m * largura_m
Nivel_Buffer (%) = (Soma da Area_Setor dos setores habilitados e ocupados / Area_Total_Habilitada) * 100
```

Se `capacidade_area_total_m2` for informada (`> 0`), ela é usada como denominador; caso contrário, usa-se a soma das áreas dos setores habilitados.

### 3.2 Topologias de Linha Suportadas
O V4 exige apenas os **2 buffers imediatos (B2 e B3)** como obrigatórios e trata B1 e B4 como camadas opcionais de feedforward:

1. **Topologia Mínima — 2 Buffers (`B2` e `B3`):**
   * Proteção local de falta (B2) e acúmulo (B3), balanço de massa com `v_in` e `v_out`, retomada sincronizada, modulação profunda e Sprint.
   * No `gerenciador_buffers.py`: B1 sem setores retorna `100.0%` (entrada plena) e B4 sem setores retorna `0.0%` (saída livre), e `cliente_opc_v4.py` ajusta automaticamente `tem_b1` e `tem_b4` conforme os setores cadastrados.
   * No otimizador offline (`otimizador_velocidade_v4.py`): existem as flags explícitas `TEM_B1` e `TEM_B4`. Quando `Col_Buffer_Antes_Entrada` ou `Col_Buffer_Pos_Saida` estão ausentes no CSV, os respectivos parâmetros (`b1_lim`/`antecip_b1` e `b4_lim`/`antecip_b4`) são removidos do vetor de busca do CMA-ES e as regras feedforward correspondentes são desativadas (`b1_alerta = 0.0` / `b4_alerta = 0.0`).
2. **Topologia Direta — 3 Buffers (`B2`, `B3` e `B4`, sem `B1` — ex.: Linha 512):**
   * A Despaletizadora alimenta diretamente B2. Com `tem_b1 = False`, a regra de B1 é desligada (`b1_alerta = 0.0`) e excluída da média ponderada e do CMA-ES, evitando que um valor neutro de fallback segure a máquina e impeça o Sprint.
3. **Topologia Completa — 4 Buffers (`B1`, `B2`, `B3` e `B4` — ex.: Linha NS-541):**
   * Todas as 4 zonas ativas, com antecipação preditiva tanto na ponta de entrada (`B1`) quanto na ponta de saída (`B4`).

### 3.3 Múltiplas Máquinas Paralelas Pós-Saída (ex.: Duas Rotuladoras após B4)
Quando há duas máquinas em paralelo após B4 (como `RT1` e `RT2` na NS-541), o V4 **não** monitora cada máquina separadamente:
* Os setores físicos de ambos os ramos (`4-PZ-RT1.*` e `4-PZ-RT2.*`) são cadastrados juntos dentro de `buffers.B4`, formando **um único percentual agregado** (`b4`) ponderado por área.
* Se uma rotuladora parar e a outra absorver o fluxo sem elevar o conjunto acima de `b4_lim - antecip_b4`, o controlador mantém a Enchedora em ritmo normal; só desacelera preventivamente quando o acúmulo agregado cresce em conjunto com redução de escoamento em `v_out` ou elevação de `B3`.

---

## 4. Pipeline de Tratamento de Sinais (Software Anti-Ruído Causal)

Em esteiras reais ocorrem ondas de pressão, vãos momentâneos (*gaps*), gotas de água e reflexos no vidro que geram quedas ou picos espúrios de um único ciclo (ex: leitura caindo de `59,6%` para `18,7%` por 10–30s e voltando para `59,6%`).

Tanto o **Controlador em Tempo Real (`funcao_controle_v4.py`)** quanto o **Otimizador Offline (`simulador_v5.py` / `otimizador_velocidade_v4.py`)** operam com o mesmo pipeline estritamente causal:
1. **EWMA Contínuo Causal:** aplica `B_f(t) = alpha_ewma * B(t) + (1 - alpha_ewma) * B_f(t-1)` a cada ciclo, limitado entre `0%` e `100%`. Em campo (`10s`), `config_opc_v4.json` usa `alpha_ewma = 0.25` (`tau ≈ 34,8 s`). No otimizador offline, o `alpha` é escalado automaticamente para o `time_step` do CSV via `1 - (1 - 0.25)^(dt / 10)` mantendo a mesma constante de tempo.
2. **Fast-Path / Bypass Dinâmico Simétrico (B2 e B3):**
   * **Entrada (`B2`):** quando `v_in < 0.20 * v_nom` e `delta_b2_raw <= -15.0%` ou `b2 <= 15.0%`, o EWMA é contornado (`b2_f = b2`), garantindo reação imediata contra falta.
   * **Saída (`B3`):** quando `v_out < 0.20 * v_nom` e `delta_b3_raw >= +15.0%` ou `b3 >= 85.0%`, o EWMA é contornado (`b3_f = b3`), evitando atraso na frenagem contra acúmulo.
   * Em ambos os casos, o estado interno `B_f(t-1)` é sobrescrito com o valor do salto para o ciclo seguinte continuar sem puxar de volta.

---

## 5. Balanço de Massa Feedforward e Retomada Sincronizada

### 5.1 Déficits de Entrada e Saída
O controlador calcula a perda proporcional de vazão das máquinas vizinhas imediatas (saturação entre `0.0` e `1.0` ao longo de uma faixa de 25% abaixo da nominal):
* **Déficit de alimentação (entrada):** se `v_in < v_nom`, então `deficit_alimentacao_entrada = clip((v_nom - v_in) / (0.25 * v_nom), 0.0, 1.0)`, senão `0.0`.
* **Déficit de escoamento (saída):** só é considerado quando B3 já saiu da zona de folga (`b3_f >= limiar_folga_b3`, onde `limiar_folga_b3 = min(50.0, max(35.0, 0.55 * b3_lim))`). Se `v_out < v_nom` e `b3_f >= limiar_folga_b3`, então `deficit_escoamento_saida = clip((v_nom - v_out) / (0.25 * v_nom), 0.0, 1.0)`, senão `0.0`.
  * Esse desacoplamento impede que flutuações passageiras do Pasteurizador freiem a Enchedora enquanto B3 ainda tem bastante espaço livre.

### 5.2 Retomada Antecipada por Tendência (`dV_out/dt > 0`)
Quando a máquina de saída volta a acelerar após uma parada, `B3` ainda está alto e um controle puramente reativo demoraria para retomar velocidade. O V4 mede a taxa de aceleração da saída:

```text
trend_vout_bruto = (v_out(t) - v_out(t - 1)) / max(1.0, delta_t_s)
trend_vout_f(t)  = 0.5 * trend_vout_bruto + 0.5 * trend_vout_f(t - 1)   (EWMA causal online e offline)
mu_acelerando    = clip((trend_vout_f - 20.0) / 100.0, 0.0, 1.0)
```

* **Faixa segura (`B3 < 80%`):** parte do peso de acúmulo em B3 é transferida para a regra de retomada (`w_retomada = b3_alto * peso_retomada * mu_acelerando`), trazendo o alvo de volta à nominal mesmo antes de B3 esvaziar.
* **Trava rígida de teto mecânico (`B3 >= 80%`):** se B3 atingir `80%` ou mais, `w_retomada = 0.0` e `w_saida_cheia = b3_alto`, bloqueando retomadas prematuras por falso arranque e priorizando a proteção contra colisão de garrafas.

---

## 6. Proteção Mecânica em Dupla Camada e Banda Morta

### 6.1 Camada 1: Modulação Fuzzy em Dois Estágios
* **Estágio 1 (Modulação Leve):** piso padrão configurado por `min_mod` (ex: `0.85` = 85% da nominal).
* **Estágio 2 (Modulação Profunda Condicional):** quando `habilitar_modulacao_profunda = True` e `b3_f >= limiar_b3_profundo` (`max(75.0, b3_lim)`), se a saída estiver severamente lenta (`v_out < 0.70 * v_nom`) ou `b3_f >= 85%`, ativa `w_mod_profunda` permitindo baixar o piso até `min_mod_profundo` (ex: `0.722` = 72,2% da nominal) para evitar parada de soco.

### 6.2 Camada 2: Limitador Temporal de Rampa (Slew-Rate Limiter)
A taxa física de variação de velocidade (CPH/s) é calculada **estritamente sobre a Velocidade Máxima Nominal** (`vel_nom`), nunca sobre a sobremarcha/sprint:

```text
taxa_subida_cph_s  = vel_nom / max(0.1, tempo_rampa_subida_s)
taxa_descida_cph_s = vel_nom / max(0.1, tempo_rampa_descida_s)
max_degrau_subida  = taxa_subida_cph_s  * max(0.1, delta_t_s)
max_degrau_descida = taxa_descida_cph_s * max(0.1, delta_t_s)
```

* Se a máquina partir do zero (`v_atual <= 0`), entra limitada no máximo a `v_piso_efetivo` antes de escalar suavemente.
* Em operação contínua, sobe no máximo `max_degrau_subida` por ciclo (aceleração cautelosa) e desce no máximo `max_degrau_descida` por ciclo (desaceleração protetiva mais rápida, ex: 30s subida / 10s descida).

### 6.3 Banda Morta Anti-Chattering (`banda_morta_cph`)
Para evitar micro-oscilações no inversor, o alvo estabilizado (`v_alvo_estabilizado`) só é atualizado quando `abs(v_alvo - v_alvo_estabilizado) >= banda_morta` **ou** em condições de contorno que garantem convergência exata sem congelamento assintótico:
* `v_alvo >= v_nom - 1.0` (chegada exata a 100%)
* `v_alvo <= v_piso_efetivo + 1.0` (chegada exata ao piso de modulação)
* `mu_acelerando > 0.0` (retomada imediata quando a jusante acelera)

---

## 7. Modo Sprint / Sobrevelocidade Condicionada e Travas de Segurança

Quando a linha está folgada, a Enchedora pode acelerar acima de 100% até `v_sprint = vel_nom * fator_sprint` (ou `velocidade_sprint_cph`), respeitando histerese e intertravamento estrito.

### 7.1 Limiares Dinâmicos de Histerese
* `b2_desliga = min(56.0, max(b2_lim + 2.0, b2_lim + margem_sprint_b2_desliga))`
* `b2_liga    = min(60.0, max(b2_desliga + 4.0, b2_lim + margem_sprint_b2_liga))`
* `b3_liga    = max(50.0, b3_lim - 8.0)`
* `b3_desliga = min(80.0, b3_lim - 1.0)`
* `saida_apta_sprint = (b3_f <= limiar_folga_b3) or (v_out >= 0.85 * vel_nom)`

### 7.2 Trava de Segurança por Velocidade Real da Enchedora
O "100%" real de operação é ditado pelo operador na IHM. Se a Enchedora estiver rebaixada na IHM (ex: 99% ou 95% por restrição mecânica, lubrificação ou qualidade) ou ainda em rampa abaixo de 99.5%, **o Sprint é terminantemente bloqueado**:
* **Bloqueio de entrada (`trava_sprint_bloqueado`):** `v_atual < 0.995 * vel_nom`.
* **Condição de ativação:** `b2_f >= b2_liga` E `b3_f <= b3_liga` E `saida_apta_sprint` E `b1_alerta == 0.0` E `b4_alerta == 0.0` E `not trava_sprint_bloqueado`.
* **Corte imediato (ignora `tempo_minimo_sprint_s`):** desarma `sprint_ativo = False` na hora se `b2_f <= b2_lim`, ou `b3_f >= b3_lim`, ou `(not b3_folgado and v_out < 0.70 * vel_nom)`, ou `b1_alerta >= 0.25`, ou `b4_alerta >= 0.25`, ou `trava_sprint_bloqueado` (`v_atual < 0.995 * vel_nom`).
* **Corte por histerese normal:** se `b2_f < b2_desliga`, `b3_f > b3_desliga`, `not saida_apta_sprint`, `b1_alerta > 0.0`, `b4_alerta > 0.05` ou `trava_sprint_bloqueado`, desarma após cumprir `tempo_minimo_sprint_s` (padrão `0.0` na função base, `60.0`s no `config_opc_v4.json`).
* **Teto rígido:** `v_teto_sprint = vel_nom if trava_sprint_bloqueado else v_sprint`.

---

## 8. Motor Fuzzy Takagi-Sugeno (Ordem Zero)

### 8.1 Fuzzificação (Funções Trapezoidais)
`rampa_trapezoidal(x, a, b, c, d)` retorna pertinência entre `0.0` e `1.0`:
* `b2_baixo`: `rampa_trapezoidal(b2_f, -1, 0, b2_lim - rampa_b2, b2_lim)`
* `b2_normal`: `rampa_trapezoidal(b2_f, b2_lim - rampa_b2, b2_lim, 100, 101)`
* `b3_normal`: `rampa_trapezoidal(b3_f, -1, 0, b3_lim, b3_lim + rampa_b3)`
* `b3_alto`: `rampa_trapezoidal(b3_f, b3_lim, b3_lim + rampa_b3, 100, 101)`
* `b1_alerta` (se `tem_b1 = True`): `alerta_b1_puro = rampa_trapezoidal(b1_f, -1, 0, b1_lim, b1_lim + antecip_b1)`. Se `b2_f > b2_lim`, é multiplicado por `deficit_alimentacao_entrada`; caso contrário, atua integralmente.
* `b4_alerta` (se `tem_b4 = True`): `rampa_trapezoidal(b4_f, b4_lim - antecip_b4, b4_lim, 100, 101)`.

### 8.2 Base de Regras e Pesos

| Regra | Condição / Composição do Peso (`w_i`) | Consequente (`z_i`) |
| :--- | :--- | :--- |
| **R1 — Falta Entrada (B2)** | `w_entrada = b2_baixo` | `v_reduz_leve` |
| **R2 — Acúmulo Saída Estágio 1 (B3)** | `w_saida_leve = max(0, w_saida_cheia - w_mod_profunda)` | `v_reduz_leve` |
| **R2b — Modulação Profunda Estágio 2** | `w_mod_profunda = mu_b3_critico * urgencia_profunda * (1 - peso_retomada * mu_acelerando)` | `v_reduz_profundo` |
| **R3 — Retomada Sincronizada** | `w_retomada = 0` se `b3_f >= 80%`, senão `b3_alto * peso_retomada * mu_acelerando` | `v_nom` |
| **R4 — Feedforward B1** *(apenas se `tem_b1`)* | `w_b1 = b1_alerta` | `v_reduz_leve` |
| **R5 — Feedforward B4** *(apenas se `tem_b4`)* | `w_ff_b4 = b4_alerta * deficit_escoamento_saida` se `b3_f < 75%`, senão `b4_alerta` | `v_reduz_leve` |
| **R6 — Fluxo Normal** | `w_normal = min(b2_normal, b3_normal) * (1 - w_sprint)` | `v_nom` |
| **R7 — Sprint / Sobrevelocidade** | `w_sprint = 1.0` se `sprint_ativo` senão `0.0` | `v_sprint` |

Onde `w_saida_cheia = b3_alto` quando `b3_f >= 80%` (`B3_TETO_SEGURO` no otimizador), ou `b3_alto * max(deficit_escoamento_saida, max(0, (b3_f - 75.0)/10.0)) * (1 - peso_retomada * mu_acelerando)` abaixo disso.

### 8.3 Defuzzificação
Média ponderada Takagi-Sugeno (se `den == 0`, retorna `v_nom`), seguida de saturação estrita `[v_piso_efetivo, v_teto_sprint]`:

```text
v_alvo = (b2_baixo*v_reduz_leve + w_saida_leve*v_reduz_leve + w_mod_profunda*v_reduz_profundo
          + w_retomada*v_nom + w_ff_b4*v_reduz_leve + w_normal*v_nom + w_sprint*v_sprint
          + [b1_alerta*v_reduz_leve se tem_b1]) / soma_dos_pesos
```

---

## 9. Otimizador Matemático CMA-ES e Digital Twin (`otimizador_velocidade_v4.py` + `simulador_v5.py`)

O otimizador calibra os parâmetros sobre o histórico CSV respeitando paradas longas externas (`V_real == 0` por tempo maior ou igual a `Filtro_Minutos_Parada_Longa`, ou via `Col_Status_Maquina` quando configurado).

### 9.1 Fronteiras Dinâmicas e Balanço de Massa em Malha Fechada
Antes de iniciar o CMA-ES:
* `calcular_fronteiras_e_limites_dinamicos` detecta `limite_falta_b2`, `limite_acumulo_b3`, `dt_frenagem`, `taxa_b3_s` e o teto seguro `b3_teto_seguro` (`76%` a `88%`).
* `estimar_capacidades_buffers_v5` estima as capacidades equivalentes `C_B2` e `C_B3` (em garrafas) a partir de janelas limpas fora de saturação (`15% < B < 85%`).
* Na simulação em malha fechada (`simular_malha_fechada_v5`), o otimizador integra o desvio incremental de vazão `(v_ech_real - v_otim)` sobre `B2` e `B3` apenas quando a máquina real está operando (`>= limiar_manut_cph`), com decaimento de ancoragem `tau_ancora_s = 150s` e reset em paradas longas, aplicando o mesmo filtro EWMA causal e Fast-Path B2/B3 do controlador em tempo real.

### 9.2 Vetor de Parâmetros Otimizados (8, 10 ou 12 Parâmetros Reais)
O vetor é montado dinamicamente conforme `TEM_B1` e `TEM_B4`:
* **Base obrigatória (8 parâmetros — B2 e B3):**
  1. `b2_lim`
  2. `b3_lim`
  3. `rampa_b2` (`10%` a `25%`)
  4. `rampa_b3` (`8%` a `20%`)
  5. `peso_retomada` (`0.10` a `0.60`)
  6. `min_mod` (`Min_Modulacao_Min` a `Min_Modulacao_Max`, padrão `85%` a `95%`)
  7. `margem_sprint_b2_liga` (`6%` a `25%` acima de `b2_lim`)
  8. `margem_sprint_b2_desliga` (`2%` a `12%` acima de `b2_lim`)
* **Se `TEM_B1 = True` (+2 parâmetros):** `b1_lim` (`15%` a `35%`) e `antecip_b1` (`5%` a `25%`).
* **Se `TEM_B4 = True` (+2 parâmetros):** `b4_lim` (`75%` a `95%`) e `antecip_b4` (`0%` a `15%`).

### 9.3 Função Objetivo (Score)
O CMA-ES maximiza o `Score` avaliado sobre os buffers simulados (`b2_eval`, `b3_eval`):

```text
Score = producao
      - (paradas_soco * 2500.0 * fator_porte)
      - (penalidade_acel * 15.0)
      - penalidade_stress_buffer
      - penalidade_intertrav
      - (penalidade_bounds * fator_porte)
```

* `producao`: volume entregue (`soma(v_otimizada) / 3600 * time_step`).
* `paradas_soco`: amostras operando acima de `vel_nominal * min_mod + 500` com `B2 <= limite_falta_clp` ou `B3 >= limite_acumulo_clp`.
* `penalidade_acel`: soma dos quadrados das variações de velocidade entre passos consecutivos (`(dV / 1000)^2`), forçando curvas suaves.
* `penalidade_stress_buffer`: penaliza rodar com modulação alta quando `B2 <= limite_falta_clp` ou `B3 >= B3_TETO_SEGURO`.
* `penalidade_intertrav`: penaliza risco iminente de intertravamento do CLP (`B2 <= max(8.0, limite_falta_clp - 2.0)` ou `B3 >= limite_acumulo_clp` com velocidade `> 82%` nominal).
* `penalidade_bounds`: restringe parâmetros aos limites físicos e exige banda morta mínima de `4%` entre `margem_sprint_liga` e `margem_sprint_desliga`.

O `cma_es` possui parada antecipada (*early stopping*) após o aquecimento mínimo (`min_iter = 50` gerações) quando o melhor fitness estagna (`<= 0,01%` ou `100` pontos por `25` gerações seguidas) com `σ < 0.15`. Ao terminar, o otimizador grava `parametros_controle_v4.json`, recompila `funcao_controle_v4.py`, `controlador_velocidade_live_v4.py`, `controlador_velocidade_grafana_v4.py` e `obter_dados_grafana_v4.py`, sincroniza parâmetros no `config_opc_v4.json` e `config_colunas.json`, e gera gráficos/relatórios no perfil ativo.

---

## 10. Diagnóstico de Causa-Raiz (Enum `motivos_modulacao_enum.json`)

Todos os códigos retornados por `ControladorVelocidadeV4.calcular_velocidade` mapeiam diretamente para [`motivos_modulacao_enum.json`](file:///home/antonio/Projetos/OtimizadorSegue/Controle_Velocidade_4/motivos_modulacao_enum.json):

| ID | Código Enum | Categoria | Máquina Causadora | Descrição Operacional |
| :---: | :--- | :--- | :--- | :--- |
| **0** | `NORMAL_FULL` | NORMAL | Nenhuma | Velocidade nominal (100%) — fluxo equilibrado. |
| **1** | `SPRINT_SOBREVELOCIDADE` | OPORTUNIDADE | Nenhuma | Sobrevelocidade / Sprint (> 100%) — linha desimpedida. |
| **10** | `FALTA_ENTRADA_B2` | ENTRADA | ECI | Falta de garrafas no buffer de entrada B2. |
| **20** | `ACUMULO_SAIDA_B3` | SAIDA | Pasteurizador | Acúmulo de garrafas no buffer de saída B3. |
| **25** | `RETOMADA_ACELERANDO_SAIDA` | TRANSICAO | Pasteurizador (Acelerando) | Saída com acúmulo, mas máquina jusante acelerando (retomada sincronizada). |
| **26** | `GARGALO_CRITICO_JUSANTE_ESTAGIO2` | GARGALO_CRITICO | Pasteurizador | Modulação profunda preventiva (Estágio 2) por gargalo crítico na saída. |
| **30** | `CONFLITO_ENTRADA_SAIDA` | CRITICO | ECI e Pasteurizador | Falta na entrada (B2) e acúmulo na saída (B3) simultâneos. |
| **40** | `FEEDFORWARD_ALERTA_B1` | FEEDFORWARD_ENTRADA | Despaletizadora (DPL) | Alerta feedforward: falta extrema em B1. |
| **50** | `FEEDFORWARD_ALERTA_B4` | FEEDFORWARD_SAIDA | Rotuladora / Empacotadora | Alerta feedforward: acúmulo extremo em B4. |
| **60** | `LIMITADOR_RAMPA_MECANICA` | MECANICA | Enchedora (Inércia) | Transição em rampa suave limitada pelo *Slew Rate*. |
| **65** | `ENCHEDORA_LIMITADA_INTERNAMENTE` | ENCHEDORA_LOCAL | Enchedora (Própria Máquina) | Linha apta, mas Enchedora limitada localmente (manutenção/IHM/processo). |
| **70** | `MAQUINA_ENTRADA_LENTA` | BALANCO_MASSA | ECI | Máquina de entrada abaixo de 85% da nominal. |
| **80** | `MAQUINA_SAIDA_LENTA` | BALANCO_MASSA | Pasteurizador | Máquina de saída abaixo de 85% da nominal (com B3 fora da folga). |
| **90** | `PARADA_SEGURANCA_BUFFER` | SEGURANCA_CLP | ECI ou Pasteurizador | Parada com B2 <= 10% e B3 >= 90% simultâneos. |
| **91** | `PARADA_INTERTRAV_ENTRADA_ECI` | SEGURANCA_CLP | ECI (Lavadora/Inspetora) | Parada crítica do CLP por falta na entrada (B2 <= 10%). |
| **92** | `PARADA_INTERTRAV_SAIDA_PASTEURIZADOR` | SEGURANCA_CLP | Pasteurizador | Parada crítica do CLP por acúmulo na saída (B3 >= 90%). |
| **99** | `PARADA_PROPRIA_ENCHEDORA` | ENCHEDORA_LOCAL | Enchedora (Própria Máquina) | Parada local com entrada e saída aptas (B2 > 10% e B3 < 90%). |

---

## 11. Arquivos de Configuração Principais

### 11.1 `config_colunas.json` (Otimizador / Histórico)
* **Identificação:** `unidade`, `linha`, `Arquivo_Dados`.
* **Buffers:** `Col_Buffer_Entrada` (B2, obrigatório), `Col_Buffer_Saida` (B3, obrigatório), `Col_Buffer_Antes_Entrada` (B1, opcional) e `Col_Buffer_Pos_Saida` (B4, opcional).
* **Velocidades usadas pelo Fuzzy:** `COL_V_Entrada` (`v_in`), `COL_V_ECH` (`v_atual`, aceita colunas separadas por vírgula) e `COL_V_Saida` (`v_out`). (`COL_V_Antes_Entrada` e `COL_V_Entrada_Pos_Saida` são apenas campos opcionais de coleta/histórico, sem uso no Fuzzy.)
* **Limites, Filtros e Slew-Rate:** `Velocidade_Nominal_ECH`, `Velocidade_Sprint_CPH`, `Fator_Sobremarcha`, `Min_Modulacao`, `Min_Modulacao_Profunda`, `Habilitar_Modulacao_Profunda`, `Max_Modulacao`, `Tempo_Rampa_Subida_s`, `Tempo_Rampa_Descida_s`, `Banda_Morta_CPH`, `Alpha_EWMA_Campo_10s`, `Usar_Filtro_Causal_V5`, `Usar_Malha_Fechada_V5`, `Limiar_Velocidade_Manutencao`, `Filtro_Minutos_Parada_Longa`, `Col_Status_Maquina`.
* **Grafana / Extrator:** `Grafana_URL`, `Grafana_Bucket`, `Grafana_Measurement`, `Grafana_Datasource`.

### 11.2 `parametros_controle_v4.json` (Saída Calibrada)
* `tem_b1`, `tem_b4`, `b1_lim`, `b2_lim`, `b3_lim`, `b4_lim`, `rampa_b2`, `rampa_b3`, `antecipacao_b1`, `antecipacao_b4`
* `fator_reducao`, `peso_retomada_tendencia`
* `fator_sprint`, `velocidade_sprint_cph`, `margem_sprint_b2_liga`, `margem_sprint_b2_desliga`
* `tempo_rampa_subida_s`, `tempo_rampa_descida_s`, `taxa_subida_cph_s`, `taxa_descida_cph_s`, `pct_rampa_subida`, `pct_rampa_descida`, `max_rampa_subida_cph_passo`, `max_rampa_descida_cph_passo`
* `alpha_ewma`, `velocidade_nominal_calculada`
* `velocidade_corte_parada_cph`, `taxa_risco_zona_parada`, `custo_medio_parada_gf` (calibrados automaticamente em 1 passada sobre o CSV histórico após o CMA-ES e espelhados em `telemetria_influx` do `config_opc_v4.json`)

### 11.3 `config_opc_v4.json` (Execução Online / OPC UA)
Consulte o dicionário completo na Seção 3 do [`MANUAL_CLIENTE_OPC_V4.md`](file:///home/antonio/Projetos/OtimizadorSegue/Controle_Velocidade_4/MANUAL_CLIENTE_OPC_V4.md).

---

## 12. Execução, Testes e Implantação

```bash
cd Controle_Velocidade_4

# 1. Extrair dados históricos do Grafana/InfluxDB (padrão 10s alinhado ao campo)
python3 obter_dados_grafana_v4.py --start -7d --intervalo-s 10

# 2. Calibrar parâmetros com CMA-ES e recompilar o controlador
python3 otimizador_velocidade_v4.py --unidade <Unidade> --linha <Linha>

# 3. Validar lógica, evolução V5 e sincronização entre configurações
python3 teste_v5.py
python3 teste_unitario_v4.py
python3 teste_sincronizacao_configs.py
python3 assistente_opc.py

# 4. Rodar em produção via OPC UA (local ou Docker; modo sombra por padrão)
python3 cliente_opc_v4.py
# ou:
docker compose up -d --build
```

Outros utilitários disponíveis:
* `controlador_velocidade_live_v4.py`: simulador interativo de bancada no terminal.
* `controlador_velocidade_grafana_v4.py`: simulação em malha aberta conectada ao Grafana/InfluxDB (inclui auditoria com totalizador físico em `parametros_query.json` quando configurado).
* `gerenciar_perfis.py`: criação, listagem e troca de perfis em `perfis/<Unidade>/L<Linha>/`.
* `medidor_ganho_continuo_v4.py` e `backfill_medidor_grafana.py`: cálculo contínuo e retroativo de ganho em garrafas e paradas evitadas.
* `auditor_ganho_influx_v5.py`: auditoria contínua de ganho real em produção via InfluxDB (integrando `v_atual_cph` vs `velocidade_maquina_sem_controle_cph` com `segue_habilitado == True`, excluindo `motivo_id` 65 e 99 e cruzando com o medidor de eventos).
