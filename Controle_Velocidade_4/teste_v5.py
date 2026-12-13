# -*- coding: utf-8 -*-
"""Testes unitarios da Evolucao V5 (4.1 Balanco de Massa, 4.2 Causalidade, 4.3 Auditoria InfluxDB)."""

import os
import sys

DIRETORIO_ATUAL = os.path.dirname(os.path.abspath(__file__))
if DIRETORIO_ATUAL not in sys.path:
    sys.path.insert(0, DIRETORIO_ATUAL)

from auditor_ganho_influx_v5 import auditar_registros_ganho_v5
from funcao_controle_v4 import ControladorVelocidadeV4
from simulador_v5 import (
    calcular_corte_parada_hist,
    calcular_trend_vout_causal_v5,
    calibrar_metricas_medidor_csv,
    escalar_alpha_ewma,
    estimar_capacidades_buffers_v5,
    filtrar_buffer_causal_v5,
    simular_malha_fechada_v5,
)


def test_42_causalidade_e_paridade():
    print("Testando V5 (4.2): Causalidade, escala de alpha EWMA e paridade com campo...")
    a30 = escalar_alpha_ewma(0.25, 10.0, 30.0)
    assert abs(a30 - (1.0 - 0.75 ** 3)) < 1e-6, f"Alpha 30s incorreto: {a30}"

    # Spike no passo t+1 (indice 3) NAO pode alterar o valor filtrado em t (indice 2)
    b_base = [50.0, 50.0, 50.0, 50.0, 50.0]
    b_fut = [50.0, 50.0, 50.0, 95.0, 50.0]
    v_ok = [60000.0] * 5
    f1 = filtrar_buffer_causal_v5(b_base, v_ok, 60000.0, 0.25, modo="b2")
    f2 = filtrar_buffer_causal_v5(b_fut, v_ok, 60000.0, 0.25, modo="b2")
    assert f1[2] == f2[2], f"Filtro vazou futuro t+1 para t: {f1[2]} vs {f2[2]}"

    # Fast-Path B3 com v_out < 20% e salto >= +15%
    b3_salto = [60.0, 60.0, 86.0, 86.0]
    v_out = [60000.0, 60000.0, 0.0, 30000.0]
    f3 = filtrar_buffer_causal_v5(b3_salto, v_out, 60000.0, 0.25, modo="b3")
    assert f3[2] == 86.0 and f3[3] == 86.0, f"Fast-Path B3 causal falhou: {f3}"

    # Paridade de trend_vout causal com ControladorVelocidadeV4
    v_out_seq = [40000.0, 40250.0, 45000.0, 50000.0]
    t_sim = calcular_trend_vout_causal_v5(v_out_seq, dt_s=10.0, alpha_trend=0.5)
    ctrl = ControladorVelocidadeV4(velocidade_nominal=60000.0, alpha_ewma=0.25)
    t_ctrl = []
    for vo in v_out_seq:
        ctrl.calcular_velocidade(50, 50, 50, 50, v_in=60000, v_out=vo, delta_t_s=10.0)
        t_ctrl.append(ctrl.trend_vout_f)
    for idx in range(len(v_out_seq)):
        assert abs(t_sim[idx] - t_ctrl[idx]) < 1e-6, f"Divergencia trend_vout em {idx}: {t_sim[idx]} vs {t_ctrl[idx]}"
    print("  ✅ V5 (4.2) OK: 100% causal e com paridade exata de trend_vout.")


