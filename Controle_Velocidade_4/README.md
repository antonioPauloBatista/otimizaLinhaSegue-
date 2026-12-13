# Controlador de Velocidade V4 (Data-Driven Feedforward, Slew-Rate & OPC UA)

Sistema inteligente de controle de velocidade e otimização para linhas de envase de bebidas (cervejaria / refrigerantes), focado na máquina mestra (**Enchedora / Filler**).

A versão V4 combina processamento de sinais em software, controle preditivo *Feedforward*, lógica Takagi-Sugeno, limitador de rampa mecânica (*Slew Rate Limiter*) e integração direta via protocolo industrial **OPC UA** ou supervisório **Grafana / InfluxDB**.

---

## 📖 1. Base Técnica de Funcionamento

### 1.1 A Enchedora como Máquina Mestra (*Benchmark Machine*)
Na linha de envase, a Enchedora dita a cadência de produção de toda a fábrica:
```text
[DPL / Lavadora] ──> ( B1 ) ──> [ ECI ] ──> ( B2 ) ──> [[ ENCHEDORA ]] ──> ( B3 ) ──> [ Pasteurizador ] ──> ( B4 ) ──> [ Rotuladora ]
```
* **Impacto no Produto (Qualidade da Cerveja):**
  * **TPO (Oxigênio Dissolvido / Total Packaged Oxygen):** Paradas bruscas ou oscilações de velocidade despressurizam o carrossel, rompem a barreira de gás carbônico (CO2) e puxam oxigênio atmosférico para dentro do gargalo. Isso oxida os compostos de lúpulo e malte, degrada o sabor (*stale flavor*) e encurta o prazo de validade da cerveja.
  * **Espumamento (*Fobbing*) e Subenchimento:** Trancos mecânicos e acelerações repentinas nas estrelas de transferência agitam o líquido pressurizado, causando transbordamento de espuma e rejeição massiva de garrafas por nível incorreto na inspetora eletrônica.
* **Impacto Mecânico:**
  * O carrossel pesa dezenas de toneladas. Saltos bruscos de setpoint (*step changes*) causam choque mecânico (*jerk*), folga nas engrenagens de acionamento e quebra de garrafas nas guias de entrada e saída.
* **Objetivo do Controlador V4:**
  * Substituir paradas de emergência por **modulações suaves de velocidade** (marcha reduzida segura).
  * Manter a enchedora o máximo de tempo na velocidade nominal de projeto ou em sobrevelocidade segura (*Sprint*).

---

### 1.2 Física dos 4 Buffers e Balanço de Massa Feedforward
Os buffers não se comportam como tanques de fluido contínuo; são esteiras com garrafas que sofrem compressões mecânicas, ondas de choque e vazios transitórios (*gaps*).

* **Buffers Imediatos (Controle Reativo Local):**
  * **Buffer B2 (Entrada Imediata: ECI ➔ Enchedora):** Evita falta de garrafas no carrossel. Se o acúmulo cai abaixo do limiar (ex: 27.3%), reduz a velocidade preventivamente.
  * **Buffer B3 (Saída Imediata: Enchedora ➔ Pasteurizador):** Evita engavetamento na saída. Se o acúmulo ultrapassa o limiar (ex: 74.4%), freia a máquina para não colidir recipientes nas estrelas. Se atingir 80%, aplica desaceleração protetiva máxima.
* **Buffers Extremos (Feedforward Preditivo de Longo Prazo):**
  * **Buffer B1 (Extremo Entrada: DPL ➔ ECI):** Alerta antecipatório de falta. Quando B1 seca (abaixo de 16.0%), o algoritmo sabe minutos antes que o buffer B2 secará. Inicia uma descida suave antecipada, evitando parada brusca quando o vazio chegar à Enchedora.
  * **Buffer B4 (Extremo Saída: Pasteurizador ➔ Rotuladora):** Alerta antecipatório de engavetamento. Se o fim de linha parar, B4 acumula. Quando o Pasteurizador começa a perder vazão de escoamento, o V4 reduz preventivamente a Enchedora, protegendo B3 de um transbordamento súbito.
* **Retomada Sincronizada Pós-Parada:**  
  Quando a máquina de jusante (Pasteurizador) destrava e sua aceleração se torna positiva, a Enchedora arranca imediatamente em sincronismo, sem esperar o esvaziamento completo das esteiras.

---

### 1.3 Pipeline de Tratamento de Sinais Causal em Software
Para operar em esteiras com sensores ópticos com ruídos, gotas e reflexos sem exigir recalibração de campo:
1. **Filtro EWMA Causal (`alpha = 0.25` @ `10s`):** Suaviza o chaveamento digital dos sensores discretos no tempo real e no otimizador (escalado automaticamente para o `time_step` do CSV), sem olhar amostras futuras.
2. **Fast-Path / Bypass Dinâmico Simétrico (B2 e B3):** Contorna o EWMA imediatamente em quedas bruscas de entrada (`B2`, `v_in < 20%`) ou acúmulos súbitos de saída (`B3`, `v_out < 20%`), mantendo o estado interno do filtro sincronizado com o salto.
3. **Filtro EWMA na Derivada de Retomada (`trend_vout`, `alpha = 0.5`):** Evita disparos falsos de aceleração da saída por ruído OPC em ciclos de 10s.

