# Memorial Técnico de Auditoria, Simulação e Calibração V4 (20/11/2026)

Este documento registra todo o ciclo de engenharia executado no dia **20/11/2026** no projeto **OtimizadorSegue (Linha 512 / Enchedora ECH512001)**. Consolida as análises de dados reais em streaming do Grafana, a unificação do Medidor de Ganho, a auditoria de paradas e estabilidade mecânica, e a simulação matemática contrafactual que calibrou o piso de modulação (`Min_Modulacao`) e a velocidade nominal da enchedora.

---

## 1. Contexto e Problemas Analisados

### 1.1 O Transitório Inicial da Partida ("De onde veio o -18k CPH?")
Na partida matinal do medidor às 09:09:20, a tela de auditoria apresentou um saldo negativo de `-103 gf (-18.465 CPH)` logo após a máquina ser ligada.
* **Causa Raiz Física:** A máquina estava subindo a rampa de aceleração (amostras com 65k e 82k CPH, média de 71.585 CPH nas primeiras 2 amostras ativas), enquanto a referência de comparação estava configurada para 90.050 CPH.
* **Duração da Janela:** Apenas 20 segundos de máquina rodando (2 amostras de 10 segundos).
* **Fórmula e Fator de Escala:** A diferença física real foi de apenas 103 garrafas a menos em 20 segundos:
  `Produção Real = 71.585 CPH * (20s / 3600s) = 398 garrafas`
  `Produção Esperada = 90.050 CPH * (20s / 3600s) = 500 garrafas`
  `Diferença = 398 - 500 = -102,6 garrafas (~103 gf)`
  Quando o medidor extrapola essa diferença de 20 segundos para uma taxa horária cheia (1 hora = 3600s), o valor projetado resulta em `-18.465 CPH`.
* **Confirmação:** Com o avanço das amostras seguintes (amostra 28), a máquina atingiu a velocidade de cruzeiro e a taxa horária de rampa diluiu imediatamente para `-6.331 CPH`.

### 1.2 Unificação da Regra de Sinais do Medidor de Ganho
Identificou-se uma ambiguidade na exibição do terminal quando o Segue estava desligado (`Segue Off`). O medidor utilizava rótulos como `Acima SP V4` com saldo positivo para indicar que a máquina manual estava rodando mais rápido que o setpoint do controlador desligado. Isso gerava confusão para a operação sobre quem estava ganhando.
* **Ajuste Realizado:** O código `medidor_ganho_controle/medir_ganho.py` foi padronizado sob uma **Regra Única Universal**:
  * **Sinal Positivo (+) e Verde:** Sempre indica **vantagem do Segue** (se ligado: gerando garrafas extras; se desligado: `Segue Ganharia`, oportunidade positiva de produção).
  * **Sinal Negativo (-) e Vermelho:** Sempre indica **desvantagem do Segue** (se ligado: Segue perdendo garrafas; se desligado: `Segue Perderia`, indicando que o modo manual está mais rápido naquele momento).

---

## 2. A Realidade das 12 Horas de Linha (Arquivo `Panel Title-data-2026-11-20 20_24_46.csv`)

Foi realizada uma auditoria profunda sobre o dataset completo de 12 horas contínuas (das 08:24 às 20:24, total de 4.320 amostras):

### 2.1 Confronto no Velocímetro de Cruzeiro
* **Modo de Operação:** A linha operou 100% do tempo no modo manual / Segue Off (modo sombra).
* **Velocidade Média Manual:** 92.309 CPH (com mediana cravada em 94.501 CPH).
* **Velocidade Média do Setpoint V4:** 92.138 CPH.
* **Saldo em Velocidade de Cruzeiro (> 75k CPH):** O manual teve uma leve vantagem de 1.488 garrafas em 12 horas (-171 CPH, diferença de apenas -0,19% em mais de 800.000 garrafas produzidas).
* **Causa da Diferença:** O operador manual manteve a máquina forçada em 92k-94k mesmo quando os buffers B2 e B3 entraram em colapso, enquanto o V4 tentou modular preventivamente para 83k CPH.

