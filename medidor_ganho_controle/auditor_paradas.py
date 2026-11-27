#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auditor_paradas.py - Auditoria Realista de Paradas e Travas Evitáveis do Segue V4.

Módulo modular e desacoplado para detectar, quantificar e auditar paradas e
intertravamentos de esteira que teriam sido 100% evitados pelo controle inteligente
(Segue V4), causados pelo operador rodando em alta velocidade sem modulação de buffers.

Premissas Físicas e Industriais (Auditoria 100% Rastreável):
1. Gatilho de Bloqueio/Parada:
   - Trava de entrada fechada (trava_entrada_int == 1) OU
   - Velocidade em rastejo (<= 15.050 CPH) ou parada (<= 1.000 CPH) OU
   - Status do CLP/LMS indicando parada (8 = Falta, 16 = Acúmulo, 1024 = Falha).
2. Isolamento de Falhas Internas e Paradas Externas (Máquinas Vizinhas):
   - Status CLP == 1024 (Falha Mecânica/Elétrica): FALHA_INTERNA -> NÃO EVITÁVEL (descarte imediato).
   - Máquina da Frente Parada (Vout <= 1.000 CPH) OU Buffer B4 Lotado (>= 85%):
     PARADA_EXTERNA_JUSANTE -> NÃO EVITÁVEL (Empacotadora/PZ quebrou ou parou; Segue não evita após encher pulmão).
   - Máquina de Trás Parada (Vin <= 1.000 CPH) OU Buffer B1 Vazio (<= 10% quando ativo):
     PARADA_EXTERNA_MONTANTE -> NÃO EVITÁVEL (Despaletizadora/Lavadora quebrou ou parou; sem garrafas entrando).
3. Paradas Evitáveis pelo Segue V4 (Máquinas vizinhas rodando, mas enchedora desregulada):
   - Status CLP == 16 OU B3 >= 73.66%: ACUMULO_EVITAVEL (Enchedora correu demais e bateu no teto de B3).
   - Status CLP == 8 OU B2 <= 28.35%: FALTA_EVITAVEL (Enchedora correu demais e secou B2 mais rápido que a entrada).
   - Velocidade excessiva contínua sem modulação (>= 70.000 CPH): ALTA_VELOCIDADE_MANUAL.
4. Isolamento por Duração:
   - Duração <= 15.0 minutos: Parada transitória de buffer evitável pelo Segue.
   - Duração > 15.0 minutos: QUEBRA_LONGA_INEVITAVEL (descartada do ganho).
5. Quantificação Contrafactual:
   - Volume recuperável: sum((V_setpoint_sombra - V_atual) * dt / 3600).