---

### 1.4 Proteção Mecânica Ativa: Rampa Slew Rate Parametrizada por Tempo
A taxa de aceleração e desaceleração é ajustada de forma física e direta em segundos (padrão de parametrização de inversores de frequência):
* **Tempo de Rampa de Subida (ex: 10.0s de 0 a 100%):** Aceleração progressiva e cautelosa.
* **Tempo de Rampa de Descida (ex: 8.0s de 100% a 0):** Desaceleração rápida para proteção contra engavetamento.
* **Referência Estrita:** A taxa (garrafas/hora por segundo) é calculada estritamente sobre a **Velocidade Máxima Nominal**, e nunca sobre sobremarcha.
* **Banda Morta (300 CPH):** Evita microvariações contínuas de setpoint no motor (*hunting*).

---

### 1.5 Trava de Segurança do Sprint por Velocidade Real da Enchedora
* **Regra de Processo Inegociável:** O verdadeiro 100% da fábrica é definido pelo operador na IHM. Se a enchedora estiver operando abaixo da velocidade nominal de projeto (ex.: operador rebaixou 5% na IHM por restrição mecânica, operacional, de embalagem ou lubrificação), o Sprint (sobrevelocidade) é **terminantemente bloqueado**.
* **Intertravamento:** A sobremarcha só é autorizada se `V_atual >= 99.5% * V_nom` e sem alertas feedforward ativos em B1/B4 (`b1_alerta == 0` e `b4_alerta == 0`).
* **Corte Imediato:** Se o operador rebaixar a velocidade abaixo de `99.5% * V_nom` na IHM (`trava_sprint_bloqueado`) ou surgir alerta feedforward relevante em B1/B4 (`>= 0.25`), o `sprint_ativo` é desarmado instantaneamente no mesmo ciclo (sem aguardar `tempo_minimo_sprint_s`).
* **Defesa em Profundidade:** Tanto o controlador de tempo real (`funcao_controle_v4.py`) quanto o simulador do gêmeo digital (`otimizador_velocidade_v4.py`) aplicam a trava diretamente.

---

### 1.6 Topologia Modular de Buffers: 2, 3 (sem B1) ou 4 Buffers (com B1)
Nem toda linha de envase possui quatro zonas físicas de esteira de acúmulo. Os únicos buffers estritamente obrigatórios são os dois imediatos da Enchedora (**B2** na entrada e **B3** na saída); **B1** e **B4** são camadas opcionais de feedforward:
```text
Mínimo (2 Buffers):       ( B2 ) ──> [[ ENCHEDORA ]] ──> ( B3 )
Linha 512 (3 Buffers):    [DPL] ──> ( B2 ) ──> [[ ENCHEDORA ]] ──> ( B3 ) ──> [ Pasteurizador ] ──> ( B4 ) ──> [ Empacotadora ]
Linha Completa (4 Buf.):  [DPL] ──> ( B1 ) ──> [ ECI/UIP ] ──> ( B2 ) ──> [[ ENCHEDORA ]] ──> ( B3 ) ──> [ Pasteurizador ] ──> ( B4 ) ──> [ Rotuladoras ]
```

* **Detecção Automática:**
  * Se `Col_Buffer_Antes_Entrada` ou `Col_Buffer_Pos_Saida` no `config_colunas.json` forem vazios (`""` ou `null`), ou se no `config_opc_v4.json` os buffers B1/B4 não tiverem setores físicos configurados (`setores: []`), o sistema desativa B1/B4 automaticamente (`tem_b1 = False` / `tem_b4 = False`).
* **Tratamento no Gerenciador de Buffers (`gerenciador_buffers.py`):**
  * Para buffers de entrada não configurados (B1/B2 sem setores), o valor retornado é **100.0%** (pleno / sem restrição de fluxo).
  * Para buffers de saída não configurados (B3/B4 sem setores), o valor retornado é **0.0%** (vazio / desimpedido).
* **Ajuste na Lógica Fuzzy e Defuzzificação (`funcao_controle_v4.py`):**
  * Quando `tem_b1 = False` ou `tem_b4 = False`, as pertinências de alerta correspondentes são isoladas (`b1_alerta = 0.0` / `b4_alerta = 0.0`) e retiradas da média ponderada Takagi-Sugeno.
  * A proteção a montante é mantida integralmente via **Feedforward de Velocidade da máquina de entrada** (`V_in`).
  * Quando há múltiplas máquinas paralelas após B4 (ex.: `RT1` e `RT2`), os setores de ambos os ramos são somados no único percentual agregado `B4`.
* **Otimizador CMA-ES Adaptativo (8, 10 ou 12 Parâmetros Reais):**
  * **Base B2+B3:** 8 parâmetros reais (`b2_lim`, `b3_lim`, rampas B2/B3, `peso_retomada`, `min_mod` e margens de histerese do Sprint).
  * **Com B1 (`tem_b1 = True`):** +2 parâmetros (`b1_lim` e `antecipacao_b1`).
  * **Com B4 (`tem_b4 = True`):** +2 parâmetros (`b4_lim` e `antecipacao_b4`).
  * **Teto de Sprint:** O teto `Velocidade_Sprint_CPH` / `Fator_Sobremarcha` é fixado pelo `config_colunas.json` como regra de engenharia.

