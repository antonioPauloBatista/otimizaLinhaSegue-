# -*- coding: utf-8 -*-
"""
Motor Causal e de Malha Fechada V5 (Digital Twin) para o Otimizador Segue.

Implementa:
- 4.1 Balanco de massa dinamico incremental ancorado (B2 e B3) com estimacao robusta de C_B2 e C_B3.
- 4.2 Filtragem 100% causal (EWMA + Fast-Path B2/B3 + EWMA na derivada de v_out) alinhada ao ciclo de campo.
"""

import math
from statistics import median


def escalar_alpha_ewma(alpha_ref: float, dt_ref_s: float, dt_atual_s: float) -> float:
    """Converte alpha EWMA de referencia (ex: 0.25 @ 10s) para qualquer passo dt_atual_s preservando tau."""
    a_ref = max(0.01, min(0.999, float(alpha_ref)))
    dt_r = max(0.1, float(dt_ref_s))
    dt_a = max(0.1, float(dt_atual_s))
    if abs(dt_a - dt_r) < 1e-9:
        return a_ref
    return float(1.0 - (1.0 - a_ref) ** (dt_a / dt_r))


def filtrar_buffer_causal_v5(b_raw, v_comp, vel_nom: float, alpha_ewma: float, modo: str = "b2"):
    """
    Aplica filtro EWMA estritamente causal (sem mediana centrada [t-1, t, t+1])
    espelhando o Fast-Path dinamico de ControladorVelocidadeV4.
    """
    n = len(b_raw)
    if n == 0:
        return []
    alpha = max(0.0, min(1.0, float(alpha_ewma)))
    limiar_v = 0.20 * float(vel_nom)
    out = [0.0] * n

    b_f = float(b_raw[0])
    b_prev = b_f
    out[0] = max(0.0, min(100.0, b_f))

    for i in range(1, n):
        b_val = float(b_raw[i])
        delta_b = b_val - b_prev
        b_prev = b_val
        vc = float(v_comp[i])

        if modo == "b2":
            bypass = (vc < limiar_v) and (delta_b <= -15.0 or b_val <= 15.0)
        elif modo == "b3":
            bypass = (vc < limiar_v) and (delta_b >= 15.0 or b_val >= 85.0)
        else:
            bypass = False

        if bypass:
            b_f = b_val
        else:
            b_f = alpha * b_val + (1.0 - alpha) * b_f

        if b_f < 0.0:
            b_f = 0.0
        elif b_f > 100.0:
            b_f = 100.0
        out[i] = b_f
    return out


def calcular_trend_vout_causal_v5(v_out_arr, dt_s: float, alpha_trend: float = 0.5):
    """Calcula a derivada causal da velocidade de saida com EWMA (paridade com ControladorVelocidadeV4)."""
    n = len(v_out_arr)
    if n == 0:
        return []
    dt = max(1.0, float(dt_s))
    alpha = max(0.0, min(1.0, float(alpha_trend)))
    out = [0.0] * n
    trend_f = 0.0
    v_prev = float(v_out_arr[0])
    for i in range(1, n):
        v_cur = float(v_out_arr[i])
        bruto = (v_cur - v_prev) / dt
        v_prev = v_cur
        trend_f = alpha * bruto + (1.0 - alpha) * trend_f
        out[i] = trend_f
    return out


