#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Auditor de Ganho Real em Producao via InfluxDB (V5 - Secao 4.3).

Integra continuamente a diferenca entre velocidade real (`v_atual_cph`) e a
referencia sem controle (`velocidade_maquina_sem_controle_cph`) nos periodos
com `segue_habilitado == True`, excluindo restricoes locais da enchedora
(`motivo_id` 65 e 99) e gaps de telemetria, alem de consolidar os eventos do
medidor continuo (`<measurement>_medidor`).
"""

import argparse
import csv
import datetime as dt
import json
import os
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

MOTIVOS_LOCAIS_ENCHEDORA = (65, 99)
MOTIVOS_EXTERNOS_LINHA = (70, 80, 90, 91, 92)


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in ("true", "1", "1.0", "t", "sim", "yes")


def _to_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val in (None, "", "null", "NaN", "nan"):
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def _to_int(val: Any, default: int = 0) -> int:
    f = _to_float(val, None)
    return int(round(f)) if f is not None else default


def _parse_ts_s(val: Any) -> Optional[float]:
    if isinstance(val, (int, float)):
        v = float(val)
        return v / 1000.0 if v > 1e12 else v
    s = str(val or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(s[:19], fmt).timestamp()
        except ValueError:
            continue
    return None


def auditar_registros_ganho_v5(
    registros: Iterable[Dict[str, Any]],
    excluir_motivos: Tuple[int, ...] = MOTIVOS_LOCAIS_ENCHEDORA,
    excluir_externos: bool = False,
    incluir_modo_sombra: bool = False,
    dt_padrao_s: float = 10.0,
    dt_max_s: float = 120.0,
) -> Dict[str, Any]:
    """
    Audita o ganho liquido real (em garrafas) a partir de registros ordenados ou nao.

    Campos aceitos por registro:
    - timestamp / _time
    - v_atual_cph / velocidade_real_cph
    - velocidade_maquina_sem_controle_cph / velocidade_maquina_sem_controle / v_sem_controle
    - segue_habilitado
    - modo_sombra (opcional, padrao False)
    - motivo_id (opcional, padrao 0)
    """
    ordenados = []
    for reg in registros:
        ts = _parse_ts_s(reg.get("timestamp", reg.get("_time")))
        ordenados.append((ts, reg))
    if any(t is not None for t, _ in ordenados):
        ordenados.sort(key=lambda item: (item[0] is None, item[0] or 0.0))

    excluidos_set = set(int(m) for m in excluir_motivos)
    if excluir_externos:
        excluidos_set.update(MOTIVOS_EXTERNOS_LINHA)

    amostras_total = 0
    amostras_validas = 0
    amostras_sem_segue = 0
    amostras_modo_sombra = 0
    amostras_excluidas_motivo = 0
    amostras_sem_tag_comparacao = 0
    gaps_descartados = 0

    tempo_valido_s = 0.0
    producao_real_gf = 0.0
    producao_sem_ctrl_gf = 0.0
    ganho_liquido_gf = 0.0
    ganho_sprint_gf = 0.0
    custo_modulacao_gf = 0.0
    ts_anterior: Optional[float] = None

    for ts, reg in ordenados:
        amostras_total += 1
        if ts is not None and ts_anterior is not None:
            dt_s = ts - ts_anterior
            if dt_s <= 0.0:
                ts_anterior = ts
                continue
            if dt_s > dt_max_s:
                gaps_descartados += 1
                ts_anterior = ts
                continue
        else:
            dt_s = float(dt_padrao_s)
        ts_anterior = ts

        if not _to_bool(reg.get("segue_habilitado", False)):
            amostras_sem_segue += 1
            continue

        if (not incluir_modo_sombra) and _to_bool(reg.get("modo_sombra", False)):
            amostras_modo_sombra += 1
            continue

        motivo_id = _to_int(reg.get("motivo_id", 0), 0)
        if motivo_id in excluidos_set:
            amostras_excluidas_motivo += 1
            continue

        v_atual = _to_float(reg.get("v_atual_cph", reg.get("velocidade_real_cph")))
        v_sem_ctrl = _to_float(
            reg.get(
                "velocidade_maquina_sem_controle_cph",
                reg.get("velocidade_maquina_sem_controle", reg.get("v_sem_controle")),
            )
        )
        if v_atual is None or v_sem_ctrl is None or v_sem_ctrl <= 0.0:
            amostras_sem_tag_comparacao += 1
            continue

        amostras_validas += 1
        tempo_valido_s += dt_s
        fator_h = dt_s / 3600.0
        gf_real = v_atual * fator_h
        gf_base = v_sem_ctrl * fator_h
        delta_gf = gf_real - gf_base

        producao_real_gf += gf_real
        producao_sem_ctrl_gf += gf_base
        ganho_liquido_gf += delta_gf
        if delta_gf >= 0.0:
            ganho_sprint_gf += delta_gf
        else:
            custo_modulacao_gf += delta_gf

    return {
        "amostras_total": amostras_total,
        "amostras_validas": amostras_validas,
        "amostras_sem_segue": amostras_sem_segue,
        "amostras_modo_sombra": amostras_modo_sombra,
        "amostras_excluidas_motivo": amostras_excluidas_motivo,
        "amostras_sem_tag_comparacao": amostras_sem_tag_comparacao,
        "gaps_descartados": gaps_descartados,
        "paired_tag_disponivel": amostras_validas > 0,
        "tempo_valido_s": round(tempo_valido_s, 1),
        "producao_real_gf": round(producao_real_gf, 1),
        "producao_sem_controle_gf": round(producao_sem_ctrl_gf, 1),
        "ganho_liquido_gf": round(ganho_liquido_gf, 1),
        "ganho_sprint_gf": round(ganho_sprint_gf, 1),
        "custo_modulacao_gf": round(custo_modulacao_gf, 1),
    }


def _flux_query_influx_v2(
    influx_url: str,
    org: str,
    token: str,
    flux_query: str,
    timeout_s: float = 15.0,
) -> List[Dict[str, Any]]:
    url = f"{influx_url.rstrip('/')}/api/v2/query"
    headers = {
        "Authorization": f"Token {token}",
        "Content-Type": "application/vnd.flux",
        "Accept": "application/csv",
    }
    resp = requests.post(url, params={"org": org}, headers=headers, data=flux_query.encode("utf-8"), timeout=timeout_s)
    resp.raise_for_status()
    linhas = [ln for ln in resp.text.splitlines() if ln and not ln.startswith("#")]
    if not linhas:
        return []
    reader = csv.DictReader(linhas)
    return list(reader)


def consultar_auditoria_influx(
    cfg_opc: Dict[str, Any],
    horas: int = 24,
    token: Optional[str] = None,
    incluir_modo_sombra: bool = False,
    excluir_externos: bool = False,
) -> Dict[str, Any]:
    """Consulta InfluxDB v2 (Flux) para auditoria continua e resumo do medidor."""
    tele = cfg_opc.get("telemetria_influx", {})
    influx_url = str(tele.get("influx_url", "")).strip()
    bucket = str(tele.get("bucket", tele.get("database", ""))).strip()
    org = str(tele.get("org", "")).strip()
    measurement = str(tele.get("measurement_destino", "")).strip()
    measurement_med = str(tele.get("measurement_medidor", f"{measurement}_medidor")).strip()
    token_eff = token or os.environ.get("INFLUX_TOKEN") or str(tele.get("token", "")).strip()
    tag_sem_ctrl = str(cfg_opc.get("maquinas", {}).get("tag_velocidade_sem_controle", "")).strip()
    ciclo_s = float(cfg_opc.get("controle", {}).get("ciclo_controle_s", 10.0))

    if not (influx_url and bucket and measurement and token_eff):
        raise ValueError("Configuracao InfluxDB v2 incompleta (influx_url, bucket, measurement_destino ou token/INFLUX_TOKEN).")

    flux_ciclos = f'''from(bucket: "{bucket}")
  |> range(start: -{int(horas)}h)
  |> filter(fn: (r) => r._measurement == "{measurement}" and (r._field == "v_atual_cph" or r._field == "velocidade_maquina_sem_controle_cph" or r._field == "motivo_id"))
  |> pivot(rowKey: ["_time", "segue_habilitado", "modo_sombra"], columnKey: ["_field"], valueColumn: "_value")
  |> sort(columns: ["_time"])'''

    registros = _flux_query_influx_v2(influx_url, org, token_eff, flux_ciclos)
    auditoria_continua = auditar_registros_ganho_v5(
        registros,
        excluir_externos=excluir_externos,
        incluir_modo_sombra=incluir_modo_sombra,
        dt_padrao_s=ciclo_s,
    )

    flux_medidor = f'''from(bucket: "{bucket}")
  |> range(start: -{int(horas)}h)
  |> filter(fn: (r) => r._measurement == "{measurement_med}" and (r._field == "ganho_gf" or r._field == "defesas" or r._field == "paradas_evitadas"))
  |> sum()'''

    try:
        med_rows = _flux_query_influx_v2(influx_url, org, token_eff, flux_medidor)
    except Exception:
        med_rows = []

    resumo_medidor: Dict[str, float] = {}
    for row in med_rows:
        campo = str(row.get("_field", "")).strip()
        val = _to_float(row.get("_value"), 0.0) or 0.0
        if campo:
            resumo_medidor[campo] = resumo_medidor.get(campo, 0.0) + val

    return {
        "measurement": measurement,
        "measurement_medidor": measurement_med,
        "horas": int(horas),
        "tag_velocidade_sem_controle_configurada": bool(tag_sem_ctrl),
        "auditoria_continua": auditoria_continua,
        "resumo_medidor": {k: round(v, 1) for k, v in resumo_medidor.items()},
    }


def _carregar_csv(caminho: str) -> List[Dict[str, Any]]:
    with open(caminho, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def main():
    parser = argparse.ArgumentParser(description="Auditor de Ganho Real em Producao V5 (InfluxDB / CSV)")
    parser.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_opc_v4.json"))
    parser.add_argument("--horas", type=int, default=24)
    parser.add_argument("--token", default=None)
    parser.add_argument("--csv", default=None, help="Opcional: auditar CSV offline em vez de consultar o InfluxDB")
    parser.add_argument("--incluir-sombra", action="store_true")
    parser.add_argument("--excluir-externos", action="store_true", help="Tambem exclui motivos externos 70, 80, 90, 91, 92")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        cfg_opc = json.load(f)

    if args.csv:
        registros = _carregar_csv(args.csv)
        ciclo_s = float(cfg_opc.get("controle", {}).get("ciclo_controle_s", 10.0))
        res = {
            "fonte": args.csv,
            "auditoria_continua": auditar_registros_ganho_v5(
                registros,
                excluir_externos=args.excluir_externos,
                incluir_modo_sombra=args.incluir_sombra,
                dt_padrao_s=ciclo_s,
            ),
        }
    else:
        res = consultar_auditoria_influx(
            cfg_opc=cfg_opc,
            horas=args.horas,
            token=args.token,
            incluir_modo_sombra=args.incluir_sombra,
            excluir_externos=args.excluir_externos,
        )

    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        ac = res["auditoria_continua"]
        print("=" * 72)
        print(" AUDITORIA DE GANHO REAL EM PRODUCAO V5")
        print("=" * 72)
        if not ac["paired_tag_disponivel"]:
            print(" Aviso: tag_velocidade_sem_controle ausente/sem amostras validas no periodo.")
        print(f" Amostras validas      : {ac['amostras_validas']} / {ac['amostras_total']} ({ac['tempo_valido_s']:.0f}s)")
        print(f" Excluidas (motivos)   : {ac['amostras_excluidas_motivo']} | Sem Segue: {ac['amostras_sem_segue']}")
        print(f" Ganho Liquido (gf)    : {ac['ganho_liquido_gf']:,.1f}")
        print(f"   ↳ Sprint (+)        : {ac['ganho_sprint_gf']:,.1f}")
        print(f"   ↳ Modulacao (-)     : {ac['custo_modulacao_gf']:,.1f}")
        if res.get("resumo_medidor"):
            print(f" Medidor Eventos (_med): {res['resumo_medidor']}")
        print("=" * 72)


if __name__ == "__main__":
    main()