---

## 🛠️ 2. Guia de Configuração e Execução do Otimizador

O processo de otimização calibra os limiares matemáticos e as rampas mecânicas a partir do histórico real da sua linha.

---

### 2.0 Passo 0: Extrair Dados Recentes do Grafana / InfluxDB
Para baixar automaticamente o histórico da fábrica no formato exato esperado pelo otimizador:

```bash
cd Controle_Velocidade_4
python3 obter_dados_grafana_v4.py --start -7d --intervalo-s 10
```
* O script divide a busca em blocos diários para evitar timeouts no Grafana (padrão `10s`, alinhado ao ciclo de campo).
* Gera automaticamente o arquivo `dados_completos_fabrica.csv` com as colunas já nomeadas e alinhadas por Timestamp.
* Se a máquina tiver uma tag/coluna de status de produção, ela pode ser puxada adicionando `--status-col <nome_campo>`.

---

### 2.1 Passo 1: Conferir o `config_colunas.json`
O arquivo [`config_colunas.json`](config_colunas.json) mapeia as colunas do seu arquivo CSV histórico (`dados_completos_fabrica.csv`) para as variáveis internas do otimizador:

```json
{
  "Arquivo_Dados": "dados_completos_fabrica.csv",
  "Col_Buffer_Antes_Entrada": "",
  "Col_Buffer_Entrada": "accumulation_percentage_dpl_to_ech_null",
  "Col_Buffer_Saida": "accumulation_percentage_ech_to_pz_null",
  "Col_Buffer_Pos_Saida": "accumulation_percentage_pz_to_epc_null",
  "COL_V_Antes_Entrada": "",
  "COL_V_Entrada": "speed_actual_cph_null_first_upstream_machine_1",
  "COL_V_ECH": "speed_actual_cph_null_filler_1",
  "COL_V_Saida": "speed_actual_cph_null_pasteurizer",
  "COL_V_Entrada_Pos_Saida": "speed_actual_cph_null_first_downstream_machine_1",
  "Velocidade_Nominal_ECH": 90000,
  "Velocidade_Sprint_CPH": 94501,
  "Tempo_Rampa_Subida_s": 30.0,
  "Tempo_Rampa_Descida_s": 10.0,
  "Fator_Sobremarcha": 1.050011,
  "Min_Modulacao": 0.85,
  "Min_Modulacao_Profunda": 0.722,
  "Habilitar_Modulacao_Profunda": true,
  "Banda_Morta_CPH": 100.0,
  "Alpha_EWMA_Campo_10s": 0.25,
  "Usar_Filtro_Causal_V5": true,
  "Usar_Malha_Fechada_V5": true
}
```

#### O que preencher em cada campo:
| Campo | Descrição e O que Inserir | Exemplo |
| :--- | :--- | :--- |
| **`Arquivo_Dados`** | Nome ou caminho do CSV exportado com o histórico da linha. | `"dados_completos_fabrica.csv"` |
| **`Col_Buffer_Antes_Entrada`** | Nome da coluna do **Buffer B1** (Extremo de entrada, ex: DPL ➔ ECI). Deixe `""` ou `null` se a linha não tiver esse sensor. | `""` ou `"accumulation_percentage_dpl_to_eci_null"` |
| **`Col_Buffer_Entrada`** | Nome da coluna do **Buffer B2** (Entrada imediata da Enchedora: ECI ➔ ECH). | `"accumulation_percentage_dpl_to_ech_null"` |
| **`Col_Buffer_Saida`** | Nome da coluna do **Buffer B3** (Saída imediata da Enchedora: ECH ➔ Pasteurizador). | `"accumulation_percentage_ech_to_pz_null"` |
| **`Col_Buffer_Pos_Saida`** | Nome da coluna do **Buffer B4** (Extremo de saída, ex: Pasteurizador ➔ Rotuladora). Deixe `""` se não houver. | `"accumulation_percentage_pz_to_epc_null"` |
| **`COL_V_Entrada`** | Coluna da velocidade da máquina imediata a montante de B2 (**V_in**, ex: ECI/UIP). *(Usada no Fuzzy.)* | `"speed_actual_cph_null_first_upstream_machine_1"` |
| **`COL_V_ECH`** | Coluna da velocidade real da **Enchedora** (**V_atual**, usada na trava do Sprint). | `"speed_actual_cph_null_filler_1"` |
| **`COL_V_Saida`** | Coluna da velocidade da máquina imediata a jusante de B3 (**V_out**, ex: Pasteurizador). *(Usada no Fuzzy.)* | `"speed_actual_cph_null_pasteurizer"` |
| **`COL_V_Antes_Entrada` / `COL_V_Entrada_Pos_Saida`** | Campos opcionais apenas para coleta/histórico; **não entram** no cálculo do Fuzzy. | `""` / `"speed_actual_cph_null_first_downstream_machine_1"` |
| **`Velocidade_Nominal_ECH`** | Velocidade nominal contínua de projeto da Enchedora em garrafas/hora (CPH). | `90000` |
| **`Velocidade_Sprint_CPH`** | Velocidade física absoluta de sobremarcha/sprint em CPH. Deriva automaticamente o `Fator_Sobremarcha`. | `94501` |
| **`Tempo_Rampa_Subida_s`** | Tempo em segundos para a máquina acelerar de 0 a 100% nominal (parâmetro do inversor). | `30.0` |
| **`Tempo_Rampa_Descida_s`** | Tempo em segundos para a máquina desacelerar de 100% a 0 (parâmetro do inversor). | `10.0` |
| **`Fator_Sobremarcha`** | Multiplicador de velocidade quando a linha estiver em sprint (ex: 1.050011 = 94.501 CPH sobre 90.000 nominal). | `1.050011` |
| **`Min_Modulacao`** | Fração mínima da velocidade nominal antes de optar por parar (ex: 0.85 = 85%). | `0.85` |
| **`Banda_Morta_CPH`** | Variação mínima em CPH para enviar novo comando ao motor (evita repique). | `100.0` |

