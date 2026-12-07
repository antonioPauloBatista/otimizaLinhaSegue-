#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Medidor de Ganho Contínuo V4 (Embarcado no Container Docker OPC)
Calcula continuamente:
1. Ritmo e Produção Ativa vs. Velocidade Nominal (Sprint > Nominal vs. Modulação Protetiva < Nominal),
   sem distorção por alterações em SEGUE.Velocidade_Projeto no CLP.
2. Auditoria realista de paradas evitáveis (incluindo perda da rampa de retomada),
   descartando falhas mecânicas (LMS 1024) e paradas externas de máquinas vizinhas.
3. Defesas bem-sucedidas em zona crítica (B2 <= b2_lim / B3 >= b3_lim sem fechar trava).

Escreve no InfluxDB/Grafana apenas quando houver novo ganho, mudança de estado,
parada evitável ou defesa concluída em `<measurement_destino>_medidor`.
Os acumuladores são zerados a cada hora cheia (com flush automático da hora que fechou),
permitindo consultas por hora, turno ou janela arbitrária no Grafana.
"""

from collections import deque
import json
import os
import time
from typing import Any, Dict, List, Optional


class MedidorGanhoContinuoV4:
    """
    Acumulador incremental leve (sem dependências pesadas como pandas/numpy)
    para rodar embarcado no loop OPC UA do Controlador V4.
    """

    def __init__(
        self,
        b2_lim: float = 25.0,
        b3_lim: float = 87.04,
        vel_nom: float = 90000.0,
        limiar_parada_cph: Optional[float] = None,
        limiar_rastejo_cph: Optional[float] = None,
        delta_minimo_emissao_gf: float = 1.0,
        lim_b1: float = 10.0,
        lim_b4: float = 85.0,
        max_duracao_evitavel_min: float = 15.0,
        max_rampa_retomada_s: float = 90.0,
        taxa_risco_zona_parada: float = 0.12,
        custo_medio_parada_gf: float = 1500.0,
        arquivo_estado: Optional[str] = None,
    ):
        self.b2_lim = float(b2_lim)
        self.b3_lim = float(b3_lim)
        self.vel_nom = float(vel_nom)
        # Corte padrão acima do rastejo (~20% da nominal -> 18.000 CPH para 90k)
        corte_padrao = round(0.20 * self.vel_nom) if self.vel_nom > 0 else 18000.0
        self.limiar_parada_cph = float(limiar_parada_cph) if limiar_parada_cph is not None else corte_padrao
        self.limiar_rastejo_cph = float(limiar_rastejo_cph) if limiar_rastejo_cph is not None else self.limiar_parada_cph
        self.delta_minimo_emissao_gf = float(delta_minimo_emissao_gf)
        self.lim_b1 = float(lim_b1)
        self.lim_b4 = float(lim_b4)
        self.max_duracao_evitavel_min = float(max_duracao_evitavel_min)
        self.max_rampa_retomada_s = float(max_rampa_retomada_s)
        self.taxa_risco_zona_parada = max(0.0, min(1.0, float(taxa_risco_zona_parada)))
        self.custo_medio_parada_gf = max(0.0, float(custo_medio_parada_gf))
        self.arquivo_estado = arquivo_estado

        # Acumuladores com trava aberta e máquina rodando (> limiar_parada_cph, LMS 128 sem falha 1024)
        self.horas_on = 0.0
        self.prod_real_on_gf = 0.0
        self.prod_v4_on_gf = 0.0
        self.prod_sem_on_gf = 0.0
        self.minutos_sprint_on = 0.0
        self.ganho_sprint_on_gf = 0.0
        self.minutos_mod_prot_on = 0.0
        self.gf_mod_prot_on = 0.0

        self.horas_off = 0.0
        self.prod_real_off_gf = 0.0
        self.prod_v4_off_gf = 0.0
        self.prod_sem_off_gf = 0.0
        self.minutos_sprint_off = 0.0
        self.ganho_sprint_off_gf = 0.0
        self.minutos_mod_prot_off = 0.0
        self.gf_mod_prot_off = 0.0

        # Auditoria realista de paradas evitáveis (com rampa de retomada) e descartadas (externas/falha)
        self._janela_pre = deque(maxlen=12)
        self._em_parada = False
        self._ev_atual: Optional[Dict[str, Any]] = None
        self._rampa_pos_parada: Optional[Dict[str, Any]] = None
        self._b1_max = 0.0
        self._b4_max = 0.0
        self._vin_max = 0.0
        self._vout_max = 0.0
        self.eventos_evitaveis = 0
        self.tempo_evitavel_s = 0.0
        self.gf_evitaveis_total = 0.0
        self.eventos_descartados = 0
        self.tempo_descartado_s = 0.0

        # Rastreamento factual de defesas em zona crítica (B2 <= b2_lim e B3 >= b3_lim)
        self._em_zona_b2 = False
        self._ep_b2: Optional[Dict[str, Any]] = None
        self._em_zona_b3 = False
        self._ep_b3: Optional[Dict[str, Any]] = None
        self.defesas_sucesso_b2 = 0
        self.falhas_zona_b2 = 0
        self.defesas_sucesso_b3 = 0
        self.falhas_zona_b3 = 0

        # Controle de emissão orientada a mudança e particionamento hora a hora
        self._hora_bucket: Optional[int] = None
        self._ultimo_segue_hab_visto: bool = False
        self._ultimo_trava_visto: int = 0
        self._pacotes_fechamento_pendentes: List[Dict[str, Any]] = []
        self._ja_enviou = False
        self._ultimo_saldo_enviado_gf = 0.0
        self._ultimo_sprint_enviado_gf = 0.0
        self._ultimo_gf_evitaveis_enviado = 0.0
        self._ultimo_eventos_evitaveis_enviado = 0
        self._ultimo_eventos_desc_enviado = 0
        self._ultimo_incursoes_enviado = 0
        self._ultimo_segue_hab_enviado: Optional[bool] = None

        if self.arquivo_estado:
            self._carregar_estado()

    @staticmethod
    def _calc_hora_bucket(ts_s: Optional[float] = None) -> int:
        ts = float(ts_s) if ts_s is not None else time.time()
        return int(ts // 3600)

    def _zerar_acumuladores_horarios(self):
        """Zera apenas os acumuladores da hora, preservando máquinas de estado em andamento."""
        self.horas_on = 0.0
        self.prod_real_on_gf = 0.0
        self.prod_v4_on_gf = 0.0
        self.prod_sem_on_gf = 0.0
        self.minutos_sprint_on = 0.0
        self.ganho_sprint_on_gf = 0.0
        self.minutos_mod_prot_on = 0.0
        self.gf_mod_prot_on = 0.0

        self.horas_off = 0.0
        self.prod_real_off_gf = 0.0
        self.prod_v4_off_gf = 0.0
        self.prod_sem_off_gf = 0.0
        self.minutos_sprint_off = 0.0
        self.ganho_sprint_off_gf = 0.0
        self.minutos_mod_prot_off = 0.0
        self.gf_mod_prot_off = 0.0

        self.eventos_evitaveis = 0
        self.tempo_evitavel_s = 0.0
        self.gf_evitaveis_total = 0.0
        self.eventos_descartados = 0
        self.tempo_descartado_s = 0.0

        self.defesas_sucesso_b2 = 0
        self.falhas_zona_b2 = 0
        self.defesas_sucesso_b3 = 0
        self.falhas_zona_b3 = 0

        self._ja_enviou = False
        self._ultimo_saldo_enviado_gf = 0.0
        self._ultimo_sprint_enviado_gf = 0.0
        self._ultimo_gf_evitaveis_enviado = 0.0
        self._ultimo_eventos_evitaveis_enviado = 0
        self._ultimo_eventos_desc_enviado = 0
        self._ultimo_incursoes_enviado = 0
        self._ultimo_segue_hab_enviado = None

    def consumir_fechamentos_pendentes(self) -> List[Dict[str, Any]]:
        """Retorna e limpa pacotes de fechamento de horas encerradas (com timestamp_s = HH:59:59)."""
        if not self._pacotes_fechamento_pendentes:
            return []
        pendentes = list(self._pacotes_fechamento_pendentes)
        self._pacotes_fechamento_pendentes.clear()
        return pendentes

    def _carregar_estado(self):
        if not self.arquivo_estado or not os.path.exists(self.arquivo_estado):
            return
        try:
            with open(self.arquivo_estado, "r", encoding="utf-8") as f:
                d = json.load(f)
            # Se o estado salvo for legado (sem hora_bucket), inicia limpo na hora atual
            # para não contaminar o balde horário com acumulados históricos antigos.
            if "hora_bucket" not in d:
                return
            self._hora_bucket = int(d["hora_bucket"])
            self._ultimo_segue_hab_visto = bool(d.get("ultimo_segue_hab_visto", False))
            self._ultimo_trava_visto = int(d.get("ultimo_trava_visto", 0))
            for k in (
                "horas_on", "prod_real_on_gf", "prod_v4_on_gf", "prod_sem_on_gf",
                "minutos_sprint_on", "ganho_sprint_on_gf", "minutos_mod_prot_on", "gf_mod_prot_on",
                "horas_off", "prod_real_off_gf", "prod_v4_off_gf", "prod_sem_off_gf",
                "minutos_sprint_off", "ganho_sprint_off_gf", "minutos_mod_prot_off", "gf_mod_prot_off",
                "eventos_evitaveis", "tempo_evitavel_s", "gf_evitaveis_total",
                "eventos_descartados", "tempo_descartado_s",
                "defesas_sucesso_b2", "falhas_zona_b2", "defesas_sucesso_b3", "falhas_zona_b3",
            ):
                if k in d:
                    setattr(self, k, d[k])
        except Exception:
            pass

    def _salvar_estado(self):
        if not self.arquivo_estado:
            return
        try:
            d = {
                "hora_bucket": self._hora_bucket,
                "ultimo_segue_hab_visto": self._ultimo_segue_hab_visto,
                "ultimo_trava_visto": self._ultimo_trava_visto,
                "horas_on": self.horas_on,
                "prod_real_on_gf": self.prod_real_on_gf,
                "prod_v4_on_gf": self.prod_v4_on_gf,
                "prod_sem_on_gf": self.prod_sem_on_gf,
                "minutos_sprint_on": self.minutos_sprint_on,
                "ganho_sprint_on_gf": self.ganho_sprint_on_gf,
                "minutos_mod_prot_on": self.minutos_mod_prot_on,
                "gf_mod_prot_on": self.gf_mod_prot_on,
                "horas_off": self.horas_off,
                "prod_real_off_gf": self.prod_real_off_gf,
                "prod_v4_off_gf": self.prod_v4_off_gf,
                "prod_sem_off_gf": self.prod_sem_off_gf,
                "minutos_sprint_off": self.minutos_sprint_off,
                "ganho_sprint_off_gf": self.ganho_sprint_off_gf,
                "minutos_mod_prot_off": self.minutos_mod_prot_off,
                "gf_mod_prot_off": self.gf_mod_prot_off,
                "eventos_evitaveis": self.eventos_evitaveis,
                "tempo_evitavel_s": self.tempo_evitavel_s,
                "gf_evitaveis_total": self.gf_evitaveis_total,
                "eventos_descartados": self.eventos_descartados,
                "tempo_descartado_s": self.tempo_descartado_s,
                "defesas_sucesso_b2": self.defesas_sucesso_b2,
                "falhas_zona_b2": self.falhas_zona_b2,
                "defesas_sucesso_b3": self.defesas_sucesso_b3,
                "falhas_zona_b3": self.falhas_zona_b3,
                "atualizado_em": time.time(),
            }
            with open(self.arquivo_estado, "w", encoding="utf-8") as f:
                json.dump(d, f, indent=2)
        except Exception:
            pass

    def _finalizar_evitavel(self, ev: Dict[str, Any]):
        dur_min = ev["duracao_s"] / 60.0
        if ev["evitavel"] and dur_min <= self.max_duracao_evitavel_min:
            self.eventos_evitaveis += 1
            self.tempo_evitavel_s += ev["duracao_s"]
            self.gf_evitaveis_total += ev["gf_perdidas"]
        else:
            self.eventos_descartados += 1
            self.tempo_descartado_s += ev["duracao_s"]

    def _processar_parada(
        self,
        v_atual: float,
        trava_int: int,
        b1: float,
        b2: float,
        b3: float,
        b4: float,
        v_in: float,
        v_out: float,
        st_cod: int,
        dt_s: float,
    ):
        if b1 > self._b1_max:
            self._b1_max = b1
        if b4 > self._b4_max:
            self._b4_max = b4
        if v_in > self._vin_max:
            self._vin_max = v_in
        if v_out > self._vout_max:
            self._vout_max = v_out

        b1_ativo = self._b1_max > 1.0
        b4_ativo = self._b4_max > 1.0
        vin_ativo = self._vin_max > 1000.0
        vout_ativo = self._vout_max > 1000.0

        is_bloqueado = (trava_int == 1) or (v_atual <= self.limiar_rastejo_cph) or (st_cod in (8, 16, 1024)) or bool(st_cod & 1024)

        # Se havia uma rampa pós-parada aberta, atualiza ou encerra antes de tratar novo ciclo
        if self._rampa_pos_parada is not None:
            rp = self._rampa_pos_parada
            if is_bloqueado or v_atual >= 0.85 * self.vel_nom or rp["rampa_s"] >= self.max_rampa_retomada_s:
                self._finalizar_evitavel(rp["ev"])
                self._rampa_pos_parada = None
            else:
                rp["rampa_s"] += dt_s
                rp["ev"]["gf_perdidas"] += max(0.0, (self.vel_nom - v_atual) * (dt_s / 3600.0))

        if is_bloqueado:
            gf_perdida = max(0.0, (self.vel_nom - v_atual) * (dt_s / 3600.0))
            if not self._em_parada:
                self._em_parada = True
                if self._janela_pre:
                    ultimo = self._janela_pre[-1]
                    v_pre_med = sum(p["v"] for p in self._janela_pre) / len(self._janela_pre)
                    b1_pre, b2_pre, b3_pre, b4_pre = ultimo["b1"], ultimo["b2"], ultimo["b3"], ultimo["b4"]
                    vin_pre, vout_pre, st_pre = ultimo["v_in"], ultimo["v_out"], ultimo["st"]
                else:
                    v_pre_med = v_atual
                    b1_pre, b2_pre, b3_pre, b4_pre = b1, b2, b3, b4
                    vin_pre, vout_pre, st_pre = v_in, v_out, st_cod

                st_ef = st_cod if (st_cod in (8, 16, 1024) or (st_cod & 1024)) else st_pre
                em_zona_critica_ini = (
                    (b2_pre <= self.b2_lim or b2 <= self.b2_lim)
                    or (b3_pre >= self.b3_lim or b3 >= self.b3_lim)
                )
                bloqueio_jusante_ini = (
                    (vout_ativo and vout_pre <= 1000.0 and v_out <= 1000.0)
                    or (b4_ativo and (b4_pre >= self.lim_b4 or b4 >= self.lim_b4))
                )
                bloqueio_montante_ini = (
                    (vin_ativo and vin_pre <= 1000.0 and v_in <= 1000.0)
                    or (b1_ativo and (b1_pre <= self.lim_b1 or b1 <= self.lim_b1))
                )
                if bloqueio_jusante_ini or bloqueio_montante_ini:
                    evitavel = False
                elif (st_ef == 1024) or (st_ef & 1024):
                    # Colapso/falha seca em buffer crítico (B2 vazio ou B3 cheio) sem parada externa é evitável;
                    # falha mecânica com buffers saudáveis continua sendo descartada como externa.
                    evitavel = em_zona_critica_ini
                elif (st_ef in (8, 16)) or (st_ef & 8) or (st_ef & 16) or em_zona_critica_ini or (v_pre_med >= 0.75 * self.vel_nom):
                    evitavel = True
                else:
                    evitavel = False

                self._ev_atual = {
                    "duracao_s": dt_s,
                    "evitavel": evitavel,
                    "gf_perdidas": gf_perdida,
                    "buffer_critico_ini": em_zona_critica_ini,
                }
            else:
                ev = self._ev_atual
                ev["duracao_s"] += dt_s
                ev["gf_perdidas"] += gf_perdida
                em_zona_agora = ev.get("buffer_critico_ini", False) or (b2 <= self.b2_lim) or (b3 >= self.b3_lim)
                bloqueio_jusante_mid = (
                    (b4_ativo and b4 >= self.lim_b4)
                    or (not b4_ativo and vout_ativo and v_out <= 1000.0)
                )
                bloqueio_montante_mid = (
                    (vin_ativo and v_in <= 1000.0)
                    or (b1_ativo and b1 <= self.lim_b1)
                )
                if ((st_cod == 1024) or (st_cod & 1024)) and not em_zona_agora:
                    ev["evitavel"] = False
                elif ev["evitavel"] and bloqueio_jusante_mid:
                    ev["evitavel"] = False
                elif ev["evitavel"] and bloqueio_montante_mid:
                    ev["evitavel"] = False
        else:
            if self._em_parada and self._ev_atual is not None:
                self._em_parada = False
                ev = self._ev_atual
                self._ev_atual = None
                dur_min = ev["duracao_s"] / 60.0
                if ev["evitavel"] and dur_min <= self.max_duracao_evitavel_min and v_atual < 0.85 * self.vel_nom:
                    ev["gf_perdidas"] += max(0.0, (self.vel_nom - v_atual) * (dt_s / 3600.0))
                    self._rampa_pos_parada = {"ev": ev, "rampa_s": dt_s}
                else:
                    self._finalizar_evitavel(ev)

            self._janela_pre.append({
                "v": v_atual, "b1": b1, "b2": b2, "b3": b3, "b4": b4,
                "v_in": v_in, "v_out": v_out, "st": st_cod,
            })

    def _encerrar_episodio_zona(self, zona: str, ep: Optional[Dict[str, Any]], apenas_se_falhou: bool = False):
        """Contabiliza defesa ou falha ao sair de zona crítica; sob falha_mec externa só fecha se já falhou dentro da zona."""
        if ep is not None and not ep["externo"]:
            if ep["falhou"]:
                if zona == "b2":
                    self.falhas_zona_b2 += 1
                else:
                    self.falhas_zona_b3 += 1
            elif not apenas_se_falhou:
                if zona == "b2":
                    self.defesas_sucesso_b2 += 1
                else:
                    self.defesas_sucesso_b3 += 1

    def _processar_zona_critica(
        self,
        v_atual: float,
        trava_int: int,
        b2: float,
        b3: float,
        b4: float,
        v_in: float,
        v_out: float,
        st_cod: int,
    ):
        falha_mec = (st_cod == 1024) or bool(st_cod & 1024)
        vin_ativo = self._vin_max > 1000.0
        vout_ativo = self._vout_max > 1000.0
        b4_ativo = self._b4_max > 1.0
        trava_fechada = (trava_int == 1)

        vout_pre = self._janela_pre[-1]["v_out"] if self._janela_pre else v_out
        b4_pre = self._janela_pre[-1]["b4"] if self._janela_pre else b4
        bloqueio_jusante_ini = (
            (b4_ativo and b4_pre >= self.lim_b4)
            or (not b4_ativo and vout_ativo and vout_pre <= 1000.0)
        )
        bloqueio_jusante_mid = (
            (b4_ativo and b4 >= self.lim_b4)
            or (not b4_ativo and vout_ativo and v_out <= 1000.0)
        )

        # 1. Zona crítica de entrada B2 (<= b2_lim), ignorando faltas externas a montante/jusante
        if b2 <= self.b2_lim:
            if not self._em_zona_b2:
                vin_pre = self._janela_pre[-1]["v_in"] if self._janela_pre else v_in
                ext_b2 = (vin_ativo and vin_pre <= 1000.0 and v_in <= 1000.0) or bloqueio_jusante_ini
                self._em_zona_b2 = True
                self._ep_b2 = {
                    "externo": ext_b2,
                    "falhou": False,
                }
            ep2 = self._ep_b2
            if (vin_ativo and v_in <= 1000.0) or bloqueio_jusante_mid:
                ep2["externo"] = True
            if trava_fechada or (st_cod == 8) or bool(st_cod & 8) or falha_mec or (v_atual <= self.limiar_rastejo_cph):
                ep2["falhou"] = True
        elif falha_mec:
            if self._em_zona_b2:
                self._encerrar_episodio_zona("b2", self._ep_b2, apenas_se_falhou=True)
            self._em_zona_b2 = False
            self._ep_b2 = None
        elif self._em_zona_b2:
            self._encerrar_episodio_zona("b2", self._ep_b2)
            self._em_zona_b2 = False
            self._ep_b2 = None

        # 2. Zona crítica de saída B3 (>= b3_lim)
        if b3 >= self.b3_lim:
            if not self._em_zona_b3:
                self._em_zona_b3 = True
                self._ep_b3 = {"externo": bloqueio_jusante_ini, "falhou": False}
            ep3 = self._ep_b3
            if bloqueio_jusante_mid:
                ep3["externo"] = True
            if trava_fechada or (st_cod == 16) or bool(st_cod & 16) or falha_mec or (v_atual <= self.limiar_rastejo_cph):
                ep3["falhou"] = True
        elif falha_mec:
            if self._em_zona_b3:
                self._encerrar_episodio_zona("b3", self._ep_b3, apenas_se_falhou=True)
            self._em_zona_b3 = False
            self._ep_b3 = None
        elif self._em_zona_b3:
            self._encerrar_episodio_zona("b3", self._ep_b3)
            self._em_zona_b3 = False
            self._ep_b3 = None

    def _calcular_snapshot(self, segue_habilitado: bool, trava_int: int) -> Dict[str, Any]:
        """Calcula o resumo consolidado da hora atual sem alterar o estado de emissão."""
        if segue_habilitado and self.horas_on > 0:
            modo_medicao = "SEGUE_ON"
            horas_ativas = self.horas_on
            prod_real = self.prod_real_on_gf
            prod_v4 = self.prod_v4_on_gf
            prod_sem = self.prod_sem_on_gf
            ganho_sprint = self.ganho_sprint_on_gf
            min_sprint = self.minutos_sprint_on
            gf_mod_prot = self.gf_mod_prot_on
            min_mod_prot = self.minutos_mod_prot_on
        elif self.horas_off > 0:
            modo_medicao = "MODO_SOMBRA"
            horas_ativas = self.horas_off
            prod_real = self.prod_real_off_gf
            prod_v4 = self.prod_v4_off_gf
            prod_sem = self.prod_sem_off_gf
            ganho_sprint = self.ganho_sprint_off_gf
            min_sprint = self.minutos_sprint_off
            gf_mod_prot = self.gf_mod_prot_off
            min_mod_prot = self.minutos_mod_prot_off
        else:
            modo_medicao = "AGUARDANDO"
            horas_ativas = 0.0
            prod_real = prod_v4 = prod_sem = 0.0
            ganho_sprint = min_sprint = gf_mod_prot = min_mod_prot = 0.0

        prod_nominal = self.vel_nom * horas_ativas

        ev_at = self._ev_atual
        ev_em_andamento = bool(self._em_parada and ev_at and ev_at.get("evitavel") and (ev_at["duracao_s"] / 60.0) <= self.max_duracao_evitavel_min)
        rp_at = self._rampa_pos_parada["ev"] if self._rampa_pos_parada is not None else None
        eventos_evit_live = self.eventos_evitaveis + (1 if ev_em_andamento else 0) + (1 if rp_at else 0)
        tempo_evit_live_s = self.tempo_evitavel_s + (ev_at["duracao_s"] if ev_em_andamento else 0.0) + (rp_at["duracao_s"] if rp_at else 0.0)
        gf_evit_live = self.gf_evitaveis_total + (ev_at["gf_perdidas"] if ev_em_andamento else 0.0) + (rp_at["gf_perdidas"] if rp_at else 0.0)
        paradas_evit_h = (eventos_evit_live / horas_ativas) if horas_ativas > 0 else 0.0

        defesas_tot = self.defesas_sucesso_b2 + self.defesas_sucesso_b3
        falhas_crit_tot = self.falhas_zona_b2 + self.falhas_zona_b3
        incursoes_tot = defesas_tot + falhas_crit_tot
        taxa_sobrev_pct = (defesas_tot / incursoes_tot * 100.0) if incursoes_tot > 0 else 100.0

        if modo_medicao == "SEGUE_ON":
            saldo_ritmo_vs_nom_gf = prod_real - prod_nominal
            gf_salvas_paradas = defesas_tot * self.taxa_risco_zona_parada * self.custo_medio_parada_gf
            ganho_total_gf = saldo_ritmo_vs_nom_gf + gf_salvas_paradas
        elif modo_medicao == "MODO_SOMBRA":
            saldo_ritmo_vs_nom_gf = -ganho_sprint
            gf_salvas_paradas = 0.0
            ganho_total_gf = -(ganho_sprint + gf_evit_live)
        else:
            saldo_ritmo_vs_nom_gf = 0.0
            gf_salvas_paradas = 0.0
            ganho_total_gf = 0.0

        v_real_med = (prod_real / horas_ativas) if horas_ativas > 0 else 0.0
        v_v4_med = (prod_v4 / horas_ativas) if horas_ativas > 0 else 0.0
        v_sem_med = (prod_sem / horas_ativas) if horas_ativas > 0 else 0.0

        return {
            "saldo_ritmo_vs_nom_gf": saldo_ritmo_vs_nom_gf,
            "ganho_sprint": ganho_sprint,
            "gf_evit_live": gf_evit_live,
            "eventos_evit_live": eventos_evit_live,
            "incursoes_tot": incursoes_tot,
            "horas_ativas": horas_ativas,
            "pacote": {
                "tags": {
                    "segue_habilitado": "true" if segue_habilitado else "false",
                    "modo_medicao": modo_medicao,
                    "trava_entrada": str(trava_int),
                    "origem_medidor": "docker_opc_v4",
                },
                "fields": {
                    "ganho_total_garrafas_gf": round(ganho_total_gf, 2),
                    "saldo_ritmo_vs_nominal_gf": round(saldo_ritmo_vs_nom_gf, 2),
                    "gf_ganhas_paradas_evitadas": round(gf_salvas_paradas, 2),
                    "ganho_sprint_gf": round(ganho_sprint, 2),
                    "minutos_em_sprint": round(min_sprint, 2),
                    "gf_modulacao_protecao": round(gf_mod_prot, 2),
                    "minutos_modulacao_protecao": round(min_mod_prot, 2),
                    "defesas_sucesso_total": int(defesas_tot),
                    "incursoes_criticas_total": int(incursoes_tot),
                    "taxa_sobrevivencia_critica_pct": round(taxa_sobrev_pct, 2),
                    "eventos_evitaveis": int(eventos_evit_live),
                    "tempo_evitavel_min": round(tempo_evit_live_s / 60.0, 2),
                    "gf_evitaveis_recuperaveis": round(gf_evit_live, 2),
                    "paradas_evitaveis_por_hora": round(paradas_evit_h, 3),
                    "eventos_descartados_externos": int(self.eventos_descartados),
                    "tempo_descartado_min": round(self.tempo_descartado_s / 60.0, 2),
                    "v_real_media_cph": round(v_real_med, 1),
                    "v_v4_media_cph": round(v_v4_med, 1),
                    "v_sem_controle_media_cph": round(v_sem_med, 1),
                    "producao_real_gf": round(prod_real, 2),
                    "producao_v4_gf": round(prod_v4, 2),
                    "producao_nominal_gf": round(prod_nominal, 2),
                    "horas_ativas_trava_aberta": round(horas_ativas, 4),
                },
            },
        }

    def atualizar_e_verificar_emissao(
        self,
        v_atual: float,
        v_setpoint: float,
        v_sem_controle: Optional[float],
        segue_habilitado: bool,
        trava_entrada: Optional[bool],
        b1: float,
        b2: float,
        b3: float,
        b4: float,
        v_in: float,
        v_out: float,
        status_maquina_codigo: Optional[int],
        dt_s: float,
        timestamp_s: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Atualiza os acumuladores da hora corrente com a amostra do ciclo atual.
        Na virada da hora cheia, faz flush do fechamento da hora anterior (em
        `consumir_fechamentos_pendentes()`) e zera os acumuladores horários.
        Retorna dicionário pronto para InfluxDB apenas quando há atualização relevante.
        """
        dt_s_val = float(dt_s) if (dt_s and 0.0 < dt_s <= 120.0) else 10.0
        dt_h = dt_s_val / 3600.0
        dt_min = dt_s_val / 60.0
        trava_int = 1 if trava_entrada is True else 0
        st_cod = int(status_maquina_codigo) if status_maquina_codigo is not None else 128
        v_sem = float(v_sem_controle) if (v_sem_controle is not None and v_sem_controle > 0) else float(self.vel_nom)

        hora_atual = self._calc_hora_bucket(timestamp_s)
        if self._hora_bucket is None:
            self._hora_bucket = hora_atual
        elif hora_atual != self._hora_bucket:
            snap_ant = self._calcular_snapshot(self._ultimo_segue_hab_visto, self._ultimo_trava_visto)
            if (
                snap_ant["horas_ativas"] > 0
                or snap_ant["eventos_evit_live"] > 0
                or self.eventos_descartados > 0
                or snap_ant["incursoes_tot"] > 0
            ):
                pac_fech = snap_ant["pacote"]
                pac_fech["timestamp_s"] = int((self._hora_bucket + 1) * 3600 - 1)
                self._pacotes_fechamento_pendentes.append(pac_fech)
            self._zerar_acumuladores_horarios()
            self._hora_bucket = hora_atual
            self._salvar_estado()

        self._ultimo_segue_hab_visto = bool(segue_habilitado)
        self._ultimo_trava_visto = trava_int

        # 1. Atualiza auditoria de paradas evitáveis (com rampa) e defesas em zona crítica
        self._processar_parada(
            v_atual=float(v_atual),
            trava_int=trava_int,
            b1=float(b1), b2=float(b2), b3=float(b3), b4=float(b4),
            v_in=float(v_in), v_out=float(v_out),
            st_cod=st_cod,
            dt_s=dt_s_val,
        )
        self._processar_zona_critica(
            v_atual=float(v_atual),
            trava_int=trava_int,
            b2=float(b2), b3=float(b3), b4=float(b4),
            v_in=float(v_in), v_out=float(v_out),
            st_cod=st_cod,
        )

        # 2. Acumula ritmo ativo (trava aberta, velocidade > corte e LMS 128 sem falha 1024)
        maquina_rodando_lms = bool((st_cod == 128 or (st_cod & 128)) and not (st_cod & 1024))
        if trava_int == 0 and v_atual > self.limiar_parada_cph and maquina_rodando_lms:
            if segue_habilitado:
                self.horas_on += dt_h
                self.prod_real_on_gf += float(v_atual) * dt_h
                self.prod_v4_on_gf += float(v_setpoint) * dt_h
                self.prod_sem_on_gf += v_sem * dt_h
                if float(v_atual) > self.vel_nom + 100.0:
                    self.minutos_sprint_on += dt_min
                    self.ganho_sprint_on_gf += (float(v_atual) - self.vel_nom) * dt_h
                elif float(v_atual) < self.vel_nom - 100.0:
                    self.minutos_mod_prot_on += dt_min
                    self.gf_mod_prot_on += (self.vel_nom - float(v_atual)) * dt_h
            else:
                self.horas_off += dt_h
                self.prod_real_off_gf += float(v_atual) * dt_h
                self.prod_v4_off_gf += float(v_setpoint) * dt_h
                self.prod_sem_off_gf += v_sem * dt_h
                if float(v_setpoint) > self.vel_nom + 100.0 and float(v_setpoint) > float(v_atual):
                    self.minutos_sprint_off += dt_min
                    self.ganho_sprint_off_gf += (float(v_setpoint) - float(v_atual)) * dt_h
                if float(v_setpoint) < self.vel_nom - 100.0:
                    self.minutos_mod_prot_off += dt_min
                    self.gf_mod_prot_off += (self.vel_nom - float(v_setpoint)) * dt_h

        # 3. Métricas consolidadas por modo (referência nominal estável)
        snap = self._calcular_snapshot(segue_habilitado, trava_int)
        saldo_ritmo_vs_nom_gf = snap["saldo_ritmo_vs_nom_gf"]
        ganho_sprint = snap["ganho_sprint"]
        gf_evit_live = snap["gf_evit_live"]
        eventos_evit_live = snap["eventos_evit_live"]
        incursoes_tot = snap["incursoes_tot"]
        horas_ativas = snap["horas_ativas"]

        # 4. Verifica mudança relevante para emissão econômica no InfluxDB
        mudou_saldo = (abs(saldo_ritmo_vs_nom_gf - self._ultimo_saldo_enviado_gf) >= self.delta_minimo_emissao_gf) or (
            abs(ganho_sprint - self._ultimo_sprint_enviado_gf) >= self.delta_minimo_emissao_gf
        )
        mudou_parada = (
            (eventos_evit_live != self._ultimo_eventos_evitaveis_enviado)
            or (self.eventos_descartados != self._ultimo_eventos_desc_enviado)
            or (abs(gf_evit_live - self._ultimo_gf_evitaveis_enviado) >= 1.0)
        )
        mudou_defesa = incursoes_tot != self._ultimo_incursoes_enviado
        mudou_estado = self._ultimo_segue_hab_enviado is not None and segue_habilitado != self._ultimo_segue_hab_enviado
        primeira_vez_valida = (not self._ja_enviou) and (horas_ativas > 0 or eventos_evit_live > 0 or self.eventos_descartados > 0 or incursoes_tot > 0)

        if not (primeira_vez_valida or mudou_saldo or mudou_parada or mudou_defesa or mudou_estado):
            return None

        self._ja_enviou = True
        self._ultimo_saldo_enviado_gf = saldo_ritmo_vs_nom_gf
        self._ultimo_sprint_enviado_gf = ganho_sprint
        self._ultimo_gf_evitaveis_enviado = gf_evit_live
        self._ultimo_eventos_evitaveis_enviado = eventos_evit_live
        self._ultimo_eventos_desc_enviado = self.eventos_descartados
        self._ultimo_incursoes_enviado = incursoes_tot
        self._ultimo_segue_hab_enviado = segue_habilitado
        self._salvar_estado()

        return snap["pacote"]
