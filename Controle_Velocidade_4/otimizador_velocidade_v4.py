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
import argparse
import unicodedata
import re
import multiprocessing as mp
import datetime as dt
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

from simulador_v5 import (
    escalar_alpha_ewma,
    filtrar_buffer_causal_v5,
    calcular_trend_vout_causal_v5,
    estimar_capacidades_buffers_v5,
    simular_malha_fechada_v5,
    calcular_corte_parada_hist,
    calibrar_metricas_medidor_csv,
)

def normalizar_nome_tabela(unidade: str, linha: str, sufixo: str = "") -> str:
    """Padroniza o nome da tabela (measurement) no InfluxDB/Grafana como <unidade>_<linha><sufixo>."""
    u = unicodedata.normalize('NFKD', str(unidade or "fabrica")).encode('ASCII', 'ignore').decode('utf-8')
    u = re.sub(r'[^a-zA-Z0-9_]', '_', u).strip('_').lower()
    l = unicodedata.normalize('NFKD', str(linha or "000")).encode('ASCII', 'ignore').decode('utf-8')
    l = re.sub(r'[^a-zA-Z0-9_]', '_', l).strip('_').lower()
    return f"{u}_{l}{sufixo}"

def copiar_arquivo_seguro(origem: str, destino: str) -> bool:
    """Copia um arquivo com segurança, evitando erro de SameFileError e garantindo diretório pai."""
    try:
        if not os.path.exists(origem):
            return False
        if os.path.abspath(origem) == os.path.abspath(destino):
            return True
        os.makedirs(os.path.dirname(os.path.abspath(destino)), exist_ok=True)
        shutil.copy2(origem, destino)
        return True
    except Exception as e:
        print(f"⚠️ Aviso ao copiar '{os.path.basename(origem)}' para '{destino}': {e}")
        return False

def resolver_sprint_config(cfg: dict, vel_nominal: float, fator_padrao: float = 1.050011):
    """Resolve (velocidade_sprint_cph, fator_sobremarcha) priorizando Velocidade_Sprint_CPH sobre Fator_Sobremarcha."""
    val_sprint_cph = cfg.get("Velocidade_Sprint_CPH", None)
    if val_sprint_cph is not None and float(val_sprint_cph) > 0 and vel_nominal > 0:
        vel_sprint = float(val_sprint_cph)
        fator = vel_sprint / vel_nominal
    else:
        fator = float(cfg.get("Fator_Sobremarcha", fator_padrao))
        vel_sprint = vel_nominal * fator
    return vel_sprint, fator

# =====================================================================
# 1. CARREGAMENTO DE CONFIGURAÇÕES E DADOS (MULTI-CERVEJARIA / MULTI-LINHA)
# =====================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in locals() else os.getcwd()

parser = argparse.ArgumentParser(description="Otimizador de Velocidade V4 - Takagi-Sugeno Multi-Planta")
parser.add_argument("--unidade", default=None, help="Nome da cervejaria/unidade (ex: Equatorial, Jaguariuna)")
parser.add_argument("--linha", default=None, help="Número ou identificador da linha (ex: 512, 501)")
parser.add_argument("--perfil-dir", default=None, help="Diretório customizado de perfil")
args, unknown = parser.parse_known_args()

# Resolução da Unidade e Linha ativa:
# Prioridade: 1) CLI (--unidade / --linha) | 2) config_colunas.json na raiz | 3) perfil_ativo.json (apenas fallback/backup)
unidade = args.unidade
linha = args.linha
usou_cli_unidade_linha = bool(args.unidade or args.linha)
perfil_ativo_path = os.path.join(BASE_DIR, "perfil_ativo.json")

if not unidade or not linha:
    cfg_temp_path = os.path.join(BASE_DIR, "config_colunas.json")
    if os.path.exists(cfg_temp_path):
        try:
            with open(cfg_temp_path, "r", encoding="utf-8") as f:
                c_tmp = json.load(f)
                if not unidade: unidade = c_tmp.get("unidade", c_tmp.get("fabrica"))
                if not linha: linha = c_tmp.get("linha")
        except Exception: pass

if not unidade or not linha:
    if os.path.exists(perfil_ativo_path):
        try:
            with open(perfil_ativo_path, "r", encoding="utf-8") as f:
                pa = json.load(f)
                if not unidade: unidade = pa.get("unidade")
                if not linha: linha = pa.get("linha")
        except Exception: pass

unidade = str(unidade or "Equatorial").strip()
linha = str(linha or "512").strip()
linha_tag = f"L{linha}" if not linha.startswith("L") else linha

# Diretórios do perfil
if args.perfil_dir and os.path.isdir(args.perfil_dir):
    pasta_perfil = args.perfil_dir
else:
    pasta_perfil = os.path.join(BASE_DIR, "perfis", unidade, linha_tag)
    if not os.path.exists(pasta_perfil):
        alt_perfil = os.path.join(BASE_DIR, "perfis", unidade, linha)
        if os.path.exists(alt_perfil):
            pasta_perfil = alt_perfil

pasta_entrada = os.path.join(pasta_perfil, "entrada")
pasta_saida = os.path.join(pasta_perfil, "saida_otimizada")
pasta_graficos = os.path.join(pasta_saida, "graficos")
pasta_relatorios = os.path.join(pasta_saida, "relatorios")

os.makedirs(pasta_entrada, exist_ok=True)
os.makedirs(pasta_saida, exist_ok=True)
os.makedirs(pasta_graficos, exist_ok=True)
os.makedirs(pasta_relatorios, exist_ok=True)

# Backup dos arquivos de entrada no perfil:
# Quando não houver override explícito via CLI (--unidade/--linha), os arquivos da raiz
# (config_colunas.json, config_opc_v4.json e dados_completos_fabrica.csv) sempre sobrescrevem o backup do perfil.
for f_nome in ["config_colunas.json", "config_opc_v4.json", "dados_completos_fabrica.csv"]:
    origem_base = os.path.join(BASE_DIR, f_nome)
    destino_perfil = os.path.join(pasta_entrada, f_nome)
    if os.path.exists(origem_base):
        if (not usou_cli_unidade_linha) or (not os.path.exists(destino_perfil)):
            copiar_arquivo_seguro(origem_base, destino_perfil)

# Limpeza apenas dos relatórios antigos do perfil específico
for f_antigo in glob.glob(os.path.join(pasta_relatorios, "relatorio_otimizacao_v4_*.txt")):
    try: os.remove(f_antigo)
    except Exception: pass

# Arquivos de Entrada
ARQUIVO_CONFIG = os.path.join(pasta_entrada, "config_colunas.json")
if not os.path.exists(ARQUIVO_CONFIG):
    ARQUIVO_CONFIG = os.path.join(BASE_DIR, "config_colunas.json")

ARQUIVO_OPC_ENTRADA = os.path.join(pasta_entrada, "config_opc_v4.json")
if not os.path.exists(ARQUIVO_OPC_ENTRADA):
    ARQUIVO_OPC_ENTRADA = os.path.join(BASE_DIR, "config_opc_v4.json")