> ℹ️ **Interface com o CLP (Normalização Percentual Automática):**  
> O Controlador V4 realiza todas as decisões fuzzy, rampas cinemáticas temporais e histereses internamente em **CPH físico**. No momento do despacho via OPC UA (`cliente_opc_v4.py`), quando `"unidade_escrita_setpoint": "percentual"`, o comando é normalizado automaticamente:  
> `Setpoint_CLP (%) = (Velocidade_Calculada_CPH / Velocidade_Nominal_ECH) * 100.0`  
> Em cruzeiro nominal (90.000 CPH), o CLP recebe **100.0%**. Em sobremarcha plena (94.501 CPH), o CLP recebe **105.001%** (ou **105.0%** no variant do inversor).

---

### 2.2 Passo 2: Executar o Otimizador V4
Com o `config_colunas.json` preenchido e o CSV na pasta, execute:

```bash
cd Controle_Velocidade_4
python3 otimizador_velocidade_v4.py
```

#### O que o otimizador faz durante a execução:
1. Carrega os dados, detecta o `time_step` do CSV e aplica o pipeline causal V5 (EWMA escalado ao `time_step` + Fast-Path B2/B3, sem olhar amostras futuras) + estimação robusta das capacidades `C_B2` e `C_B3`.
2. **Detecta a topologia da linha:**
   * Ativa ou desativa `TEM_B1` e `TEM_B4` automaticamente conforme presença das colunas no CSV, ajustando o espaço de busca do CMA-ES entre **8, 10 ou 12 parâmetros reais**.
   * O piso seguro e o teto do sprint são mantidos como regras fixas de engenharia via `config_colunas.json`.
3. Executa a calibração matemática via CMA-ES com **balanço de massa dinâmico incremental em malha fechada** (`simulador_v5.py`).
4. **Recompila e salva** os módulos e parâmetros prontos:
   * [`funcao_controle_v4.py`](funcao_controle_v4.py) (Função autônoma do controlador, com `self.tem_b1` e `self.tem_b4` sincronizados)
   * [`parametros_controle_v4.json`](parametros_controle_v4.json) (Parâmetros ótimos com `tem_b1` e `tem_b4`)
   * [`obter_dados_grafana_v4.py`](obter_dados_grafana_v4.py) (Extrator de histórico Grafana com paridade de colunas)
   * [`controlador_velocidade_live_v4.py`](controlador_velocidade_live_v4.py) (Simulador interativo de bancada)
5. **Gera as Imagens e Gráficos de Produção:**
   * Pasta **`graficos_velocidade_otimizada_v4/`**: Imagens `.png` de cada dia com o comparativo `Velocidade Real vs V4 Otimizada`, buffers e motivos.
   * Arquivo **`curva_convergencia_v4.png`**: Gráfico demonstrando a minimização da função custo e convergência do algoritmo.
   * Arquivo **`relatorio_otimizacao_v4_<data>.txt`**: Resumo de garrafas ganhas e paradas evitadas.

---

## 🏭 3. Configuração do CLP / OPC UA (`config_opc_v4.json`)

Para conectar o controlador ao CLP físico da fábrica através do módulo [`cliente_opc_v4.py`](cliente_opc_v4.py), preencha o arquivo [`config_opc_v4.json`](config_opc_v4.json):