def test_41_estimacao_capacidades_e_malha_fechada():
    print("Testando V5 (4.1): Estimacao de C_B2/C_B3 e balanco de massa incremental...")
    dt_s = 10.0
    vel_nom = 60000.0
    c_b2_true = 1500.0
    c_b3_true = 2000.0
    n = 30
    b2_raw = [50.0] * n
    b3_raw = [50.0] * n
    v_in = [60000.0] * n
    v_ech = [60000.0] * n
    v_out = [60000.0] * n

    for i in range(1, n):
        if i < 15:
            # ECI cai para 42000 enquanto Enchedora fica em 60000 -> B2 drena
            v_in[i] = 42000.0
        else:
            # Pasteurizador cai para 40000 enquanto Enchedora fica em 60000 -> B3 enche
            v_out[i] = 40000.0
        b2_raw[i] = max(0.0, min(100.0, b2_raw[i - 1] + ((v_in[i] - v_ech[i]) / c_b2_true) * (dt_s / 3600.0) * 100.0))
        b3_raw[i] = max(0.0, min(100.0, b3_raw[i - 1] + ((v_ech[i] - v_out[i]) / c_b3_true) * (dt_s / 3600.0) * 100.0))

    c_b2_est, c_b3_est, info = estimar_capacidades_buffers_v5(
        b2_raw, b3_raw, v_in, v_ech, v_out, dt_s=dt_s, vel_nom=vel_nom, janela_passos=4, min_amostras=3
    )
    assert info["estimado_b2_por_dados"] and abs(c_b2_est - c_b2_true) < 50.0, f"C_B2 inesperado: {c_b2_est}"
    assert info["estimado_b3_por_dados"] and abs(c_b3_est - c_b3_true) < 50.0, f"C_B3 inesperado: {c_b3_est}"

    # Simulacao em malha fechada: quando b3_raw sobe para 85% e controlador desacelera abaixo de v_ech_real,
    # B3 simulado deve ficar menor que B3 bruto (alivio fisico real pela desaceleracao).
    m = 20
    b2_r = [60.0] * m
    b3_r = [84.0] * m
    v_ech_r = [60000.0] * m
    v_in_r = [60000.0] * m
    v_out_r = [45000.0] * m
    zeros = [0.0] * m
    paradas = [False] * m
    paradas[-1] = True  # Testa reset na parada longa

    v_otim, _, b2_sim, b3_sim = simular_malha_fechada_v5(
        b2_raw=b2_r, b3_raw=b3_r, v_ech_real=v_ech_r, v_in_real=v_in_r, v_out_real=v_out_r,
        w_ff_b1=zeros, b4_alerta=zeros, mu_acelerando_jusante=zeros, mascara_parada_longa=paradas,
        vel_nominal=60000.0, v_nominal=60000.0, v_sprint=62000.0, v_reduz=51000.0, v_reduz_profundo=43320.0,
        b2_lim=25.0, b3_lim=78.0, rampa_b2=15.0, rampa_b3=15.0, peso_retomada=0.37,
        margem_sprint_liga=24.8, margem_sprint_desliga=2.0, b3_teto_seguro=80.0,
        tem_b1=False, tem_b4=False, habilitar_mod_profunda=True,
        max_rampa_subida=20000.0, max_rampa_descida=60000.0,
        dt_s=10.0, alpha_ewma=0.25, c_b2=1500.0, c_b3=2000.0,
    )
    assert v_otim[5] < 60000.0, f"Deveria modular abaixo da nominal com B3=84%: {v_otim[5]}"
    assert b3_sim[5] < 84.0, f"Malha fechada deveria aliviar B3 abaixo de 84%: {b3_sim[5]}"
    assert b2_sim[5] > 60.0, f"Malha fechada deveria preservar B2 acima de 60%: {b2_sim[5]}"
    assert v_otim[-1] == 0.0, "Parada longa deve zerar velocidade"
    print(f"  ✅ V5 (4.1) OK: C_B2={c_b2_est:.0f} gf, C_B3={c_b3_est:.0f} gf | B3 aliviado para {b3_sim[5]:.2f}%.")