"""

from collections import deque
import json
import os
import sys
import pandas as pd
import numpy as np


def _obter_limiares_v4():
    """Tenta carregar os limiares dinâmicos do arquivo de parâmetros do Segue V4."""
    caminhos_tentativa = [
        os.path.join(os.path.dirname(__file__), "..", "Controle_Velocidade_4", "parametros_controle_v4.json"),
        os.path.join(os.getcwd(), "Controle_Velocidade_4", "parametros_controle_v4.json"),
        "Controle_Velocidade_4/parametros_controle_v4.json",
    ]
    for p in caminhos_tentativa:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    dados = json.load(f)
                    b3 = dados.get("b3_lim")
                    b2 = dados.get("b2_lim")
                    v_nom = dados.get("velocidade_nominal_calculada", 90000.0)
                    return float(b3) if b3 is not None else 73.66, float(b2) if b2 is not None else 28.35, float(v_nom)
            except Exception:
                pass
    return 73.66, 28.35, 90000.0


class AuditorParadasEvitaveis:
    """
    Rastreia eventos de parada e trava em tempo real e calcula o ganho
    líquido recuperável pelo controle Segue V4, isolando paradas externas de máquinas vizinhas.
    """

    def __init__(
        self,
        lim_b3=None,
        lim_b2=None,
        lim_b1=10.0,
        lim_b4=85.0,
        v_nominal=None,
        lim_v_alta=70000.0,
        lim_rastejo=15050.0,
        lim_parada=1000.0,
        max_duracao_evitavel_min=15.0,
        janela_pre_segundos=60.0,
        col_v="v_atual_cph",
        col_tr="trava_entrada_int",
        col_sp="v_setpoint_cph",
        col_b1="b1_pct",
        col_b2="b2_pct",
        col_b3="b3_pct",
        col_b4="b4_pct",
        col_v_in="v_in_cph",
        col_v_out="v_out_cph",
        col_en="segue_habilitado",
        col_status="status_maquina_int",
        tem_b1=None,
        tem_b4=None,
    ):
        b3_padrao, b2_padrao, v_nom_padrao = _obter_limiares_v4()
        self.lim_b3 = float(lim_b3) if lim_b3 is not None else b3_padrao
        self.lim_b2 = float(lim_b2) if lim_b2 is not None else b2_padrao
        self.lim_b1 = float(lim_b1) if lim_b1 is not None else 10.0
        self.lim_b4 = float(lim_b4) if lim_b4 is not None else 85.0
        self.v_nominal = float(v_nominal) if v_nominal is not None else v_nom_padrao
        self.lim_v_alta = float(lim_v_alta)
        self.lim_rastejo = float(lim_rastejo)
        self.lim_parada = float(lim_parada)
        self.max_duracao_evitavel_min = float(max_duracao_evitavel_min)
        self.janela_pre_segundos = float(janela_pre_segundos)

        self.col_v = col_v
        self.col_tr = col_tr
        self.col_sp = col_sp
        self.col_b1 = col_b1
        self.col_b2 = col_b2
        self.col_b3 = col_b3
        self.col_b4 = col_b4
        self.col_v_in = col_v_in
        self.col_v_out = col_v_out
        self.col_en = col_en
        self.col_status = col_status

        self.tem_b1 = tem_b1
        self.tem_b4 = tem_b4

        # Rastreamento de atividade dinâmica dos sensores
        self._b1_max = 0.0
        self._b4_max = 0.0
        self._vin_max = 0.0
        self._vout_max = 0.0

        # Estado interno
        self._janela_pre = deque()
        self._em_parada = False
        self._evento_atual = None
        self.eventos = []

        # Totais acumulados para consulta rápida
        self.total_eventos_evitaveis = 0
        self.tempo_evitavel_s = 0.0
        self.gf_evitaveis_total = 0.0

        self.por_causa = {
            "ACUMULO (LMS 16 / Buffer Saída)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "FALTA (LMS 8 / Buffer Entrada)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "B3_LOTOU (Buffer Saída)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "B2_SECOU (Buffer Entrada)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "ALTA_VELOCIDADE_MANUAL": {"qtd": 0, "min": 0.0, "gf": 0.0},
        }

        self.paradas_externas_descartadas = {
            "EXTERNA_JUSANTE (Máquina da frente / B4)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "EXTERNA_MONTANTE (Máquina de trás / B1)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "FALHA_INTERNA (LMS 1024)": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "QUEBRA_LONGA_INEVITAVEL": {"qtd": 0, "min": 0.0, "gf": 0.0},
            "OUTRA_PARADA_CURTA": {"qtd": 0, "min": 0.0, "gf": 0.0},
        }

    def b1_ativo(self):
        """Retorna True se B1 existe e está ativo na linha."""
        if self.tem_b1 is not None:
            return bool(self.tem_b1)
        return self._b1_max > 1.0

    def b4_ativo(self):
        """Retorna True se B4 existe e está ativo na linha."""
        if self.tem_b4 is not None:
            return bool(self.tem_b4)
        return self._b4_max > 1.0

    def vin_ativo(self):
        """Retorna True se telemetria de velocidade da máquina montante está ativa."""
        return self._vin_max > self.lim_parada

    def vout_ativo(self):
        """Retorna True se telemetria de velocidade da máquina jusante está ativa."""
        return self._vout_max > self.lim_parada

    def resetar(self):
        """Reinicia os acumuladores do auditor."""
        self._janela_pre.clear()
        self._em_parada = False
        self._evento_atual = None
        self.eventos = []
        self.total_eventos_evitaveis = 0
        self.tempo_evitavel_s = 0.0
        self.gf_evitaveis_total = 0.0
        self._b1_max = 0.0
        self._b4_max = 0.0
        self._vin_max = 0.0
        self._vout_max = 0.0
        for k in self.por_causa:
            self.por_causa[k] = {"qtd": 0, "min": 0.0, "gf": 0.0}
        for k in self.paradas_externas_descartadas:
            self.paradas_externas_descartadas[k] = {"qtd": 0, "min": 0.0, "gf": 0.0}

    def _extrair_valor(self, row, col_nome, padrao=0.0):
        if hasattr(row, "get"):
            v = row.get(col_nome, padrao)
        elif hasattr(row, col_nome):
            v = getattr(row, col_nome, padrao)
        elif hasattr(row, "__getitem__"):
            try:
                v = row[col_nome]
            except Exception:
                v = padrao
        else:
            v = padrao
        if pd.isna(v) or v is None:
            return padrao
        try:
            return float(v)
        except Exception:
            return padrao

    def _extrair_timestamp(self, row):
        for chave in ("Time", "Timestamp", "timestamp", "time", "data_hora"):
            if hasattr(row, "get"):
                ts = row.get(chave)
            elif hasattr(row, chave):
                ts = getattr(row, chave, None)
            else:
                try:
                    ts = row[chave]
                except Exception:
                    ts = None
            if ts is not None and not pd.isna(ts):
                return pd.to_datetime(ts)
        return pd.Timestamp.now()

    def processar_ponto(self, row, dt_s=None):
        """
        Processa uma única amostra de telemetria em tempo real.
        Retorna tupla: (evento_iniciado: bool, evento_finalizado: dict|None)
        """
        t = self._extrair_timestamp(row)
        v = self._extrair_valor(row, self.col_v, 0.0)
        tr = int(self._extrair_valor(row, self.col_tr, 0.0))
        b1 = self._extrair_valor(row, self.col_b1, 0.0)
        b2 = self._extrair_valor(row, self.col_b2, 50.0)
        b3 = self._extrair_valor(row, self.col_b3, 50.0)
        b4 = self._extrair_valor(row, self.col_b4, 0.0)
        v_in = self._extrair_valor(row, self.col_v_in, None)
        v_out = self._extrair_valor(row, self.col_v_out, None)
        st = int(self._extrair_valor(row, self.col_status, 0.0))
        sp = self._extrair_valor(row, self.col_sp, self.v_nominal * 0.9)
        if sp <= 0:
            sp = self.v_nominal * 0.9

        # Registra máximos de sensores observados
        if b1 > self._b1_max:
            self._b1_max = b1
        if b4 > self._b4_max:
            self._b4_max = b4
        if v_in is not None and v_in > self._vin_max:
            self._vin_max = v_in
        if v_out is not None and v_out > self._vout_max:
            self._vout_max = v_out

        # Determina dt
        if dt_s is None or dt_s <= 0 or dt_s > 120.0:
            dt_s = 10.0

        # Condição de travamento / parada da enchedora:
        # Trava de entrada fechada (tr == 1) OU enchedora em rastejo/parada (<= lim_rastejo)
        # OU status oficial do CLP indicando parada (8=Falta, 16=Acúmulo, 1024=Falha)
        is_bloqueado = (tr == 1) or (v <= self.lim_rastejo) or (st in (8, 16, 1024))

        evento_iniciado = False
        evento_finalizado = None

        if is_bloqueado:
            gf_perdida_ponto = max(0.0, (sp - v) * (dt_s / 3600.0))

            if not self._em_parada:
                # Transição: a máquina acabou de cair ou travar!
                self._em_parada = True
                evento_iniciado = True

                # Analisa histórico recente para descobrir a causa-raiz
                if len(self._janela_pre) > 0:
                    v_pre_med = np.mean([p["v"] for p in self._janela_pre])
                    b1_pre = self._janela_pre[-1].get("b1", b1)
                    b2_pre = self._janela_pre[-1]["b2"]
                    b3_pre = self._janela_pre[-1]["b3"]
                    b4_pre = self._janela_pre[-1].get("b4", b4)
                    vin_pre = self._janela_pre[-1].get("v_in", v_in)
                    vout_pre = self._janela_pre[-1].get("v_out", v_out)
                    st_pre = self._janela_pre[-1].get("st", 0)
                else:
                    v_pre_med = v
                    b1_pre = b1
                    b2_pre = b2
                    b3_pre = b3
                    b4_pre = b4
                    vin_pre = v_in
                    vout_pre = v_out
                    st_pre = st

                st_efetivo = st if st in (8, 16, 1024) else st_pre

                # ÁRVORE DE DECISÃO FÍSICA E AUDITORIA INDUSTRIAL
                # 1. Falha Mecânica/Elétrica Interna da Própria Enchedora (LMS 1024)
                if (st_efetivo == 1024) or (st_efetivo & 1024):
                    causa = "FALHA_INTERNA (LMS 1024)"
                    evitavel = False

                # 2. Parada Externa a Jusante: Máquina à frente (Empacotadora/PZ) parou ou B4 lotou
                elif (
                    (self.vout_ativo() and (vout_pre is not None and vout_pre <= self.lim_parada) and (v_out is not None and v_out <= self.lim_parada))
                    or (self.b4_ativo() and (b4_pre >= self.lim_b4 or b4 >= self.lim_b4))
                ):
                    causa = "EXTERNA_JUSANTE (Máquina da frente / B4)"
                    evitavel = False

                # 3. Parada Externa a Montante: Máquina de trás (Despaletizadora/Lavadora) parou ou B1 secou
                elif (
                    (self.vin_ativo() and (vin_pre is not None and vin_pre <= self.lim_parada) and (v_in is not None and v_in <= self.lim_parada))
                    or (self.b1_ativo() and (b1_pre <= self.lim_b1 or b1 <= self.lim_b1))
                ):
                    causa = "EXTERNA_MONTANTE (Máquina de trás / B1)"
                    evitavel = False

                # 4. Paradas Evitáveis pelo Segue V4 (máquinas vizinhas rodando, enchedora desregulada)
                elif (st_efetivo == 16) or (st_efetivo & 16):
                    causa = "ACUMULO (LMS 16 / Buffer Saída)"
                    evitavel = True
                elif (st_efetivo == 8) or (st_efetivo & 8):
                    causa = "FALTA (LMS 8 / Buffer Entrada)"
                    evitavel = True
                elif b3_pre >= self.lim_b3 or b3 >= self.lim_b3:
                    causa = "B3_LOTOU (Buffer Saída)"
                    evitavel = True
                elif b2_pre <= self.lim_b2 or b2 <= self.lim_b2:
                    causa = "B2_SECOU (Buffer Entrada)"
                    evitavel = True
                elif v_pre_med >= self.lim_v_alta:
                    causa = "ALTA_VELOCIDADE_MANUAL"
                    evitavel = True
                else:
                    causa = "OUTRA_PARADA_CURTA"
                    evitavel = False

                self._evento_atual = {
                    "inicio": t,
                    "fim": t,
                    "duracao_s": dt_s,
                    "causa": causa,
                    "evitavel_inicial": evitavel,
                    "evitavel": False,
                    "v_pre_med": v_pre_med,
                    "b1_pre": b1_pre,
                    "b2_pre": b2_pre,
                    "b3_pre": b3_pre,
                    "b4_pre": b4_pre,
                    "vin_pre": vin_pre,
                    "vout_pre": vout_pre,
                    "st_inicial": st_efetivo,
                    "gf_perdidas": gf_perdida_ponto,
                    "amostras": 1,
                    "v_atual_med": v,
                    "v_sp_med": sp,
                }
            else:
                # Evento em andamento
                ev = self._evento_atual
                ev["fim"] = t
                ev["duracao_s"] += dt_s
                ev["amostras"] += 1
                ev["gf_perdidas"] += gf_perdida_ponto
                ev["v_atual_med"] = ((ev["v_atual_med"] * (ev["amostras"] - 1)) + v) / ev["amostras"]
                ev["v_sp_med"] = ((ev["v_sp_med"] * (ev["amostras"] - 1)) + sp) / ev["amostras"]

                # Verificações durante a parada:
                # Se o CLP acusar falha mecânica/elétrica interna, descarta imediatamente!
                if (st == 1024) or (st & 1024):
                    ev["causa"] = "FALHA_INTERNA (LMS 1024)"
                    ev["evitavel_inicial"] = False
                # Se a máquina da frente parou de vez ou B4 lotou durante o evento, reclassifica para jusante
                elif self.vout_ativo() and (v_out is not None and v_out <= self.lim_parada) and ev["evitavel_inicial"]:
                    ev["causa"] = "EXTERNA_JUSANTE (Máquina da frente / B4)"
                    ev["evitavel_inicial"] = False
                elif self.b4_ativo() and (b4 >= self.lim_b4) and ev["evitavel_inicial"]:
                    ev["causa"] = "EXTERNA_JUSANTE (Máquina da frente / B4)"
                    ev["evitavel_inicial"] = False
                # Se a máquina de trás parou de vez ou B1 secou durante o evento, reclassifica para montante
                elif self.vin_ativo() and (v_in is not None and v_in <= self.lim_parada) and ev["evitavel_inicial"]:
                    ev["causa"] = "EXTERNA_MONTANTE (Máquina de trás / B1)"
                    ev["evitavel_inicial"] = False
                elif self.b1_ativo() and (b1 <= self.lim_b1) and ev["evitavel_inicial"]:
                    ev["causa"] = "EXTERNA_MONTANTE (Máquina de trás / B1)"
                    ev["evitavel_inicial"] = False
                # Refinamento de acúmulo/falta caso o CLP confirme posteriormente
                elif ev["evitavel_inicial"] and ev["causa"] in ("B3_LOTOU (Buffer Saída)", "ALTA_VELOCIDADE_MANUAL") and ((st == 16) or (st & 16)):
                    ev["causa"] = "ACUMULO (LMS 16 / Buffer Saída)"
                elif ev["evitavel_inicial"] and ev["causa"] in ("B2_SECOU (Buffer Entrada)", "ALTA_VELOCIDADE_MANUAL") and ((st == 8) or (st & 8)):
                    ev["causa"] = "FALTA (LMS 8 / Buffer Entrada)"
        else:
            if self._em_parada:
                # Transição: a máquina voltou a rodar com trava aberta!
                self._em_parada = False
                ev = self._evento_atual
                dur_min = ev["duracao_s"] / 60.0

                if dur_min > self.max_duracao_evitavel_min:
                    ev["evitavel"] = False
                    ev["causa"] = "QUEBRA_LONGA_INEVITAVEL"
                else:
                    ev["evitavel"] = ev["evitavel_inicial"]

                if ev["evitavel"]:
                    self.total_eventos_evitaveis += 1
                    self.tempo_evitavel_s += ev["duracao_s"]
                    self.gf_evitaveis_total += ev["gf_perdidas"]
                    c_nome = ev["causa"]
                    if c_nome not in self.por_causa:
                        self.por_causa[c_nome] = {"qtd": 0, "min": 0.0, "gf": 0.0}
                    self.por_causa[c_nome]["qtd"] += 1
                    self.por_causa[c_nome]["min"] += dur_min
                    self.por_causa[c_nome]["gf"] += ev["gf_perdidas"]
                else:
                    c_nome = ev["causa"]
                    if c_nome not in self.paradas_externas_descartadas:
                        self.paradas_externas_descartadas[c_nome] = {"qtd": 0, "min": 0.0, "gf": 0.0}
                    self.paradas_externas_descartadas[c_nome]["qtd"] += 1
                    self.paradas_externas_descartadas[c_nome]["min"] += dur_min
                    self.paradas_externas_descartadas[c_nome]["gf"] += ev["gf_perdidas"]

                self.eventos.append(ev)
                evento_finalizado = ev
                self._evento_atual = None

            # Atualiza janela deslizante quando a enchedora está em fluxo
            self._janela_pre.append({
                "t": t, "v": v,
                "b1": b1, "b2": b2, "b3": b3, "b4": b4,
                "v_in": v_in, "v_out": v_out,
                "st": st
            })
            while len(self._janela_pre) > 1 and (t - self._janela_pre[0]["t"]).total_seconds() > self.janela_pre_segundos:
                self._janela_pre.popleft()

        return evento_iniciado, evento_finalizado

    def esta_em_parada_evitavel(self):
        """Verifica se há um evento evitável em andamento."""
        return self._em_parada and self._evento_atual and self._evento_atual.get("evitavel_inicial", False)

    def obter_evento_ativo(self):
        """Retorna o dicionário do evento ativo, se houver."""
        if self._em_parada and self._evento_atual:
            return dict(self._evento_atual)
        return None

    def obter_tag_live(self):
        """
        Retorna uma tag de status sucinta e visual para exibição em tempo real na linha de status.
        """
        if self._em_parada and self._evento_atual:
            ev = self._evento_atual
            dur_m = ev["duracao_s"] / 60.0
            causa_curta = ev["causa"].split()[0]
            if ev.get("evitavel_inicial"):
                gf_ev = ev["gf_perdidas"]
                return f"🛑 [TRAVA EVITÁVEL: {causa_curta} | {dur_m:.1f}m | +{gf_ev:,.0f} gf]"
            else:
                return f"⚪ [PARADA DESCARTADA: {causa_curta} | {dur_m:.1f}m]"
        elif self.total_eventos_evitaveis > 0:
            min_tot = self.tempo_evitavel_s / 60.0
            return f"🛑 Evit: {self.total_eventos_evitaveis}ev ({min_tot:.0f}m | +{self.gf_evitaveis_total:,.0f}gf)"
        return ""

    def auditar_dataframe(self, df, dt_padrao_s=10.0):
        """
        Audita em lote um DataFrame completo contendo o histórico de telemetria.
        Retorna dicionário com o resumo executivo auditado.
        """
        self.resetar()
        if df is None or len(df) == 0:
            return self.obter_resumo()

        df_calc = df.copy()
        for c in ("Time", "Timestamp", "timestamp", "time"):
            if c in df_calc.columns:
                df_calc["Time"] = pd.to_datetime(df_calc[c])
                break
        if "Time" not in df_calc.columns:
            df_calc["Time"] = pd.date_range(end=pd.Timestamp.now(), periods=len(df_calc), freq=f"{dt_padrao_s}s")

        df_calc["dt_s"] = df_calc["Time"].diff().dt.total_seconds().fillna(dt_padrao_s)
        df_calc.loc[(df_calc["dt_s"] <= 0) | (df_calc["dt_s"] > 120.0), "dt_s"] = dt_padrao_s

        # Pré-escaneamento de sensores presentes no histórico
        if self.col_b1 in df_calc.columns:
            v_max_b1 = pd.to_numeric(df_calc[self.col_b1], errors="coerce").max()
            if not pd.isna(v_max_b1) and v_max_b1 > 1.0:
                self._b1_max = float(v_max_b1)
        if self.col_b4 in df_calc.columns:
            v_max_b4 = pd.to_numeric(df_calc[self.col_b4], errors="coerce").max()
            if not pd.isna(v_max_b4) and v_max_b4 > 1.0:
                self._b4_max = float(v_max_b4)
        if self.col_v_in in df_calc.columns:
            v_max_vin = pd.to_numeric(df_calc[self.col_v_in], errors="coerce").max()
            if not pd.isna(v_max_vin) and v_max_vin > self.lim_parada:
                self._vin_max = float(v_max_vin)
        if self.col_v_out in df_calc.columns:
            v_max_vout = pd.to_numeric(df_calc[self.col_v_out], errors="coerce").max()
            if not pd.isna(v_max_vout) and v_max_vout > self.lim_parada:
                self._vout_max = float(v_max_vout)

        for _, row in df_calc.iterrows():
            self.processar_ponto(row, dt_s=row["dt_s"])

        # Se terminou ainda em evento, finaliza temporariamente para o relatório
        if self._em_parada and self._evento_atual:
            ev = self._evento_atual
            dur_min = ev["duracao_s"] / 60.0
            if dur_min <= self.max_duracao_evitavel_min and ev["evitavel_inicial"]:
                ev["evitavel"] = True
                self.total_eventos_evitaveis += 1
                self.tempo_evitavel_s += ev["duracao_s"]
                self.gf_evitaveis_total += ev["gf_perdidas"]
                c_nome = ev["causa"]
                if c_nome not in self.por_causa:
                    self.por_causa[c_nome] = {"qtd": 0, "min": 0.0, "gf": 0.0}
                self.por_causa[c_nome]["qtd"] += 1
                self.por_causa[c_nome]["min"] += dur_min
                self.por_causa[c_nome]["gf"] += ev["gf_perdidas"]
            else:
                c_nome = ev["causa"] if dur_min <= self.max_duracao_evitavel_min else "QUEBRA_LONGA_INEVITAVEL"
                if c_nome not in self.paradas_externas_descartadas:
                    self.paradas_externas_descartadas[c_nome] = {"qtd": 0, "min": 0.0, "gf": 0.0}
                self.paradas_externas_descartadas[c_nome]["qtd"] += 1
                self.paradas_externas_descartadas[c_nome]["min"] += dur_min
                self.paradas_externas_descartadas[c_nome]["gf"] += ev["gf_perdidas"]
            self.eventos.append(ev)

        return self.obter_resumo()

    def obter_resumo(self):
        """Retorna as métricas consolidadas em forma de dicionário."""
        dur_h = self.tempo_evitavel_s / 3600.0
        cph_eq = (self.gf_evitaveis_total / dur_h) if dur_h > 0 else 0.0
        tot_desc_qtd = sum(v["qtd"] for v in self.paradas_externas_descartadas.values())
        tot_desc_min = sum(v["min"] for v in self.paradas_externas_descartadas.values())
        return {
            "total_eventos_evitaveis": self.total_eventos_evitaveis,
            "tempo_evitavel_min": self.tempo_evitavel_s / 60.0,
            "tempo_evitavel_horas": dur_h,
            "gf_evitaveis_total": self.gf_evitaveis_total,
            "cph_equivalente_recuperavel": cph_eq,
            "por_causa": {k: dict(v) for k, v in self.por_causa.items() if v["qtd"] > 0},
            "paradas_externas_descartadas": {k: dict(v) for k, v in self.paradas_externas_descartadas.items() if v["qtd"] > 0},
            "total_paradas_descartadas_qtd": tot_desc_qtd,
            "total_paradas_descartadas_min": tot_desc_min,
            "total_geral_eventos": len(self.eventos),
            "sensores_ativos": {
                "b1": self.b1_ativo(),
                "b2": True,
                "b3": True,
                "b4": self.b4_ativo(),
                "v_in": self.vin_ativo(),
                "v_out": self.vout_ativo()
            }
        }

    def exibir_relatorio(self, titulo="🛑 AUDITORIA DE PARADAS E TRAVAS EVITÁVEIS (GANHO OCULTO)"):
        """Exibe no terminal o relatório formatado sem sintaxe LaTeX crua."""
        resumo = self.obter_resumo()
        tot_ev = resumo["total_eventos_evitaveis"]
        t_min = resumo["tempo_evitavel_min"]
        t_h = resumo["tempo_evitavel_horas"]
        gf_tot = resumo["gf_evitaveis_total"]
        sensores = resumo.get("sensores_ativos", {})

        b_status = []
        b_status.append(f"B1:{'Ativo' if sensores.get('b1') else 'Inativo/Não existe'}")
        b_status.append("B2:Ativo")
        b_status.append("B3:Ativo")
        b_status.append(f"B4:{'Ativo' if sensores.get('b4') else 'Inativo/Não existe'}")
        if sensores.get("v_in") or sensores.get("v_out"):
            b_status.append(f"Vizinhos (Vin:{'Ativo' if sensores.get('v_in') else 'Off'} | Vout:{'Ativo' if sensores.get('v_out') else 'Off'})")

        print("\n" + "═" * 70)
        print(f" {titulo:^68}")
        print("═" * 70)
        print(" Premissa: Eventos oficiais do CLP (LMS: 16 Acúmulo, 8 Falta) ou choques")
        print(" de buffer (B3 cheio / B2 vazio).")
        print(" Descarta falhas mecânicas internas (1024 Falha) e paradas externas causadas")
        print(" por máquinas vizinhas (B4 cheio / Máquina frente parada ou B1 vazio / Máquina trás parada).")
        print(f" Sensores Rastreados: {' | '.join(b_status)}")
        print("─" * 70)
        print(f" • Total de Eventos Evitáveis  : {tot_ev} microparadas/travas")
        print(f" • Tempo Perdido Evitável      : {t_min:.1f} minutos ({t_h:.2f} horas de linha parada)")
        print(f" • Garrafas Recuperáveis       : 🟢 +{gf_tot:,.0f} gf que o Segue teria produzido")
        if t_h > 0:
            print(f" • Ritmo Médio Recuperável     : ~{resumo['cph_equivalente_recuperavel']:,.0f} CPH durante os bloqueios")
        print("─" * 70)
        print(" 📋 DETALHAMENTO DAS CAUSAS-RAIZ EVITÁVEIS PELO SEGUE:")
        if not resumo["por_causa"]:
            print("   (Nenhuma microparada evitável identificada no período)")
        else:
            for causa, dados in resumo["por_causa"].items():
                print(
                    f"   • {causa:<32}: {dados['qtd']:3d} eventos | "
                    f"{dados['min']:5.1f} min | "
                    f"🟢 +{dados['gf']:7,.0f} gf"
                )
        if resumo.get("paradas_externas_descartadas"):
            print("─" * 70)
            print(" 🚫 PARADAS EXTERNAS / MECÂNICAS DESCARTADAS (NÃO ATRIBUÍDAS AO SEGUE):")
            for causa, dados in resumo["paradas_externas_descartadas"].items():
                print(
                    f"   • {causa:<32}: {dados['qtd']:3d} eventos | "
                    f"{dados['min']:5.1f} min | "
                    f"⚪ {dados['gf']:7,.0f} gf descartadas"
                )
        print("═" * 70 + "\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Auditor de Paradas Evitáveis do Segue V4")
    parser.add_argument("--csv", required=True, help="Caminho do CSV de telemetria")
    parser.add_argument("--lim-b3", type=float, default=None, help="Limiar máximo B3 (%)")
    parser.add_argument("--lim-b2", type=float, default=None, help="Limiar mínimo B2 (%)")
    parser.add_argument("--lim-b1", type=float, default=10.0, help="Limiar mínimo B1 (%)")
    parser.add_argument("--lim-b4", type=float, default=85.0, help="Limiar máximo B4 (%)")
    parser.add_argument("--max-duracao", type=float, default=15.0, help="Duração máxima de parada evitável (min)")
    args = parser.parse_args()

    df = pd.read_csv(args.csv)
    auditor = AuditorParadasEvitaveis(
        lim_b3=args.lim_b3,
        lim_b2=args.lim_b2,
        lim_b1=args.lim_b1,
        lim_b4=args.lim_b4,
        max_duracao_evitavel_min=args.max_duracao
    )
    auditor.auditar_dataframe(df)
    auditor.exibir_relatorio()