```json
{
  "servidor_opc": {
    "url": "opc.tcp://192.168.1.10:4840",
    "usuario": "",
    "senha": "",
    "timeout_s": 5.0,
    "reconectar_delay_s": 3.0,
    "publishing_interval_ms": 500
  },
  "heartbeat": {
    "tag": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.OTIMIZADOR.HEARTBEAT",
    "intervalo_s": 1.0,
    "modo": "pulse_one"
  },
  "maquinas": {
    "tag_velocidade_montante": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.DPL.VELOCIDADE_ATUAL",
    "tag_velocidade_atual": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.ECH.VELOCIDADE_ATUAL",
    "tag_velocidade_jusante": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.PZ.VELOCIDADE_ATUAL",
    "tag_escrita_setpoint": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.ECH.SETPOINT_VELOCIDADE",
    "tag_segue_habilitado": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.GERAL.HABILITADO",
    "velocidade_nominal": 94500.0
  },
  "buffers": {
    "B2": {
      "nome": "B2 - Entrada Imediata",
      "capacidade_area_total_m2": 32.0,
      "setores": [
        {
          "ordem": 1,
          "tag": "ns=2;s=L512_TRP512002.TRP512001.SEGUE.DPL-ECH.106B2",
          "comprimento_m": 2.9,
          "largura_m": 0.4,
          "contato_ativo": false,
          "habilitado": true
        }
      ]
    }
  },
  "controle": {
    "ciclo_controle_s": 10.0,
    "tempo_rampa_subida_s": 30.0,
    "tempo_rampa_descida_s": 10.0,
    "banda_morta_cph": 100.0,
    "alpha_ewma": 0.25,
    "modo_sombra": true,
    "escrever_heartbeat_modo_sombra": false
  }
}
```

#### Pontos Principais do `config_opc_v4.json`:
* **`url`**: Endereço do Servidor OPC UA do CLP ou Gateway industrial.
* **`usuario` e `senha` (Opcional)**: Se o servidor OPC UA exigir autenticação, informe o usuário e senha (ou defina via variáveis de ambiente `OPC_USER` e `OPC_PASSWORD`). Se deixados vazios `""`, a conexão é estabelecida de forma anônima (`None`).
* **`tag_escrita_setpoint`**: Tag do CLP onde o setpoint calculado em CPH será gravado.
* **`tag_segue_habilitado`**: Tag booleana da IHM/CLP que permite ligar/desligar a modulação. Quando `False`, o V4 entra em bypass automaticamente.
* **`heartbeat.modo` (3 Modos Suportados)**:
  * **`pulse_one`** *(Padrão de Fábrica)*: O controlador sempre escreve `1` (ou `True`) e o CLP é quem zera a tag de volta para `0` (handshake ativo).
  * **`toggle`**: O controlador inverte o booleano a cada segundo (`True` ➔ `False` ➔ `True`...), e o CLP detecta bordas de subida/descida.
  * **`counter`**: O controlador incrementa um número de `0` até `32767` (Int16) a cada pulso.
