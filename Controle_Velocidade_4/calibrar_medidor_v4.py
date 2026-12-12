#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Calibrador Sob Demanda (One-Shot) do Medidor Contínuo V4.
Consulta a measurement `<measurement>_medidor` no InfluxDB agrupada por hora (`last`),
calcula `taxa_risco` e `custo_parada_gf` a partir do período `MODO_SOMBRA` (OFF),
imprime o resumo nos logs/terminal e grava o resultado na measurement de calibração.
"""

import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import requests

from gravador_grafana_v4 import GravadorGrafanaV4


def _carregar_config(caminho: str) -> Dict[str, Any]:
    if not os.path.exists(caminho):
        return {}
    with open(caminho, "r", encoding="utf-8") as f:
        return json.load(f)


def _consultar_influx_medidor(
    influx_url: str,
    database: str,
    measurement: str,
    janela_dias: int,
    usuario: str = "",
    senha: str = "",
    timeout_s: float = 10.0,
) -> List[Dict[str, Any]]:
    query = (
        'SELECT '
        'last("incursoes_criticas_total") AS "incursoes", '
        'last("defesas_sucesso_total") AS "defesas", '
        'last("eventos_evitaveis") AS "eventos", '
        'last("gf_evitaveis_recuperaveis") AS "gf_evitaveis", '
        'last("horas_ativas_trava_aberta") AS "horas", '
        'last("saldo_ritmo_vs_nominal_gf") AS "saldo_ritmo", '
        'last("ganho_total_garrafas_gf") AS "ganho_total" '
        f'FROM "{measurement}" '
        f"WHERE time >= now() - {int(janela_dias)}d "
        'GROUP BY time(1h), "modo_medicao" fill(none)'
    )
    url = f"{influx_url.rstrip('/')}/query"
    params = {"db": database, "q": query}
    auth = (usuario, senha) if usuario else None
    resp = requests.get(url, params=params, auth=auth, timeout=timeout_s)
    resp.raise_for_status()
    payload = resp.json()
    results = payload.get("results", [])
    if not results:
        return []
    return results[0].get("series", [])


def _agregar_series(series: List[Dict[str, Any]]) -> Dict[str, Dict[str, float]]:
    acumulado: Dict[str, Dict[str, float]] = {}
    for serie in series:
        tags = serie.get("tags", {}) or {}
        modo = str(tags.get("modo_medicao", "DESCONHECIDO"))
        cols = serie.get("columns", [])
        vals = serie.get("values", [])
        bucket = acumulado.setdefault(
            modo,
            {
                "horas": 0.0,
                "incursoes": 0.0,
                "defesas": 0.0,
                "eventos": 0.0,
                "gf_evitaveis": 0.0,
                "saldo_ritmo": 0.0,
                "ganho_total": 0.0,
                "buckets_horarios": 0.0,
            },
        )
        idx = {c: i for i, c in enumerate(cols)}
        for row in vals:
            bucket["buckets_horarios"] += 1.0
            for campo in ("horas", "incursoes", "defesas", "eventos", "gf_evitaveis", "saldo_ritmo", "ganho_total"):
                i_col = idx.get(campo)
                if i_col is not None and row[i_col] is not None:
                    bucket[campo] += float(row[i_col])
    return acumulado


def main() -> int:
    caminho_cfg = os.environ.get("CONFIG_OPC_PATH", "/app/config_opc_v4.json")
    if not os.path.exists(caminho_cfg):
        caminho_cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_opc_v4.json")

    cfg = _carregar_config(caminho_cfg)
    ident = cfg.get("identificacao_linha", {})
    tel = dict(cfg.get("telemetria_influx", {}))

    influx_url = str(os.environ.get("INFLUX_URL") or tel.get("influx_url") or "http://localhost:8086").rstrip("/")
    database = str(os.environ.get("INFLUX_DB") or tel.get("database") or "soda")
    usuario = str(os.environ.get("INFLUX_USER") or tel.get("usuario") or "")
    senha = str(os.environ.get("INFLUX_PASS") or tel.get("senha") or "")

    meas_base = str(tel.get("measurement_destino") or "linha_v4")
    meas_origem = str(os.environ.get("MEASUREMENT_ORIGEM") or tel.get("measurement_medidor") or f"{meas_base}_medidor")
    meas_destino = str(os.environ.get("MEASUREMENT_DESTINO") or f"{meas_base}_calibracao")
    janela_dias = int(os.environ.get("JANELA_DIAS") or 7)

    print("=" * 72)
    print(f"[CALIBRADOR V4] Consultando '{meas_origem}' em {influx_url} (db='{database}', janela={janela_dias}d)")

    try:
        series = _consultar_influx_medidor(
            influx_url=influx_url,
            database=database,
            measurement=meas_origem,
            janela_dias=janela_dias,
            usuario=usuario,
            senha=senha,
        )
    except Exception as exc:
        print(f"[CALIBRADOR V4] ERRO ao consultar InfluxDB: {exc}")
        return 1

    if not series:
        print(f"[CALIBRADOR V4] Nenhum dado encontrado em '{meas_origem}' nos últimos {janela_dias} dias.")
        return 0

    por_modo = _agregar_series(series)
    off = por_modo.get("MODO_SOMBRA", {})
    on = por_modo.get("SEGUE_ON", {})

    inc_off = off.get("incursoes", 0.0)
    def_off = off.get("defesas", 0.0)
    falhas_off = max(0.0, inc_off - def_off)
    ev_off = off.get("eventos", 0.0)
    gf_ev_off = off.get("gf_evitaveis", 0.0)
    horas_off = off.get("horas", 0.0)

    taxa_risco: Optional[float] = (falhas_off / inc_off) if inc_off > 0 else None
    custo_parada_gf: Optional[float] = (gf_ev_off / ev_off) if ev_off > 0 else None
    paradas_h_off = (ev_off / horas_off) if horas_off > 0 else 0.0

    print("-" * 72)
    print(f"MODO_SOMBRA (OFF) | Horas ativas: {horas_off:.2f}h | Buckets 1h: {int(off.get('buckets_horarios', 0))}")
    print(f"  Incursões críticas : {int(inc_off)} | Defesas: {int(def_off)} | Falhas: {int(falhas_off)}")
    print(f"  Eventos evitáveis  : {int(ev_off)} ({paradas_h_off:.2f}/h) | Garrafas perdidas: {gf_ev_off:,.1f} gf")
    print(f"  -> taxa_risco      : {f'{taxa_risco:.4f} ({taxa_risco * 100:.2f}%)' if taxa_risco is not None else 'N/A (sem incursões)'}")
    print(f"  -> custo_parada_gf : {f'{custo_parada_gf:,.1f} gf' if custo_parada_gf is not None else 'N/A (sem eventos)'}")

    inc_on = on.get("incursoes", 0.0)
    def_on = on.get("defesas", 0.0)
    horas_on = on.get("horas", 0.0)
    ev_on = on.get("eventos", 0.0)
    saldo_on = on.get("saldo_ritmo", 0.0)
    sobrev_on = (def_on / inc_on * 100.0) if inc_on > 0 else 100.0
    paradas_h_on = (ev_on / horas_on) if horas_on > 0 else 0.0
    taxa_usar = taxa_risco if taxa_risco is not None else float(tel.get("taxa_risco_zona_parada", 0.12))
    custo_usar = custo_parada_gf if custo_parada_gf is not None else float(tel.get("custo_medio_parada_gf", 1500.0))
    ganho_recal_on = saldo_on + (def_on * taxa_usar * custo_usar)

    if horas_on > 0 or inc_on > 0:
        print("-" * 72)
        print(f"SEGUE_ON (ON)     | Horas ativas: {horas_on:.2f}h | Buckets 1h: {int(on.get('buckets_horarios', 0))}")
        print(f"  Incursões críticas : {int(inc_on)} | Defesas: {int(def_on)} | Sobrevivência: {sobrev_on:.1f}%")
        print(f"  Eventos evitáveis  : {int(ev_on)} ({paradas_h_on:.2f}/h)")
        print(f"  Saldo ritmo        : {saldo_on:+,.1f} gf")
        print(f"  Ganho recalc. ON   : {ganho_recal_on:+,.1f} gf (usando taxa={taxa_usar:.4f}, custo={custo_usar:.1f})")

    cfg_grav = dict(tel)
    cfg_grav["habilitado"] = True
    cfg_grav["influx_url"] = influx_url
    cfg_grav["database"] = database
    cfg_grav["measurement_destino"] = meas_destino
    gravador = GravadorGrafanaV4(cfg_grav)

    fields: Dict[str, Any] = {
        "janela_dias": int(janela_dias),
        "horas_off_analisadas": round(horas_off, 4),
        "incursoes_off": int(inc_off),
        "defesas_off": int(def_off),
        "falhas_off": int(falhas_off),
        "eventos_evitaveis_off": int(ev_off),
        "paradas_evitaveis_por_hora_off": round(paradas_h_off, 3),
        "gf_evitaveis_off": round(gf_ev_off, 2),
        "taxa_risco_calibrada": round(taxa_usar, 6),
        "custo_parada_calibrado_gf": round(custo_usar, 2),
        "ganho_por_defesa_gf": round(taxa_usar * custo_usar, 2),
        "horas_on_analisadas": round(horas_on, 4),
        "incursoes_on": int(inc_on),
        "defesas_on": int(def_on),
        "taxa_sobrevivencia_on_pct": round(sobrev_on, 2),
        "paradas_evitaveis_por_hora_on": round(paradas_h_on, 3),
        "saldo_ritmo_on_gf": round(saldo_on, 2),
        "ganho_recalculado_on_gf": round(ganho_recal_on, 2),
        "calibracao_valida": 1 if (taxa_risco is not None and custo_parada_gf is not None) else 0,
    }
    tags = {
        "linha": str(os.environ.get("LINHA") or ident.get("linha", "541")),
        "fabrica": str(os.environ.get("FABRICA") or ident.get("fabrica", "Itapissuma")),
        "maquina": str(os.environ.get("MAQUINA") or ident.get("nome_principal", "ECH541001")),
        "origem": meas_origem,
    }
    lp = gravador.formatar_line_protocol(measurement=meas_destino, tags=tags, fields=fields)
    ok_envio = gravador.enviar_ponto_sync(lp)
    print("-" * 72)
    print(f"[CALIBRADOR V4] Resultado gravado em '{meas_destino}' (ok={ok_envio} | status={gravador.ultimo_status_envio}).")
    print("=" * 72)
    return 0 if ok_envio else 1


if __name__ == "__main__":
    sys.exit(main())