### 2.2 O Custo Oculto do Modo Manual: Mais de 2 Horas de Paradas!
Ao mesmo tempo em que o operador manteve o velocímetro alto, a falta de modulação preventiva causou um estrago severo no OEE da linha:
* **Total de Paradas Físicas:** 727 eventos de parada total ou rastejo.
* **Tempo Total Parado:** 121,2 minutos (mais de 2 horas de máquina parada em 10,7 horas úteis).
* **Volume Perdido em Paradas:** A 92.000 CPH (~1.533 garrafas por minuto), essas 2 horas representam mais de **180.000 garrafas perdidas no chão**.
* **Causa Raiz de Processo:**
  * O operador rodou a 92,2k CPH durante 30 minutos com o Buffer B2 seco em 19%.
  * O operador rodou a 92,9k CPH durante 25 minutos com o Buffer B3 lotado em 79%.
  * Ao esgotar os pulmões sem reduzir a velocidade, a enchedora sofreu paradas secas repetitivas.

---

## 3. Topologia de Buffers e Papel de B1 e B4

Ficou formalmente documentado o papel de cada buffer no Controlador V4:
* **Buffer B1 (Extremo de Entrada):** Desativado no `config_opc_v4.json`. A Linha 512 possui topologia de 3 buffers, onde a Despaletizadora descarrega diretamente no Buffer B2 da Enchedora. O V4 desativa a regra de B1 automaticamente ao detectar zero setores cadastrados.
* **Buffer B4 (Extremo de Saída - 80,35 m²):** Ativo com a regra Feedforward `FEEDFORWARD_ALERTA_B4`. Se a Empacotadora parar e o B4 encher além de 90%, o V4 prepara a modulação da Enchedora, mas com filtro de desacoplamento: só intervém na enchedora se o Pasteurizador também começar a reter garrafas ou se B3 passar de 75%.

---

## 4. Simulação Matemática Contrafactual e Otimização do Piso (`Min_Modulacao`)

Para eliminar o déficit de velocidade que o V4 apresentava durante modulações leves, executou-se uma simulação contrafactual em grade fina sobre as 12 horas reais de dados.

### 4.1 Salvaguardas Estritas (Dinâmica 100% Preservada)
* Rampas mecânicas de subida (30s) e descida (10s) congeladas e inalteradas.
* Banda morta de 300 CPH inalterada (sem tremor de inversor).
* Filtro EWMA (alpha = 0.65) e mediana mantidos.
* Teto máximo de Sprint preservado em 94.500 CPH.

### 4.2 Resultados Comparativos da Simulação (4.320 Amostras)

Produção Real Manual no Período: 803.086 garrafas (Média: 92.308,7 CPH).

| Cenário | Nominal | Min_Modulacao | V_Ctrl Méd | Produção V4 | Saldo vs Manual | Piso Mínimo | Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **Base Anterior** | 90.000 CPH | 0.85 | 92.076,8 CPH | 801.068 gf | -2.018 gf | 76.500 CPH | Déficit em regime normal |
| **Cenário 1** | 90.000 CPH | 0.87 | 92.173,3 CPH | 801.908 gf | -1.178 gf | 78.300 CPH | Melhoria parcial |
| **Cenário 2** | 90.000 CPH | 0.88 | 92.221,5 CPH | 802.327 gf | -759 gf | 79.200 CPH | Saldo negativo residual |
| **Cenário 3** | 90.000 CPH | 0.90 | 92.316,4 CPH | 803.152 gf | +66 gf | 81.000 CPH | Empate técnico |
| **Cenário 4** | 92.000 CPH | 0.87 | 92.372,5 CPH | 803.641 gf | +555 gf | 80.040 CPH | Saldo positivo seguro |
| **CENÁRIO VENCEDOR** | **92.000 CPH** | **0.88** | **92.421,8 CPH** | **804.069 gf** | **+983 gf** | **80.960 CPH** | **ÓTIMO DE ENGENHARIA** |
| **Cenário 6** | 92.000 CPH | 0.90 | 92.518,6 CPH | 804.912 gf | +1.826 gf | 82.800 CPH | Piso elevado demais |

### 4.3 Por que `Min_Modulacao = 0.88` com Nominal em 92k é o Ponto Ideal?
1. **Reversão do Saldo:** O V4 reverte o déficit de -2.018 garrafas para **+983 garrafas a mais que o modo manual** (+113 CPH acima da linha manual).
2. **Eliminação do "Vale" de 76,5k:** Ao subir o piso para 80.960 CPH, o V4 não despenca desnecessariamente a velocidade em quedas leves de vasilhame.
3. **Margem de Segurança contra Parada Seca:** O piso em 80.960 CPH ainda reduz 12% da vazão nominal da enchedora, permitindo que a mesa de acúmulo B2 se recomponha antes de esvaziar por completo.

---

## 5. Rastreabilidade das Modificações Realizadas