* **`fator_sprint`**: Multiplicador de velocidade em sobremarcha quando a linha estiver livre (ex: `1.03` = 103%).
* **`margem_sprint_b2_liga` e `margem_sprint_b2_desliga`**: Histerese de garrafas no buffer de entrada B2 para ligar (+15%) e desligar (+5%) o sprint com estabilidade.
* **`tempo_minimo_sprint_s`**: Tempo mínimo de permanência em sobremarcha (ex: `60.0`s) para eliminar repicadas mecânicas.
* **`tag_status_maquina`**: Tag do CLP de status operacional da máquina (usada para diagnóstico de parada própria).
* **`tag_trava_entrada` e `trava_entrada_invertida`**: Tag da trava de entrada de garrafas (estrela) monitorada para telemetria e medidor de ganho (`0` = Aberta, `1` = Fechada). Se outra linha usar polaridade invertida (`1` = Aberta), basta definir `"trava_entrada_invertida": true` (ou `TRAVA_ENTRADA_INVERTIDA=true`) que o cliente normaliza na entrada.
* **`habilitar_segue` (Comando Temporizado 15s)**: Permite pulsar ou manter a tag de habilitação no CLP (controlado via variáveis de ambiente `HABILITAR_SEGUE_ATIVAR=1`, `HABILITAR_SEGUE_TEMPO_S=15`, `HABILITAR_SEGUE_MODO=pulso_15s`).
* **`telemetria_influx` e Medidor Contínuo Embarcado (`_medidor`)**: Além da gravação por ciclo em `measurement_destino` (`<unidade>_<linha>_v4`), o container roda o `medidor_ganho_continuo_v4.py`, gravando em `measurement_medidor` (`<measurement_destino>_medidor`) **apenas quando há variação relevante** (`MEDIDOR_DELTA_MIN_GF=1.0`), acima do rastejo (`velocidade_quando_trava_acionada=18000.0`). Os acumuladores são **zerados a cada hora cheia** (com flush automático da hora encerrada para `HH:59:59`, preservando paradas e defesas em andamento na virada da hora), permitindo consultar cada hora separadamente ou somar qualquer janela no filtro do Grafana (`$timeFilter`). Mede o ganho total em garrafas (`ganho_total_garrafas_gf`), o ganho líquido de velocidade vs. nominal (`saldo_ritmo_vs_nominal_gf`), as garrafas salvas por paradas evitadas na zona de parada (`gf_ganhas_paradas_evitadas`, `defesas_sucesso_total`, `incursoes_criticas_total`, `taxa_sobrevivencia_critica_pct`) e as paradas que ainda ocorreram (`eventos_evitaveis`, `paradas_evitaveis_por_hora`, `gf_evitaveis_recuperaveis`). O painel pronto para importação está em `dashboards_grafana/dashboard_segue_v4_ganho_medidor.json` (com carga retroativa opcional via `backfill_medidor_grafana.py`).
* Para ver a tabela completa de todos os parâmetros detalhados, consulte a Seção 3 do [MANUAL_CLIENTE_OPC_V4.md](MANUAL_CLIENTE_OPC_V4.md#3-dicionário-completo-de-parâmetros-config_opc_v4json).

---

## 🐳 4. Como Gerar a Imagem Docker e Rodar com Docker Compose

O diretório já possui o [`Dockerfile`](Dockerfile) autocontido e o arquivo [`docker-compose.yml`](docker-compose.yml) configurado.

### 4.1 Anatomia do `Dockerfile`:
O `Dockerfile` copia todos os módulos necessários diretamente para a imagem, dispensando mapeamento de volumes de código e fixando o Modo Sombra por padrão:
```dockerfile
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MODO_SOMBRA=true

WORKDIR /app

RUN pip install --no-cache-dir asyncua==1.1.5 cryptography

COPY cliente_opc_v4.py /app/cliente_opc_v4.py
COPY gravador_grafana_v4.py /app/gravador_grafana_v4.py
COPY medidor_ganho_continuo_v4.py /app/medidor_ganho_continuo_v4.py
COPY funcao_controle_v4.py /app/funcao_controle_v4.py
COPY gerenciador_buffers.py /app/gerenciador_buffers.py
COPY motivos_modulacao_enum.json /app/motivos_modulacao_enum.json
COPY config_opc_v4.json /app/config_opc_v4.json

CMD ["python", "cliente_opc_v4.py"]
```

---

### 4.2 Gerando a Imagem e Subindo com Docker Compose

Execute diretamente de dentro da pasta `Controle_Velocidade_4`:

```bash
cd Controle_Velocidade_4

# 1. Construir a imagem Docker e iniciar o serviço em segundo plano:
docker compose up -d --build

# 2. Visualizar os logs estruturados e o fluxograma sinótico da linha:
docker logs -f controlador-v4-opc

# 3. Parar o serviço:
docker compose down
```

---

### 4.3 Gerando a Imagem via Docker Build e Exportando (.tar) para Fábrica / Edge

Em ambientes industriais onde o servidor/IPC na fábrica **não possui acesso à internet** para baixar dependências, você pode compilar a imagem na sua máquina e exportar o arquivo `.tar`:

```bash
cd Controle_Velocidade_4

# 1. Gerar a imagem com tag de versão:
docker build -t controlador-v4-opc:latest .

# 2. Exportar (salvar) a imagem em arquivo compactado para levar via pendrive/SCP:
docker save controlador-v4-opc:latest | gzip > controlador-v4-opc.tar.gz

# (Opcional) Sem compactação gzip:
# docker save -o controlador-v4-opc.tar controlador-v4-opc:latest
```

#### No IPC / Servidor da Fábrica (Máquina Destino sem Internet):
```bash
# 1. Carregar a imagem a partir do arquivo exportado:
docker load < controlador-v4-opc.tar.gz

# 2. Iniciar o container usando a imagem carregada:
docker run -d \
  --name controlador-v4-opc \
  --restart always \
  -e MODO_SOMBRA=true \
  --network host \
  controlador-v4-opc:latest

# 3. Acompanhar os logs ao vivo:
docker logs -f controlador-v4-opc
```

> **Como liberar a escrita no CLP no futuro (Modo Ativo):**  
> Altere a variável de ambiente para `MODO_SOMBRA=false` (no `docker-compose.yml` ou no `docker run -e MODO_SOMBRA=false`) e recrie o container. Caso contrário, ele permanecerá protegido em modo sombra (apenas leitura).

## 📊 5. Modos Alternativos: Live Grafana e Simulador de Bancada

### 5.1 Simulador Interativo de Bancada
Permite ao operador digitar valores manuais de buffers e velocidades no terminal para testar as reações do algoritmo e o motivo disparado:
```bash
python3 Controle_Velocidade_4/controlador_velocidade_live_v4.py
```

### 5.2 Controlador Live e Auditoria via Grafana / InfluxDB
Usado para auditoria e simulação em malha aberta a partir dos dados gravados no InfluxDB:
```bash
python3 Controle_Velocidade_4/controlador_velocidade_grafana_v4.py
```

Para auditoria direta de ganho real em garrafas (`v_atual_cph` vs `velocidade_maquina_sem_controle_cph`, filtrando `segue_habilitado == True` e excluindo motivos locais `65` e `99`) cruzada com o medidor de eventos (`_medidor`):
```bash
python3 Controle_Velocidade_4/auditor_ganho_influx_v5.py --horas 24
```

---

## 🏷️ 6. Tabela de Causas-Raiz e Diagnóstico Operacional

O V4 categoriza cada decisão de velocidade em códigos mapeados em [`motivos_modulacao_enum.json`](motivos_modulacao_enum.json):

| ID | Código | Categoria | Descrição Operacional |
| :---: | :--- | :--- | :--- |
| **0** | `NORMAL_FULL` | Operação Normal | Enchedora operando a 100% da velocidade nominal plena. |
| **1** | `SPRINT_SOBREVELOCIDADE` | Oportunidade | Linha com entrada abundante e saída livre. Operação a 101% - 105%. |
| **10** | `FALTA_ENTRADA_B2` | Modulação / Gargalo | Buffer imediato B2 baixo. Modulação suave para evitar parada por falta. |
| **20** | `ACUMULO_SAIDA_B3` | Modulação / Gargalo | Buffer imediato B3 alto. Redução de velocidade para evitar colisão. |
| **25** | `RETOMADA_ACELERANDO_SAIDA` | Retomada | Pasteurizador acelerando. Enchedora retoma velocidade antecipadamente. |
| **26** | `GARGALO_CRITICO_JUSANTE_ESTAGIO2` | Gargalo Crítico | Modulação profunda preventiva (Estágio 2) por gargalo severo no Pasteurizador. |
| **30** | `CONFLITO_ENTRADA_SAIDA` | Conflito | B2 baixo e B3 alto simultaneamente. Prioridade para proteção de saída. |
| **40** | `FEEDFORWARD_ALERTA_B1` | Preditivo Montante | Buffer extremo B1 secando. Redução suave preventiva antes de afetar B2. |
| **50** | `FEEDFORWARD_ALERTA_B4` | Preditivo Jusante | Fim de linha acumulando. Pasteurizador perdendo vazão e limitando enchedora. |
| **60** | `LIMITADOR_RAMPA_MECANICA` | Inércia | Transição suave limitada pela rampa de aceleração/desaceleração. |
| **65** | `ENCHEDORA_LIMITADA_INTERNAMENTE` | Enchedora Local | Linha apta, mas Enchedora com restrição local (IHM/manutenção/processo). |
| **70** | `MAQUINA_ENTRADA_LENTA` | Balanço de Massa | ECI operando abaixo de 85% da capacidade. |
| **80** | `MAQUINA_SAIDA_LENTA` | Balanço de Massa | Pasteurizador operando abaixo de 85% da capacidade (com B3 fora da folga). |
| **90** | `PARADA_SEGURANCA_BUFFER` | Intertravamento | Buffers em níveis críticos simultâneos. |
| **91** | `PARADA_INTERTRAV_ENTRADA_ECI` | Intertravamento | Falta total de embalagens na entrada (B2 <= 10%). |
| **92** | `PARADA_INTERTRAV_SAIDA_PASTEURIZADOR` | Intertravamento | Saída completamente bloqueada (B3 >= 90%). |
| **99** | `PARADA_PROPRIA_ENCHEDORA` | Enchedora Local | Parada local com entrada e saída aptas (B2 > 10% e B3 < 90%). |

---

## 🧪 7. Testes Automatizados e Validação

O projeto possui suítes automatizadas de testes para garantir a robustez antes de qualquer implantação em campo ou container Docker:

### 7.1 Suíte de Testes Unitários de Controle (`teste_unitario_v4.py`)
Valida as regras de negócio, limites mecânicos, rampas de aceleração e a nova topologia modular:
```bash
python3 Controle_Velocidade_4/teste_unitario_v4.py
```
* **Cenários testados:**
  * Rampa de aceleração suave respeitando o Slew Rate em segundos.
  * Respeito estrito aos tetos mecânicos de desaceleração.
  * Intertravamento do modo Sprint e acionamento somente com `V_atual >= 99.5% * V_nom`.
  * Retomada antecipada sincronizada quando a máquina a jusante acelera.
  * **Topologia sem B1 (Linha 512):** Valida que linhas sem B1 destravam o modo Sprint (105% / 94.501 CPH) com B2 abastecido e esteiras livres.
  * **Alternância de Topologia (3 vs 4 Buffers):** Garante compatibilidade bidirecional ao alternar `tem_b1` entre `True` e `False`.

### 7.2 Teste da Evolução V5 (`teste_v5.py`)
Valida o filtro causal, o balanço de massa dinâmico em malha fechada (`C_B2`/`C_B3`) e a auditoria de ganho via InfluxDB:
```bash
python3 Controle_Velocidade_4/teste_v5.py
```

### 7.3 Teste de Sincronização e Integridade de Configurações (`teste_sincronizacao_configs.py`)
Valida a paridade entre os arquivos de configuração do CLP (`config_opc_v4.json`), colunas históricas (`config_colunas.json`) e parâmetros treinados (`parametros_controle_v4.json`):
```bash
python3 Controle_Velocidade_4/teste_sincronizacao_configs.py
```
* **Itens verificados:**
  * Paridade de tags e velocidades nominais entre arquivos.
  * Consistência de limites físicos e rampas mecânicas.
  * Consistência dos flags `tem_b1` e `tem_b4` entre a configuração de buffers e a função de controle.

---

## 🏢 8. Arquitetura Multi-Cervejaria e Multi-Linha

O Controlador V4 suporta múltiplas fábricas e linhas com **isolamento completo de dados e backups persistidos por unidade**.

### 8.1 Estrutura de Perfis (`perfis/<Unidade>/L<Linha>/`)
```text
Controle_Velocidade_4/
├── perfis/
│   ├── Equatorial/
│   │   └── L512/
│   │       ├── entrada/                  # config_colunas.json, config_opc_v4.json, dados_completos_fabrica.csv
│   │       └── saida_otimizada/          # parametros_controle_v4.json, funcao_controle_v4.py, graficos, relatorios
│   └── Jaguariuna/
│       └── L501/
│           ├── entrada/
│           └── saida_otimizada/
```

### 8.2 Padronização das Tabelas no Grafana / InfluxDB
* **Leitura de Dados da Fábrica:** `<unidade>_<linha>` (ex.: `equatorial_512`, `jaguariuna_501`)
* **Telemetria Gravada pelo Segue V4:** `<unidade>_<linha>_v4` (ex.: `equatorial_512_v4`, `jaguariuna_501_v4`)

### 8.3 Utilitário de Gestão de Perfis (`gerenciar_perfis.py`)
```bash
# 1. Listar todas as cervejarias e linhas cadastradas
python3 Controle_Velocidade_4/gerenciar_perfis.py listar

# 2. Ver o perfil ativo no momento
python3 Controle_Velocidade_4/gerenciar_perfis.py status

# 3. Criar uma nova cervejaria e linha
python3 Controle_Velocidade_4/gerenciar_perfis.py criar --unidade Jaguariuna --linha 501

# 4. Ativar uma cervejaria para execução local e Docker
python3 Controle_Velocidade_4/gerenciar_perfis.py ativar --unidade Equatorial --linha 512
```

### 8.4 Calibração com o Otimizador V4
```bash
# Otimiza diretamente a cervejaria e linha informadas
python3 Controle_Velocidade_4/otimizador_velocidade_v4.py --unidade Equatorial --linha 512
```
Ao concluir, o otimizador:
1. Salva todos os parâmetros, relatórios, gráficos e CSV na pasta `perfis/<Unidade>/L<Linha>/saida_otimizada/`.
2. Sincroniza os arquivos ativos na raiz para consumo imediato do container Docker.

### 8.5 Execução no Docker
No `docker-compose.yml`, defina a unidade e linha desejadas via variáveis de ambiente:
```bash
UNIDADE=Equatorial LINHA=512 docker compose up -d
```

---

## 📊 9. Calibrador Sob Demanda do Medidor (`docker-compose.calibrador.yml`)

Para calcular `taxa_risco` e `custo_parada_gf` a partir do histórico `MODO_SOMBRA` gravado no InfluxDB em produção (complementando os valores já calibrados automaticamente pelo `otimizador_velocidade_v4.py` via CSV histórico em `parametros_controle_v4.json` e `config_opc_v4.json`), utilize a stack separada [`docker-compose.calibrador.yml`](docker-compose.calibrador.yml) junto com o script [`calibrar_medidor_v4.py`](calibrar_medidor_v4.py).

### 9.1 Pré-requisito (Imagem Atualizada no Servidor)
Como o `docker-compose.calibrador.yml` não usa volumes relativos (para funcionar direto no editor web do Portainer), a imagem `controlador-v4-opc:latest` no servidor deve conter `/app/calibrar_medidor_v4.py`:
```bash
cd Controle_Velocidade_4
docker build -t controlador-v4-opc:latest .

# Caso o Portainer rode em outro servidor:
docker save controlador-v4-opc:latest | gzip > controlador-v4-opc.tar.gz
# No servidor remoto:
docker load -i controlador-v4-opc.tar.gz
```

### 9.2 Como Executar
* **Via Portainer:** faça o deploy de uma segunda stack com o conteúdo de [`docker-compose.calibrador.yml`](docker-compose.calibrador.yml) e clique em **Start** no container `calibrador-medidor-v4` sempre que quiser recalcular (`restart: "no"` — ele executa e encerra sozinho).
* **Via Terminal (SSH no servidor):**
  ```bash
  cd Controle_Velocidade_4
  docker compose -f docker-compose.calibrador.yml run --rm calibrador-medidor-v4
  ```

### 9.3 Onde Conferir os Resultados
* **Logs do container / Terminal:** exibe `taxa_risco`, `custo_parada_gf`, horas analisadas, incursões críticas, eventos evitáveis e o comparativo com `SEGUE_ON` (quando disponível).
* **InfluxDB:** grava o resumo consolidado na measurement configurada em `MEASUREMENT_DESTINO` (padrão `itapissuma_541_v4_calibracao`).

### 9.4 Variáveis de Ambiente do Calibrador
| Variável | Padrão | Descrição |
| :--- | :--- | :--- |
| `JANELA_DIAS` | `7` | Quantidade de dias recentes consultados em `MEASUREMENT_ORIGEM`. |
| `INFLUX_URL` | `http://10.50.20.50:8086` | URL HTTP do InfluxDB na rede `segue-network`. |
| `INFLUX_DB` | `soda` | Banco/database no InfluxDB. |
| `MEASUREMENT_ORIGEM` | `itapissuma_541_v4_medidor` | Measurement do medidor contínuo lida para o cálculo. |
| `MEASUREMENT_DESTINO` | `itapissuma_541_v4_calibracao` | Measurement onde o resultado da calibração é gravado. |
| `FABRICA` / `LINHA` / `MAQUINA` | `Itapissuma` / `541` / `ECH541001` | Tags de identificação gravadas junto ao ponto no InfluxDB. |