def estimar_capacidades_buffers_v5(
    b2_raw,
    b3_raw,
    v_in,
    v_ech,
    v_out,
    dt_s: float,
    vel_nom: float,
    janela_passos: int = 6,
    min_amostras: int = 5,
):
    """
    Estima as capacidades equivalentes C_B2 e C_B3 (em garrafas de 0% a 100%) via janelas
    limpas fora de saturacao (15% < B < 85%) com desequilibrio de vazao consistente.
    """
    n = len(b2_raw)
    dt = max(1.0, float(dt_s))
    v_nom = max(1000.0, float(vel_nom))
    w = max(2, int(janela_passos))

    cap_min = v_nom * (18.0 / 3600.0)
    cap_max = v_nom * (900.0 / 3600.0)
    cap_padrao = v_nom * (90.0 / 3600.0)
    limiar_fluxo_cph = max(4000.0, 0.08 * v_nom)

    def _estimar_um(b_arr, v_a, v_b):
        amostras = []
        if n <= w:
            return cap_padrao, 0
        for i in range(0, n - w, max(1, w // 2)):
            b_ini = float(b_arr[i])
            b_fim = float(b_arr[i + w])
            if not (15.0 < b_ini < 85.0 and 15.0 < b_fim < 85.0):
                continue
            db = b_fim - b_ini
            if abs(db) < 1.5:
                continue
            fluxo_soma = 0.0
            for j in range(i, i + w):
                fluxo_soma += float(v_a[j]) - float(v_b[j])
            fluxo_medio = fluxo_soma / float(w)
            if abs(fluxo_medio) < limiar_fluxo_cph:
                continue
            if (fluxo_medio > 0.0 and db <= 0.0) or (fluxo_medio < 0.0 and db >= 0.0):
                continue
            garrafas_liquidas = fluxo_soma * (dt / 3600.0)
            cap_est = (garrafas_liquidas / db) * 100.0
            if cap_min <= cap_est <= cap_max:
                amostras.append(cap_est)
        if len(amostras) >= min_amostras:
            return float(median(amostras)), len(amostras)
        return float(cap_padrao), len(amostras)

    c_b2, n_b2 = _estimar_um(b2_raw, v_in, v_ech)
    c_b3, n_b3 = _estimar_um(b3_raw, v_ech, v_out)
    info = {
        "c_b2_garrafas": round(c_b2, 1),
        "c_b3_garrafas": round(c_b3, 1),
        "amostras_b2": n_b2,
        "amostras_b3": n_b3,
        "estimado_b2_por_dados": n_b2 >= min_amostras,
        "estimado_b3_por_dados": n_b3 >= min_amostras,
    }
    return c_b2, c_b3, info


def _trap(x: float, a: float, b: float, c: float, d: float) -> float:
    if x <= a or x >= d:
        return 0.0
    if a < x <= b:
        return (x - a) / (b - a) if b > a else 1.0
    if b < x <= c:
        return 1.0
    return (d - x) / (d - c) if d > c else 1.0


def simular_malha_fechada_v5(
    b2_raw,
    b3_raw,
    v_ech_real,
    v_in_real,
    v_out_real,
    w_ff_b1,
    b4_alerta,
    mu_acelerando_jusante,
    mascara_parada_longa,
    vel_nominal: float,
    v_nominal: float,
    v_sprint: float,
    v_reduz: float,
    v_reduz_profundo: float,
    b2_lim: float,
    b3_lim: float,
    rampa_b2: float,
    rampa_b3: float,
    peso_retomada: float,
    margem_sprint_liga: float,
    margem_sprint_desliga: float,
    b3_teto_seguro: float,
    tem_b1: bool,
    tem_b4: bool,
    habilitar_mod_profunda: bool,
    max_rampa_subida: float,
    max_rampa_descida: float,
    dt_s: float,
    alpha_ewma: float,
    c_b2: float,
    c_b3: float,
    tau_ancora_s: float = 150.0,
    limiar_manut_cph: float = None,
):
    """
    Executa simulacao causal passo a passo em malha fechada incremental (B2 e B3).
    Retorna (v_otimizada, v_sug_bruta, b2_sim_f, b3_sim_f).
    """
    n = len(b2_raw)
    v_otimizada = [0.0] * n
    v_sug_bruta = [0.0] * n
    b2_sim_f = [0.0] * n
    b3_sim_f = [0.0] * n

    if n == 0:
        return v_otimizada, v_sug_bruta, b2_sim_f, b3_sim_f

    dt = max(1.0, float(dt_s))
    decay = math.exp(-dt / max(60.0, float(tau_ancora_s))) if tau_ancora_s > 0 else 1.0
    fator_b2 = (dt / 3600.0) * 100.0 / max(100.0, float(c_b2))
    fator_b3 = (dt / 3600.0) * 100.0 / max(100.0, float(c_b3))
    limiar_v = 0.20 * float(vel_nominal)
    limiar_manut = float(limiar_manut_cph) if limiar_manut_cph is not None else limiar_v
    limiar_folga_b3 = min(50.0, max(35.0, 0.55 * b3_lim))
    limiar_b3_prof = max(75.0, b3_lim)
    limiar_b3_prof_hi = min(95.0, limiar_b3_prof + 10.0)

    b2_sprint_off = min(56.0, max(b2_lim + 2.0, b2_lim + margem_sprint_desliga))
    b2_sprint_on = min(60.0, max(b2_sprint_off + 4.0, b2_lim + margem_sprint_liga))
    b3_sprint_on = max(50.0, b3_lim - 8.0)
    b3_sprint_off = min(b3_teto_seguro, max(48.0, b3_lim - 1.0))

    v_piso_min = min(v_reduz, v_reduz_profundo)
    alpha = max(0.0, min(1.0, float(alpha_ewma)))
    one_minus_alpha = 1.0 - alpha

    delta_b2 = 0.0
    delta_b3 = 0.0
    b2_f = float(b2_raw[0])
    b3_f = float(b3_raw[0])
    b2_prev_raw = b2_f
    b3_prev_raw = b3_f
    v_atual = float(v_nominal)
    v_prev_otim = float(v_ech_real[0])
    sprint_at = False

    for i in range(n):
        parada_longa = bool(mascara_parada_longa[i])
        v_ech_i = float(v_ech_real[i])
        v_in_i = float(v_in_real[i])
        v_out_i = float(v_out_real[i])
        b2_r = float(b2_raw[i])
        b3_r = float(b3_raw[i])

        if parada_longa:
            delta_b2 = 0.0
            delta_b3 = 0.0
        elif i > 0:
            v_ech_prev = float(v_ech_real[i - 1])
            if v_ech_i >= limiar_manut and v_ech_prev >= limiar_manut:
                dv_ech = v_ech_prev - v_prev_otim
                delta_b2 = decay * delta_b2 + dv_ech * fator_b2
                delta_b3 = decay * delta_b3 - dv_ech * fator_b3
            else:
                # Maquina real parada (< limiar_manut): nao integra dv_ech ficticio, apenas ancora
                delta_b2 *= decay
                delta_b3 *= decay
            if b2_r <= 2.0 or b2_r >= 98.0:
                delta_b2 *= 0.5
            if b3_r <= 2.0 or b3_r >= 98.0:
                delta_b3 *= 0.5

        b2_sim_r = b2_r + delta_b2
        if b2_sim_r < 0.0:
            b2_sim_r = 0.0
            delta_b2 = -b2_r
        elif b2_sim_r > 100.0:
            b2_sim_r = 100.0
            delta_b2 = 100.0 - b2_r

        b3_sim_r = b3_r + delta_b3
        if b3_sim_r < 0.0:
            b3_sim_r = 0.0
            delta_b3 = -b3_r
        elif b3_sim_r > 100.0:
            b3_sim_r = 100.0
            delta_b3 = 100.0 - b3_r

        if i == 0:
            b2_f = b2_sim_r
            b3_f = b3_sim_r
        else:
            db2_step = b2_sim_r - b2_prev_raw
            if (v_in_i < limiar_v) and (db2_step <= -15.0 or b2_sim_r <= 15.0):
                b2_f = b2_sim_r
            else:
                b2_f = alpha * b2_sim_r + one_minus_alpha * b2_f

            db3_step = b3_sim_r - b3_prev_raw
            if (v_out_i < limiar_v) and (db3_step >= 15.0 or b3_sim_r >= 85.0):
                b3_f = b3_sim_r
            else:
                b3_f = alpha * b3_sim_r + one_minus_alpha * b3_f

        b2_prev_raw = b2_sim_r
        b3_prev_raw = b3_sim_r
        b2_sim_f[i] = b2_f
        b3_sim_f[i] = b3_f

        # Regras Fuzzy Takagi-Sugeno
        b2_baixo = _trap(b2_f, -1.0, 0.0, b2_lim - rampa_b2, b2_lim)
        b2_normal = _trap(b2_f, b2_lim - rampa_b2, b2_lim, 100.0, 101.0)
        b3_normal = _trap(b3_f, -1.0, 0.0, b3_lim, b3_lim + rampa_b3)
        b3_alto = _trap(b3_f, b3_lim, b3_lim + rampa_b3, 100.0, 101.0)

        w_b1 = float(w_ff_b1[i]) if tem_b1 else 0.0
        b4_al = float(b4_alerta[i]) if tem_b4 else 0.0
        mu_acel = float(mu_acelerando_jusante[i])

        if v_out_i < vel_nominal and b3_f >= limiar_folga_b3:
            deficit_saida = min(1.0, max(0.0, (vel_nominal - v_out_i) / (0.25 * vel_nominal)))
        else:
            deficit_saida = 0.0

        if b3_f >= b3_teto_seguro:
            w_saida_cheia = b3_alto
            w_retomada = 0.0
        else:
            urgencia_b3 = max(deficit_saida, min(1.0, max(0.0, (b3_f - 75.0) / 10.0)))
            w_saida_cheia = b3_alto * urgencia_b3 * (1.0 - peso_retomada * mu_acel)
            w_retomada = b3_alto * (peso_retomada * mu_acel)

        if tem_b4:
            w_ff_b4_i = b4_al * deficit_saida if b3_f < 75.0 else b4_al
        else:
            w_ff_b4_i = 0.0

        b3_folgado = b3_f <= limiar_folga_b3
        saida_apta = b3_folgado or (v_out_i >= 0.85 * vel_nominal)
        trava_ok = v_ech_i >= 0.995 * vel_nominal

        if not sprint_at:
            if (b2_f >= b2_sprint_on) and (b3_f <= b3_sprint_on) and saida_apta and (w_b1 == 0.0) and (b4_al == 0.0) and trava_ok:
                sprint_at = True
        else:
            corte = (
                (b2_f <= b2_lim)
                or (b3_f >= b3_lim)
                or ((not b3_folgado) and (v_out_i < 0.70 * vel_nominal))
                or (w_b1 >= 0.25)
                or (b4_al >= 0.25)
                or (not trava_ok)
            )
            saida_h = (
                (b2_f < b2_sprint_off)
                or (b3_f > b3_sprint_off)
                or (not saida_apta)
                or (w_b1 > 0.0)
                or (b4_al > 0.05)
            )
            if corte or saida_h:
                sprint_at = False

        w_sprint = 1.0 if sprint_at else 0.0

        if habilitar_mod_profunda and b3_f >= limiar_b3_prof:
            mu_b3_c = _trap(b3_f, limiar_b3_prof, limiar_b3_prof_hi, 100.0, 101.0)
            mu_sl = min(1.0, max(0.0, (0.70 * vel_nominal - v_out_i) / (0.20 * vel_nominal))) if v_out_i < 0.70 * vel_nominal else 0.0
            urg_prof = max(mu_sl, min(1.0, max(0.0, (b3_f - 85.0) / 10.0))) if b3_f >= 85.0 else mu_sl
            w_mod_prof = mu_b3_c * urg_prof * (1.0 - peso_retomada * mu_acel)
        else:
            w_mod_prof = 0.0

        w_saida_leve = max(0.0, w_saida_cheia - w_mod_prof)
        w_normal = min(b2_normal, b3_normal) * (1.0 - w_sprint)

        num = (
            (b2_baixo * v_reduz)
            + (w_saida_leve * v_reduz)
            + (w_mod_prof * v_reduz_profundo)
            + (w_retomada * v_nominal)
            + (w_ff_b4_i * v_reduz)
            + (w_normal * v_nominal)
            + (w_sprint * v_sprint)
        )
        den = b2_baixo + w_saida_leve + w_mod_prof + w_retomada + w_ff_b4_i + w_normal + w_sprint
        if tem_b1 and w_b1 > 0.0:
            num += w_b1 * v_reduz
            den += w_b1

        v_bruta = v_nominal if den == 0.0 else (num / den)
        v_piso = v_piso_min if (habilitar_mod_profunda and w_mod_prof > 0.01) else v_reduz
        if v_bruta < v_piso:
            v_bruta = v_piso
        elif v_bruta > v_sprint:
            v_bruta = v_sprint
        v_sug_bruta[i] = v_bruta

        if parada_longa:
            v_atual = 0.0
        else:
            if v_atual == 0.0:
                v_atual = min(v_bruta, v_reduz)
            else:
                delta_v = v_bruta - v_atual
                if delta_v > 0.0:
                    v_atual += min(delta_v, max_rampa_subida)
                elif delta_v < 0.0:
                    v_atual -= min(-delta_v, max_rampa_descida)
                else:
                    v_atual = v_bruta
        v_otimizada[i] = v_atual
        v_prev_otim = v_atual

    return v_otimizada, v_sug_bruta, b2_sim_f, b3_sim_f


def calcular_corte_parada_hist(v_ech_hist, vel_nominal: float) -> float:
    """Detecta o platô de rastejo no histórico para o corte do medidor de ganho."""
    corte_base = round(0.20 * vel_nominal) if vel_nominal > 0 else 18000.0
    v_rastejo = [float(v) for v in v_ech_hist if 1000.0 < float(v) <= 0.35 * vel_nominal]
    if len(v_rastejo) >= 20:
        contagem = {}
        for v in v_rastejo:
            b = round(v / 500.0) * 500.0
            contagem[b] = contagem.get(b, 0) + 1
        pico_rastejo = float(max(contagem.items(), key=lambda kv: (kv[1], -kv[0]))[0])
        return max(float(corte_base), float(round((pico_rastejo * 1.15) / 500.0) * 500.0))
    return float(corte_base)


def _converter_timestamps_para_epoch_s(ts_series) -> list:
    """Converte série de timestamps (pandas/datetime/epoch) para segundos epoch float."""
    if hasattr(ts_series, "dt"):
        import pandas as pd

        ts_col = ts_series
        if getattr(ts_col.dt, "tz", None) is not None:
            ts_col = ts_col.dt.tz_convert("UTC").dt.tz_localize(None)
        return ((ts_col - pd.Timestamp("1970-01-01")) / pd.Timedelta("1s")).tolist()
    return [float(t) for t in ts_series]


def calibrar_metricas_medidor_csv(
    ts_series,
    v_ech,
    v_in,
    v_out,
    b1,
    b2,
    b3,
    b4,
    b1_lim,
    b2_lim: float,
    b3_lim: float,
    b4_lim,
    vel_nom: float,
    limiar_parada_cph: float,
    status_arr=None,
    tem_b1: bool = True,
    tem_b4: bool = True,
    default_time_step: float = 30.0,
) -> dict:
    """
    Executa uma passada única do MedidorGanhoContinuoV4 em MODO_SOMBRA sobre o CSV histórico
    para calibrar automaticamente `taxa_risco_zona_parada` e `custo_medio_parada_gf`.
    """
    retorno_padrao = {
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
    n = len(v_ech)
    if n == 0:
        return retorno_padrao

    from medidor_ganho_continuo_v4 import MedidorGanhoContinuoV4

    lim_b1_val = float(b1_lim) if (tem_b1 and b1_lim is not None) else 10.0
    lim_b4_val = float(b4_lim) if (tem_b4 and b4_lim is not None) else 85.0
    med = MedidorGanhoContinuoV4(
        b2_lim=float(b2_lim),
        b3_lim=float(b3_lim),
        vel_nom=float(vel_nom),
        limiar_parada_cph=float(limiar_parada_cph) if limiar_parada_cph is not None else None,
        lim_b1=lim_b1_val,
        lim_b4=lim_b4_val,
    )

    ts_list = _converter_timestamps_para_epoch_s(ts_series)
    prev_ts = None
    step_def = float(default_time_step) if (default_time_step and default_time_step > 0) else 30.0

    for i in range(n):
        ts_val = ts_list[i]
        if ts_val is None or (isinstance(ts_val, float) and math.isnan(ts_val)):
            dt = step_def
            ts_atual = (prev_ts + dt) if prev_ts is not None else float(i * dt)
        else:
            ts_atual = float(ts_val)
            dt = (ts_atual - prev_ts) if prev_ts is not None else step_def
            if dt <= 0.0 or dt > 120.0:
                dt = step_def
        prev_ts = ts_atual

        st_cod = int(status_arr[i]) if status_arr is not None else 128
        med.atualizar_e_verificar_emissao(
            v_atual=float(v_ech[i]),
            v_setpoint=float(v_ech[i]),
            v_sem_controle=float(vel_nom),
            segue_habilitado=False,
            trava_entrada=False,
            b1=float(b1[i]),
            b2=float(b2[i]),
            b3=float(b3[i]),
            b4=float(b4[i]),
            v_in=float(v_in[i]),
            v_out=float(v_out[i]),
            status_maquina_codigo=st_cod,
            dt_s=dt,
            timestamp_s=ts_atual,
        )

    pacotes = med.consumir_fechamentos_pendentes() + [med._calcular_snapshot(False, 0)["pacote"]]
    inc_tot = sum(int(p["fields"]["incursoes_criticas_total"]) for p in pacotes)
    def_tot = sum(int(p["fields"]["defesas_sucesso_total"]) for p in pacotes)
    falhas_tot = max(0, inc_tot - def_tot)
    ev_tot = sum(int(p["fields"]["eventos_evitaveis"]) for p in pacotes)
    gf_ev_tot = sum(float(p["fields"]["gf_evitaveis_recuperaveis"]) for p in pacotes)
    hrs_tot = sum(float(p["fields"]["horas_ativas_trava_aberta"]) for p in pacotes)

    cal_taxa = inc_tot > 0
    cal_custo = ev_tot > 0
    taxa_risco = (falhas_tot / inc_tot) if cal_taxa else 0.12
    custo_parada = (gf_ev_tot / ev_tot) if cal_custo else 1500.0
    paradas_h = (ev_tot / hrs_tot) if hrs_tot > 0 else 0.0

    return {
        "taxa_risco_zona_parada": round(float(taxa_risco), 4),
        "custo_medio_parada_gf": round(float(custo_parada), 1),
        "incursoes_criticas_hist": inc_tot,
        "defesas_criticas_hist": def_tot,
        "falhas_criticas_hist": falhas_tot,
        "eventos_evitaveis_hist": ev_tot,
        "gf_evitaveis_hist": round(float(gf_ev_tot), 1),
        "horas_ativas_hist": round(float(hrs_tot), 1),
        "paradas_evitaveis_por_hora_hist": round(float(paradas_h), 3),
        "calibrado_taxa_risco": cal_taxa,
        "calibrado_custo_parada": cal_custo,
        "calibrado_do_csv": bool(cal_taxa and cal_custo),
    }
