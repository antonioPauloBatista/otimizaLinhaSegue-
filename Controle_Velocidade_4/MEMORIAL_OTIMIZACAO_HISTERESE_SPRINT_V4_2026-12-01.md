# MEMORIAL TÉCNICO: OTIMIZAÇÃO DA HISTERESE DE SPRINT VIA CMA-ES E REMOÇÃO DE PISO FIXO (V4.5)

**Data:** 01/12/2026  
**Linha:** Linha 512 (Enchedora ECH512001) — Aplicável universalmente a qualquer perfil V4  
**Versão do Controlador:** Segue V4.5  
**Status:** Implementado e Validado (Zero Regressão)

---

## 1. Contexto e Problema Identificado

Na auditoria do histórico `Panel Title-data-2026-12-01 08_29_34.csv`, observou-se que o controlador V4 permaneceu em velocidade nominal (`90.000 CPH`, motivo `NORMAL_FULL`) durante 47,7 minutos mesmo quando o buffer de entrada `B2` operava em média a `35,7%` — mais de 16 pontos percentuais acima do limiar crítico de falta otimizado pelo CMA-ES (`b2_lim = 19,52%`).

A investigação no código-fonte identificou duas causas acopladas:
1. **Piso fixo hardcoded no controlador:** As regras em `funcao_controle_v4.py` e `templates/funcao_controle_v4.template.py` impunham `max(38.0, b2_lim + margem_sprint_b2_liga)` e `max(28.0, b2_lim + margem_sprint_b2_desliga)`. Com `b2_lim = 19,52%` e `margem_sprint_b2_liga = 12,0%`, o cálculo `31,52%` era forçado para `38,0%`.
2. **Margens fora do CMA-ES:** `margem_sprint_b2_liga` e `margem_sprint_b2_desliga` eram parâmetros manuais em `config_opc_v4.json`, não otimizados pelo `otimizador_velocidade_v4.py`, que ainda simulava apenas uma regra estática sem histerese de desligamento.

---

## 2. Alterações Implementadas

### 2.1. Remoção do Piso Fixo Hardcoded (`funcao_controle_v4.py` e Template)
Os pisos estáticos `38.0` e `28.0` foram substituídos por **travas relativas físicas** ancoradas diretamente no `b2_lim` calibrado pelo CMA-ES:

* `b2_desliga = min(56.0, max(self.b2_lim + 2.0, self.b2_lim + self.margem_sprint_b2_desliga))`
* `b2_liga = min(60.0, max(b2_desliga + 4.0, self.b2_lim + self.margem_sprint_b2_liga))`

**Benefícios:**
* Garante que o desligamento nunca ocorra abaixo de `b2_lim + 2,0%` (proteção contra falta de entrada).
* Garante uma zona morta mínima de `4,0%` entre ligar e desligar (proteção anti-hunting).
* Permite que linhas com `b2_lim` baixo (ex.: `19,52%`) utilizem faixas reais como `31,5%` para ligar e `23,5%` para desligar o Sprint.

### 2.2. Otimização de `margem_sprint_b2_liga` e `margem_sprint_b2_desliga` no CMA-ES
Em `Controle_Velocidade_4/otimizador_velocidade_v4.py`:
* **Novas variáveis no espaço de busca:**
  * `margem_sprint_b2_liga`: faixa de `6,0%` a `25,0%` acima de `b2_lim` (ponto inicial `12,0%`).
  * `margem_sprint_b2_desliga`: faixa de `2,0%` a `12,0%` acima de `b2_lim` (ponto inicial `4,0%`).
* **Simulação fiel com histerese:** `simular_controle_v4` passou a simular a máquina de estados completa do Sprint (ativação por `b2_sprint_on`, retenção até `b2_sprint_off`, corte imediato em `b2_lim`/`b3_lim` e desacoplamento de saída `B3`), aplicando penalidade suave caso a banda morta seja inferior a `4,0%`.
* **Propagação automática:** Os valores ótimos são salvos em `parametros_controle_v4.json`, sincronizados em `config_opc_v4.json`, injetados no template `funcao_controle_v4.template.py` (placeholders `__MARGEM_SPRINT_B2_LIGA__` e `__MARGEM_SPRINT_B2_DESLIGA__`) e exibidos no relatório final.

