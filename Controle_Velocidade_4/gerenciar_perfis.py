#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
UTILITÁRIO DE GESTÃO DE PERFIS MULTI-CERVEJARIA E MULTI-LINHA (SEGUE V4)
========================================================================
Comandos:
  python gerenciar_perfis.py listar
  python gerenciar_perfis.py status
  python gerenciar_perfis.py ativar --unidade <NOME> --linha <NUM>
  python gerenciar_perfis.py criar --unidade <NOME> --linha <NUM> [--copiar-de <UNIDADE_REF>]
"""

import os
import sys
import json
import shutil
import argparse
import unicodedata
import re
from typing import Dict, Any, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__)) if "__file__" in locals() else os.getcwd()
PERFIS_DIR = os.path.join(BASE_DIR, "perfis")
ARQUIVO_PERFIL_ATIVO = os.path.join(BASE_DIR, "perfil_ativo.json")


def normalizar_nome_tabela(unidade: str, linha: str, sufixo: str = "") -> str:
    """Padroniza o nome da tabela (measurement) no InfluxDB/Grafana como <unidade>_<linha><sufixo>."""
    u = unicodedata.normalize('NFKD', str(unidade or "fabrica")).encode('ASCII', 'ignore').decode('utf-8')
    u = re.sub(r'[^a-zA-Z0-9_]', '_', u).strip('_').lower()
    l = unicodedata.normalize('NFKD', str(linha or "000")).encode('ASCII', 'ignore').decode('utf-8')
    l = re.sub(r'[^a-zA-Z0-9_]', '_', l).strip('_').lower()
    return f"{u}_{l}{sufixo}"


def obter_perfil_ativo() -> Dict[str, str]:
    """Retorna os dados do perfil atualmente ativo."""
    if os.path.exists(ARQUIVO_PERFIL_ATIVO):
        try:
            with open(ARQUIVO_PERFIL_ATIVO, "r", encoding="utf-8") as f:
                dados = json.load(f)
                return {
                    "unidade": str(dados.get("unidade", "Equatorial")),
                    "linha": str(dados.get("linha", "512"))
                }
        except Exception:
            pass
    return {"unidade": "Equatorial", "linha": "512"}


def definir_perfil_ativo(unidade: str, linha: str) -> None:
    """Grava o perfil ativo em perfil_ativo.json."""
    dados = {"unidade": str(unidade), "linha": str(linha)}
    with open(ARQUIVO_PERFIL_ATIVO, "w", encoding="utf-8") as f:
        json.dump(dados, f, indent=2, ensure_ascii=False)


def normalizar_linha_dir(linha: str) -> str:
    l_str = str(linha).strip()
    return f"L{l_str}" if not l_str.startswith("L") else l_str


def comando_listar(args):
    """Lista todos os perfis cadastrados e seu estado."""
    ativo = obter_perfil_ativo()
    print("=" * 80)
    print(" LISTA DE PERFIS DE CERVEJARIAS E LINHAS (CONTROLADOR V4)")
    print("=" * 80)

    if not os.path.exists(PERFIS_DIR):
        print("⚠️ Nenhum diretório de perfis encontrado em 'perfis/'.")
        return

    unidades = sorted([d for d in os.listdir(PERFIS_DIR) if os.path.isdir(os.path.join(PERFIS_DIR, d))])
    if not unidades:
        print("ℹ️ Nenhuma cervejaria cadastrada.")
        return

    encontrou_linhas = False
    for u in unidades:
        pasta_u = os.path.join(PERFIS_DIR, u)
        linhas = sorted([d for d in os.listdir(pasta_u) if os.path.isdir(os.path.join(pasta_u, d))])
        for l_dir in linhas:
            encontrou_linhas = True
            l_num = l_dir[1:] if l_dir.startswith("L") else l_dir
            is_ativo = (u.lower() == ativo["unidade"].lower() and str(l_num) == str(ativo["linha"]))

            p_entrada = os.path.join(pasta_u, l_dir, "entrada")
            p_saida = os.path.join(pasta_u, l_dir, "saida_otimizada")

            tem_csv = os.path.exists(os.path.join(p_entrada, "dados_completos_fabrica.csv"))
            tem_cfg_col = os.path.exists(os.path.join(p_entrada, "config_colunas.json"))
            tem_cfg_opc = os.path.exists(os.path.join(p_entrada, "config_opc_v4.json"))
            tem_otim = os.path.exists(os.path.join(p_saida, "parametros_controle_v4.json"))

            marcador = "➔ [ATIVO] " if is_ativo else "         "
            tabela_leitura = normalizar_nome_tabela(u, l_num)
            tabela_escrita = normalizar_nome_tabela(u, l_num, "_v4")

            status_otim = "Otimizado (V4 Pronto)" if tem_otim else "Pendente de Otimização"
            print(f"{marcador}Cervejaria: {u:<14} | Linha: {l_num:<5} | Status: {status_otim}")
            print(f"           - Tabela Leitura (Fábrica)  : '{tabela_leitura}'")
            print(f"           - Tabela Gravação (V4)      : '{tabela_escrita}'")
            print(f"           - Arquivos: CSV={'Sim' if tem_csv else 'Nao'} | ConfigCol={'Sim' if tem_cfg_col else 'Nao'} | ConfigOPC={'Sim' if tem_cfg_opc else 'Nao'}")
            print("-" * 80)

    if not encontrou_linhas:
        print("ℹ️ Nenhuma linha cadastrada dentro das cervejarias.")


def comando_status(args):
    """Exibe o status do perfil ativo."""
    ativo = obter_perfil_ativo()
    u = ativo["unidade"]
    l = ativo["linha"]
    l_dir = normalizar_linha_dir(l)
    pasta_perfil = os.path.join(PERFIS_DIR, u, l_dir)

    print("=" * 75)
    print(" STATUS DO PERFIL ATIVO NO CONTROLADOR V4")
    print("=" * 75)
    print(f"➔ Unidade / Cervejaria          : {u}")
    print(f"➔ Linha de Produção             : {l}")
    print(f"➔ Diretório do Perfil           : {pasta_perfil}")
    print(f"➔ Tabela no Grafana (Leitura)   : {normalizar_nome_tabela(u, l)}")
    print(f"➔ Tabela no Grafana (Telemetria): {normalizar_nome_tabela(u, l, '_v4')}")

    p_saida = os.path.join(pasta_perfil, "saida_otimizada")
    params_path = os.path.join(p_saida, "parametros_controle_v4.json")
    if os.path.exists(params_path):
        try:
            with open(params_path, "r", encoding="utf-8") as f:
                params = json.load(f)
            print("\n[PARÂMETROS ÓTIMOS V4]")
            print(f"  • Velocidade Nominal : {params.get('velocidade_nominal_calculada', 90000)} CPH")
            print(f"  • Teto Sprint        : {params.get('velocidade_sprint_cph', 94500)} CPH ({params.get('fator_sprint', 1.05)*100:.1f}%)")
            print(f"  • Gatilho Entrada B2 : < {params.get('b2_lim', 'N/A')}% (Rampa: {params.get('rampa_b2', 'N/A')}%)")
            print(f"  • Gatilho Saída B3   : > {params.get('b3_lim', 'N/A')}% (Rampa: {params.get('rampa_b3', 'N/A')}%)")
            print(f"  • Rampa Subida       : {params.get('tempo_rampa_subida_s', 'N/A')}s (Taxa: {params.get('taxa_subida_cph_s', 'N/A')} CPH/s)")
            print(f"  • Rampa Descida      : {params.get('tempo_rampa_descida_s', 'N/A')}s (Taxa: {params.get('taxa_descida_cph_s', 'N/A')} CPH/s)")
            print(f"  • Banda Morta        : {params.get('banda_morta_cph', 100)} CPH")
        except Exception as e:
            print(f"  ⚠️ Erro ao ler parâmetros: {e}")
    else:
        print("\n⚠️ Este perfil ainda não possui parâmetros otimizados.")
        print(f"Execute: python otimizador_velocidade_v4.py --unidade {u} --linha {l}")
    print("=" * 75)


def comando_ativar(args):
    """Ativa um perfil existente copiando seus arquivos para o ambiente ativo de execução (raiz/Docker)."""
    unidade = args.unidade
    linha = args.linha
    l_dir = normalizar_linha_dir(linha)
    pasta_perfil = os.path.join(PERFIS_DIR, unidade, l_dir)

    if not os.path.exists(pasta_perfil):
        print(f"❌ Perfil para '{unidade}' Linha '{linha}' não encontrado em: {pasta_perfil}")
        sys.exit(1)

    pasta_entrada = os.path.join(pasta_perfil, "entrada")
    pasta_saida = os.path.join(pasta_perfil, "saida_otimizada")

    # 1. Copia arquivos de configuração para a raiz
    copiados = 0
    c_col = os.path.join(pasta_entrada, "config_colunas.json")
    if os.path.exists(c_col):
        shutil.copy2(c_col, os.path.join(BASE_DIR, "config_colunas.json"))
        copiados += 1

    c_opc = os.path.join(pasta_entrada, "config_opc_v4.json")
    if os.path.exists(c_opc):
        shutil.copy2(c_opc, os.path.join(BASE_DIR, "config_opc_v4.json"))
        copiados += 1

    c_csv = os.path.join(pasta_entrada, "dados_completos_fabrica.csv")
    if os.path.exists(c_csv):
        shutil.copy2(c_csv, os.path.join(BASE_DIR, "dados_completos_fabrica.csv"))
        copiados += 1

    c_params = os.path.join(pasta_saida, "parametros_controle_v4.json")
    if os.path.exists(c_params):
        shutil.copy2(c_params, os.path.join(BASE_DIR, "parametros_controle_v4.json"))
        copiados += 1

    c_func = os.path.join(pasta_saida, "funcao_controle_v4.py")
    if os.path.exists(c_func):
        shutil.copy2(c_func, os.path.join(BASE_DIR, "funcao_controle_v4.py"))
        copiados += 1

    # 2. Atualiza perfil_ativo.json e sincroniza dashboards Grafana
    definir_perfil_ativo(unidade, linha)
    med_dest = normalizar_nome_tabela(unidade, linha, "_v4")
    med_med = f"{med_dest}_medidor"
    c_opc_raiz = os.path.join(BASE_DIR, "config_opc_v4.json")
    if os.path.exists(c_opc_raiz):
        try:
            with open(c_opc_raiz, "r", encoding="utf-8") as f_opc:
                tel_opc = json.load(f_opc).get("telemetria_influx", {})
            med_dest = tel_opc.get("measurement_destino") or med_dest
            med_med = tel_opc.get("measurement_medidor") or f"{med_dest}_medidor"
        except Exception:
            pass
    try:
        from gravador_grafana_v4 import sincronizar_dashboards_grafana
        sincronizar_dashboards_grafana(BASE_DIR, med_dest, med_med, pasta_saida=pasta_saida if os.path.isdir(pasta_saida) else None)
    except Exception as e_dash:
        print(f"⚠️ Aviso ao sincronizar dashboards Grafana: {e_dash}")

    print(f"✅ Perfil ativado com sucesso: {unidade} (Linha {linha})")
    print(f"   • Tabela InfluxDB Leitura : '{normalizar_nome_tabela(unidade, linha)}'")
    print(f"   • Tabela InfluxDB Escrita : '{med_dest}' / '{med_med}'")
    print(f"   • Arquivos sincronizados na raiz: {copiados}")
    print("   • O ambiente local e o container Docker já podem executar este perfil.")


def comando_criar(args):
    """Cria uma nova estrutura de perfil para uma cervejaria e linha."""
    unidade = args.unidade
    linha = args.linha
    l_dir = normalizar_linha_dir(linha)
    pasta_perfil = os.path.join(PERFIS_DIR, unidade, l_dir)

    if os.path.exists(pasta_perfil):
        print(f"⚠️ O perfil para '{unidade}' Linha '{linha}' já existe em: {pasta_perfil}")
        sys.exit(0)

    p_entrada = os.path.join(pasta_perfil, "entrada")
    p_saida = os.path.join(pasta_perfil, "saida_otimizada")
    os.makedirs(p_entrada, exist_ok=True)
    os.makedirs(p_saida, exist_ok=True)
    os.makedirs(os.path.join(p_saida, "graficos"), exist_ok=True)
    os.makedirs(os.path.join(p_saida, "relatorios"), exist_ok=True)

    # Fonte de modelo base (ou da cópia informada)
    u_ref = args.copiar_de or "Equatorial"
    l_ref_dir = "L512"
    pasta_ref = os.path.join(PERFIS_DIR, u_ref, l_ref_dir, "entrada")
    if not os.path.exists(pasta_ref):
        pasta_ref = BASE_DIR

    # Copia config_colunas.json e adapta
    ref_col = os.path.join(pasta_ref, "config_colunas.json")
    if os.path.exists(ref_col):
        with open(ref_col, "r", encoding="utf-8") as f:
            c_data = json.load(f)
        c_data["unidade"] = unidade
        c_data["linha"] = str(linha)
        c_data["Grafana_Measurement"] = normalizar_nome_tabela(unidade, linha)
        with open(os.path.join(p_entrada, "config_colunas.json"), "w", encoding="utf-8") as f:
            json.dump(c_data, f, indent=2, ensure_ascii=False)

    # Copia config_opc_v4.json e adapta
    ref_opc = os.path.join(pasta_ref, "config_opc_v4.json")
    if os.path.exists(ref_opc):
        with open(ref_opc, "r", encoding="utf-8") as f:
            opc_data = json.load(f)
        if "identificacao_linha" in opc_data:
            opc_data["identificacao_linha"]["fabrica"] = unidade
            opc_data["identificacao_linha"]["linha"] = str(linha)
        if "telemetria_influx" in opc_data:
            med_dest_novo = normalizar_nome_tabela(unidade, linha, "_v4")
            opc_data["telemetria_influx"]["measurement_destino"] = med_dest_novo
            opc_data["telemetria_influx"]["measurement_medidor"] = f"{med_dest_novo}_medidor"
        with open(os.path.join(p_entrada, "config_opc_v4.json"), "w", encoding="utf-8") as f:
            json.dump(opc_data, f, indent=2, ensure_ascii=False)

    print(f"🎉 Novo perfil criado com sucesso para {unidade} (Linha {linha})!")
    print(f"   • Diretório de Entrada : {p_entrada}")
    print(f"   • Diretório de Saída   : {p_saida}")
    print(f"   • Tabela Grafana       : {normalizar_nome_tabela(unidade, linha)}")
    print(f"   • Telemetria V4        : {normalizar_nome_tabela(unidade, linha, '_v4')}")
    print("\nPróximos passos:")
    print(f"1. Coloque a base histórica 'dados_completos_fabrica.csv' em: {p_entrada}/")
    print(f"2. Ajuste as tags e colunas em: {p_entrada}/config_colunas.json")
    print(f"3. Execute a calibração com:")
    print(f"   python otimizador_velocidade_v4.py --unidade {unidade} --linha {linha}")


def main():
    parser = argparse.ArgumentParser(description="Gerenciador de Perfis Multi-Cervejaria e Multi-Linha (Segue V4)")
    subparsers = parser.add_subparsers(dest="comando", help="Comandos disponíveis")

    # Comando: listar
    subparsers.add_parser("listar", help="Lista todas as cervejarias e linhas cadastradas")

    # Comando: status
    subparsers.add_parser("status", help="Exibe o perfil atualmente ativo")

    # Comando: ativar
    parser_ativar = subparsers.add_parser("ativar", help="Ativa um perfil para execução e Docker")
    parser_ativar.add_argument("--unidade", required=True, help="Nome da cervejaria (ex: Equatorial, Jaguariuna)")
    parser_ativar.add_argument("--linha", required=True, help="Número da linha (ex: 512, 501)")

    # Comando: criar
    parser_criar = subparsers.add_parser("criar", help="Cria um novo perfil de cervejaria/linha")
    parser_criar.add_argument("--unidade", required=True, help="Nome da cervejaria (ex: Jaguariuna)")
    parser_criar.add_argument("--linha", required=True, help="Número da linha (ex: 501)")
    parser_criar.add_argument("--copiar-de", default=None, help="Cervejaria existente para copiar configurações modelo")

    args = parser.parse_args()

    if not args.comando:
        parser.print_help()
        sys.exit(0)

    comandos = {
        "listar": comando_listar,
        "status": comando_status,
        "ativar": comando_ativar,
        "criar": comando_criar,
    }
    comandos[args.comando](args)


if __name__ == "__main__":
    main()
