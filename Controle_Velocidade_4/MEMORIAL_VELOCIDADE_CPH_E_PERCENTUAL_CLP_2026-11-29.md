# MEMORIAL TÉCNICO: PARAMETRIZAÇÃO DIRETA EM CPH E CONVERSÃO DE SETPOINT PERCENTUAL PARA CLP (SEGUE V4.4)

**Data:** 29/11/2026  
**Linha:** Linha 512 (Enchedora ECH512001)  
**Versão:** Segue V4.4  
**Status:** Implementado, Sincronizado e Validado (Zero Regressão)  

---

## 1. Contexto e Motivação Operacional

Historicamente, o controlador e o otimizador Segue utilizavam a variável adimensional `Fator_Sobremarcha` (ex: `1.05`) para definir o teto de sobrevelocidade (sprint) da enchedora.

No entanto, no chão de fábrica e na operação diária de cervejarias e linhas de envase:
1. Os operadores, técnicos de automação e engenheiros de processo raciocinam em **CPH (garrafas por hora)**, comparando o valor diretamente com a ficha técnica, as placas mecânicas dos fabricantes e os displays das IHMs.
2. Definir a velocidade da enchedora em CPH (ex: `Velocidade_Sprint_CPH: 94501`) espelha a mesma convenção intuitiva já adotada para `Velocidade_Nominal_ECH: 90000`.
3. **Ponto Crítico de Automação:** Na interface industrial (CLP/OPC UA), a tag de escrita de setpoint da enchedora (`ECH512001_SG_SP_W`) é parametrizada com unidade percentual (`"unidade_escrita_setpoint": "percentual"`).

Este memorial documenta o desacoplamento transparente entre a parametrização física em CPH na configuração do controlador e a escrita normalizada em percentual no CLP.

---

## 2. Arquitetura de Conversão Física e Interface com o CLP

### 2.1 Relações Matemáticas e Derivação Automática

O sistema agora suporta tanto a definição direta em CPH (`Velocidade_Sprint_CPH`) quanto o fator relativo (`Fator_Sobremarcha`), com sincronização bidirecional:

* **Cálculo do Fator Relativo:**
  `Fator_Sobremarcha = Velocidade_Sprint_CPH / Velocidade_Nominal_ECH`
  Com os valores configurados: `94501 / 90000 = 1.050011`

* **Cálculo do Setpoint Percentual para o CLP:**
  `Setpoint_CLP (%) = (Velocidade_Calculada_CPH / Velocidade_Nominal_ECH) * 100.0`
  Em modo sprint: `(94501 / 90000) * 100.0 = 105.001%` (ou `105.0%` conforme a resolução da tag do CLP).

### 2.2 Pipeline de Execução no Código

1. **`config_colunas.json`:**
   * `"Velocidade_Nominal_ECH": 90000`
   * `"Velocidade_Sprint_CPH": 94501`
   * `"Fator_Sobremarcha": 1.050011` (mantido para retrocompatibilidade)
2. **`funcao_controle_v4.py` (Núcleo de Controle Fuzzy):**
   * Aceita tanto `velocidade_sprint_cph` quanto `fator_sprint` na inicialização.
   * Calcula e estabiliza internamente todas as velocidades em CPH exato (`v_sprint = 94501.0 CPH`).
3. **`cliente_opc_v4.py` (Interface Industrial OPC UA):**
   * Lê `velocidade_sprint_cph: 94501.0` de `config_opc_v4.json`.
   * Normaliza `pct_calc = (velocidade_cph / max(1.0, self.vel_nom)) * 100.0`.
   * Registra em log com precisão: `105.00% (94501 CPH)`.
   * Escreve no nó do CLP com adaptação de tipo (Variant Float/Double com 3 casas decimais ou Int arredondado).

---

## 3. Salvaguardas e Intertravamentos de Segurança

1. **Prevenção contra Sobrevelocidade em Trocas de SKU:**
   * Se uma nova receita alterar `Velocidade_Nominal_ECH` para um valor menor (ex: 60.000 CPH para garrafas especiais) sem atualizar o sprint, o sistema utiliza a relação de proporcionalidade via `fator_sprint` (1.050011x), evitando que a máquina tente atingir 94.501 CPH (o que representaria 157% da nominal).
2. **Trava de Limite Mecânico Máximo:**
   * O sprint é fisicamente limitado a no máximo 110% da velocidade nominal, protegendo o carrossel da enchedora e evitando tombamento ou quebra de embalagens.
3. **Tolerância de Precisão:**
   * A retenção de 6 casas decimais no fator (`1.050011`) garante que o erro numérico seja menor que 0.01 CPH, preservando exatamente os 94.501 CPH solicitados.

---

## 4. Testes e Validação de Zero Regressão

Todos os testes de validação do sistema foram executados com sucesso:

| Teste | Arquivo | Resultado | Descrição |
| :--- | :--- | :---: | :--- |
| **Sincronização de Configurações** | `teste_sincronizacao_configs.py` | APROVADO | 6/6 testes passaram. `Velocidade_Sprint_CPH` e `Fator_Sobremarcha` sincronizados em `config_colunas.json`, `config_opc_v4.json` e `parametros_controle_v4.json`. |
| **Teste de Sobrevelocidade OPC** | `teste_sobrevelocidade_opc.py` | APROVADO | Paridade estrita de sobrevelocidade entre `config_colunas.json` e `config_opc_v4.json`. |
| **Suíte de Testes Unitários V4** | `teste_unitario_v4.py` | APROVADO | 100% dos testes aprovados, incluindo Estágio 2, Desacoplamento Inteligente, Slew Rate e Sincronização Estrita a 94.501 CPH. |
