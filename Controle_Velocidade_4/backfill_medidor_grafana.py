#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backfill_medidor_grafana.py
Popula o measurement `<measurement_destino>_medidor` no InfluxDB com o histórico passado
a partir de um CSV exportado do Grafana, preservando os timestamps originais.

Uso:
  .venv/bin/python Controle_Velocidade_4/backfill_medidor_grafana.py --csv "Panel Title-data-2026-12-01 08_29_34.csv"
  .venv/bin/python Controle_Velocidade_4/backfill_medidor_grafana.py --csv "Panel Title-data-2026-12-01 08_29_34.csv" --dry-run
"""

import argparse
import csv
import datetime
import json
import os
import sys

DIRETORIO_ATUAL = os.path.dirname(os.path.abspath(__file__))
if DIRETORIO_ATUAL not in sys.path:
    sys.path.insert(0, DIRETORIO_ATUAL)

from gravador_grafana_v4 import GravadorGrafanaV4
from medidor_ganho_continuo_v4 import MedidorGanhoContinuoV4


def _f(val, default=0.0):
    try:
        return float(val) if val not in (None, "", "null", "NaN") else default
    except (ValueError, TypeError):
        return default


def _b(val):
    return str(val).strip().lower() in ("true", "1", "1.0", "t", "sim", "yes")


def _parse_ts_epoch(val):
    s = str(val).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.datetime.strptime(s[:19], fmt)
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def main():
    parser = argparse.ArgumentParser(description="Backfill histórico para o measurement _medidor no InfluxDB")
    parser.add_argument("--csv", required=True, help="Caminho do CSV exportado do Grafana")
    parser.add_argument("--config", default=os.path.join(DIRETORIO_ATUAL, "config_opc_v4.json"), help="Caminho do config_opc_v4.json")
    parser.add_argument("--limiar-parada", type=float, default=None, help="Corte de velocidade de parada (CPH). Padrão: config_opc_v4.json ou 20%% nominal")
    parser.add_argument("--delta-min", type=float, default=1.0, help="Ganho mínimo (gf) para emitir ponto")
    parser.add_argument("--dry-run", action="store_true", help="Apenas simula e exibe amostra sem gravar no InfluxDB")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg_opc = json.load(f)

    params_path = os.path.join(DIRETORIO_ATUAL, "parametros_controle_v4.json")
    params_ia = {}
    if os.path.exists(params_path):
        with open(params_path, "r", encoding="utf-8") as f:
            params_ia = json.load(f)

    id_linha = cfg_opc.get("identificacao_linha", {})
    cfg_tel = dict(cfg_opc.get("telemetria_influx", {}))
    med_base = str(cfg_tel.get("measurement_destino", "equatorial_512_v4")).strip()
    med_destino = str(cfg_tel.get("measurement_medidor", "")).strip() or f"{med_base}_medidor"
    cfg_tel["measurement_destino"] = med_destino

    gravador = GravadorGrafanaV4(cfg_tel)
    vel_nom = float(cfg_opc.get("maquinas", {}).get("velocidade_nominal", 90000.0))
    cfg_lim = cfg_tel.get("velocidade_quando_trava_acionada", cfg_tel.get("limiar_parada_cph"))
    lim_parada = args.limiar_parada if args.limiar_parada is not None else (float(cfg_lim) if cfg_lim is not None else None)
    medidor = MedidorGanhoContinuoV4(
        b2_lim=float(params_ia.get("b2_lim") or 25.0),
        b3_lim=float(params_ia.get("b3_lim") or 87.04),
        vel_nom=vel_nom,
        limiar_parada_cph=lim_parada,
        delta_minimo_emissao_gf=args.delta_min,
    )

    linhas_lp = []
    prev_ts = None
    with open(args.csv, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ts_s = _parse_ts_epoch(row.get("Time", row.get("Timestamp", "")))
            dt_s = float(ts_s - prev_ts) if (ts_s and prev_ts and 0 < (ts_s - prev_ts) <= 120) else 10.0
            if ts_s:
                prev_ts = ts_s

            pac = medidor.atualizar_e_verificar_emissao(
                v_atual=_f(row.get("velocidade_real_cph", row.get("v_atual_cph"))),
                v_setpoint=_f(row.get("velocidade_v4_cph", row.get("v_setpoint_cph"))),
                v_sem_controle=_f(row.get("velocidade_maquina_sem_controle_cph", row.get("velocidade_maquina_sem_controle")), vel_nom),
                segue_habilitado=_b(row.get("segue_habilitado", "false")),
                trava_entrada=(int(_f(row.get("trava_entrada_int", row.get("trava_entrada", 0)))) == 1),
                b1=_f(row.get("b1_pct")),
                b2=_f(row.get("b2_pct")),
                b3=_f(row.get("b3_pct")),
                b4=_f(row.get("b4_pct")),
                v_in=_f(row.get("v_in_cph")),
                v_out=_f(row.get("v_out_cph")),
                status_maquina_codigo=int(_f(row.get("status_maquina_int", 128), 128)),
                dt_s=dt_s,
                timestamp_s=ts_s,
            )
            pacotes = list(medidor.consumir_fechamentos_pendentes())
            if pac is not None:
                pacotes.append(pac)
            for p_env in pacotes:
                tags = {
                    "linha": row.get("linha", id_linha.get("linha", "512")),
                    "fabrica": row.get("fabrica", id_linha.get("fabrica", "Equatorial")),
                    "maquina": row.get("maquina", id_linha.get("nome_principal", "ECH512001")),
                    **p_env["tags"],
                }
                lp = gravador.formatar_line_protocol(
                    measurement=med_destino,
                    tags=tags,
                    fields=p_env["fields"],
                    timestamp_s=p_env.get("timestamp_s", ts_s),
                )
                linhas_lp.append(lp)

    print(f"Measurement destino: {med_destino} | Pontos gerados: {len(linhas_lp)}")
    if not linhas_lp:
        return
    if args.dry_run:
        print("Modo --dry-run (primeira e última linha):")
        print(" ", linhas_lp[0][:180] + "...")
        print(" ", linhas_lp[-1][:180] + "...")
        return

    lote = 200
    enviados = 0
    for i in range(0, len(linhas_lp), lote):
        bloco = "\n".join(linhas_lp[i : i + lote])
        if gravador.enviar_ponto_sync(bloco):
            enviados += len(linhas_lp[i : i + lote])
        else:
            print(f"❌ Falha ao enviar lote {i}: {gravador.ultimo_motivo_falha}")
            break
    print(f"✅ Backfill concluído: {enviados}/{len(linhas_lp)} pontos gravados em '{med_destino}'.")


if __name__ == "__main__":
    main()