### 5.1 Backups de Segurança Criados
* `Controle_Velocidade_4/config_colunas.json.bak_20261120_210800`
* `Controle_Velocidade_4/config_opc_v4.json.bak_20261120_210800`
* `Controle_Velocidade_4/parametros_controle_v4.json.bak_20261120_210800`

### 5.2 Arquivos Atualizados
1. **`Controle_Velocidade_4/config_colunas.json`:**
   * `"Velocidade_Nominal_ECH": 92000`
   * `"Min_Modulacao": 0.88`
2. **`Controle_Velocidade_4/parametros_controle_v4.json`:**
   * `"fator_reducao": 0.88`
   * `"velocidade_nominal_calculada": 92000`
3. **`Controle_Velocidade_4/config_opc_v4.json`:**
   * `"velocidade_nominal": 92000.0`
4. **`medidor_ganho_controle/medir_ganho.py`:**
   * Padronização dos textos e vereditos de `Segue Ganharia (+)` e `Segue Perderia (-)`.

### 5.3 Testes Automatizados de Validação
* Executado `Controle_Velocidade_4/teste_unitario_v4.py`: **100% APROVADO** (todos os testes de rampa, banda morta, fast-path, histerese de sprint e travas mecânicas passaram com sucesso).
* Validação de sintaxe JSON em todos os arquivos de configuração: **100% ÍNTEGRO**.

---

## 6. Otimização Adaptativa CMA-ES da Modulação Mínima Multi-Linhas

Para atender de forma universal a múltiplas linhas (ex: L512 a 92k CPH, L501 a 60k CPH, L502 a 45k CPH, NS541 a 30k CPH) e diferentes autonomias de esteira, o otimizador nativo CMA-ES em `Controle_Velocidade_4/otimizador_velocidade_v4.py` foi evoluído para pesquisar automaticamente o piso ótimo de modulação (`Min_Modulacao`):

### 6.1 Vetor de Parâmetros e Dimensionalidade
* **Topologia sem B1 (Linha 512):** Vetor expandido de 7 para 8 parâmetros reais:
  `[b2_lim, b3_lim, b4_lim, rampa_b2, rampa_b3, antecip_b4, peso_retomada, min_mod_pct]`
* **Topologia com B1 (Linhas de 4 Buffers):** Vetor expandido de 9 para 10 parâmetros reais:
  `[b1_lim, b2_lim, b3_lim, b4_lim, rampa_b2, rampa_b3, antecip_b1, antecip_b4, peso_retomada, min_mod_pct]`
* **Normalização Dimensional:** `min_mod` é mapeado no CMA-ES em percentual (75% a 90%), mantendo a mesma ordem de grandeza das variáveis de buffer e preservando a convergência da matriz de covariância.

### 6.2 Função Objetivo com Balanço Físico de Risco
A função objetivo pondera o ganho de garrafas contra o risco de colapso do pulmão, normalizada pelo porte da linha (`fator_porte = vel_nominal / 90000.0`):
1. **Termo de Produção:** Maximiza o volume total envasado.
2. **Penalidade de Estresse no Pulmão:** Pondera amostras em que a enchedora opera em velocidade elevada com buffers em zona de atenção (`B2 <= 15%` ou `B3 >= 85%`).
3. **Penalidade de Intertravamento Iminente:** Penaliza severamente velocidades acima de 82% nominal em momentos de colapso (`B2 <= 10%` ou `B3 >= 90%`), prevenindo paradas do CLP.
4. **Restrições de Autonomia:** Mantém `b2_lim` em faixa segura (`28% a 45%`) para garantir autonomia mecânica de pelo menos 15 a 20 segundos antes do desarme de emergência.

### 6.3 Resultados da Convergência (Linha 512)
* **Gerações:** 120 gerações completadas, reduzindo sigma de 1.8000 para 0.0258.
* **Piso Ótimo Encontrado:** `Min_Modulacao = 0.900` (90.0% nominal = 82.800 CPH).
* **Gatilho de Entrada (B2):** `< 30.0%` com rampa de `21.2%`.
* **Gatilho de Saída (B3):** `> 74.3%` com rampa de `16.6%`.
* **Feedforward B4:** `> 90.0%` com margem de `7.7%`.
* **Sincronização Automática:** Valores persistidos em `config_colunas.json`, `parametros_controle_v4.json`, `funcao_controle_v4.py` e controladores live.
* **Validação Unitária:** Todos os testes em `teste_unitario_v4.py` executados com **100% de sucesso**.
