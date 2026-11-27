#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
OTIMIZADOR DE VELOCIDADE E CONTROLADOR FUZZY V4 (TAKAGI-SUGENO FEEDFORWARD)
=============================================================================
Inovações V4:
1. Pipeline 100% em Dados: Filtro Mediano + EWMA nos Buffers (elimina ruídos e comutação fora de ordem).
2. Balanço de Massa Feedforward: Velocidades das máquinas a montante e a jusante integradas.
3. Tendência de Aceleração em Retomada: Acelera a enchedora antecipadamente se a máquina posterior está destravando.
4. Proteção Mecânica Ativa: Slew-Rate Limiter (taxa máxima de rampa por ciclo) evitando trancos, socos e espumamento.
5. Modo Sprint / Sobrevelocidade Condicionada: Aceleração controlada (101% a 105%) quando a linha está desimpedida.
6. Diagnóstico de Causa-Raiz (Enum JSON): Identifica e exporta o motivo numérico exato de cada modulação/parada.
7. Gráficos Diários Completos (Padrão V3 com faixas coloridas e resampling 15min) para todos os dias do histórico.
"""

import os
import sys
import json
import glob
import shutil
import datetime as dt
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

# =====================================================================
# 1. CARREGAMENTO DE CONFIGURAÇÕES E DADOS
# =====================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in locals() else os.getcwd()
ARQUIVO_CSV = os.path.join(BASE_DIR, "dados_completos_fabrica.csv")
ARQUIVO_CONFIG = os.path.join(BASE_DIR, "config_colunas.json")
ARQUIVO_MOTIVOS = os.path.join(BASE_DIR, "motivos_modulacao_enum.json")

MIN_MODULACAO = 0.75
OTIMIZAR_MIN_MODULACAO = True
MIN_MOD_BUSCA_MIN = 0.75
MIN_MOD_BUSCA_MAX = 0.90
MAX_MODULACAO = 1.00
VELOCIDADE_NOMINAL_ECH = 90000.0
LIMIAR_VELOCIDADE_MANUTENCAO = 30000.0
MAX_RAMPA_CPH_PASSO = 1000.0   # CPH por ciclo (ex: 30s) legado
TEMPO_RAMPA_SUBIDA_S = 10.0    # Segundos para ir de 0 a 100% nominal (ex: 10s)
TEMPO_RAMPA_DESCIDA_S = 8.0    # Segundos para ir de 100% nominal a 0 (ex: 8s)
PCT_RAMPA_SUBIDA = 0.017       # Legado
PCT_RAMPA_DESCIDA = 0.042      # Legado
FATOR_SOBREMARCHA = 1.05
ALPHA_FILTRO_BUFFER = 0.65
JANELA_MEDIANA = 3
FILTRO_MINUTOS_PARADA_LONGA = 10
BANDA_MORTA_CPH = 300.0

COL_B1_DPL_UIP = ""
COL_B2_UIP_ECH = "accumulation_percentage_dpl_to_ech_null"
COL_B3_ECH_PZ  = "accumulation_percentage_ech_to_pz_null"
COL_B4_PZ_EPC  = "accumulation_percentage_pz_to_epc_null"

COL_V_MONTANTE = ""
COL_V_ENTRADA  = "speed_actual_cph_null_first_upstream_machine_1"
COL_V_ECH      = "speed_actual_cph_null_filler_1"
COL_V_SAIDA    = "speed_actual_cph_null_pasteurizer"
COL_V_JUSANTE  = "speed_actual_cph_null_first_downstream_machine_1"

# Limpeza de relatórios antigos na pasta
for f_antigo in glob.glob(os.path.join(BASE_DIR, "relatorio_otimizacao_v4_*.txt")):
    try: os.remove(f_antigo)
    except Exception: pass

pasta_graficos = os.path.join(BASE_DIR, "graficos_velocidade_otimizada_v4")
if os.path.exists(pasta_graficos):
    try: shutil.rmtree(pasta_graficos)
    except Exception: pass

if os.path.exists(ARQUIVO_CONFIG):
    try:
        with open(ARQUIVO_CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            csv_nome = cfg.get("Arquivo_Dados", "")
            if csv_nome:
                if os.path.isabs(csv_nome):
                    ARQUIVO_CSV = csv_nome
                elif os.path.exists(os.path.join(BASE_DIR, csv_nome)):
                    ARQUIVO_CSV = os.path.join(BASE_DIR, csv_nome)
                else:
                    ARQUIVO_CSV = csv_nome
            COL_B1_DPL_UIP = cfg.get("Col_Buffer_Antes_Entrada", COL_B1_DPL_UIP)
            COL_B2_UIP_ECH = cfg.get("Col_Buffer_Entrada", COL_B2_UIP_ECH)
            COL_B3_ECH_PZ  = cfg.get("Col_Buffer_Saida", COL_B3_ECH_PZ)
            COL_B4_PZ_EPC  = cfg.get("Col_Buffer_Pos_Saida", COL_B4_PZ_EPC)
            
            COL_V_MONTANTE = cfg.get("COL_V_Antes_Entrada", COL_V_MONTANTE)
            COL_V_ENTRADA  = cfg.get("COL_V_Entrada", COL_V_ENTRADA)
            COL_V_ECH      = cfg.get("COL_V_ECH", COL_V_ECH)
            COL_V_SAIDA    = cfg.get("COL_V_Saida", COL_V_SAIDA)
            COL_V_JUSANTE  = cfg.get("COL_V_Entrada_Pos_Saida", COL_V_JUSANTE)
            
            MIN_MODULACAO = float(cfg.get("Min_Modulacao", MIN_MODULACAO))
            MIN_MOD_BUSCA_MIN = float(cfg.get("Min_Modulacao_Min", 0.75))
            MIN_MOD_BUSCA_MAX = float(cfg.get("Min_Modulacao_Max", 0.90))
            OTIMIZAR_MIN_MODULACAO = True
            MAX_MODULACAO = float(cfg.get("Max_Modulacao", MAX_MODULACAO))
            FATOR_SOBREMARCHA = float(cfg.get("Fator_Sobremarcha", FATOR_SOBREMARCHA))
            MAX_RAMPA_CPH_PASSO = float(cfg.get("Max_Rampa_CPH_Passo", MAX_RAMPA_CPH_PASSO))
            PCT_RAMPA_SUBIDA = float(cfg.get("Pct_Rampa_Subida_Passo", PCT_RAMPA_SUBIDA))
            PCT_RAMPA_DESCIDA = float(cfg.get("Pct_Rampa_Descida_Passo", PCT_RAMPA_DESCIDA))
            ALPHA_FILTRO_BUFFER = float(cfg.get("Alpha_Filtro_Buffer", ALPHA_FILTRO_BUFFER))
            JANELA_MEDIANA = int(cfg.get("Janela_Mediana_Buffer", JANELA_MEDIANA))
            FILTRO_MINUTOS_PARADA_LONGA = int(cfg.get("Filtro_Minutos_Parada_Longa", FILTRO_MINUTOS_PARADA_LONGA))
            
            val_nom = cfg.get("Velocidade_Nominal_ECH", None)
            if val_nom is not None: VELOCIDADE_NOMINAL_ECH = float(val_nom)
            
            val_manut = cfg.get("Limiar_Velocidade_Manutencao", None)
            if val_manut is not None: LIMIAR_VELOCIDADE_MANUTENCAO = float(val_manut)

            if "Tempo_Rampa_Subida_s" in cfg or "tempo_rampa_subida_s" in cfg:
                TEMPO_RAMPA_SUBIDA_S = float(cfg.get("Tempo_Rampa_Subida_s", cfg.get("tempo_rampa_subida_s", TEMPO_RAMPA_SUBIDA_S)))
            if "Tempo_Rampa_Descida_s" in cfg or "tempo_rampa_descida_s" in cfg:
                TEMPO_RAMPA_DESCIDA_S = float(cfg.get("Tempo_Rampa_Descida_s", cfg.get("tempo_rampa_descida_s", TEMPO_RAMPA_DESCIDA_S)))
            if "Banda_Morta_CPH" in cfg or "banda_morta_cph" in cfg:
                BANDA_MORTA_CPH = float(cfg.get("Banda_Morta_CPH", cfg.get("banda_morta_cph", BANDA_MORTA_CPH)))
    except Exception as e:
        print(f"⚠️ Aviso ao carregar '{ARQUIVO_CONFIG}': {e}. Usando padrões.")

# Base de cálculo física das rampas: Velocidade Máxima Nominal (VELOCIDADE_NOMINAL_ECH).
# Diretriz de processo e automação: NUNCA se utiliza a velocidade de sobremarcha/sprint como base da rampa.
if 'cfg' in locals() and ("Tempo_Rampa_Subida_s" in cfg or "tempo_rampa_subida_s" in cfg):
    TAXA_SUBIDA_CPH_S = VELOCIDADE_NOMINAL_ECH / max(0.1, TEMPO_RAMPA_SUBIDA_S)
    MAX_RAMPA_SUBIDA = TAXA_SUBIDA_CPH_S * 30.0
    PCT_RAMPA_SUBIDA = MAX_RAMPA_SUBIDA / VELOCIDADE_NOMINAL_ECH
else:
    MAX_RAMPA_SUBIDA = float(cfg.get("Max_Rampa_Subida_CPH_Passo", VELOCIDADE_NOMINAL_ECH * PCT_RAMPA_SUBIDA)) if 'cfg' in locals() else VELOCIDADE_NOMINAL_ECH * PCT_RAMPA_SUBIDA
    TAXA_SUBIDA_CPH_S = MAX_RAMPA_SUBIDA / 30.0
    TEMPO_RAMPA_SUBIDA_S = round(VELOCIDADE_NOMINAL_ECH / max(0.1, TAXA_SUBIDA_CPH_S), 1)

if 'cfg' in locals() and ("Tempo_Rampa_Descida_s" in cfg or "tempo_rampa_descida_s" in cfg):
    TAXA_DESCIDA_CPH_S = VELOCIDADE_NOMINAL_ECH / max(0.1, TEMPO_RAMPA_DESCIDA_S)
    MAX_RAMPA_DESCIDA = TAXA_DESCIDA_CPH_S * 30.0
    PCT_RAMPA_DESCIDA = MAX_RAMPA_DESCIDA / VELOCIDADE_NOMINAL_ECH
else:
    MAX_RAMPA_DESCIDA = float(cfg.get("Max_Rampa_Descida_CPH_Passo", VELOCIDADE_NOMINAL_ECH * PCT_RAMPA_DESCIDA)) if 'cfg' in locals() else VELOCIDADE_NOMINAL_ECH * PCT_RAMPA_DESCIDA
    TAXA_DESCIDA_CPH_S = MAX_RAMPA_DESCIDA / 30.0
    TEMPO_RAMPA_DESCIDA_S = round(VELOCIDADE_NOMINAL_ECH / max(0.1, TAXA_DESCIDA_CPH_S), 1)

if not os.path.exists(ARQUIVO_CSV):
    print(f"❌ Arquivo '{ARQUIVO_CSV}' não encontrado!")
    sys.exit(1)

df = pd.read_csv(ARQUIVO_CSV)
df["Timestamp"] = pd.to_datetime(df["Timestamp"])
df.sort_values("Timestamp", inplace=True)
df.ffill(inplace=True)
df.fillna(0.0, inplace=True)

# Função para resolver e somar colunas de máquinas em paralelo
def extrair_coluna_ou_soma(df, col_str, opcional=False):
    if not col_str or str(col_str).strip().lower() in ["null", "none", ""]:
        return np.zeros(len(df)) if not opcional else None
    cols = [c.strip() for c in str(col_str).split(',')]
    cols_validas = [c for c in cols if c in df.columns]
    if not cols_validas:
        if opcional: return None
        raise ValueError(f"Coluna(s) '{col_str}' não encontrada(s) no CSV.")
    soma = np.zeros(len(df))
    for c in cols_validas:
        soma += df[c].fillna(0.0).values
    return soma

v_ech_real_hist = extrair_coluna_ou_soma(df, COL_V_ECH)
v_in_real_hist  = extrair_coluna_ou_soma(df, COL_V_ENTRADA, opcional=True)
if v_in_real_hist is None: v_in_real_hist = v_ech_real_hist.copy()

v_out_real_hist = extrair_coluna_ou_soma(df, COL_V_SAIDA, opcional=True)
if v_out_real_hist is None: v_out_real_hist = v_ech_real_hist.copy()

v_up_real_hist   = extrair_coluna_ou_soma(df, COL_V_MONTANTE, opcional=True)
v_down_real_hist = extrair_coluna_ou_soma(df, COL_V_JUSANTE, opcional=True)

# Níveis brutos dos buffers
def extrair_buffer(col_nome, default_val=50.0):
    if col_nome and col_nome in df.columns:
        return df[col_nome].fillna(default_val).values
    return np.full(len(df), default_val)

TEM_B1 = bool(COL_B1_DPL_UIP and COL_B1_DPL_UIP in df.columns)
if TEM_B1:
    print(f"✓ Buffer B1 localizado: '{COL_B1_DPL_UIP}' (Modo 4 Buffers ativo)")
    b1_raw = extrair_buffer(COL_B1_DPL_UIP, 50.0)
else:
    print("ℹ️ Linha sem Buffer B1 (Layout de 3 Buffers: B2, B3, B4). Desativando B1 da Lógica Fuzzy e da Otimização.")
    b1_raw = np.full(len(df), 100.0)

b2_raw = extrair_buffer(COL_B2_UIP_ECH, 50.0)
b3_raw = extrair_buffer(COL_B3_ECH_PZ, 50.0)
b4_raw = extrair_buffer(COL_B4_PZ_EPC, 50.0)

# =====================================================================
# 2. PIPELINE DE DADOS 100% SOFTWARE (FILTRAGEM DE SENSORES DESORDENADOS)
# =====================================================================
def filtrar_buffer_data_driven(b_arr, janela_med=3, alpha_ewma=0.65):
    n = len(b_arr)
    # Etapa 1: Mediana com reflexão nas bordas
    b_med = np.copy(b_arr)
    metade = janela_med // 2
    for i in range(n):
        i_min = max(0, i - metade)
        i_max = min(n, i + metade + 1)
        b_med[i] = np.median(b_arr[i_min:i_max])
    
    # Etapa 2: EWMA
    b_filtrado = np.empty(n, dtype=float)
    b_filtrado[0] = b_med[0]
    for i in range(1, n):
        b_filtrado[i] = alpha_ewma * b_med[i] + (1.0 - alpha_ewma) * b_filtrado[i - 1]
    
    return np.clip(b_filtrado, 0.0, 100.0)

print("🔍 Aplicando pipeline de dados nos buffers (Mediana + EWMA)...")
b1_hist = filtrar_buffer_data_driven(b1_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
b2_hist = filtrar_buffer_data_driven(b2_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
b3_hist = filtrar_buffer_data_driven(b3_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
b4_hist = filtrar_buffer_data_driven(b4_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)

time_step = int((df["Timestamp"].iloc[1] - df["Timestamp"].iloc[0]).total_seconds())
if time_step <= 0: time_step = 30

# Tendência de velocidade da máquina a jusante (Pasteurizador / Saída)
diff_vout = np.zeros(len(df))
diff_vout[1:] = (v_out_real_hist[1:] - v_out_real_hist[:-1]) / float(time_step)
trend_vout_hist = np.empty(len(df))
trend_vout_hist[0] = diff_vout[0]
for i in range(1, len(df)):
    trend_vout_hist[i] = 0.5 * diff_vout[i] + 0.5 * trend_vout_hist[i - 1]

# Identificar paradas externas longas inegociáveis ou paradas informadas por status
COL_STATUS_MAQUINA = cfg.get("Col_Status_Maquina", "") if 'cfg' in locals() else ""
status_maquina_arr = extrair_coluna_ou_soma(df, COL_STATUS_MAQUINA, opcional=True) if COL_STATUS_MAQUINA else None

limite_amostras_parada = int((FILTRO_MINUTOS_PARADA_LONGA * 60) / time_step)
is_zero = (v_ech_real_hist == 0.0)
mascara_parada_longa = np.zeros(len(df), dtype=bool)
contador_parada = 0
inicio_parada = -1

for i in range(len(df)):
    if is_zero[i]:
        if contador_parada == 0: inicio_parada = i
        contador_parada += 1
    else:
        if contador_parada > limite_amostras_parada:
            mascara_parada_longa[inicio_parada:i] = True
        contador_parada = 0
if contador_parada > limite_amostras_parada:
    mascara_parada_longa[inicio_parada:] = True

# Se a coluna de status da máquina estiver presente, qualquer parada local da enchedora também é marcada
if status_maquina_arr is not None:
    parada_por_status = (status_maquina_arr <= 0) & is_zero
    mascara_parada_longa |= parada_por_status
    print(f"➔ Status da máquina ativo: {np.sum(parada_por_status)} amostras identificadas como parada própria da enchedora.")

# =====================================================================
# 3. MOTOR FUZZY V4 (TAKAGI-SUGENO COM TENDÊNCIA E SOBREVELOCIDADE)
# =====================================================================
def vec_trapezoidal(x_arr, a, b, c, d):
    res = np.zeros_like(x_arr, dtype=float)
    m1 = (x_arr > a) & (x_arr <= b)
    if b > a: res[m1] = (x_arr[m1] - a) / (b - a)
    else: res[m1] = 1.0
    m2 = (x_arr > b) & (x_arr <= c)
    res[m2] = 1.0
    m3 = (x_arr > c) & (x_arr < d)
    if d > c: res[m3] = (d - x_arr[m3]) / (d - c)
    else: res[m3] = 1.0
    return res

def simular_controle_v4(x_params, override_vel_nominal=None):
    if TEM_B1:
        # Modo Com B1 (9 parâmetros fixos ou 10 com busca de min_mod)
        b1_lim = np.clip(x_params[0], 10.0, 30.0)
        b2_lim = np.clip(x_params[1], 28.0, 45.0)
        b3_lim = np.clip(x_params[2], 65.0, 85.0)
        b4_lim = np.clip(x_params[3], 75.0, 90.0)
        rampa_b2 = np.clip(x_params[4], 15.0, 30.0)
        rampa_b3 = np.clip(x_params[5], 10.0, 30.0)
        antecip_b1 = np.clip(x_params[6], 5.0, 30.0)
        antecip_b4 = np.clip(x_params[7], 5.0, 30.0)
        peso_retomada = np.clip(x_params[8], 0.10, 0.60)
        if OTIMIZAR_MIN_MODULACAO:
            min_mod = float(np.clip(x_params[9] / 100.0, MIN_MOD_BUSCA_MIN, MIN_MOD_BUSCA_MAX))
        else:
            min_mod = MIN_MODULACAO
        fator_sprint = float(FATOR_SOBREMARCHA)
    else:
        # Modo Sem B1 (7 parâmetros fixos ou 8 com busca de min_mod)
        b1_lim = 0.0
        antecip_b1 = 0.0
        b2_lim = np.clip(x_params[0], 28.0, 45.0)
        b3_lim = np.clip(x_params[1], 65.0, 85.0)
        b4_lim = np.clip(x_params[2], 75.0, 90.0)
        rampa_b2 = np.clip(x_params[3], 15.0, 30.0)
        rampa_b3 = np.clip(x_params[4], 10.0, 30.0)
        antecip_b4 = np.clip(x_params[5], 5.0, 30.0)
        peso_retomada = np.clip(x_params[6], 0.10, 0.60)
        if OTIMIZAR_MIN_MODULACAO:
            min_mod = float(np.clip(x_params[7] / 100.0, MIN_MOD_BUSCA_MIN, MIN_MOD_BUSCA_MAX))
        else:
            min_mod = MIN_MODULACAO
        fator_sprint = float(FATOR_SOBREMARCHA)

    vel_nominal = override_vel_nominal if override_vel_nominal is not None else VELOCIDADE_NOMINAL_ECH
    v_nominal = vel_nominal * MAX_MODULACAO
    v_sprint  = vel_nominal * fator_sprint
    v_reduz   = vel_nominal * min_mod

    # 1. Pertinências dos Buffers Filtrados
    b2_baixo  = vec_trapezoidal(b2_hist, -1, 0, b2_lim - rampa_b2, b2_lim)
    b2_normal = vec_trapezoidal(b2_hist, b2_lim - rampa_b2, b2_lim, 100, 101)
    b3_normal = vec_trapezoidal(b3_hist, -1, 0, b3_lim, b3_lim + rampa_b3)
    b3_alto   = vec_trapezoidal(b3_hist, b3_lim, b3_lim + rampa_b3, 100, 101)

    # 2. Feedforward Extremo
    if TEM_B1:
        # Se tem B1, acopla com déficit de alimentação a montante (simétrico a B4)
        deficit_alimentacao_entrada = np.where(v_in_real_hist < vel_nominal, np.clip((vel_nominal - v_in_real_hist) / (0.25 * vel_nominal), 0.0, 1.0), 0.0)
        b1_alerta_puro = vec_trapezoidal(b1_hist, -1, 0, b1_lim, b1_lim + antecip_b1)
        w_ff_b1 = np.where(b2_hist > b2_lim, b1_alerta_puro * deficit_alimentacao_entrada, b1_alerta_puro)
    else:
        w_ff_b1 = np.zeros_like(b2_hist)

    b4_alerta = vec_trapezoidal(b4_hist, b4_lim - antecip_b4, b4_lim, 100, 101)

    # 3. Balanço de Massa e Tendência de Aceleração da Máquina da Frente
    deficit_escoamento_saida = np.where(v_out_real_hist < vel_nominal, np.clip((vel_nominal - v_out_real_hist) / (0.25 * vel_nominal), 0.0, 1.0), 0.0)
    mu_acelerando_jusante = np.clip((trend_vout_hist - 20.0) / 100.0, 0.0, 1.0)
    
    urgencia_b3 = np.maximum(deficit_escoamento_saida, np.clip((b3_hist - 75.0) / 10.0, 0.0, 1.0))
    w_saida_cheia = np.where(
        b3_hist >= 80.0,
        b3_alto,
        b3_alto * urgencia_b3 * (1.0 - peso_retomada * mu_acelerando_jusante)
    )
    w_retomada_sinc = np.where(
        b3_hist >= 80.0,
        0.0,
        b3_alto * (peso_retomada * mu_acelerando_jusante)
    )

    # Feedforward B4 acoplado ao escoamento do Pasteurizador
    w_ff_b4 = np.where(b3_hist < 75.0, b4_alerta * deficit_escoamento_saida, b4_alerta)

    # 4. Condição de Sprint / Sobrevelocidade (desacoplada de v_in com Trava de Velocidade da Enchedora)
    b2_sprint_on = np.clip(b2_lim + 15.0, 38.0, 60.0)
    cond_sprint_buffers = (b2_hist >= b2_sprint_on) & (b3_hist <= (b3_lim - 5.0))
    trava_sprint_enchedora = (v_ech_real_hist >= 0.98 * vel_nominal)
    cond_sprint_maquinas = (v_out_real_hist >= 0.85 * vel_nominal) & trava_sprint_enchedora
    w_sprint = np.where(cond_sprint_buffers & cond_sprint_maquinas, 1.0, 0.0)

    w_entrada_vazia = b2_baixo
    w_normal = np.minimum(b2_normal, b3_normal) * (1.0 - w_sprint)

    num = (w_entrada_vazia * v_reduz) + \
          (w_saida_cheia * v_reduz) + \
          (w_retomada_sinc * v_nominal) + \
          (w_ff_b4 * v_reduz) + \
          (w_normal * v_nominal) + \
          (w_sprint * v_sprint)
    
    den = w_entrada_vazia + w_saida_cheia + w_retomada_sinc + w_ff_b4 + w_normal + w_sprint

    if TEM_B1:
        num += (w_ff_b1 * v_reduz)
        den += w_ff_b1

    den_safe = np.where(den == 0, 1.0, den)
    v_sug_bruta = np.where(den == 0, v_nominal, num / den_safe)
    v_sug_bruta = np.clip(v_sug_bruta, v_reduz, v_sprint)

    # 5. Slew-Rate Limiter (Proteção Mecânica na saída)
    n_pts = len(v_sug_bruta)
    v_otimizada = np.empty(n_pts, dtype=float)
    
    v_atual = v_nominal
    for i in range(n_pts):
        if mascara_parada_longa[i]:
            v_atual = 0.0
        else:
            alvo = v_sug_bruta[i]
            if v_atual == 0.0:
                v_atual = min(alvo, v_reduz)
            else:
                delta = alvo - v_atual
                if delta > 0:
                    v_atual += min(delta, MAX_RAMPA_SUBIDA)
                elif delta < 0:
                    v_atual -= min(abs(delta), MAX_RAMPA_DESCIDA)
                else:
                    v_atual = alvo
        v_otimizada[i] = v_atual

    # Métricas de Função Objetivo
    fator_porte = vel_nominal / 90000.0
    producao = np.sum(v_otimizada) / 3600.0 * time_step
    paradas_soco = np.sum((v_otimizada > (vel_nominal * min_mod + 500.0)) & ((b2_hist <= 10.0) | (b3_hist >= 90.0)))
    penalidade_acel = np.sum((np.diff(v_otimizada) / 1000.0) ** 2) * (fator_porte ** 0.5)

    # Risco de estresse no buffer: operar em alta modulação quando o buffer está em nível de perigo
    # Penaliza modulação excessivamente agressiva em linhas com buffers curtos ou paradas longas
    stress_critico = np.maximum(0.0, (v_otimizada - 0.75 * vel_nominal) / (0.25 * vel_nominal))
    penalidade_stress_buffer = np.sum(((b2_hist <= 15.0) | (b3_hist >= 85.0)) * stress_critico) * 200.0 * fator_porte

    # Risco iminente de intertravamento físico do CLP (buffer <= 10% ou >= 90% rodando acima de 82% nominal)
    amostras_intertrav_iminente = np.sum(((b2_hist <= 10.0) | (b3_hist >= 90.0)) & (v_otimizada > 0.82 * vel_nominal))
    penalidade_intertrav = amostras_intertrav_iminente * 1200.0 * fator_porte

    if TEM_B1:
        # Parâmetros Reais (9 padrão ou 10 com busca de min_mod)
        limites = [
            (10.0, 30.0), (28.0, 45.0), (65.0, 85.0), (75.0, 90.0),
            (15.0, 30.0), (10.0, 30.0), (5.0, 30.0), (5.0, 30.0),
            (0.10, 0.60)
        ]
        if OTIMIZAR_MIN_MODULACAO:
            limites.append((MIN_MOD_BUSCA_MIN * 100.0, MIN_MOD_BUSCA_MAX * 100.0))
    else:
        # Parâmetros Reais (7 padrão ou 8 com busca de min_mod)
        limites = [
            (28.0, 45.0), (65.0, 85.0), (75.0, 90.0),
            (15.0, 30.0), (10.0, 30.0), (5.0, 30.0),
            (0.10, 0.60)
        ]
        if OTIMIZAR_MIN_MODULACAO:
            limites.append((MIN_MOD_BUSCA_MIN * 100.0, MIN_MOD_BUSCA_MAX * 100.0))

    penalidade_bounds = 0.0
    for i, val in enumerate(x_params):
        inf, sup = limites[i]
        escala = max(1e-4, sup - inf)
        peso_param = 100000.0 / (escala ** 2)
        if val < inf: penalidade_bounds += ((inf - val) ** 2) * peso_param
        if val > sup: penalidade_bounds += ((val - sup) ** 2) * peso_param

    score = producao - (paradas_soco * 2500.0 * fator_porte) - (penalidade_acel * 15.0) - penalidade_stress_buffer - penalidade_intertrav - (penalidade_bounds * fator_porte)
    return score, producao, v_otimizada, v_sug_bruta

# Função wrapper para o CMA-ES
def obj_cma(params):
    score, prod, v_otim, _ = simular_controle_v4(params)
    return score

# =====================================================================
# 4. ALGORITMO DE OTIMIZAÇÃO CMA-ES
# =====================================================================
def cma_es(func, x0, sigma0=1.5, max_iter=150, seed=42):
    rng = np.random.default_rng(seed)
    n = len(x0)
    lam = 4 + int(np.floor(3 * np.log(n)))
    mu = lam // 2

    weights_raw = np.log(mu + 0.5) - np.log(np.arange(1, mu + 1))
    weights = weights_raw / weights_raw.sum()
    mueff = 1.0 / (weights ** 2).sum()

    cc = (4 + mueff / n) / (n + 4 + 2 * mueff / n)
    cs = (mueff + 2) / (n + mueff + 5)
    c1 = 2.0 / ((n + 1.3) ** 2 + mueff)
    cmu = min(1 - c1, 2 * (mueff - 2 + 1 / mueff) / ((n + 2) ** 2 + mueff))
    damps = 1 + 2 * max(0, np.sqrt((mueff - 1) / (n + 1)) - 1) + cs
    chiN = n ** 0.5 * (1 - 1 / (4 * n) + 1 / (21 * n ** 2))

    xmean = x0.copy().astype(float)
    sigma = float(sigma0)
    pc = np.zeros(n)
    ps = np.zeros(n)
    B = np.eye(n)
    D = np.ones(n)
    C = np.eye(n)
    invsqrtC = np.eye(n)
    eigeneval = 0

    melhor_score = -np.inf
    melhor_x = xmean.copy()
    historico_scores = []

    print(f"\n{'='*75}")
    print(f" INICIANDO OTIMIZAÇÃO CMA-ES V4 | {n} PARÂMETROS REAIS | Gerações: {max_iter}")
    print(f"{'='*75}")

    for gen in range(max_iter):
        arz = rng.standard_normal((lam, n))
        arx = xmean + sigma * (arz @ (B * D).T)

        fitness = np.zeros(lam)
        for i in range(lam):
            fitness[i] = func(arx[i])

        idx = np.argsort(fitness)[::-1]

        if fitness[idx[0]] > melhor_score:
            melhor_score = fitness[idx[0]]
            melhor_x = arx[idx[0]].copy()

        historico_scores.append(melhor_score)

        if gen % 10 == 0 or gen == max_iter - 1:
            print(f" Geração {gen:3d} | Melhor Fitness: {melhor_score:,.1f} | σ: {sigma:.4f}")

        xold = xmean.copy()
        xmean = weights @ arx[idx[:mu]]

        ps = (1 - cs) * ps + np.sqrt(cs * (2 - cs) * mueff) * invsqrtC @ (xmean - xold) / sigma
        hsig = (np.linalg.norm(ps) / np.sqrt(1 - (1 - cs) ** (2 * (gen + 1))) / chiN) < (1.4 + 2 / (n + 1))
        pc = (1 - cc) * pc + hsig * np.sqrt(cc * (2 - cc) * mueff) * (xmean - xold) / sigma

        artmp = (1 / sigma) * (arx[idx[:mu]] - xold)
        C_mu = np.einsum('k,ki,kj->ij', weights, artmp, artmp)
        C = (1 - c1 - cmu) * C + c1 * (np.outer(pc, pc) + (1 - hsig) * cc * (2 - cc) * C) + cmu * C_mu

        sigma *= np.exp((cs / damps) * (np.linalg.norm(ps) / chiN - 1))

        if gen - eigeneval > lam / (c1 + cmu) / n / 10:
            eigeneval = gen
            C = np.triu(C) + np.triu(C, 1).T
            D, B = np.linalg.eigh(C)
            D = np.sqrt(np.maximum(D, 1e-20))
            invsqrtC = B @ np.diag(1.0 / D) @ B.T

    return melhor_x, melhor_score, historico_scores

# Ponto de Partida Inicial
if TEM_B1:
    # 9 ou 10 Parâmetros reais (Com B1)
    x_inicial_lista = [
        20.0,  # b1_lim
        30.0,  # b2_lim
        70.0,  # b3_lim
        85.0,  # b4_lim
        20.0,  # rampa_b2
        20.0,  # rampa_b3
        15.0,  # antecip_b1
        15.0,  # antecip_b4
        0.35   # peso_retomada
    ]
    if OTIMIZAR_MIN_MODULACAO:
        x_inicial_lista.append(float(np.clip(MIN_MODULACAO * 100.0, MIN_MOD_BUSCA_MIN * 100.0, MIN_MOD_BUSCA_MAX * 100.0)))
    x_inicial = np.array(x_inicial_lista, dtype=float)
else:
    # 7 ou 8 Parâmetros reais (Sem B1)
    x_inicial_lista = [
        32.0,  # b2_lim
        72.0,  # b3_lim
        85.0,  # b4_lim
        20.0,  # rampa_b2
        18.0,  # rampa_b3
        15.0,  # antecip_b4
        0.25   # peso_retomada
    ]
    if OTIMIZAR_MIN_MODULACAO:
        x_inicial_lista.append(float(np.clip(MIN_MODULACAO * 100.0, MIN_MOD_BUSCA_MIN * 100.0, MIN_MOD_BUSCA_MAX * 100.0)))
    x_inicial = np.array(x_inicial_lista, dtype=float)

melhores_params, melhor_score, hist_scores = cma_es(
    func=obj_cma,
    x0=x_inicial,
    sigma0=1.8,
    max_iter=120
)

# Execução final com os melhores parâmetros
_, producao_otimizada, v_sug_final, v_alvo_bruta = simular_controle_v4(melhores_params)

# =====================================================================
# 5. DIAGNÓSTICO DE CAUSA-RAIZ (CÓDIGOS DE MOTIVO / ENUM)
# =====================================================================
if TEM_B1:
    b1_opt = float(np.clip(melhores_params[0], 10.0, 30.0))
    b2_opt = float(np.clip(melhores_params[1], 28.0, 45.0))
    b3_opt = float(np.clip(melhores_params[2], 65.0, 85.0))
    b4_opt = float(np.clip(melhores_params[3], 70.0, 90.0))
    rampa_b2_opt = float(np.clip(melhores_params[4], 15.0, 30.0))
    rampa_b3_opt = float(np.clip(melhores_params[5], 10.0, 30.0))
    antecip_b1_opt = float(np.clip(melhores_params[6], 5.0, 30.0))
    antecip_b4_opt = float(np.clip(melhores_params[7], 5.0, 30.0))
    peso_retomada_opt = float(np.clip(melhores_params[8], 0.10, 0.60))
    if OTIMIZAR_MIN_MODULACAO:
        min_mod_opt = float(np.clip(melhores_params[9] / 100.0, MIN_MOD_BUSCA_MIN, MIN_MOD_BUSCA_MAX))
    else:
        min_mod_opt = float(MIN_MODULACAO)
    fator_sprint_opt = float(FATOR_SOBREMARCHA)
else:
    b1_opt = None
    antecip_b1_opt = None
    b2_opt = float(np.clip(melhores_params[0], 28.0, 45.0))
    b3_opt = float(np.clip(melhores_params[1], 65.0, 85.0))
    b4_opt = float(np.clip(melhores_params[2], 70.0, 90.0))
    rampa_b2_opt = float(np.clip(melhores_params[3], 15.0, 30.0))
    rampa_b3_opt = float(np.clip(melhores_params[4], 10.0, 30.0))
    antecip_b4_opt = float(np.clip(melhores_params[5], 5.0, 30.0))
    peso_retomada_opt = float(np.clip(melhores_params[6], 0.10, 0.60))
    if OTIMIZAR_MIN_MODULACAO:
        min_mod_opt = float(np.clip(melhores_params[7] / 100.0, MIN_MOD_BUSCA_MIN, MIN_MOD_BUSCA_MAX))
    else:
        min_mod_opt = float(MIN_MODULACAO)
    fator_sprint_opt = float(FATOR_SOBREMARCHA)

# Carregar mapa de motivos
mapa_motivos = {}
if os.path.exists(ARQUIVO_MOTIVOS):
    with open(ARQUIVO_MOTIVOS, "r", encoding="utf-8") as f:
        mapa_motivos = json.load(f)

n_pts = len(v_sug_final)
motivos_id = np.zeros(n_pts, dtype=int)
motivos_cod = []

for i in range(n_pts):
    v = v_sug_final[i]
    if v == 0.0:
        if b2_hist[i] <= 10.0 and b3_hist[i] >= 90.0:
            m_id = 90  # PARADA_SEGURANCA_BUFFER
        elif b2_hist[i] <= 10.0:
            m_id = 91  # PARADA_INTERTRAV_ENTRADA_ECI
        elif b3_hist[i] >= 90.0:
            m_id = 92  # PARADA_INTERTRAV_SAIDA_PASTEURIZADOR
        else:
            m_id = 99  # PARADA_EXTERNA_MANUTENCAO
    elif v > VELOCIDADE_NOMINAL_ECH + 10.0:
        m_id = 1   # SPRINT_SOBREVELOCIDADE
    elif v >= VELOCIDADE_NOMINAL_ECH - 10.0:
        m_id = 0   # NORMAL_FULL
    else:
        # Velocidade abaixo da nominal -> Diagnosticar Causa Raiz
        if v_alvo_bruta[i] > v + 150.0:
            m_id = 60  # LIMITADOR_RAMPA_MECANICA
        elif b2_hist[i] < b2_opt and b3_hist[i] > b3_opt:
            m_id = 30  # CONFLITO_ENTRADA_SAIDA
        elif b3_hist[i] > b3_opt and trend_vout_hist[i] > 20.0:
            m_id = 25  # RETOMADA_ACELERANDO_JUSANTE
        elif b3_hist[i] > b3_opt:
            m_id = 20  # ACUMULO_SAIDA_B3
        elif b2_hist[i] < b2_opt:
            m_id = 10  # FALTA_ENTRADA_B2
        elif v_out_real_hist[i] < 0.85 * VELOCIDADE_NOMINAL_ECH:
            m_id = 80  # MAQUINA_JUSANTE_LENTA
        elif v_in_real_hist[i] < 0.85 * VELOCIDADE_NOMINAL_ECH:
            m_id = 70  # MAQUINA_MONTANTE_LENTA
        elif b4_hist[i] > b4_opt:
            m_id = 50  # FEEDFORWARD_ALERTA_B4
        elif TEM_B1 and b1_opt is not None and b1_hist[i] < b1_opt:
            m_id = 40  # FEEDFORWARD_ALERTA_B1
        else:
            m_id = 20 if (b3_hist[i] - b3_opt) > (b2_opt - b2_hist[i]) else 10

    motivos_id[i] = m_id
    info = mapa_motivos.get(str(m_id), {"codigo": "MODULANDO"})
    motivos_cod.append(info.get("codigo", "MODULANDO"))

# Salvar parâmetros otimizados em JSON
parametros_json = {
    "tem_b1": TEM_B1,
    "b1_lim": round(b1_opt, 2) if b1_opt is not None else None,
    "b2_lim": round(b2_opt, 2),
    "b3_lim": round(b3_opt, 2),
    "b4_lim": round(b4_opt, 2),
    "rampa_b2": round(rampa_b2_opt, 2),
    "rampa_b3": round(rampa_b3_opt, 2),
    "antecipacao_b1": round(antecip_b1_opt, 2) if antecip_b1_opt is not None else None,
    "antecipacao_b4": round(antecip_b4_opt, 2),
    "fator_reducao": round(min_mod_opt, 3),
    "peso_retomada_tendencia": round(peso_retomada_opt, 3),
    "fator_sprint": round(fator_sprint_opt, 3),
    "tempo_rampa_subida_s": round(TEMPO_RAMPA_SUBIDA_S, 1),
    "tempo_rampa_descida_s": round(TEMPO_RAMPA_DESCIDA_S, 1),
    "taxa_subida_cph_s": round(TAXA_SUBIDA_CPH_S, 1),
    "taxa_descida_cph_s": round(TAXA_DESCIDA_CPH_S, 1),
    "pct_rampa_subida": round(PCT_RAMPA_SUBIDA, 4),
    "pct_rampa_descida": round(PCT_RAMPA_DESCIDA, 4),
    "max_rampa_subida_cph_passo": round(MAX_RAMPA_SUBIDA, 1),
    "max_rampa_descida_cph_passo": round(MAX_RAMPA_DESCIDA, 1),
    "max_rampa_cph_passo": round(MAX_RAMPA_SUBIDA, 1),
    "alpha_ewma": float(ALPHA_FILTRO_BUFFER),
    "velocidade_nominal_calculada": int(VELOCIDADE_NOMINAL_ECH)
}

dir_atual = os.path.dirname(os.path.abspath(__file__)) if "__file__" in locals() else os.getcwd()

with open(os.path.join(dir_atual, "parametros_controle_v4.json"), "w", encoding="utf-8") as f:
    json.dump(parametros_json, f, indent=4)
print("➔ Parâmetros salvos em 'parametros_controle_v4.json'.")

# Sincronização automática no config_opc_v4.json
caminho_opc_json = os.path.join(dir_atual, "config_opc_v4.json")
if os.path.exists(caminho_opc_json):
    try:
        with open(caminho_opc_json, "r", encoding="utf-8") as f_opc:
            cfg_opc = json.load(f_opc)
        modificado = False
        if "maquinas" in cfg_opc and isinstance(cfg_opc["maquinas"], dict):
            cfg_opc["maquinas"]["velocidade_nominal"] = float(VELOCIDADE_NOMINAL_ECH)
            if "cfg" in locals() and isinstance(cfg, dict) and "Col_Status_Maquina" in cfg and cfg["Col_Status_Maquina"]:
                cfg_opc["maquinas"]["tag_status_maquina"] = str(cfg["Col_Status_Maquina"])
            modificado = True
        if "controle" in cfg_opc and isinstance(cfg_opc["controle"], dict):
            cfg_opc["controle"]["fator_sprint"] = round(fator_sprint_opt, 3)
            cfg_opc["controle"]["tempo_rampa_subida_s"] = float(TEMPO_RAMPA_SUBIDA_S)
            cfg_opc["controle"]["tempo_rampa_descida_s"] = float(TEMPO_RAMPA_DESCIDA_S)
            cfg_opc["controle"]["banda_morta_cph"] = float(BANDA_MORTA_CPH)
            modificado = True
        if modificado:
            with open(caminho_opc_json, "w", encoding="utf-8") as f_opc:
                json.dump(cfg_opc, f_opc, indent=2, ensure_ascii=False)
            print("➔ Velocidade nominal, fator_sprint, rampas e banda morta sincronizados automaticamente em 'config_opc_v4.json'.")
    except Exception as e:
        print(f"⚠️ Aviso ao sincronizar 'config_opc_v4.json': {e}")

# Sincronização automática do piso de modulação no config_colunas.json
if os.path.exists(ARQUIVO_CONFIG):
    try:
        with open(ARQUIVO_CONFIG, "r", encoding="utf-8") as f_cfg:
            cfg_col = json.load(f_cfg)
        cfg_col["Min_Modulacao"] = round(min_mod_opt, 3)
        cfg_col.pop("Otimizar_Min_Modulacao", None)
        cfg_col.pop("Min_Modulacao_Min", None)
        cfg_col.pop("Min_Modulacao_Max", None)
        cfg_col.pop("Faixa_Busca_Modulacao_Min", None)
        cfg_col.pop("Faixa_Busca_Modulacao_Max", None)
        with open(ARQUIVO_CONFIG, "w", encoding="utf-8") as f_cfg:
            json.dump(cfg_col, f_cfg, indent=2, ensure_ascii=False)
        print(f"➔ Piso de modulação ótimo ({min_mod_opt*100:.1f}% / {round(min_mod_opt, 3)}) sincronizado em 'config_colunas.json'.")
    except Exception as e:
        print(f"⚠️ Aviso ao atualizar 'config_colunas.json': {e}")

# =====================================================================
# 6. GERAÇÃO AUTOMÁTICA DE CÓDIGO AUTÔNOMO E CONTROLADORES LIVE
# =====================================================================
caminho_tpl_funcao = os.path.join(dir_atual, "templates", "funcao_controle_v4.template.py")
caminho_tpl_live = os.path.join(dir_atual, "templates", "controlador_velocidade_live_v4.template.py")
caminho_tpl_graf = os.path.join(dir_atual, "templates", "controlador_velocidade_grafana_v4.template.py")

# 1. Gerar funcao_controle_v4.py
with open(caminho_tpl_funcao, "r", encoding="utf-8") as f:
    cod_funcao = f.read()

cod_funcao = (
    cod_funcao
    .replace("__DATA_GERACAO__", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    .replace("__VEL_NOMINAL__", str(int(VELOCIDADE_NOMINAL_ECH)))
    .replace("__TEM_B1__", "True" if TEM_B1 else "False")
    .replace("__B1_OPT__", f"{b1_opt:.2f}" if b1_opt is not None else "None")
    .replace("__B2_OPT__", f"{b2_opt:.2f}")
    .replace("__B3_OPT__", f"{b3_opt:.2f}")
    .replace("__B4_OPT__", f"{b4_opt:.2f}")
    .replace("__RAMPA_B2_OPT__", f"{rampa_b2_opt:.2f}")
    .replace("__RAMPA_B3_OPT__", f"{rampa_b3_opt:.2f}")
    .replace("__ANTECIP_B1_OPT__", f"{antecip_b1_opt:.2f}" if antecip_b1_opt is not None else "None")
    .replace("__ANTECIP_B4_OPT__", f"{antecip_b4_opt:.2f}")
    .replace("__MIN_MOD_OPT__", f"{min_mod_opt:.3f}")
    .replace("__PESO_RETOMADA_OPT__", f"{peso_retomada_opt:.3f}")
    .replace("__FATOR_SPRINT_OPT__", f"{fator_sprint_opt:.3f}")
    .replace("__TEMPO_RAMPA_SUBIDA_S__", f"{TEMPO_RAMPA_SUBIDA_S:.1f}")
    .replace("__TEMPO_RAMPA_DESCIDA_S__", f"{TEMPO_RAMPA_DESCIDA_S:.1f}")
    .replace("__PCT_RAMPA_SUBIDA__", f"{PCT_RAMPA_SUBIDA:.4f}")
    .replace("__PCT_RAMPA_DESCIDA__", f"{PCT_RAMPA_DESCIDA:.4f}")
    .replace("__MAX_RAMPA__", f"{MAX_RAMPA_SUBIDA:.1f}")
    .replace("__ALPHA_EWMA__", f"{ALPHA_FILTRO_BUFFER:.2f}")
)
with open(os.path.join(dir_atual, "funcao_controle_v4.py"), "w", encoding="utf-8") as f:
    f.write(cod_funcao)
print("➔ Função autônoma gerada em 'funcao_controle_v4.py'.")

# 2. Gerar controlador_velocidade_live_v4.py
with open(caminho_tpl_live, "r", encoding="utf-8") as f:
    cod_live = f.read()

cod_live = (
    cod_live
    .replace("__VEL_NOMINAL__", str(int(VELOCIDADE_NOMINAL_ECH)))
    .replace("__TEMPO_RAMPA_SUBIDA_S__", f"{TEMPO_RAMPA_SUBIDA_S:.1f}")
    .replace("__TEMPO_RAMPA_DESCIDA_S__", f"{TEMPO_RAMPA_DESCIDA_S:.1f}")
)
with open(os.path.join(dir_atual, "controlador_velocidade_live_v4.py"), "w", encoding="utf-8") as f:
    f.write(cod_live)
print("➔ Simulador live gerado em 'controlador_velocidade_live_v4.py'.")

# 3. Gerar controlador_velocidade_grafana_v4.py
with open(caminho_tpl_graf, "r", encoding="utf-8") as f:
    cod_graf = f.read()

cod_graf = (
    cod_graf
    .replace("__VEL_NOMINAL__", str(float(VELOCIDADE_NOMINAL_ECH)))
    .replace("__LIMIAR_PARADA__", str(float(LIMIAR_VELOCIDADE_MANUTENCAO)))
    .replace("__TEMPO_RAMPA_SUBIDA_S__", f"{TEMPO_RAMPA_SUBIDA_S:.1f}")
    .replace("__TEMPO_RAMPA_DESCIDA_S__", f"{TEMPO_RAMPA_DESCIDA_S:.1f}")
)
with open(os.path.join(dir_atual, "controlador_velocidade_grafana_v4.py"), "w", encoding="utf-8") as f:
    f.write(cod_graf)
print("➔ Controlador Grafana live gerado em 'controlador_velocidade_grafana_v4.py'.")

# 4. Gerar obter_dados_grafana_v4.py
caminho_tpl_obter = os.path.join(dir_atual, "templates", "obter_dados_grafana_v4.template.py")
if os.path.exists(caminho_tpl_obter):
    with open(caminho_tpl_obter, "r", encoding="utf-8") as f:
        cod_obter = f.read()

    tele_cfg = cfg_opc.get("telemetria_influx", {}) if 'cfg_opc' in locals() and isinstance(cfg_opc, dict) else {}
    g_url = cfg.get("Grafana_URL", tele_cfg.get("grafana_url", "http://10.46.12.163:3000")) if 'cfg' in locals() else "http://10.46.12.163:3000"
    g_bucket = cfg.get("Grafana_Bucket", tele_cfg.get("database", tele_cfg.get("bucket", "Segue"))) if 'cfg' in locals() else "Segue"
    g_meas = cfg.get("Grafana_Measurement", tele_cfg.get("measurement_origem", "512")) if 'cfg' in locals() else "512"
    g_ds = str(cfg.get("Grafana_Datasource", "17")) if 'cfg' in locals() else "17"
    g_output = cfg.get("Arquivo_Dados", "dados_completos_fabrica.csv") if 'cfg' in locals() else "dados_completos_fabrica.csv"
    g_linha = cfg_opc.get("identificacao_linha", {}).get("linha", "512") if 'cfg_opc' in locals() and isinstance(cfg_opc, dict) else "512"

    cod_obter = (
        cod_obter
        .replace("__DATA_GERACAO__", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        .replace("__LINHA__", str(g_linha))
        .replace("__GRAFANA_URL__", str(g_url))
        .replace("__GRAFANA_USER__", "admin")
        .replace("__GRAFANA_PASSWORD__", "!ambev2021")
        .replace("__GRAFANA_TOKEN__", "")
        .replace("__DATASOURCE_SELECTOR__", str(g_ds))
        .replace("__BUCKET__", str(g_bucket))
        .replace("__MEASUREMENT__", str(g_meas))
        .replace("__ORG__", "ABinbev")
        .replace("__OUTPUT_FILE__", str(g_output))
    )
    with open(os.path.join(dir_atual, "obter_dados_grafana_v4.py"), "w", encoding="utf-8") as f:
        f.write(cod_obter)
    print("➔ Extrator de dados gerado em 'obter_dados_grafana_v4.py'.")

# =====================================================================
# 7. EXPORTAÇÃO CSV COMPLETA COM CÓDIGOS DE MOTIVO
# =====================================================================
motivos_desc = [mapa_motivos.get(str(mid), {}).get("descricao", "Modulação") for mid in motivos_id]
maquinas_causa = [mapa_motivos.get(str(mid), {}).get("maquina_causadora", "N/A") for mid in motivos_id]

df_export = pd.DataFrame({
    "Timestamp": df["Timestamp"],
    "Velocidade_Real_Enchedora": v_ech_real_hist,
    "Velocidade_Otimizada_V4": v_sug_final,
    "Motivo_ID": motivos_id,
    "Motivo_Codigo": motivos_cod,
    "Motivo_Descricao": motivos_desc,
    "Maquina_Causadora": maquinas_causa,
    "Velocidade_Entrada_ECI": v_in_real_hist,
    "Velocidade_Saida_PZ": v_out_real_hist,
    "Buffer_B2_Bruto": b2_raw,
    "Buffer_B2_Filtrado": b2_hist,
    "Buffer_B3_Bruto": b3_raw,
    "Buffer_B3_Filtrado": b3_hist,
    "Tendencia_Aceleracao_Saida": trend_vout_hist
})
if COL_B1_DPL_UIP:
    df_export["Buffer_B1_Filtrado"] = b1_hist
if COL_B4_PZ_EPC:
    df_export["Buffer_B4_Filtrado"] = b4_hist

df_export.to_csv(os.path.join(dir_atual, "dados_velocidade_otimizada_v4.csv"), index=False)
print("➔ Base de dados com motivos exportada para 'dados_velocidade_otimizada_v4.csv'.")

# =====================================================================
# 8. GRÁFICOS DIÁRIOS COMPLETOS (PADRÃO V3: 15MIN RESAMPLE + FAIXAS COLORIDAS)
# =====================================================================
pasta_graf = os.path.join(dir_atual, "graficos_velocidade_otimizada_v4")
os.makedirs(pasta_graf, exist_ok=True)

df_plot = df_export.copy()
# Substitui 0 por NaN temporariamente para não falsear médias no resample
df_plot.loc[df_plot["Velocidade_Otimizada_V4"] == 0, "Velocidade_Otimizada_V4"] = np.nan
df_plot.loc[df_plot["Velocidade_Real_Enchedora"] == 0, "Velocidade_Real_Enchedora"] = np.nan

df_smooth = df_plot.set_index("Timestamp").resample("15Min").mean(numeric_only=True).reset_index()
df_smooth["Velocidade_Otimizada_V4"] = df_smooth["Velocidade_Otimizada_V4"].fillna(0)
df_smooth["Velocidade_Real_Enchedora"] = df_smooth["Velocidade_Real_Enchedora"].fillna(0)
df_smooth["Date"] = df_smooth["Timestamp"].dt.date

dias_unicos = df_smooth["Date"].dropna().unique()
print(f"\n➔ Gerando gráficos diários comparativos V4 para TODOS os {len(dias_unicos)} dias do histórico...")

def pintar_regioes(ax, timestamps, mascara, cor, rotulo, alpha=0.18):
    in_region, t_inicio, primeiro = False, None, True
    for t, ativo in zip(timestamps, mascara):
        if ativo and not in_region:
            t_inicio, in_region = t, True
        elif not ativo and in_region:
            ax.axvspan(t_inicio, t, alpha=alpha, color=cor, label=rotulo if primeiro else "_nolegend_")
            primeiro, in_region = False, False
    if in_region:
        ax.axvspan(t_inicio, timestamps.iloc[-1], alpha=alpha, color=cor, label=rotulo if primeiro else "_nolegend_")

for dia in dias_unicos:
    df_dia = df_smooth[df_smooth["Date"] == dia].copy()
    if df_dia.empty: continue

    fig, (ax_vel, ax_buf) = plt.subplots(2, 1, figsize=(16, 10), sharex=True, gridspec_kw={'height_ratios': [2, 1]})
    fig.suptitle(f"Controle de Velocidade Otimizado V4 - Balanço, Tendência e Motivos (Dia: {dia})", fontsize=14, fontweight="bold")

    # Gatilhos operacionais do dia
    gatilho_b2    = df_dia["Buffer_B2_Filtrado"] < b2_opt
    gatilho_b3    = df_dia["Buffer_B3_Filtrado"] > b3_opt
    gatilho_ambos = gatilho_b2 & gatilho_b3
    gatilho_sprint = df_dia["Velocidade_Otimizada_V4"] > (VELOCIDADE_NOMINAL_ECH + 10.0)

    # Faixas coloridas nos dois painéis
    pintar_regioes(ax_vel, df_dia["Timestamp"], gatilho_b2 & ~gatilho_b3, "#2980B9", "⬇ [10] B2 Entrada Baixa")
    pintar_regioes(ax_vel, df_dia["Timestamp"], gatilho_b3 & ~gatilho_b2, "#E67E22", "⬇ [20] B3 Saída Cheia")
    pintar_regioes(ax_vel, df_dia["Timestamp"], gatilho_ambos,             "#8E44AD", "⬇ [30] B2+B3 Simultâneos")
    pintar_regioes(ax_vel, df_dia["Timestamp"], gatilho_sprint,            "#27AE60", "▲ [1] Sprint (> 100%)", alpha=0.12)

    pintar_regioes(ax_buf, df_dia["Timestamp"], gatilho_b2 & ~gatilho_b3, "#2980B9", "_nolegend_")
    pintar_regioes(ax_buf, df_dia["Timestamp"], gatilho_b3 & ~gatilho_b2, "#E67E22", "_nolegend_")
    pintar_regioes(ax_buf, df_dia["Timestamp"], gatilho_ambos,             "#8E44AD", "_nolegend_")
    pintar_regioes(ax_buf, df_dia["Timestamp"], gatilho_sprint,            "#27AE60", "_nolegend_", alpha=0.12)

    # Painel 1: Velocidades
    ax_vel.plot(df_dia["Timestamp"], df_dia["Velocidade_Real_Enchedora"], label="Real Fábrica", color="#E74C3C", alpha=0.7, linewidth=1.5)
    ax_vel.plot(df_dia["Timestamp"], df_dia["Velocidade_Otimizada_V4"], label="Otimizado V4 (Suave)", color="#2ECC71", alpha=0.9, linewidth=2.0)
    ax_vel.axhline(VELOCIDADE_NOMINAL_ECH * fator_sprint_opt, color="#8E44AD", linestyle=":", alpha=0.7, label=f"Sprint {fator_sprint_opt*100:.0f}%")
    ax_vel.axhline(VELOCIDADE_NOMINAL_ECH, color="#27AE60", linestyle=":", alpha=0.7, label="Nominal 100%")
    ax_vel.axhline(VELOCIDADE_NOMINAL_ECH * min_mod_opt, color="#F39C12", linestyle=":", alpha=0.7, label=f"Piso Modulação {min_mod_opt*100:.0f}%")
    ax_vel.set_ylabel("Velocidade (CPH)", fontsize=11)
    ax_vel.set_ylim(bottom=0)
    ax_vel.legend(loc="upper right", fontsize=8, ncol=3)
    ax_vel.grid(True, linestyle="--", alpha=0.35)

    # Painel 2: Buffers
    ax_buf.plot(df_dia["Timestamp"], df_dia["Buffer_B2_Filtrado"], label="B2 Entrada (Filtrado)", color="#2980B9", alpha=0.9, linewidth=1.8)
    ax_buf.plot(df_dia["Timestamp"], df_dia["Buffer_B3_Filtrado"], label="B3 Saída (Filtrado)", color="#E67E22", alpha=0.9, linewidth=1.8)
    if "Buffer_B1_Filtrado" in df_dia.columns:
        ax_buf.plot(df_dia["Timestamp"], df_dia["Buffer_B1_Filtrado"], label="B1 Ext. Entrada", color="#8E44AD", alpha=0.7, linewidth=1.2)
    if "Buffer_B4_Filtrado" in df_dia.columns:
        ax_buf.plot(df_dia["Timestamp"], df_dia["Buffer_B4_Filtrado"], label="B4 Ext. Saída", color="#C0392B", alpha=0.7, linewidth=1.2)

    ax_buf.axhline(b2_opt, color="#2980B9", linestyle="--", alpha=0.7, linewidth=1.2, label=f"Gatilho B2 ({b2_opt:.0f}%) — entrada")
    ax_buf.axhline(b3_opt, color="#E67E22", linestyle="--", alpha=0.7, linewidth=1.2, label=f"Gatilho B3 ({b3_opt:.0f}%) — saída")
    ax_buf.set_ylabel("Nível do Buffer (%)", fontsize=11)
    ax_buf.set_ylim(0, 105)
    ax_buf.set_xlabel("Hora do Dia", fontsize=10)
    ax_buf.xaxis.set_major_locator(mdates.AutoDateLocator())
    ax_buf.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M'))
    plt.setp(ax_buf.xaxis.get_majorticklabels(), rotation=45, ha="right", fontsize=9)
    ax_buf.legend(loc="upper right", fontsize=8, ncol=3)
    ax_buf.grid(True, linestyle="--", alpha=0.35)

    plt.tight_layout()
    caminho_fig = os.path.join(pasta_graf, f"otimizacao_v4_{dia}.png")
    plt.savefig(caminho_fig, dpi=140)
    plt.close(fig)

print(f"➔ Todos os {len(dias_unicos)} gráficos diários salvos com sucesso em '{pasta_graf}/'.")

# Curva de Convergência CMA-ES
fig, ax = plt.subplots(figsize=(10, 4))
ax.plot(hist_scores, color="#2980B9", linewidth=2.2)
ax.set_title(f"Curva de Convergência CMA-ES V4 ({len(x_inicial)} Parâmetros Reais)", fontweight="bold")
ax.set_xlabel("Geração")
ax.set_ylabel("Fitness Score")
ax.grid(True, linestyle="--", alpha=0.4)
plt.tight_layout()
plt.savefig("curva_convergencia_v4.png", dpi=140)
plt.close(fig)

# =====================================================================
# 9. RELATÓRIO FINAL DETALHADO COM RESUMO DE MOTIVOS
# =====================================================================
prod_real = (np.sum(v_ech_real_hist) / 3600.0) * time_step
ganho = producao_otimizada - prod_real
percentual = (ganho / prod_real * 100.0) if prod_real > 0 else 0.0

hist_stops_buffer = int(((v_ech_real_hist == 0.0) & ((b2_hist <= 10.0) | (b3_hist >= 90.0))).sum())
sim_stops_buffer  = int(((v_sug_final > (VELOCIDADE_NOMINAL_ECH * min_mod_opt + 500.0)) & ((b2_hist <= 10.0) | (b3_hist >= 90.0))).sum())
reducao_amostras = max(0, hist_stops_buffer - sim_stops_buffer)

# Distribuição dos motivos
contagem_motivos = pd.Series(motivos_id).value_counts()

rel = []
rel.append("="*75)
rel.append("   RELATÓRIO FINAL DO OTIMIZADOR DE VELOCIDADE V4: BALANÇO + MOTIVOS   ")
rel.append("="*75)
rel.append(f"➔ Produção Real Registrada no Histórico : {int(prod_real):,} unidades.")
rel.append(f"➔ Produção Simulada Otimizada V4       : {int(producao_otimizada):,} unidades.")
rel.append(f"➔ GANHO DE PRODUÇÃO ESTIMADO (V4)       : +{int(ganho):,} unidades (+{percentual:.2f}%)")

rel.append("")
rel.append("[MÉTRICAS DE PARADAS E ESTABILIDADE DE PROCESSO]")
rel.append(f"➔ Amostras em Risco de Soco Mecânico no Histórico : {hist_stops_buffer}")
rel.append(f"➔ Amostras em Risco na Simulação Otimizada V4      : {sim_stops_buffer}")
rel.append(f"➔ Amostras Críticas Evitadas                       : {reducao_amostras} ({(reducao_amostras / max(1, hist_stops_buffer) * 100):.1f}% de melhoria)")
rel.append(f"➔ Tempo Extra de Uptime Recuperado                : {int(reducao_amostras * time_step // 3600)}h {int((reducao_amostras * time_step % 3600) // 60)}min")

rel.append("")
rel.append("[DISTRIBUIÇÃO DOS MOTIVOS DE OPERAÇÃO NO HISTÓRICO]")
for m_id, count in contagem_motivos.items():
    perc_m = (count / n_pts) * 100.0
    info_m = mapa_motivos.get(str(m_id), {"codigo": "OUTRO", "descricao": "Modulação"})
    rel.append(f"   ↳ [ID {m_id:2d} - {info_m.get('codigo'):26s}]: {count:6d} amostras ({perc_m:5.1f}%) | {info_m.get('descricao')}")

rel.append("")
rel.append("[PARÂMETROS OTIMIZADOS V4]")
rel.append(f"➔ Velocidade Nominal Enchedora: {int(VELOCIDADE_NOMINAL_ECH):,} CPH")
if OTIMIZAR_MIN_MODULACAO:
    rel.append(f"➔ Piso de Modulação (CMA-ES)  : {min_mod_opt*100:.1f}% ({int(VELOCIDADE_NOMINAL_ECH * min_mod_opt):,} CPH) [Busca Automática: {MIN_MOD_BUSCA_MIN*100:.0f}% a {MIN_MOD_BUSCA_MAX*100:.0f}%]")
else:
    rel.append(f"➔ Piso de Modulação Seguro     : {min_mod_opt*100:.1f}% ({int(VELOCIDADE_NOMINAL_ECH * min_mod_opt):,} CPH) [Fixo config]")
rel.append(f"➔ Teto Sprint / Sobrevelocidade: {fator_sprint_opt*100:.1f}% ({int(VELOCIDADE_NOMINAL_ECH * fator_sprint_opt):,} CPH)")
rel.append(f"➔ Rampa Mecânica Máxima (Slew) : {MAX_RAMPA_CPH_PASSO:.0f} CPH por passo de 30s ({MAX_RAMPA_CPH_PASSO/30:.1f} CPH/s)")
rel.append(f"➔ Gatilho Falta Entrada (B2)   : < {b2_opt:.1f}% (Rampa: {rampa_b2_opt:.1f}%)")
rel.append(f"➔ Gatilho Acúmulo Saída (B3)   : > {b3_opt:.1f}% (Rampa: {rampa_b3_opt:.1f}%)")
if TEM_B1 and b1_opt is not None and antecip_b1_opt is not None:
    rel.append(f"➔ Feedforward Extremo B1       : < {b1_opt:.1f}% (Margem: {antecip_b1_opt:.1f}%)")
else:
    rel.append("➔ Feedforward Extremo B1       : [Desativado / Topologia sem B1]")
rel.append(f"➔ Feedforward Extremo B4       : > {b4_opt:.1f}% (Margem: {antecip_b4_opt:.1f}%)")
rel.append(f"➔ Fator Retomada Sincronizada  : {peso_retomada_opt*100:.1f}% de alívio quando a jusante está acelerando")
rel.append("="*75)

relatorio_texto = "\n".join(rel)
print("\n" + relatorio_texto)

nome_rel = f"relatorio_otimizacao_v4_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
with open(nome_rel, "w", encoding="utf-8") as f:
    f.write(relatorio_texto + "\n")
print(f"➔ Relatório salvo em '{nome_rel}'.")
print("\n✅ EXECUÇÃO V4 CONCLUÍDA COM SUCESSO!")