### 2.3. Herança Segura no Cliente OPC (`cliente_opc_v4.py`)
`ClienteOPCV4` passou a herdar `margem_sprint_b2_liga` e `margem_sprint_b2_desliga` de `parametros_controle_v4.json` como fallback automático caso não estejam explicitamente definidos em `config_opc_v4.json`, preservando 100% de retrocompatibilidade.

---

## 3. Validação e Zero Regressão

* Adicionado o teste `test_histerese_sprint_sem_piso_fixo` em `teste_unitario_v4.py` validando que, com `b2_lim = 19,52%`, `margem_sprint_b2_liga = 12,0` e `margem_sprint_b2_desliga = 4,0`, o Sprint liga em `34%` (abaixo do antigo piso de `38%`), mantém em `25%` (abaixo do antigo piso de `28%`) e desliga em `22%`.
* Todos os testes existentes (`teste_unitario_v4.py`, `teste_sincronizacao_configs.py` e `teste_sobrevelocidade_opc.py`) executados e aprovados sem regressões.

---

## 4. Evoluções Complementares Implementadas na Mesma Data

1. **Prioridade de Entrada e Backup de Perfis (`otimizador_velocidade_v4.py`):**
   * `config_colunas.json` na raiz passou a ter prioridade sobre `perfil_ativo.json` (que permanece apenas como registro/backup de histórico).
   * Ao rodar sem `--unidade` / `--linha`, `config_colunas.json`, `config_opc_v4.json` e `dados_completos_fabrica.csv` da raiz sobrescrevem o backup em `perfis/<Unidade>/L<Linha>/entrada/`, garantindo uso imediato dos dados novos.
   * `measurement_destino` (`<unidade>_<linha>_v4`) e `measurement_medidor` (`<unidade>_<linha>_v4_medidor`) são gravados explicitamente em `config_opc_v4.json`.

2. **Medidor Contínuo Embarcado no Container Docker (`medidor_ganho_continuo_v4.py`):**
   * Integrado ao `cliente_opc_v4.py` e ao `Dockerfile` / `docker-compose.yml` sem dependências pesadas (`pandas`/`numpy`).
   * Escreve em `<measurement_destino>_medidor` apenas quando há variação relevante (`>= MEDIDOR_DELTA_MIN_GF`), mudança de estado, parada evitável ou defesa concluída em zona crítica, usando corte acima do rastejo (`velocidade_quando_trava_acionada=18000.0` CPH / 20% da nominal).
   * Mede sobre referência nominal estável: **ganho total em garrafas** (`ganho_total_garrafas_gf`), **ganho na velocidade e Sprint** (`saldo_ritmo_vs_nominal_gf`, `ganho_sprint_gf`, `minutos_em_sprint`), **redução protetiva** (`gf_modulacao_protecao`, `minutos_modulacao_protecao`), **entradas em zona de parada e paradas evitadas** (`incursoes_criticas_total`, `defesas_sucesso_total`, `taxa_sobrevivencia_critica_pct`, `gf_ganhas_paradas_evitadas`), **paradas que ocorreram incluindo rampa** (`eventos_evitaveis`, `paradas_evitaveis_por_hora`, `gf_evitaveis_recuperaveis`) e **paradas externas/falhas descartadas** (`eventos_descartados_externos`, `tempo_descartado_min`).
   * Script auxiliar de carga retroativa em `backfill_medidor_grafana.py`.

3. **Polaridade Configurável da Trava de Entrada (`trava_entrada_invertida`):**
   * Adicionada a chave `"trava_entrada_invertida": false` em `config_opc_v4.json` (e ENV `TRAVA_ENTRADA_INVERTIDA` no `docker-compose.yml`) para linhas onde o CLP opere invertido (`1 = Aberta`, `0 = Fechada`), normalizando internamente sempre para `0 = Aberta`, `1 = Fechada`.

4. **Dashboards Grafana Prontos para Importação (`dashboards_grafana/`):**
   * `dashboard_segue_v4_operacao.json`: sinóptico horizontal da linha, alertas em vermelho nos pulmões na zona de modulação, motivo ativo via `motivo_id`, status `Segue Ativo`, diagnóstico/ação recomendada e duelo de velocidades.
   * `dashboard_segue_v4_ganho_medidor.json`: ganho real em garrafas (velocidade + paradas evitadas), entradas em zona de parada e paradas evitadas.
   * `dashboard_segue_v4_analise_linha_falhas.json`: pareto e timeline de falhas (`LMS 1024`, `LMS 16`, `LMS 8`, travas e máquinas causadoras).
