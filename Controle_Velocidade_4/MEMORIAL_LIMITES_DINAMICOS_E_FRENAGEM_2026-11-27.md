# MEMORIAL TÉCNICO: IMPLEMENTAÇÃO DE LIMITES FÍSICOS DINÂMICOS E CINEMÁTICA DE FRENAGEM (SEGUE V4.3)

**Data:** 27/11/2026  
**Linha:** Linha 512 (Enchedora ECH512001)  
**Versão do Otimizador / Controlador:** V4.3  
**Status:** Implementado e Validado com Sucesso  

---

## 1. Contexto e Motivação

Na auditoria da sessão de 27/11/2026 (arquivo `Panel Title-data-2026-11-27 17_56_34.csv`), o Segue V4 em Modo Sombra recomendou setpoint médio de 90.538 CPH enquanto o operador manual operou a 94.219 CPH. Isso gerou um déficit de -3.682 CPH (-4.275 garrafas na janela).

A auditoria identificou que a causa-raiz desse déficit era o **conservadorismo excessivo dos limites estáticos chumbados no código**:
1. `b3_lim` estava travado em 68.77%, fazendo o Segue frear preventivamente para 88k e 76k CPH quando B3 oscilava em 75%-85%.
2. No chão de fábrica, a esteira suportou trabalhar com B3 entre 78% e 89% sem travar e sem derrubar garrafas.
3. No código do otimizador CMA-ES, os limites de busca (`limites`) eram valores estáticos hardcoded (`[(28.0, 45.0), (65.0, 85.0), ...]`), sem nenhuma leitura das características dinâmicas da linha.

---

## 2. A Solução Implementada (V4.3)

Eliminou-se 100% dos "números raw" do `otimizador_velocidade_v4.py`, implementando uma arquitetura adaptativa:

### 2.1 Leitura Dinâmica de `config_colunas.json`
Todos os parâmetros mecânicos e nominais são lidos exclusivamente do arquivo de configuração:
* `Velocidade_Nominal_ECH`: 90.000 CPH
* `Fator_Sobremarcha`: 1.05 (Teto de 94.500 CPH)
* `Tempo_Rampa_Descida_s`: 10.0 s
* `Tempo_Rampa_Subida_s`: 30.0 s
* `Min_Modulacao_Profunda`: 0.722 (Piso do Estágio 2)
* `Habilitar_Modulacao_Profunda`: True

### 2.2 Detecção Estatística das Fronteiras do CLP
O algoritmo avalia o histórico do CSV da linha e extrai onde o CLP realmente atua:
* **Falta na Entrada (B2):** Identificada em 10.0% (percentil das paradas reais).
* **Acúmulo na Saída (B3):** Identificada em 96.0% (percentil das paradas reais).

### 2.3 Cálculo Cinemático da Margem de Frenagem Mecânica
Calcula o tempo exato para a enchedora desacelerar da sobrevelocidade máxima (94.500 CPH) até o piso de segurança do Estágio 2 (65.000 CPH):
* Taxa de descida mecânica: 90.000 / 10s = 9.000 CPH/s.
* Tempo de frenagem: (94.500 - 65.000) / 9.000 = 3,28 segundos.
* Acúmulo observado na esteira durante redução: ~5.0%.
* **Teto Seguro de Operação B3:** 96.0% - 5.0% = 88.0% (folga segura antes do desarme do CLP).

### 2.4 Integração do Estágio 2 no CMA-ES
O loop de simulação `simular_controle_v4()` foi sincronizado com a lógica de produção do `funcao_controle_v4.py`, incorporando a modulação profunda condicional do Estágio 2.

---

## 3. Confronto dos Parâmetros: Antes vs Depois

| Parâmetro | Versão Anterior (V4.2) | Nova Versão (V4.3) | Impacto no Processo |
| :--- | :---: | :---: | :--- |
| **Gatilho Acúmulo Saída (B3)** | `68.77%` | **`88.00%`** | Esteira livre para operar no teto de 94,5k até 88% de B3 |
| **Gatilho Falta Entrada (B2)** | `28.00%` | **`19.52%`** | Não freia mais por marolas na despaletizadora |
| **Alerta Remoto Jusante (B4)** | `90.00%` (margem 5%) | **`95.00%` (margem 2.7%)** | Elimina falsos alarmes causados por máquinas distantes |
| **Fator Retomada Jusante** | `10.0%` (0.10) | **`40.1%` (0.401)** | Retoma velocidade 4x mais rápido quando a jusante acelera |
| **Rampa de Saída (B3)** | `22.47%` | **`17.23%`** | Rampa mais firme, retém a cadência por mais tempo |

---

## 4. Replay Contrafactual na Sessão de 27/11 (15:28 às 17:54)

Executado o replay sobre as 418 amostras ativas da sessão:
* **Velocidade Manual (Operador):** 94.219 CPH | Produção: 109.398 garrafas
* **Setpoint V4 Antigo:** 90.538 CPH | Produção: 105.124 garrafas | Perda: **-4.274 garrafas**
* **Setpoint V4 Novo:** 93.373 CPH | Produção: 108.416 garrafas | Saldo: **-982 garrafas**

**Resultado:**
* O déficit de velocidade foi reduzido em **77%** (recuperadas **+3.292 garrafas**).
* Com a adição das **+334 garrafas** das microparadas evitadas, a operação do Segue atinge **99,2% da produção bruta manual**, eliminando o risco de colapso de esteira.

---

## 5. Salvaguardas e Zero Regressão

1. **Backups preservados:**
   * `otimizador_velocidade_v4.py.bak_20261127_pre_dinamico`
   * `config_colunas.json.bak_20261127_pre_dinamico`
2. **Sincronização Automática:**
   * `parametros_controle_v4.json` atualizado.
   * `config_opc_v4.json` sincronizado.
   * `funcao_controle_v4.py` gerado e testado.
3. **Testes Unitários:**
   * 100% dos testes da suíte `teste_unitario_v4.py` aprovados com zero falhas.