def test_43_auditoria_ganho_influx():
    print("Testando V5 (4.3): Auditoria de ganho liquido via InfluxDB/registros...")
    registros = [
        # t=0s: referencia inicial (dt=10s) - Sprint +2000 CPH por 10s = +5.555... gf
        {"_time": "2026-12-13T10:00:00Z", "v_atual_cph": 62000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 1},
        # t=10s: Sprint +2000 CPH por 10s = +5.555... gf
        {"_time": "2026-12-13T10:00:10Z", "v_atual_cph": 62000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 1},
        # t=20s: motivo_id=65 (restricao local enchedora) -> DEVE SER EXCLUIDO
        {"_time": "2026-12-13T10:00:20Z", "v_atual_cph": 40000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 65},
        # t=30s: motivo_id=99 (parada propria) -> DEVE SER EXCLUIDO
        {"_time": "2026-12-13T10:00:30Z", "v_atual_cph": 0.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 99},
        # t=40s: segue_habilitado=false -> DEVE SER EXCLUIDO
        {"_time": "2026-12-13T10:00:40Z", "v_atual_cph": 50000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "false", "modo_sombra": "false", "motivo_id": 0},
        # t=50s: modo_sombra=true -> EXCLUIDO por padrao
        {"_time": "2026-12-13T10:00:50Z", "v_atual_cph": 50000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "true", "motivo_id": 10},
        # t=60s: modulacao preventiva (-1000 CPH por 10s = -2.777... gf)
        {"_time": "2026-12-13T10:01:00Z", "v_atual_cph": 59000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 20},
        # t=600s: gap de 540s (> dt_max_s=120s) -> GAP DESCARTADO
        {"_time": "2026-12-13T10:10:00Z", "v_atual_cph": 62000.0, "velocidade_maquina_sem_controle_cph": 60000.0, "segue_habilitado": "true", "modo_sombra": "false", "motivo_id": 1},
    ]
    res = auditar_registros_ganho_v5(registros, dt_padrao_s=10.0, dt_max_s=120.0)
    assert res["amostras_validas"] == 3, f"Esperadas 3 amostras validas, obtido {res['amostras_validas']}"
    assert res["amostras_excluidas_motivo"] == 2
    assert res["amostras_sem_segue"] == 1
    assert res["amostras_modo_sombra"] == 1
    assert res["gaps_descartados"] == 1
    # Ganho liquido esperado: (+2000 +2000 -1000) * 10 / 3600 = +8.333... -> round 8.3
    assert abs(res["ganho_liquido_gf"] - 8.3) < 0.2, f"Ganho liquido inesperado: {res['ganho_liquido_gf']}"

    # Caso sem tag_velocidade_sem_controle -> nao inventa baseline
    res_sem_tag = auditar_registros_ganho_v5([
        {"_time": "2026-12-13T10:00:00Z", "v_atual_cph": 60000.0, "segue_habilitado": "true", "motivo_id": 0}
    ])
    assert res_sem_tag["paired_tag_disponivel"] is False and res_sem_tag["ganho_liquido_gf"] == 0.0
    print(f"  ✅ V5 (4.3) OK: Ganho liquido={res['ganho_liquido_gf']} gf, motivos 65/99/sombra/gap isolados.")


def test_calibracao_medidor_csv():
    print("Testando calibracao automatica de taxa_risco e custo_parada_gf via CSV...")
    vel_nom = 60000.0
    # 25 amostras no plato de rastejo ~20.000 CPH -> 20000 * 1.15 = 23000.0
    v_rastejo = [20000.0] * 25 + [60000.0] * 10
    corte = calcular_corte_parada_hist(v_rastejo, vel_nom)
    assert corte == 23000.0, f"Corte esperado 23000.0, obtido {corte}"

    # Cenario sintetico com 1 incursao critica que falha (B2 <= 25% -> v_ech zera) e recupera
    n = 30
    ts = [float(1700000000 + i * 30) for i in range(n)]
    v_ech = [60000.0] * n
    v_in = [60000.0] * n
    v_out = [60000.0] * n
    b1 = [80.0] * n
    b2 = [60.0] * n
    b3 = [40.0] * n
    b4 = [20.0] * n

    for idx in range(10, 14):
        b2[idx] = 15.0
    v_ech[12] = 0.0
    v_ech[13] = 0.0

    cal = calibrar_metricas_medidor_csv(
        ts_series=ts,
        v_ech=v_ech,
        v_in=v_in,
        v_out=v_out,
        b1=b1,
        b2=b2,
        b3=b3,
        b4=b4,
        b1_lim=10.0,
        b2_lim=25.0,
        b3_lim=85.0,
        b4_lim=85.0,
        vel_nom=vel_nom,
        limiar_parada_cph=corte,
        default_time_step=30.0,
    )
    assert cal["incursoes_criticas_hist"] >= 1, f"Esperada incursao critica, obtido {cal}"
    assert cal["eventos_evitaveis_hist"] >= 1, f"Esperado evento evitavel, obtido {cal}"
    assert cal["calibrado_do_csv"] is True
    assert 0.0 <= cal["taxa_risco_zona_parada"] <= 1.0
    assert cal["custo_medio_parada_gf"] > 0.0
    print(f"  ✅ Calibracao OK: taxa_risco={cal['taxa_risco_zona_parada']}, custo_parada={cal['custo_medio_parada_gf']} gf")


if __name__ == "__main__":
    test_42_causalidade_e_paridade()
    test_41_estimacao_capacidades_e_malha_fechada()
    test_43_auditoria_ganho_influx()
    test_calibracao_medidor_csv()
    print("\n🎉 TODOS OS TESTES V5 PASSARAM!")