ARQUIVO_CSV = os.path.join(pasta_entrada, "dados_completos_fabrica.csv")
if not os.path.exists(ARQUIVO_CSV):
    ARQUIVO_CSV = os.path.join(BASE_DIR, "dados_completos_fabrica.csv")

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
FATOR_SOBREMARCHA = 1.050011
VELOCIDADE_SPRINT_CPH = 94501.0
ALPHA_FILTRO_BUFFER = 0.65
ALPHA_EWMA_CAMPO_10S = 0.25
JANELA_MEDIANA = 3
USAR_FILTRO_CAUSAL_V5 = True
USAR_MALHA_FECHADA_V5 = True
NUCLEOS_OTIMIZADOR = min(4, max(1, (os.cpu_count() or 1) // 2))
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

print(f"=====================================================================")
print(f" OTIMIZADOR DE VELOCIDADE V4 - PERFIL: {unidade} (Linha {linha})")
print(f" Pasta de Entrada : {pasta_entrada}")
print(f" Pasta de Saída   : {pasta_saida}")
print(f"=====================================================================")

if os.path.exists(ARQUIVO_CONFIG):
    try:
        with open(ARQUIVO_CONFIG, "r", encoding="utf-8") as f:
            cfg = json.load(f)
            unidade = cfg.get("unidade", unidade)
            linha = str(cfg.get("linha", linha))
            csv_nome = cfg.get("Arquivo_Dados", "")
            if csv_nome:
                if os.path.isabs(csv_nome):
                    ARQUIVO_CSV = csv_nome
                elif os.path.exists(os.path.join(pasta_entrada, csv_nome)):
                    ARQUIVO_CSV = os.path.join(pasta_entrada, csv_nome)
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
            MIN_MOD_BUSCA_MIN = float(cfg.get("Min_Modulacao_Min", 0.85))
            MIN_MOD_BUSCA_MAX = float(cfg.get("Min_Modulacao_Max", 0.95))
            OTIMIZAR_MIN_MODULACAO = True
            MIN_MOD_PROFUNDA = float(cfg.get("Min_Modulacao_Profunda", 0.722))
            HABILITAR_MODULACAO_PROFUNDA = bool(cfg.get("Habilitar_Modulacao_Profunda", True))
            MAX_MODULACAO = float(cfg.get("Max_Modulacao", MAX_MODULACAO))
            val_nom = cfg.get("Velocidade_Nominal_ECH", None)
            if val_nom is not None: VELOCIDADE_NOMINAL_ECH = float(val_nom)

            VELOCIDADE_SPRINT_CPH, FATOR_SOBREMARCHA = resolver_sprint_config(
                cfg, VELOCIDADE_NOMINAL_ECH, FATOR_SOBREMARCHA
            )
            MAX_RAMPA_CPH_PASSO = float(cfg.get("Max_Rampa_CPH_Passo", MAX_RAMPA_CPH_PASSO))
            PCT_RAMPA_SUBIDA = float(cfg.get("Pct_Rampa_Subida_Passo", PCT_RAMPA_SUBIDA))
            PCT_RAMPA_DESCIDA = float(cfg.get("Pct_Rampa_Descida_Passo", PCT_RAMPA_DESCIDA))
            ALPHA_FILTRO_BUFFER = float(cfg.get("Alpha_Filtro_Buffer", ALPHA_FILTRO_BUFFER))
            ALPHA_EWMA_CAMPO_10S = float(cfg.get("Alpha_EWMA_Campo_10s", ALPHA_EWMA_CAMPO_10S))
            JANELA_MEDIANA = int(cfg.get("Janela_Mediana_Buffer", JANELA_MEDIANA))
            USAR_FILTRO_CAUSAL_V5 = bool(cfg.get("Usar_Filtro_Causal_V5", USAR_FILTRO_CAUSAL_V5))
            USAR_MALHA_FECHADA_V5 = bool(cfg.get("Usar_Malha_Fechada_V5", USAR_MALHA_FECHADA_V5))
            NUCLEOS_OTIMIZADOR = min(4, max(1, int(cfg.get("Nucleos_Otimizador", NUCLEOS_OTIMIZADOR))))
            FILTRO_MINUTOS_PARADA_LONGA = int(cfg.get("Filtro_Minutos_Parada_Longa", FILTRO_MINUTOS_PARADA_LONGA))
            
            val_manut = cfg.get("Limiar_Velocidade_Manutencao", None)
            if val_manut is not None: LIMIAR_VELOCIDADE_MANUTENCAO = float(val_manut)

            LIMITE_PARADA_FALTA_CFG = cfg.get("Limite_Parada_Falta", None)
            LIMITE_PARADA_ACUMULO_CFG = cfg.get("Limite_Parada_Acumulo", None)

            if "Tempo_Rampa_Subida_s" in cfg or "tempo_rampa_subida_s" in cfg:
                TEMPO_RAMPA_SUBIDA_S = float(cfg.get("Tempo_Rampa_Subida_s", cfg.get("tempo_rampa_subida_s", TEMPO_RAMPA_SUBIDA_S)))
            if "Tempo_Rampa_Descida_s" in cfg or "tempo_rampa_descida_s" in cfg:
                TEMPO_RAMPA_DESCIDA_S = float(cfg.get("Tempo_Rampa_Descida_s", cfg.get("tempo_rampa_descida_s", TEMPO_RAMPA_DESCIDA_S)))
            if "Banda_Morta_CPH" in cfg or "banda_morta_cph" in cfg:
                BANDA_MORTA_CPH = float(cfg.get("Banda_Morta_CPH", cfg.get("banda_morta_cph", BANDA_MORTA_CPH)))
    except Exception as e:
        print(f"⚠️ Aviso ao carregar '{ARQUIVO_CONFIG}': {e}. Usando padrões.")

if not os.path.exists(ARQUIVO_CSV):
    print(f"❌ Arquivo '{ARQUIVO_CSV}' não encontrado!")
    sys.exit(1)

df = pd.read_csv(ARQUIVO_CSV)
df["Timestamp"] = pd.to_datetime(df["Timestamp"])
df.sort_values("Timestamp", inplace=True)
df.ffill(inplace=True)
df.fillna(0.0, inplace=True)

time_step = int((df["Timestamp"].iloc[1] - df["Timestamp"].iloc[0]).total_seconds()) if len(df) > 1 else 10
if time_step <= 0:
    time_step = 30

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

MAX_RAMPA_SUBIDA_PASSO = TAXA_SUBIDA_CPH_S * float(time_step)
MAX_RAMPA_DESCIDA_PASSO = TAXA_DESCIDA_CPH_S * float(time_step)

if USAR_FILTRO_CAUSAL_V5:
    ALPHA_FILTRO_BUFFER = escalar_alpha_ewma(ALPHA_EWMA_CAMPO_10S, 10.0, time_step)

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

TEM_B4 = bool(COL_B4_PZ_EPC and COL_B4_PZ_EPC in df.columns)
if TEM_B4:
    print(f"✓ Buffer B4 localizado: '{COL_B4_PZ_EPC}' (Feedforward pós-saída ativo)")
    b4_raw = extrair_buffer(COL_B4_PZ_EPC, 50.0)
else:
    print("ℹ️ Linha sem Buffer B4 (pós-saída). Desativando B4 da Lógica Fuzzy e da Otimização.")
    b4_raw = np.full(len(df), 0.0)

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

if USAR_FILTRO_CAUSAL_V5:
    print(f"🔍 Pipeline Causal V5 (EWMA alpha={ALPHA_FILTRO_BUFFER:.3f} @ {time_step}s + Fast-Path B2/B3, sem mediana futura)...")
    b1_hist = np.array(filtrar_buffer_causal_v5(b1_raw, v_in_real_hist, VELOCIDADE_NOMINAL_ECH, ALPHA_FILTRO_BUFFER, modo="none"), dtype=float)
    b2_hist = np.array(filtrar_buffer_causal_v5(b2_raw, v_in_real_hist, VELOCIDADE_NOMINAL_ECH, ALPHA_FILTRO_BUFFER, modo="b2"), dtype=float)
    b3_hist = np.array(filtrar_buffer_causal_v5(b3_raw, v_out_real_hist, VELOCIDADE_NOMINAL_ECH, ALPHA_FILTRO_BUFFER, modo="b3"), dtype=float)
    b4_hist = np.array(filtrar_buffer_causal_v5(b4_raw, v_out_real_hist, VELOCIDADE_NOMINAL_ECH, ALPHA_FILTRO_BUFFER, modo="none"), dtype=float)
    trend_vout_hist = np.array(calcular_trend_vout_causal_v5(v_out_real_hist, time_step, alpha_trend=0.5), dtype=float)
else:
    print("🔍 Aplicando pipeline legado nos buffers (Mediana + EWMA)...")
    b1_hist = filtrar_buffer_data_driven(b1_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
    b2_hist = filtrar_buffer_data_driven(b2_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
    b3_hist = filtrar_buffer_data_driven(b3_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)
    b4_hist = filtrar_buffer_data_driven(b4_raw, JANELA_MEDIANA, ALPHA_FILTRO_BUFFER)

    # Tendência de velocidade da máquina a jusante (Pasteurizador / Saída)
    diff_vout = np.zeros(len(df))
    diff_vout[1:] = (v_out_real_hist[1:] - v_out_real_hist[:-1]) / float(time_step)
    trend_vout_hist = np.empty(len(df))
    trend_vout_hist[0] = diff_vout[0]
    for i in range(1, len(df)):
        trend_vout_hist[i] = 0.5 * diff_vout[i] + 0.5 * trend_vout_hist[i - 1]

C_B2_GARRAFAS, C_B3_GARRAFAS, INFO_CAPACIDADES = estimar_capacidades_buffers_v5(
    b2_raw, b3_raw, v_in_real_hist, v_ech_real_hist, v_out_real_hist, time_step, VELOCIDADE_NOMINAL_ECH
)
if USAR_MALHA_FECHADA_V5:
    print(
        f"✓ Balanço de Massa Dinâmico V5 (Malha Fechada): "
        f"C_B2={C_B2_GARRAFAS:,.0f} gf (amostras={INFO_CAPACIDADES['amostras_b2']}) | "
        f"C_B3={C_B3_GARRAFAS:,.0f} gf (amostras={INFO_CAPACIDADES['amostras_b3']})"
    )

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
# 2.5 DETECÇÃO AUTOMÁTICA DE FRONTEIRAS FÍSICAS E CINEMÁTICA DE FRENAGEM
# =====================================================================
def calcular_fronteiras_e_limites_dinamicos(
    df,
    cfg,
    col_v_ech,
    col_b2,
    col_b3,
    col_b1=None,
    col_b4=None,
    col_v_saida=None
):
    """
    Zero números raw: analisa estatisticamente o histórico da fábrica e projeta
    a margem cinemática de frenagem mecânica a partir de config_colunas.json.
    """
    vel_nom = float(cfg.get("Velocidade_Nominal_ECH", 90000.0))
    t_desc_s = float(cfg.get("Tempo_Rampa_Descida_s", 10.0))
    _, f_sprint = resolver_sprint_config(cfg, vel_nom, 1.05)
    min_mod_prof = float(cfg.get("Min_Modulacao_Profunda", 0.722))
    limiar_manut = float(cfg.get("Limiar_Velocidade_Manutencao", 10000.0))
    
    lim_falta_cfg = cfg.get("Limite_Parada_Falta", None)
    lim_acum_cfg = cfg.get("Limite_Parada_Acumulo", None)
    min_mod_busca_min = float(cfg.get("Min_Modulacao_Min", 0.85))
    min_mod_busca_max = float(cfg.get("Min_Modulacao_Max", 0.95))

    v = df[col_v_ech].values
    mask_paradas = (v <= limiar_manut)
    mask_rodando = (v >= 0.5 * vel_nom)
    total_paradas = int(mask_paradas.sum())

    # 1. Detecção da Fronteira de Falta na Entrada (B2)
    if col_b2 and col_b2 in df.columns:
        b2_parado = df.loc[mask_paradas, col_b2].dropna().values
        b2_rodando = df.loc[mask_rodando, col_b2].dropna().values
        med_b2_rod = float(np.percentile(b2_rodando, 50)) if len(b2_rodando) else 60.0
        paradas_falta_b2 = b2_parado[b2_parado < med_b2_rod]
        p_falta_b2 = float(np.percentile(paradas_falta_b2, 25)) if len(paradas_falta_b2) > 0 else (float(np.percentile(b2_parado, 15)) if len(b2_parado) else 15.0)
        limite_falta_b2 = float(lim_falta_cfg) if lim_falta_cfg is not None else float(np.clip(p_falta_b2, 10.0, 30.0))
    else:
        limite_falta_b2 = 15.0

    b2_lo = float(max(15.0, limite_falta_b2 + 2.0))
    b2_hi = float(min(40.0, max(b2_lo + 8.0, limite_falta_b2 + 15.0)))

    # 2. Detecção da Fronteira de Acúmulo na Saída (B3)
    if col_b3 and col_b3 in df.columns:
        b3_parado = df.loc[mask_paradas, col_b3].dropna().values
        b3_rodando = df.loc[mask_rodando, col_b3].dropna().values
        med_b3_rod = float(np.percentile(b3_rodando, 50)) if len(b3_rodando) else 55.0
        paradas_acum_b3 = b3_parado[b3_parado > med_b3_rod]
        p_acum_b3 = float(np.percentile(paradas_acum_b3, 85)) if len(paradas_acum_b3) > 0 else (float(np.percentile(b3_parado, 85)) if len(b3_parado) else 92.0)
        limite_acum_b3 = float(lim_acum_cfg) if lim_acum_cfg is not None else float(np.clip(p_acum_b3, 85.0, 96.0))
    else:
        limite_acum_b3 = 92.0

    # 3. Cálculo Cinemático da Margem de Frenagem Mecânica
    taxa_descida = vel_nom / max(0.1, t_desc_s)
    v_max = vel_nom * f_sprint
    v_piso = vel_nom * min_mod_prof
    dt_frenagem = (v_max - v_piso) / taxa_descida  # segundos para descida do sprint até o piso

    # Taxa de variação percentual de B3 nos momentos em que a máquina jusante desacelera
    if col_v_saida and col_v_saida in df.columns:
        mask_acum = mask_rodando & (df[col_v_saida] < 0.6 * vel_nom)
        if mask_acum.sum() > 5:
            diff_b3 = np.diff(df[col_b3].values)
            diff_t = np.diff(df["Timestamp"].values).astype('timedelta64[s]').astype(float)
            taxas_obs = diff_b3[mask_acum[:-1]] / np.maximum(1.0, diff_t[mask_acum[:-1]])
            taxas_positivas = taxas_obs[taxas_obs > 0]
            taxa_b3_s = float(np.median(taxas_positivas)) if len(taxas_positivas) else 2.0
            taxa_b3_s = float(np.clip(taxa_b3_s, 0.5, 3.0))
        else:
            taxa_b3_s = 2.0
    else:
        taxa_b3_s = 2.0

    delta_b3_frenagem = float(np.clip(dt_frenagem * taxa_b3_s, 5.0, 10.0))
    b3_teto_seguro = float(np.clip(limite_acum_b3 - delta_b3_frenagem, 76.0, 88.0))

    b3_hi = float(b3_teto_seguro)
    b3_lo = float(max(68.0, b3_teto_seguro - 10.0))

    # 4. Fronteira B4 (se ativo)
    tem_b1_arg = bool(col_b1 and col_b1 in df.columns)
    tem_b4_arg = bool(col_b4 and col_b4 in df.columns)
    if tem_b4_arg:
        b4_lo = 75.0
        b4_hi = 95.0
        antecip_b4_lo = 0.0
        antecip_b4_hi = 15.0
    else:
        b4_lo = None
        b4_hi = None
        antecip_b4_lo = None
        antecip_b4_hi = None

    # 5. Fronteira B1 (se ativo)
    b1_lo = 15.0
    b1_hi = 35.0
    antecip_b1_lo = 5.0
    antecip_b1_hi = 25.0

    # 6. Piso de Modulação
    min_mod_lo = min_mod_busca_min * 100.0
    min_mod_hi = min_mod_busca_max * 100.0

    info = {
        "total_paradas": total_paradas,
        "limite_falta_b2": limite_falta_b2,
        "limite_acumulo_b3": limite_acum_b3,
        "taxa_descida_cph_s": taxa_descida,
        "dt_frenagem_s": round(dt_frenagem, 2),
        "taxa_b3_s": round(taxa_b3_s, 3),
        "delta_b3_frenagem": round(delta_b3_frenagem, 2),
        "b3_teto_seguro": round(b3_teto_seguro, 2),
        "b2_faixa": (round(b2_lo, 2), round(b2_hi, 2)),
        "b3_faixa": (round(b3_lo, 2), round(b3_hi, 2)),
        "b4_faixa": (round(b4_lo, 2), round(b4_hi, 2)) if tem_b4_arg else None,
        "min_mod_faixa": (round(min_mod_lo, 1), round(min_mod_hi, 1))
    }

    param_specs = []
    if tem_b1_arg:
        param_specs.append(("b1_lim", (b1_lo, b1_hi), (b1_lo + b1_hi) / 2.0))
    param_specs.append(("b2_lim", (b2_lo, b2_hi), (b2_lo + b2_hi) / 2.0))
    param_specs.append(("b3_lim", (b3_lo, b3_hi), (b3_lo + b3_hi) / 2.0))
    if tem_b4_arg:
        param_specs.append(("b4_lim", (b4_lo, b4_hi), (b4_lo + b4_hi) / 2.0))
    param_specs.append(("rampa_b2", (10.0, 25.0), 18.0))
    param_specs.append(("rampa_b3", (8.0, 20.0), 15.0))
    if tem_b1_arg:
        param_specs.append(("antecip_b1", (antecip_b1_lo, antecip_b1_hi), 10.0))
    if tem_b4_arg:
        param_specs.append(("antecip_b4", (antecip_b4_lo, antecip_b4_hi), 5.0))
    param_specs.extend([
        ("peso_retomada", (0.10, 0.60), 0.35),
        ("min_mod_pct", (min_mod_lo, min_mod_hi), (min_mod_lo + min_mod_hi) / 2.0),
        ("margem_sprint_liga", (6.0, 25.0), 12.0),
        ("margem_sprint_desliga", (2.0, 12.0), 4.0),
    ])

    param_names = [p[0] for p in param_specs]
    limites = [p[1] for p in param_specs]
    x0 = [p[2] for p in param_specs]

    return info, limites, np.array(x0, dtype=float), param_names, b3_teto_seguro, limite_acum_b3, limite_falta_b2

INFO_FRONTEIRAS, LIMITES_CMA, X0_CMA, PARAM_NAMES, B3_TETO_SEGURO, LIMITE_ACUMULO_CLP, LIMITE_FALTA_CLP = calcular_fronteiras_e_limites_dinamicos(
    df=df,
    cfg=cfg if 'cfg' in locals() else {},
    col_v_ech=COL_V_ECH,
    col_b2=COL_B2_UIP_ECH,
    col_b3=COL_B3_ECH_PZ,
    col_b1=COL_B1_DPL_UIP if TEM_B1 else None,
    col_b4=COL_B4_PZ_EPC if TEM_B4 else None,
    col_v_saida=COL_V_SAIDA
)

print(f"✓ Fronteiras Físicas do CLP: Falta B2 = {LIMITE_FALTA_CLP:.1f}% | Acúmulo B3 = {LIMITE_ACUMULO_CLP:.1f}%")
print(f"✓ Cinemática de Frenagem: Rampa = {INFO_FRONTEIRAS['dt_frenagem_s']}s (ΔB3 = {INFO_FRONTEIRAS['delta_b3_frenagem']}%) -> Teto Seguro B3 = {B3_TETO_SEGURO:.1f}%")
print(f"✓ Limites Dinâmicos do CMA-ES ({len(PARAM_NAMES)} parâmetros):")
print(f"   ↳ B2 Limiar: {INFO_FRONTEIRAS['b2_faixa'][0]:.1f}% a {INFO_FRONTEIRAS['b2_faixa'][1]:.1f}%")
print(f"   ↳ B3 Limiar: {INFO_FRONTEIRAS['b3_faixa'][0]:.1f}% a {INFO_FRONTEIRAS['b3_faixa'][1]:.1f}%")
if INFO_FRONTEIRAS['b4_faixa'] is not None:
    print(f"   ↳ B4 Limiar: {INFO_FRONTEIRAS['b4_faixa'][0]:.1f}% a {INFO_FRONTEIRAS['b4_faixa'][1]:.1f}%")
else:
    print("   ↳ B4 Limiar: [Desativado / Sem B4]")
print(f"   ↳ Piso Modulação: {INFO_FRONTEIRAS['min_mod_faixa'][0]:.1f}% a {INFO_FRONTEIRAS['min_mod_faixa'][1]:.1f}%")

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

def decodificar_parametros_cma(x_params):
    """Decodifica e limita o vetor x_params conforme PARAM_NAMES e LIMITES_CMA."""
    valores = {}
    for idx, nome in enumerate(PARAM_NAMES):
        lo, hi = LIMITES_CMA[idx]
        valores[nome] = float(np.clip(x_params[idx], lo, hi))
    min_mod_val = (valores["min_mod_pct"] / 100.0) if OTIMIZAR_MIN_MODULACAO else float(MIN_MODULACAO)
    margem_desliga = valores["margem_sprint_desliga"]
    margem_liga = valores["margem_sprint_liga"]
    return {
        "b1_lim": valores.get("b1_lim"),
        "b2_lim": valores["b2_lim"],
        "b3_lim": valores["b3_lim"],
        "b4_lim": valores.get("b4_lim"),
        "rampa_b2": valores["rampa_b2"],
        "rampa_b3": valores["rampa_b3"],
        "antecip_b1": valores.get("antecip_b1"),
        "antecip_b4": valores.get("antecip_b4"),
        "peso_retomada": valores["peso_retomada"],
        "min_mod": float(min_mod_val),
        "margem_sprint_liga": float(margem_liga),
        "margem_sprint_desliga": float(margem_desliga),
        "fator_sprint": float(FATOR_SOBREMARCHA),
    }

def simular_controle_v4(x_params, override_vel_nominal=None, retornar_buffers=False):
    p = decodificar_parametros_cma(x_params)
    b1_lim = p["b1_lim"] if p["b1_lim"] is not None else 0.0
    antecip_b1 = p["antecip_b1"] if p["antecip_b1"] is not None else 0.0
    b2_lim = p["b2_lim"]
    b3_lim = p["b3_lim"]
    b4_lim = p["b4_lim"] if p["b4_lim"] is not None else 0.0
    antecip_b4 = p["antecip_b4"] if p["antecip_b4"] is not None else 0.0
    rampa_b2 = p["rampa_b2"]
    rampa_b3 = p["rampa_b3"]
    peso_retomada = p["peso_retomada"]
    min_mod = p["min_mod"]
    margem_sprint_liga = p["margem_sprint_liga"]
    margem_sprint_desliga = p["margem_sprint_desliga"]
    fator_sprint = p["fator_sprint"]

    vel_nominal = override_vel_nominal if override_vel_nominal is not None else VELOCIDADE_NOMINAL_ECH
    v_nominal = vel_nominal * MAX_MODULACAO
    v_sprint  = vel_nominal * fator_sprint
    v_reduz   = vel_nominal * min_mod
    v_reduz_profundo = vel_nominal * MIN_MOD_PROFUNDA

    if TEM_B1:
        deficit_alimentacao_entrada = np.where(v_in_real_hist < vel_nominal, np.clip((vel_nominal - v_in_real_hist) / (0.25 * vel_nominal), 0.0, 1.0), 0.0)
        b1_alerta_puro = vec_trapezoidal(b1_hist, -1, 0, b1_lim, b1_lim + antecip_b1)
        w_ff_b1 = np.where(b2_hist > b2_lim, b1_alerta_puro * deficit_alimentacao_entrada, b1_alerta_puro)
    else:
        w_ff_b1 = np.zeros_like(b2_hist)

    if TEM_B4:
        b4_alerta = vec_trapezoidal(b4_hist, b4_lim - antecip_b4, b4_lim, 100, 101)
    else:
        b4_alerta = np.zeros_like(b2_hist)

    mu_acelerando_jusante = np.clip((trend_vout_hist - 20.0) / 100.0, 0.0, 1.0)

    if USAR_MALHA_FECHADA_V5:
        v_otim_l, v_bruta_l, b2_sim_l, b3_sim_l = simular_malha_fechada_v5(
            b2_raw=b2_raw,
            b3_raw=b3_raw,
            v_ech_real=v_ech_real_hist,
            v_in_real=v_in_real_hist,
            v_out_real=v_out_real_hist,
            w_ff_b1=w_ff_b1,
            b4_alerta=b4_alerta,
            mu_acelerando_jusante=mu_acelerando_jusante,
            mascara_parada_longa=mascara_parada_longa,
            vel_nominal=vel_nominal,
            v_nominal=v_nominal,
            v_sprint=v_sprint,
            v_reduz=v_reduz,
            v_reduz_profundo=v_reduz_profundo,
            b2_lim=b2_lim,
            b3_lim=b3_lim,
            rampa_b2=rampa_b2,
            rampa_b3=rampa_b3,
            peso_retomada=peso_retomada,
            margem_sprint_liga=margem_sprint_liga,
            margem_sprint_desliga=margem_sprint_desliga,
            b3_teto_seguro=B3_TETO_SEGURO,
            tem_b1=TEM_B1,
            tem_b4=TEM_B4,
            habilitar_mod_profunda=HABILITAR_MODULACAO_PROFUNDA,
            max_rampa_subida=MAX_RAMPA_SUBIDA_PASSO,
            max_rampa_descida=MAX_RAMPA_DESCIDA_PASSO,
            dt_s=time_step,
            alpha_ewma=ALPHA_FILTRO_BUFFER,
            c_b2=C_B2_GARRAFAS,
            c_b3=C_B3_GARRAFAS,
            limiar_manut_cph=LIMIAR_VELOCIDADE_MANUTENCAO,
        )
        v_otimizada = np.array(v_otim_l, dtype=float)
        v_sug_bruta = np.array(v_bruta_l, dtype=float)
        b2_eval = np.array(b2_sim_l, dtype=float)
        b3_eval = np.array(b3_sim_l, dtype=float)
    else:
        # 1. Pertinências dos Buffers Filtrados (Malha Aberta Legado)
        b2_baixo  = vec_trapezoidal(b2_hist, -1, 0, b2_lim - rampa_b2, b2_lim)
        b2_normal = vec_trapezoidal(b2_hist, b2_lim - rampa_b2, b2_lim, 100, 101)
        b3_normal = vec_trapezoidal(b3_hist, -1, 0, b3_lim, b3_lim + rampa_b3)
        b3_alto   = vec_trapezoidal(b3_hist, b3_lim, b3_lim + rampa_b3, 100, 101)

        # 3. Balanço de Massa e Tendência de Aceleração da Máquina da Frente
        deficit_escoamento_saida = np.where(v_out_real_hist < vel_nominal, np.clip((vel_nominal - v_out_real_hist) / (0.25 * vel_nominal), 0.0, 1.0), 0.0)
        urgencia_b3 = np.maximum(deficit_escoamento_saida, np.clip((b3_hist - 75.0) / 10.0, 0.0, 1.0))
        w_saida_cheia = np.where(
            b3_hist >= B3_TETO_SEGURO,
            b3_alto,
            b3_alto * urgencia_b3 * (1.0 - peso_retomada * mu_acelerando_jusante)
        )
        w_retomada_sinc = np.where(
            b3_hist >= B3_TETO_SEGURO,
            0.0,
            b3_alto * (peso_retomada * mu_acelerando_jusante)
        )

        # Feedforward B4 acoplado ao escoamento do Pasteurizador
        w_ff_b4 = np.where(b3_hist < 75.0, b4_alerta * deficit_escoamento_saida, b4_alerta) if TEM_B4 else np.zeros_like(b2_hist)

        # 4. Condição de Sprint / Sobrevelocidade com Histerese Dinâmica otimizada pelo CMA-ES (sem piso fixo hardcoded)
        b2_sprint_off = float(min(56.0, max(b2_lim + 2.0, b2_lim + margem_sprint_desliga)))
        b2_sprint_on = float(min(60.0, max(b2_sprint_off + 4.0, b2_lim + margem_sprint_liga)))
        b3_sprint_on = float(max(50.0, b3_lim - 8.0))
        b3_sprint_off = float(np.clip(b3_lim - 1.0, 48.0, B3_TETO_SEGURO))
        limiar_folga_b3 = float(min(50.0, max(35.0, 0.55 * b3_lim)))

        b3_folgado_arr = (b3_hist <= limiar_folga_b3)
        saida_apta_arr = b3_folgado_arr | (v_out_real_hist >= 0.85 * vel_nominal)
        trava_sprint_ok = (v_ech_real_hist >= 0.995 * vel_nominal)
        cond_entrada_arr = (b2_hist >= b2_sprint_on) & (b3_hist <= b3_sprint_on) & saida_apta_arr & (w_ff_b1 == 0.0) & (b4_alerta == 0.0) & trava_sprint_ok
        cond_corte_arr = (b2_hist <= b2_lim) | (b3_hist >= b3_lim) | ((~b3_folgado_arr) & (v_out_real_hist < 0.70 * vel_nominal)) | (w_ff_b1 >= 0.25) | (b4_alerta >= 0.25) | (~trava_sprint_ok)
        cond_saida_arr = (b2_hist < b2_sprint_off) | (b3_hist > b3_sprint_off) | (~saida_apta_arr) | (w_ff_b1 > 0.0) | (b4_alerta > 0.05) | (~trava_sprint_ok)

        w_sprint = np.zeros_like(b2_hist, dtype=float)
        sprint_at = False
        for i in range(len(b2_hist)):
            if not sprint_at:
                if cond_entrada_arr[i]:
                    sprint_at = True
            else:
                if cond_corte_arr[i] or cond_saida_arr[i]:
                    sprint_at = False
            if sprint_at:
                w_sprint[i] = 1.0

        # ESTÁGIO 2: MODULAÇÃO PROFUNDA (Gargalo Severo de Jusante)
        if HABILITAR_MODULACAO_PROFUNDA:
            limiar_b3_profundo = np.maximum(75.0, b3_lim)
            mu_b3_critico = vec_trapezoidal(b3_hist, limiar_b3_profundo, np.minimum(95.0, limiar_b3_profundo + 10.0), 100.0, 101.0)
            mu_saida_lenta = np.where(v_out_real_hist < 0.70 * vel_nominal, np.clip((0.70 * vel_nominal - v_out_real_hist) / (0.20 * vel_nominal), 0.0, 1.0), 0.0)
            urgencia_profunda = np.where(b3_hist >= 85.0, np.maximum(mu_saida_lenta, np.clip((b3_hist - 85.0) / 10.0, 0.0, 1.0)), mu_saida_lenta)
            w_mod_profunda = mu_b3_critico * urgencia_profunda * (1.0 - peso_retomada * mu_acelerando_jusante)
        else:
            w_mod_profunda = np.zeros_like(b3_hist)

        w_saida_leve = np.maximum(0.0, w_saida_cheia - w_mod_profunda)
        w_entrada_vazia = b2_baixo
        w_normal = np.minimum(b2_normal, b3_normal) * (1.0 - w_sprint)

        num = (w_entrada_vazia * v_reduz) + \
              (w_saida_leve * v_reduz) + \
              (w_mod_profunda * v_reduz_profundo) + \
              (w_retomada_sinc * v_nominal) + \
              (w_ff_b4 * v_reduz) + \
              (w_normal * v_nominal) + \
              (w_sprint * v_sprint)
        den = w_entrada_vazia + w_saida_leve + w_mod_profunda + w_retomada_sinc + w_ff_b4 + w_normal + w_sprint

        if TEM_B1:
            num += (w_ff_b1 * v_reduz)
            den += w_ff_b1

        den_safe = np.where(den == 0, 1.0, den)
        v_sug_bruta = np.where(den == 0, v_nominal, num / den_safe)
        v_piso_efetivo = np.where((w_mod_profunda > 0.01) & HABILITAR_MODULACAO_PROFUNDA, min(v_reduz, v_reduz_profundo), v_reduz)
        v_sug_bruta = np.clip(v_sug_bruta, v_piso_efetivo, v_sprint)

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
                        v_atual += min(delta, MAX_RAMPA_SUBIDA_PASSO)
                    elif delta < 0:
                        v_atual -= min(abs(delta), MAX_RAMPA_DESCIDA_PASSO)
                    else:
                        v_atual = alvo
            v_otimizada[i] = v_atual

        b2_eval = b2_hist
        b3_eval = b3_hist

    # Métricas de Função Objetivo
    fator_porte = vel_nominal / 90000.0
    producao = np.sum(v_otimizada) / 3600.0 * time_step
    paradas_soco = np.sum((v_otimizada > (vel_nominal * min_mod + 500.0)) & ((b2_eval <= LIMITE_FALTA_CLP) | (b3_eval >= LIMITE_ACUMULO_CLP)))
    penalidade_acel = np.sum((np.diff(v_otimizada) / 1000.0) ** 2) * (fator_porte ** 0.5)

    # Risco de estresse no buffer: operar em alta modulação quando o buffer está em nível de perigo
    stress_critico = np.maximum(0.0, (v_otimizada - 0.75 * vel_nominal) / (0.25 * vel_nominal))
    penalidade_stress_buffer = np.sum(((b2_eval <= LIMITE_FALTA_CLP) | (b3_eval >= B3_TETO_SEGURO)) * stress_critico) * 200.0 * fator_porte

    # Risco iminente de intertravamento físico do CLP
    amostras_intertrav_iminente = np.sum(((b2_eval <= max(8.0, LIMITE_FALTA_CLP - 2.0)) | (b3_eval >= LIMITE_ACUMULO_CLP)) & (v_otimizada > 0.82 * vel_nominal))
    penalidade_intertrav = amostras_intertrav_iminente * 1200.0 * fator_porte

    penalidade_bounds = 0.0
    for i, val in enumerate(x_params):
        inf, sup = LIMITES_CMA[i]
        escala = max(1e-4, sup - inf)
        peso_param = 100000.0 / (escala ** 2)
        if val < inf: penalidade_bounds += ((inf - val) ** 2) * peso_param
        if val > sup: penalidade_bounds += ((val - sup) ** 2) * peso_param

    # Penalidade suave se a zona morta da histerese de Sprint for menor que 4%
    if margem_sprint_liga < (margem_sprint_desliga + 4.0):
        penalidade_bounds += ((margem_sprint_desliga + 4.0 - margem_sprint_liga) ** 2) * 5000.0

    score = producao - (paradas_soco * 2500.0 * fator_porte) - (penalidade_acel * 15.0) - penalidade_stress_buffer - penalidade_intertrav - (penalidade_bounds * fator_porte)
    if retornar_buffers:
        return score, producao, v_otimizada, v_sug_bruta, b2_eval, b3_eval
    return score, producao, v_otimizada, v_sug_bruta

# Função wrapper para o CMA-ES
def obj_cma(params):
    score, prod, v_otim, _ = simular_controle_v4(params)
    return score

# =====================================================================
# 4. ALGORITMO DE OTIMIZAÇÃO CMA-ES
# =====================================================================
def cma_es(func, x0, sigma0=1.5, max_iter=150, seed=42, min_iter=50, paciencia=25, sigma_tol=0.15, n_workers=None):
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
    score_ref_estag = -np.inf
    geracoes_sem_melhora = 0

    if n_workers is None:
        n_workers = min(4, max(1, (os.cpu_count() or 1) // 2))
    workers_eff = min(lam, max(1, int(n_workers)))

    pool = None
    if workers_eff > 1 and "fork" in mp.get_all_start_methods():
        try:
            pool = mp.get_context("fork").Pool(processes=workers_eff)
        except Exception:
            pool = None

    print(f"\n{'='*75}")
    print(f" INICIANDO OTIMIZAÇÃO CMA-ES V4 | {n} PARÂMETROS REAIS | Gerações: {max_iter} | Núcleos: {workers_eff if pool else 1}")
    print(f"{'='*75}")

    try:
        for gen in range(max_iter):
            arz = rng.standard_normal((lam, n))
            arx = xmean + sigma * (arz @ (B * D).T)

            if pool is not None:
                try:
                    fitness = np.array(pool.map(func, [arx[i] for i in range(lam)]), dtype=float)
                except Exception:
                    pool.close()
                    pool.join()
                    pool = None
                    fitness = np.array([func(arx[i]) for i in range(lam)], dtype=float)
            else:
                fitness = np.array([func(arx[i]) for i in range(lam)], dtype=float)

            idx = np.argsort(fitness)[::-1]

            if fitness[idx[0]] > melhor_score:
                melhor_score = fitness[idx[0]]
                melhor_x = arx[idx[0]].copy()

            historico_scores.append(melhor_score)

            limiar_melhora = max(100.0, abs(score_ref_estag) * 1e-4) if np.isfinite(score_ref_estag) else 100.0
            if (not np.isfinite(score_ref_estag)) or (melhor_score - score_ref_estag) > limiar_melhora:
                score_ref_estag = melhor_score
                geracoes_sem_melhora = 0
            else:
                geracoes_sem_melhora += 1

            if gen % 10 == 0 or gen == max_iter - 1:
                print(f" Geração {gen:3d} | Melhor Fitness: {melhor_score:,.1f} | σ: {sigma:.4f}")

            if (gen + 1) >= min_iter and geracoes_sem_melhora >= paciencia and sigma < sigma_tol:
                print(f" ✓ Convergência atingida na geração {gen} (estagnação por {geracoes_sem_melhora} gerações com σ={sigma:.4f} < {sigma_tol}). Encerrando antecipadamente.")
                break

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
    finally:
        if pool is not None:
            pool.close()
            pool.join()

    return melhor_x, melhor_score, historico_scores

# Ponto de Partida Inicial gerado dinamicamente das fronteiras físicas
x_inicial = np.array(X0_CMA, dtype=float)

melhores_params, melhor_score, hist_scores = cma_es(
    func=obj_cma,
    x0=x_inicial,
    sigma0=1.8,
    max_iter=200,
    n_workers=NUCLEOS_OTIMIZADOR,
)

# Execução final com os melhores parâmetros
_, producao_otimizada, v_sug_final, v_alvo_bruta, b2_sim_final, b3_sim_final = simular_controle_v4(
    melhores_params, retornar_buffers=True
)

# =====================================================================
# 5. DIAGNÓSTICO DE CAUSA-RAIZ (CÓDIGOS DE MOTIVO / ENUM)
# =====================================================================
p_opt = decodificar_parametros_cma(melhores_params)
b1_opt = p_opt["b1_lim"]
b2_opt = p_opt["b2_lim"]
b3_opt = p_opt["b3_lim"]
b4_opt = p_opt["b4_lim"]
rampa_b2_opt = p_opt["rampa_b2"]
rampa_b3_opt = p_opt["rampa_b3"]
antecip_b1_opt = p_opt["antecip_b1"]
antecip_b4_opt = p_opt["antecip_b4"]
peso_retomada_opt = p_opt["peso_retomada"]
min_mod_opt = p_opt["min_mod"]
margem_sprint_desliga_opt = p_opt["margem_sprint_desliga"]
margem_sprint_liga_opt = float(max(margem_sprint_desliga_opt + 4.0, p_opt["margem_sprint_liga"]))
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
    b2_r_i = b2_sim_final[i]
    b3_r_i = b3_sim_final[i]
    if v == 0.0:
        if b2_r_i <= 10.0 and b3_r_i >= 90.0:
            m_id = 90  # PARADA_SEGURANCA_BUFFER
        elif b2_r_i <= 10.0:
            m_id = 91  # PARADA_INTERTRAV_ENTRADA_ECI
        elif b3_r_i >= 90.0:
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
        elif HABILITAR_MODULACAO_PROFUNDA and v <= (VELOCIDADE_NOMINAL_ECH * min_mod_opt + 500.0) and b3_r_i >= b3_opt and (v <= VELOCIDADE_NOMINAL_ECH * MIN_MOD_PROFUNDA + 2000.0):
            m_id = 26  # GARGALO_CRITICO_JUSANTE_ESTAGIO2
        elif b2_r_i < b2_opt and b3_r_i > b3_opt:
            m_id = 30  # CONFLITO_ENTRADA_SAIDA
        elif b3_r_i > b3_opt and trend_vout_hist[i] > 20.0:
            m_id = 25  # RETOMADA_ACELERANDO_JUSANTE
        elif b3_r_i > b3_opt:
            m_id = 20  # ACUMULO_SAIDA_B3
        elif b2_r_i < b2_opt:
            m_id = 10  # FALTA_ENTRADA_B2
        elif v_out_real_hist[i] < 0.85 * VELOCIDADE_NOMINAL_ECH:
            m_id = 80  # MAQUINA_JUSANTE_LENTA
        elif v_in_real_hist[i] < 0.85 * VELOCIDADE_NOMINAL_ECH:
            m_id = 70  # MAQUINA_MONTANTE_LENTA
        elif TEM_B4 and b4_opt is not None and b4_hist[i] > b4_opt:
            m_id = 50  # FEEDFORWARD_ALERTA_B4
        elif TEM_B1 and b1_opt is not None and b1_hist[i] < b1_opt:
            m_id = 40  # FEEDFORWARD_ALERTA_B1
        else:
            m_id = 20 if (b3_r_i - b3_opt) > (b2_opt - b2_r_i) else 10

    motivos_id[i] = m_id
    info = mapa_motivos.get(str(m_id), {"codigo": "MODULANDO"})
    motivos_cod.append(info.get("codigo", "MODULANDO"))

# Detecção automática do platô de rastejo e calibração de taxa_risco / custo_parada_gf no CSV histórico
corte_detectado = calcular_corte_parada_hist(v_ech_real_hist, VELOCIDADE_NOMINAL_ECH)
try:
    cal_med = calibrar_metricas_medidor_csv(
        ts_series=df["Timestamp"],
        v_ech=v_ech_real_hist,
        v_in=v_in_real_hist,
        v_out=v_out_real_hist,
        b1=b1_raw,
        b2=b2_raw,
        b3=b3_raw,
        b4=b4_raw,
        b1_lim=b1_opt,
        b2_lim=b2_opt,
        b3_lim=b3_opt,
        b4_lim=b4_opt,
        vel_nom=VELOCIDADE_NOMINAL_ECH,
        limiar_parada_cph=corte_detectado,
        status_arr=status_maquina_arr,
        tem_b1=TEM_B1,
        tem_b4=TEM_B4,
        default_time_step=float(time_step),
    )
    print(
        f"➔ Medidor calibrado via histórico ({cal_med['horas_ativas_hist']:.1f}h ativas): "
        f"taxa_risco={cal_med['taxa_risco_zona_parada']:.4f} ({cal_med['falhas_criticas_hist']}/{cal_med['incursoes_criticas_hist']}) | "
        f"custo_parada_gf={cal_med['custo_medio_parada_gf']:.1f} gf ({cal_med['eventos_evitaveis_hist']} eventos)"
    )
except Exception as e_cal:
    print(f"⚠️ Aviso ao calibrar métricas do medidor pelo CSV (usando padrão): {e_cal}")
    cal_med = {
        "taxa_risco_zona_parada": 0.12,
        "custo_medio_parada_gf": 1500.0,
        "incursoes_criticas_hist": 0,
        "defesas_criticas_hist": 0,
        "falhas_criticas_hist": 0,
        "eventos_evitaveis_hist": 0,
        "gf_evitaveis_hist": 0.0,
        "horas_ativas_hist": 0.0,
        "paradas_evitaveis_por_hora_hist": 0.0,
        "calibrado_taxa_risco": False,
        "calibrado_custo_parada": False,
        "calibrado_do_csv": False,
    }

# Salvar parâmetros otimizados em JSON
parametros_json = {
    "tem_b1": TEM_B1,
    "tem_b4": TEM_B4,
    "b1_lim": round(b1_opt, 2) if b1_opt is not None else None,
    "b2_lim": round(b2_opt, 2),
    "b3_lim": round(b3_opt, 2),
    "b4_lim": round(b4_opt, 2) if b4_opt is not None else None,
    "rampa_b2": round(rampa_b2_opt, 2),
    "rampa_b3": round(rampa_b3_opt, 2),
    "antecipacao_b1": round(antecip_b1_opt, 2) if antecip_b1_opt is not None else None,
    "antecipacao_b4": round(antecip_b4_opt, 2) if antecip_b4_opt is not None else None,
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
    "velocidade_nominal_calculada": int(VELOCIDADE_NOMINAL_ECH),
    "velocidade_sprint_cph": round(VELOCIDADE_SPRINT_CPH, 1),
    "fator_sprint": round(fator_sprint_opt, 6),
    "margem_sprint_b2_liga": round(margem_sprint_liga_opt, 2),
    "margem_sprint_b2_desliga": round(margem_sprint_desliga_opt, 2),
    "velocidade_corte_parada_cph": float(corte_detectado),
    "taxa_risco_zona_parada": float(cal_med["taxa_risco_zona_parada"]),
    "custo_medio_parada_gf": float(cal_med["custo_medio_parada_gf"]),
}

# 1. Garante pastas de saida e salva parametros_controle_v4.json no perfil e na raiz
os.makedirs(pasta_entrada, exist_ok=True)
os.makedirs(pasta_saida, exist_ok=True)
os.makedirs(pasta_graficos, exist_ok=True)
os.makedirs(pasta_relatorios, exist_ok=True)

caminho_params_perfil = os.path.join(pasta_saida, "parametros_controle_v4.json")
with open(caminho_params_perfil, "w", encoding="utf-8") as f:
    json.dump(parametros_json, f, indent=4)
copiar_arquivo_seguro(caminho_params_perfil, os.path.join(BASE_DIR, "parametros_controle_v4.json"))
print(f"➔ Parâmetros salvos no perfil '{caminho_params_perfil}' e sincronizados na raiz.")

# 2. Sincronização automática no config_opc_v4.json (perfil e raiz)
caminho_opc_perfil = os.path.join(pasta_entrada, "config_opc_v4.json")
caminho_opc_raiz = os.path.join(BASE_DIR, "config_opc_v4.json")
caminho_opc_leitura = caminho_opc_perfil if os.path.exists(caminho_opc_perfil) else caminho_opc_raiz

if os.path.exists(caminho_opc_leitura):
    try:
        with open(caminho_opc_leitura, "r", encoding="utf-8") as f_opc:
            cfg_opc = json.load(f_opc)
        modificado = False
        if "identificacao_linha" in cfg_opc and isinstance(cfg_opc["identificacao_linha"], dict):
            cfg_opc["identificacao_linha"]["fabrica"] = str(unidade)
            cfg_opc["identificacao_linha"]["linha"] = str(linha)
            modificado = True
        if "telemetria_influx" in cfg_opc and isinstance(cfg_opc["telemetria_influx"], dict):
            med_base = normalizar_nome_tabela(unidade, linha, "_v4")
            cfg_opc["telemetria_influx"]["measurement_destino"] = med_base
            cfg_opc["telemetria_influx"]["measurement_medidor"] = f"{med_base}_medidor"
            sinal_opc = cfg_opc.get("telemetria_influx", {}).get("sinal_trava_aberta", 0)
            try:
                sinal_opc_inv = int(sinal_opc) == 1
            except (TypeError, ValueError):
                sinal_opc_inv = str(sinal_opc).strip().lower() in ["true", "1", "yes", "sim"]
            trava_inv = (
                bool(cfg["Trava_Entrada_Invertida"])
                if ("cfg" in locals() and isinstance(cfg, dict) and "Trava_Entrada_Invertida" in cfg)
                else (bool(cfg_opc.get("maquinas", {}).get("trava_entrada_invertida", False)) or sinal_opc_inv)
            )
            cfg_opc["telemetria_influx"]["velocidade_quando_trava_acionada"] = float(corte_detectado)
            cfg_opc["telemetria_influx"]["taxa_risco_zona_parada"] = float(cal_med["taxa_risco_zona_parada"])
            cfg_opc["telemetria_influx"]["custo_medio_parada_gf"] = float(cal_med["custo_medio_parada_gf"])
            cfg_opc["telemetria_influx"].pop("limiar_parada_cph", None)
            cfg_opc["telemetria_influx"].pop("limiar_regime_off_cph", None)
            cfg_opc["telemetria_influx"].pop("min_horas_off_baseline", None)
            cfg_opc["telemetria_influx"]["sinal_trava_aberta"] = 1 if trava_inv else 0
            cfg_opc["telemetria_influx"].pop("trava_aberta_sinal", None)
            modificado = True
        if "maquinas" in cfg_opc and isinstance(cfg_opc["maquinas"], dict):
            cfg_opc["maquinas"]["velocidade_nominal"] = float(VELOCIDADE_NOMINAL_ECH)
            if "cfg" in locals() and isinstance(cfg, dict):
                if "Col_Status_Maquina" in cfg and cfg["Col_Status_Maquina"]:
                    cfg_opc["maquinas"]["tag_status_maquina"] = str(cfg["Col_Status_Maquina"])
            cfg_opc["maquinas"]["trava_entrada_invertida"] = bool(trava_inv) if "trava_inv" in locals() else bool(cfg_opc["maquinas"].get("trava_entrada_invertida", False))
            modificado = True
        if "controle" in cfg_opc and isinstance(cfg_opc["controle"], dict):
            cfg_opc["controle"]["fator_sprint"] = round(fator_sprint_opt, 6)
            cfg_opc["controle"]["velocidade_sprint_cph"] = round(VELOCIDADE_SPRINT_CPH, 1)
            cfg_opc["controle"]["margem_sprint_b2_liga"] = round(margem_sprint_liga_opt, 2)
            cfg_opc["controle"]["margem_sprint_b2_desliga"] = round(margem_sprint_desliga_opt, 2)
            cfg_opc["controle"]["tempo_rampa_subida_s"] = float(TEMPO_RAMPA_SUBIDA_S)
            cfg_opc["controle"]["tempo_rampa_descida_s"] = float(TEMPO_RAMPA_DESCIDA_S)
            cfg_opc["controle"]["banda_morta_cph"] = float(BANDA_MORTA_CPH)
            modificado = True
        if modificado:
            with open(caminho_opc_perfil, "w", encoding="utf-8") as f_opc:
                json.dump(cfg_opc, f_opc, indent=2, ensure_ascii=False)
            copiar_arquivo_seguro(caminho_opc_perfil, caminho_opc_raiz)
            print(f"➔ 'config_opc_v4.json' atualizado com measurement='{normalizar_nome_tabela(unidade, linha, '_v4')}' e sincronizado na raiz.")
            try:
                from gravador_grafana_v4 import sincronizar_dashboards_grafana
                tel_opc = cfg_opc.get("telemetria_influx", {})
                med_dest = tel_opc.get("measurement_destino") or normalizar_nome_tabela(unidade, linha, "_v4")
                med_med = tel_opc.get("measurement_medidor") or f"{med_dest}_medidor"
                sincronizar_dashboards_grafana(BASE_DIR, med_dest, med_med, pasta_saida=pasta_saida)
                print(f"➔ Dashboards Grafana sincronizados para '{med_dest}' e '{med_med}'.")
            except Exception as e_dash:
                print(f"⚠️ Aviso ao sincronizar dashboards Grafana: {e_dash}")
    except Exception as e:
        print(f"⚠️ Aviso ao sincronizar 'config_opc_v4.json': {e}")

# 3. Sincronização automática do piso de modulação no config_colunas.json (perfil e raiz)
caminho_col_perfil = os.path.join(pasta_entrada, "config_colunas.json")
caminho_col_raiz = os.path.join(BASE_DIR, "config_colunas.json")
caminho_col_leitura = caminho_col_perfil if os.path.exists(caminho_col_perfil) else caminho_col_raiz

if os.path.exists(caminho_col_leitura):
    try:
        with open(caminho_col_leitura, "r", encoding="utf-8") as f_cfg:
            cfg_col = json.load(f_cfg)
        cfg_col["unidade"] = str(unidade)
        cfg_col["linha"] = str(linha)
        cfg_col["Grafana_Measurement"] = normalizar_nome_tabela(unidade, linha)
        cfg_col["Min_Modulacao"] = round(min_mod_opt, 3)
        cfg_col["Velocidade_Sprint_CPH"] = round(VELOCIDADE_SPRINT_CPH, 1)
        cfg_col["Fator_Sobremarcha"] = round(fator_sprint_opt, 6)
        cfg_col.pop("Otimizar_Min_Modulacao", None)
        cfg_col.pop("Min_Modulacao_Min", None)
        cfg_col.pop("Min_Modulacao_Max", None)
        cfg_col.pop("Faixa_Busca_Modulacao_Min", None)
        cfg_col.pop("Faixa_Busca_Modulacao_Max", None)
        with open(caminho_col_perfil, "w", encoding="utf-8") as f_cfg:
            json.dump(cfg_col, f_cfg, indent=2, ensure_ascii=False)
        copiar_arquivo_seguro(caminho_col_perfil, caminho_col_raiz)
        print(f"➔ 'config_colunas.json' atualizado com tabela='{normalizar_nome_tabela(unidade, linha)}' e sincronizado na raiz.")
    except Exception as e:
        print(f"⚠️ Aviso ao atualizar 'config_colunas.json': {e}")

# 4. Atualizar perfil_ativo.json na raiz
try:
    with open(os.path.join(BASE_DIR, "perfil_ativo.json"), "w", encoding="utf-8") as f_pa:
        json.dump({"unidade": unidade, "linha": linha}, f_pa, indent=2, ensure_ascii=False)
    print(f"➔ Perfil ativo registrado: {unidade} (Linha {linha}).")
except Exception as e:
    print(f"⚠️ Aviso ao registrar 'perfil_ativo.json': {e}")

# =====================================================================
# 6. GERAÇÃO AUTOMÁTICA DE CÓDIGO AUTÔNOMO E CONTROLADORES LIVE
# =====================================================================
caminho_tpl_funcao = os.path.join(BASE_DIR, "templates", "funcao_controle_v4.template.py")
caminho_tpl_live = os.path.join(BASE_DIR, "templates", "controlador_velocidade_live_v4.template.py")
caminho_tpl_graf = os.path.join(BASE_DIR, "templates", "controlador_velocidade_grafana_v4.template.py")

# 1. Gerar funcao_controle_v4.py
with open(caminho_tpl_funcao, "r", encoding="utf-8") as f:
    cod_funcao = f.read()

cod_funcao = (
    cod_funcao
    .replace("__DATA_GERACAO__", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    .replace("__VEL_NOMINAL__", str(int(VELOCIDADE_NOMINAL_ECH)))
    .replace("__TEM_B1__", "True" if TEM_B1 else "False")
    .replace("__TEM_B4__", "True" if TEM_B4 else "False")
    .replace("__B1_OPT__", f"{b1_opt:.2f}" if b1_opt is not None else "None")
    .replace("__B2_OPT__", f"{b2_opt:.2f}")
    .replace("__B3_OPT__", f"{b3_opt:.2f}")
    .replace("__B4_OPT__", f"{b4_opt:.2f}" if b4_opt is not None else "None")
    .replace("__RAMPA_B2_OPT__", f"{rampa_b2_opt:.2f}")
    .replace("__RAMPA_B3_OPT__", f"{rampa_b3_opt:.2f}")
    .replace("__ANTECIP_B1_OPT__", f"{antecip_b1_opt:.2f}" if antecip_b1_opt is not None else "None")
    .replace("__ANTECIP_B4_OPT__", f"{antecip_b4_opt:.2f}" if antecip_b4_opt is not None else "None")
    .replace("__MIN_MOD_OPT__", f"{min_mod_opt:.3f}")
    .replace("__PESO_RETOMADA_OPT__", f"{peso_retomada_opt:.3f}")
    .replace("__FATOR_SPRINT_OPT__", f"{fator_sprint_opt:.6f}")
    .replace("__MARGEM_SPRINT_B2_LIGA__", f"{margem_sprint_liga_opt:.2f}")
    .replace("__MARGEM_SPRINT_B2_DESLIGA__", f"{margem_sprint_desliga_opt:.2f}")
    .replace("__TEMPO_RAMPA_SUBIDA_S__", f"{TEMPO_RAMPA_SUBIDA_S:.1f}")
    .replace("__TEMPO_RAMPA_DESCIDA_S__", f"{TEMPO_RAMPA_DESCIDA_S:.1f}")
    .replace("__PCT_RAMPA_SUBIDA__", f"{PCT_RAMPA_SUBIDA:.4f}")
    .replace("__PCT_RAMPA_DESCIDA__", f"{PCT_RAMPA_DESCIDA:.4f}")
    .replace("__MAX_RAMPA__", f"{MAX_RAMPA_SUBIDA:.1f}")
    .replace("__ALPHA_EWMA__", f"{ALPHA_FILTRO_BUFFER:.2f}")
)
caminho_funcao_perfil = os.path.join(pasta_saida, "funcao_controle_v4.py")
with open(caminho_funcao_perfil, "w", encoding="utf-8") as f:
    f.write(cod_funcao)
copiar_arquivo_seguro(caminho_funcao_perfil, os.path.join(BASE_DIR, "funcao_controle_v4.py"))
print("➔ Função autônoma gerada no perfil e sincronizada em 'funcao_controle_v4.py'.")

# 2. Gerar controlador_velocidade_live_v4.py
with open(caminho_tpl_live, "r", encoding="utf-8") as f:
    cod_live = f.read()

cod_live = (
    cod_live
    .replace("__VEL_NOMINAL__", str(int(VELOCIDADE_NOMINAL_ECH)))
    .replace("__TEMPO_RAMPA_SUBIDA_S__", f"{TEMPO_RAMPA_SUBIDA_S:.1f}")
    .replace("__TEMPO_RAMPA_DESCIDA_S__", f"{TEMPO_RAMPA_DESCIDA_S:.1f}")
)
caminho_live_perfil = os.path.join(pasta_saida, "controlador_velocidade_live_v4.py")
with open(caminho_live_perfil, "w", encoding="utf-8") as f:
    f.write(cod_live)
copiar_arquivo_seguro(caminho_live_perfil, os.path.join(BASE_DIR, "controlador_velocidade_live_v4.py"))
print("➔ Simulador live gerado no perfil e sincronizado em 'controlador_velocidade_live_v4.py'.")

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
caminho_graf_perfil = os.path.join(pasta_saida, "controlador_velocidade_grafana_v4.py")
with open(caminho_graf_perfil, "w", encoding="utf-8") as f:
    f.write(cod_graf)
copiar_arquivo_seguro(caminho_graf_perfil, os.path.join(BASE_DIR, "controlador_velocidade_grafana_v4.py"))
print("➔ Controlador Grafana live gerado no perfil e sincronizado em 'controlador_velocidade_grafana_v4.py'.")

# 4. Gerar obter_dados_grafana_v4.py
caminho_tpl_obter = os.path.join(BASE_DIR, "templates", "obter_dados_grafana_v4.template.py")
if os.path.exists(caminho_tpl_obter):
    with open(caminho_tpl_obter, "r", encoding="utf-8") as f:
        cod_obter = f.read()

    tele_cfg = cfg_opc.get("telemetria_influx", {}) if 'cfg_opc' in locals() and isinstance(cfg_opc, dict) else {}
    g_url = cfg.get("Grafana_URL", tele_cfg.get("grafana_url", "http://10.46.12.163:3000")) if 'cfg' in locals() else "http://10.46.12.163:3000"
    g_bucket = cfg.get("Grafana_Bucket", tele_cfg.get("database", tele_cfg.get("bucket", "Segue"))) if 'cfg' in locals() else "Segue"
    g_meas = cfg.get("Grafana_Measurement", normalizar_nome_tabela(unidade, linha)) if 'cfg' in locals() else normalizar_nome_tabela(unidade, linha)
    g_ds = str(cfg.get("Grafana_Datasource", "17")) if 'cfg' in locals() else "17"
    g_output = cfg.get("Arquivo_Dados", "dados_completos_fabrica.csv") if 'cfg' in locals() else "dados_completos_fabrica.csv"
    g_linha = cfg_opc.get("identificacao_linha", {}).get("linha", linha) if 'cfg_opc' in locals() and isinstance(cfg_opc, dict) else linha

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
    caminho_obter_perfil = os.path.join(pasta_saida, "obter_dados_grafana_v4.py")
    with open(caminho_obter_perfil, "w", encoding="utf-8") as f:
        f.write(cod_obter)
    copiar_arquivo_seguro(caminho_obter_perfil, os.path.join(BASE_DIR, "obter_dados_grafana_v4.py"))
    print("➔ Extrator de dados gerado no perfil e sincronizado em 'obter_dados_grafana_v4.py'.")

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
    "Buffer_B2_Simulado": b2_sim_final,
    "Buffer_B3_Bruto": b3_raw,
    "Buffer_B3_Filtrado": b3_hist,
    "Buffer_B3_Simulado": b3_sim_final,
    "Tendencia_Aceleracao_Saida": trend_vout_hist
})
if TEM_B1:
    df_export["Buffer_B1_Filtrado"] = b1_hist
if TEM_B4:
    df_export["Buffer_B4_Filtrado"] = b4_hist

caminho_csv_otim = os.path.join(pasta_saida, "dados_velocidade_otimizada_v4.csv")
df_export.to_csv(caminho_csv_otim, index=False)
copiar_arquivo_seguro(caminho_csv_otim, os.path.join(BASE_DIR, "dados_velocidade_otimizada_v4.csv"))
print(f"➔ Base de dados com motivos exportada para '{caminho_csv_otim}' e sincronizada na raiz.")

# =====================================================================
# 8. GRÁFICOS DIÁRIOS COMPLETOS (PADRÃO V3: 15MIN RESAMPLE + FAIXAS COLORIDAS)
# =====================================================================
pasta_graf = pasta_graficos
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
    fig.suptitle(f"Controle de Velocidade Otimizado V4 - {unidade} L{linha} - (Dia: {dia})", fontsize=14, fontweight="bold")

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
ax.set_title(f"Curva de Convergência CMA-ES V4 - {unidade} L{linha} ({len(x_inicial)} Parâmetros)", fontweight="bold")
ax.set_xlabel("Geração")
ax.set_ylabel("Fitness Score")
ax.grid(True, linestyle="--", alpha=0.4)
plt.tight_layout()
caminho_convergencia = os.path.join(pasta_saida, "curva_convergencia_v4.png")
plt.savefig(caminho_convergencia, dpi=140)
plt.close(fig)
copiar_arquivo_seguro(caminho_convergencia, os.path.join(BASE_DIR, "curva_convergencia_v4.png"))
print(f"➔ Curva de convergência salva em '{caminho_convergencia}' e sincronizada na raiz.")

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
rel.append(f"   RELATÓRIO FINAL DO OTIMIZADOR DE VELOCIDADE V4: {unidade} (Linha {linha})   ")
rel.append("="*75)
rel.append(f"➔ Unidade / Cervejaria                  : {unidade}")
rel.append(f"➔ Linha de Produção                     : {linha}")
rel.append(f"➔ Tabela no Grafana (Measurement)       : {normalizar_nome_tabela(unidade, linha)}")
rel.append(f"➔ Tabela Telemetria V4                  : {normalizar_nome_tabela(unidade, linha, '_v4')}")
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
b2_desliga_efetivo = min(56.0, max(b2_opt + 2.0, b2_opt + margem_sprint_desliga_opt))
b2_liga_efetivo = min(60.0, max(b2_desliga_efetivo + 4.0, b2_opt + margem_sprint_liga_opt))
rel.append(f"➔ Histerese Sprint B2 (CMA-ES) : Liga >= {b2_liga_efetivo:.1f}% (+{margem_sprint_liga_opt:.1f}%) | Desliga < {b2_desliga_efetivo:.1f}% (+{margem_sprint_desliga_opt:.1f}%)")
rel.append(f"➔ Rampa Mecânica Máxima (Slew) : {MAX_RAMPA_CPH_PASSO:.0f} CPH por passo de 30s ({MAX_RAMPA_CPH_PASSO/30:.1f} CPH/s)")
rel.append(f"➔ Gatilho Falta Entrada (B2)   : < {b2_opt:.1f}% (Rampa: {rampa_b2_opt:.1f}%)")
rel.append(f"➔ Gatilho Acúmulo Saída (B3)   : > {b3_opt:.1f}% (Rampa: {rampa_b3_opt:.1f}%)")
if TEM_B1 and b1_opt is not None and antecip_b1_opt is not None:
    rel.append(f"➔ Feedforward Extremo B1       : < {b1_opt:.1f}% (Margem: {antecip_b1_opt:.1f}%)")
else:
    rel.append("➔ Feedforward Extremo B1       : [Desativado / Topologia sem B1]")
if TEM_B4 and b4_opt is not None and antecip_b4_opt is not None:
    rel.append(f"➔ Feedforward Extremo B4       : > {b4_opt:.1f}% (Margem: {antecip_b4_opt:.1f}%)")
else:
    rel.append("➔ Feedforward Extremo B4       : [Desativado / Topologia sem B4]")
rel.append(f"➔ Fator Retomada Sincronizada  : {peso_retomada_opt*100:.1f}% de alívio quando a jusante está acelerando")
rel.append("")
rel.append("[CALIBRAÇÃO AUTOMÁTICA DO MEDIDOR DE GANHO (HISTÓRICO)]")
rel.append(f"➔ Horas Ativas Auditadas        : {cal_med['horas_ativas_hist']:.1f} h (Corte parada: {corte_detectado:,.0f} CPH)")
rel.append(f"➔ Incursões Críticas / Falhas  : {cal_med['incursoes_criticas_hist']:,} incursões | {cal_med['defesas_criticas_hist']:,} defesas | {cal_med['falhas_criticas_hist']:,} falhas")
rel.append(f"➔ Taxa de Risco (Zona Crítica) : {cal_med['taxa_risco_zona_parada']:.4f} ({cal_med['taxa_risco_zona_parada']*100:.2f}%){' [Histórico CSV]' if cal_med['calibrado_taxa_risco'] else ' [Padrão 0.12]'}")
rel.append(f"➔ Eventos Evitáveis / Hora     : {cal_med['eventos_evitaveis_hist']:,} eventos ({cal_med['paradas_evitaveis_por_hora_hist']:.2f}/h) | Perda: {cal_med['gf_evitaveis_hist']:,.1f} gf")
rel.append(f"➔ Custo Médio por Parada       : {cal_med['custo_medio_parada_gf']:,.1f} gf/parada{' [Histórico CSV]' if cal_med['calibrado_custo_parada'] else ' [Padrão 1500.0]'}")
rel.append(f"➔ Ganho Médio por Defesa       : {cal_med['taxa_risco_zona_parada'] * cal_med['custo_medio_parada_gf']:,.1f} gf")
rel.append("="*75)

relatorio_texto = "\n".join(rel)
print("\n" + relatorio_texto)

nome_rel = f"relatorio_otimizacao_v4_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
caminho_rel = os.path.join(pasta_relatorios, nome_rel)
with open(caminho_rel, "w", encoding="utf-8") as f:
    f.write(relatorio_texto + "\n")
copiar_arquivo_seguro(caminho_rel, os.path.join(BASE_DIR, "relatorio_otimizacao_v4_recente.txt"))
print(f"➔ Relatório salvo no perfil '{caminho_rel}' e sincronizado na raiz.")
print(f"\n✅ EXECUÇÃO V4 CONCLUÍDA COM SUCESSO PARA {unidade} (Linha {linha})!")
