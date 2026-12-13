#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CLIENTE OPC UA INDUSTRIAL EM TEMPO REAL - CONTROLADOR DE VELOCIDADE V4
Executa a leitura em modo SUBSCRIPTION (assinatura de eventos DataChange) para:
- Sensores discretos de esteiras (calculando acúmulo geométrico dos buffers B1, B2, B3 e B4).
- Velocidades das máquinas vizinhas (v_in e v_out).

Executa a escrita em tempo real para:
- Setpoint de velocidade calculado para a Enchedora (via ControladorVelocidadeV4).
- Pulso de Heartbeat (Watchdog industrial para o CLP).
"""

import os
import sys
import json
import asyncio
import logging
import argparse
import datetime
from typing import Dict, Any, Optional

# Garante importação dos módulos locais
DIRETORIO_ATUAL = os.path.dirname(os.path.abspath(__file__))
if DIRETORIO_ATUAL not in sys.path:
    sys.path.insert(0, DIRETORIO_ATUAL)

from gerenciador_buffers import GerenciadorBuffers
from funcao_controle_v4 import ControladorVelocidadeV4
from gravador_grafana_v4 import GravadorGrafanaV4
try:
    from medidor_ganho_continuo_v4 import MedidorGanhoContinuoV4
except ImportError:
    MedidorGanhoContinuoV4 = None

try:
    from asyncua import Client, Node, ua
    from asyncua.common.subscription import Subscription
    TEM_ASYNCUA = True
except ImportError:
    TEM_ASYNCUA = False
    Client = Any
    Node = Any
    class _MockUa:
        Variant = Any
    ua = _MockUa()
    Subscription = Any

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
logger = logging.getLogger("ClienteOPC_V4")

# Silencia logs internos e repetitivos de subscrição da biblioteca asyncua (só loga falhas)
logging.getLogger("asyncua").setLevel(logging.WARNING)
logging.getLogger("asyncua.common.subscription").setLevel(logging.WARNING)
logging.getLogger("asyncua.client.ua_client.UaClient").setLevel(logging.WARNING)


class EstadoLinha:
    """Cache de variáveis em memória alimentado instantaneamente pelas subscrições OPC UA."""
    def __init__(self, velocidade_nominal: float = 94500.0):
        self.v_nominal = float(velocidade_nominal)
        self.v_in = float(velocidade_nominal)
        self.v_atual = float(velocidade_nominal)
        self.v_out = float(velocidade_nominal)
        self.v_sem_controle = float(velocidade_nominal)
        self.v_setpoint_calculado = float(velocidade_nominal)
        self.segue_habilitado = False
        self.status_maquina = True
        self.status_maquina_codigo: int = 128
        self.trava_entrada: Optional[bool] = None
        self.habilitar_segue_status: str = "Inativo"
        self.ultimo_motivo_id = 0
        self.heartbeat_val = False
        self.heartbeat_counter = 0
        self.total_eventos_recebidos = 0
        self.ultima_atualizacao = datetime.datetime.now()
        self.subscricao_falhou = False
        self.motivo_falha_subscricao = ""


class SubscricaoHandler:
    """
    Tratador de eventos DataChange do OPC UA.
    Disparado pelo servidor OPC UA sempre que o valor de uma tag assinada se altera.
    """
    def __init__(self, gerenciador_buffers: GerenciadorBuffers, estado: EstadoLinha, mapa_nos_para_tags: Dict[str, str], config_maquinas: Dict[str, str], forcar_segue_habilitado: bool = False):
        self.gerenciador_buffers = gerenciador_buffers
        self.estado = estado
        self.mapa_nos_para_tags = mapa_nos_para_tags
        self.cfg_maquinas = config_maquinas
        self.forcar_segue_habilitado = forcar_segue_habilitado

        # Tags de máquinas normalizadas
        self.tag_vin = self.cfg_maquinas.get("tag_velocidade_montante", "").strip()
        self.tag_vatual = self.cfg_maquinas.get("tag_velocidade_atual", "").strip()
        self.tag_vout = self.cfg_maquinas.get("tag_velocidade_jusante", "").strip()
        self.tag_sem_controle = self.cfg_maquinas.get("tag_velocidade_sem_controle", "").strip()
        self.tag_segue_hab = "" if forcar_segue_habilitado else self.cfg_maquinas.get("tag_segue_habilitado", "").strip()
        self.tag_status_maq = self.cfg_maquinas.get("tag_status_maquina", "").strip()
        self.tag_trava_entrada = self.cfg_maquinas.get("tag_trava_entrada", "").strip()
        self.trava_entrada_invertida = bool(self.cfg_maquinas.get("trava_entrada_invertida", False))

    def datachange_notification(self, node: Node, val: Any, data: Any):
        """Callback assíncrono executado quando uma tag assinada comuta de valor."""
        try:
            node_str = node.nodeid.to_string()
            tag_original = self.mapa_nos_para_tags.get(node_str, node_str)

            # Validação de StatusCode OPC UA (inspirada no segue-subscriber): ignora e loga BadStatus/None
            val_obj = getattr(getattr(data, "monitored_item", None), "Value", None)
            status_obj = getattr(val_obj, "StatusCode", None) or getattr(val_obj, "StatusCode_", None)
            status_val = getattr(status_obj, "value", 0) if status_obj is not None else 0
            if status_val != 0 or val is None:
                logger.warning(f"[OPC SUBSCRIBER BAD_STATUS] tag='{tag_original}' status=0x{int(status_val):08X} valor={val}")
                return

            self.estado.total_eventos_recebidos += 1
            self.estado.ultima_atualizacao = datetime.datetime.now()

            # 0. Verifica se é a tag de Habilitação do Segue no CLP
            if self.tag_segue_hab and (tag_original == self.tag_segue_hab or node_str == self.tag_segue_hab):
                self.estado.segue_habilitado = bool(val)
                logger.info(f"[CLP] Segue Habilitado atualizado para: {self.estado.segue_habilitado}")
                return

            # 0.1 Verifica se é a tag de Status Operacional da Máquina (LMS / CLP)
            if self.tag_status_maq and (tag_original == self.tag_status_maq or node_str == self.tag_status_maq):
                try:
                    cod_st = int(val) if val is not None else 128
                except Exception:
                    cod_st = 128 if bool(val) else 0
                self.estado.status_maquina_codigo = cod_st
                self.estado.status_maquina = bool(cod_st == 128 or cod_st > 0)
                desc_st = "FALTA" if (cod_st == 8 or (cod_st & 8)) else (
                    "ACUMULO" if (cod_st == 16 or (cod_st & 16)) else (
                        "FALHA" if (cod_st == 1024 or (cod_st & 1024)) else (
                            "RODANDO" if (cod_st == 128 or (cod_st & 128)) else str(cod_st)
                        )
                    )
                )
                logger.info(f"[CLP] Status da Máquina atualizado para: {cod_st} ({desc_st})")
                return

            # 0.2 Verifica se é a tag de Trava de Entrada de Garrafas (normalizada: 0=Aberta, 1=Fechada)
            if self.tag_trava_entrada and (tag_original == self.tag_trava_entrada or node_str == self.tag_trava_entrada):
                if val is None:
                    self.estado.trava_entrada = None
                else:
                    b_val = bool(val)
                    self.estado.trava_entrada = (not b_val) if self.trava_entrada_invertida else b_val
                logger.info(f"[CLP] Trava de Entrada de Garrafas atualizada para: {self.estado.trava_entrada} (0=Aberta, 1=Fechada)")
                return

            # 1. Verifica se é tag de sensor de buffer
            if self.gerenciador_buffers.atualizar_valor_sensor(tag_original, val):
                return

            # 2. Verifica se é tag de velocidade de máquina (ifs independentes caso duas tags compartilhem NodeID)
            if tag_original == self.tag_vin or node_str == self.tag_vin:
                self.estado.v_in = float(val)
            if tag_original == self.tag_vatual or node_str == self.tag_vatual:
                self.estado.v_atual = float(val)
            if tag_original == self.tag_vout or node_str == self.tag_vout:
                self.estado.v_out = float(val)
            if self.tag_sem_controle and (tag_original == self.tag_sem_controle or node_str == self.tag_sem_controle):
                self.estado.v_sem_controle = float(val)

        except Exception as e:
            logger.error(f"Erro no processamento da notificação DataChange: {e}")

    def status_change_notification(self, status: Any):
        """Callback acionado se o status da subscrição mudar; força reconexão se houver falha."""
        logger.warning(f"[OPC SUBSCRIBER STATUS_CHANGE] status={status}")
        st_obj = getattr(status, "Status", status)
        st_val = getattr(st_obj, "value", 0)
        if st_val != 0:
            self.estado.subscricao_falhou = True
            self.estado.motivo_falha_subscricao = f"StatusChange 0x{int(st_val):08X} ({st_obj})"

    def event_notification(self, event: Any):
        """Callback acionado para eventos gerais OPC UA."""
        pass


def _barra_buffer(pct: float, largura: int = 5, tipo: str = "b2", existe: bool = True) -> str:
    """Retorna uma barra compacta colorida: [███░░] 60% ou [----] 0.0% se inexistente"""
    if not existe:
        return f"\033[2m[----]  0.0%\033[0m"

    pct = max(0.0, min(100.0, float(pct)))
    cheios = int(round((pct / 100.0) * largura))
    vazios = max(0, largura - cheios)
    barra = "█" * cheios + "░" * vazios

    # Cores conforme criticidade
    if tipo in ["b1", "b2"]:  # Buffers de entrada: perigo é secar
        if pct <= 20.0: cor = "\033[91m"     # Vermelho (falta crítica)
        elif pct <= 35.0: cor = "\033[93m"   # Amarelo (atenção)
        else: cor = "\033[92m"              # Verde (abundante)
    else:                     # Buffers de saída: perigo é transbordar
        if pct >= 80.0: cor = "\033[91m"     # Vermelho (acúmulo crítico)
        elif pct >= 65.0: cor = "\033[93m"   # Amarelo (atenção)
        else: cor = "\033[92m"              # Verde (escoamento livre)

    rst = "\033[0m"
    return f"{cor}[{barra}] {pct:4.1f}%{rst}"


def desenhar_fluxograma_terminal(
    timestamp: str,
    linha_info: Dict[str, str],
    b1: float, b2: float, b3: float, b4: float,
    v_in: float, v_atual: float, v_out: float,
    vel_calculada: float, vel_nom: float,
    motivo_info: Dict[str, Any],
    modo_sombra: bool,
    hb_status: str,
    segue_habilitado: bool = True,
    telemetria_status: Optional[str] = None,
    telemetria_motivo_falha: Optional[str] = None,
    buffers_ativos: Optional[Dict[str, bool]] = None,
    v_sem_controle: Optional[float] = None,
    trava_entrada: Optional[bool] = None,
    habilitar_segue_status: Optional[str] = None
):
    """
    Renderiza um fluxograma sinótico completo no terminal simulando a interface supervisória da linha de envase.
    """
    rst = "\033[0m"
    bold = "\033[1m"
    cyan = "\033[96m"
    green = "\033[92m"
    yellow = "\033[93m"
    red = "\033[91m"
    dim = "\033[2m"

    linha = linha_info.get("linha", "512")
    fabrica = linha_info.get("fabrica", "Uberlândia")
    nome_ante = str(linha_info.get("nome_ante_montante", "") or "").strip()
    nome_dpl = linha_info.get("nome_montante", "DPL512001")
    nome_ech = linha_info.get("nome_principal", "ECH512001")
    nome_pz  = linha_info.get("nome_jusante", "PZ512001")
    nome_epc = linha_info.get("nome_pos_jusante", "EPC512001")

    perc = round((vel_calculada / vel_nom) * 100.0, 1)
    diff_cph = vel_calculada - v_atual

    # Status de Modulação
    if perc > 100.0:
        mod_status = f"{cyan}{bold}SOBREMARCHA (SPRINT){rst}"
        decisao_str = f"sobremarcha [ {perc:.1f}% ]"
    elif perc == 100.0:
        mod_status = f"{green}{bold}DESATIVADA (NOMINAL 100%){rst}"
        decisao_str = f"velocidade nominal [ 100% ]"
    else:
        mod_status = f"{red}{bold}ATIVA (MODULAÇÃO){rst}"
        decisao_str = f"velocidade modulada [ {perc:.1f}% ]"

    bloco_ativo = motivo_info.get("codigo", "NORMAL_FULL")
    bloco_desc = motivo_info.get("descricao", "Operação Normal")

    if not segue_habilitado:
        modo_banner = f"{yellow}{bold}⚡ ESCRITA NO CLP ATIVA | MODULAÇÃO EM BYPASS NO CLP{rst}"
    elif modo_sombra:
        modo_banner = f"{yellow}{bold}🛡️ MODO SOMBRA (APENAS LEITURA - SEM ESCRITA NO CLP){rst}"
    else:
        modo_banner = f"{green}{bold}⚡ MODO ATIVO (ESCRITA NO CLP HABILITADA){rst}"

    # Cores de velocidade das máquinas
    cor_dpl = green if v_in > 0 else red
    cor_ech = green if v_atual > 0 else red
    cor_pz  = green if v_out > 0 else red
    cor_epc = green

    # Determina existência física dos buffers
    b_atv = buffers_ativos or {}
    b1_bar = _barra_buffer(b1, largura=4, tipo="b1", existe=b_atv.get("b1", True))
    b2_bar = _barra_buffer(b2, largura=4, tipo="b2", existe=b_atv.get("b2", True))
    b3_bar = _barra_buffer(b3, largura=4, tipo="b3", existe=b_atv.get("b3", True))
    b4_bar = _barra_buffer(b4, largura=4, tipo="b4", existe=b_atv.get("b4", True))

    # Strings das caixas (largura 16 caracteres)
    box_ante = [f"┌──────────────┐", f"│ {nome_ante[:12]:^12} │", f"│ {dim}{'Pré-B1':^12}{rst} │", f"└──────────────┘"] if nome_ante else None
    box_dpl = [f"┌──────────────┐", f"│ {nome_dpl[:12]:^12} │", f"│ {cor_dpl}{v_in:>8,.0f} CPH{rst} │", f"└──────────────┘"]
    box_ech = [f"┌──────────────┐", f"│ {cyan}{nome_ech[:12]:^12}{rst} │", f"│ {cor_ech}{v_atual:>8,.0f} CPH{rst} │", f"└──────┬───────┘"]
    box_pz  = [f"┌──────────────┐", f"│ {nome_pz[:12]:^12} │", f"│ {cor_pz}{v_out:>8,.0f} CPH{rst} │", f"└──────────────┘"]
    box_epc = [f"┌──────────────┐", f"│ {nome_epc[:12]:^12} │", f"│ {cor_epc}{vel_nom:>8,.0f} CPH{rst} │", f"└──────────────┘"]

    # Largura total
    sep = "=" * (136 if box_ante else 106)
    print("\n" + sep)
    print(f" {bold}LINHA {linha}{rst} | Fábrica: {fabrica} | Máquina: {cyan}{nome_ech}{rst} | Modulação: {mod_status} | Decisão: {bold}{vel_calculada:,.0f} CPH{rst} [ {perc:.1f}% ]")
    print(f" Bloco Ativo: {yellow}[ {bloco_ativo} ]{rst} {bloco_desc} | {modo_banner}")
    print("-" * len(sep))
    print(f" {dim}FLUXOGRAMA SINÓTICO DA LINHA EM TEMPO REAL:{rst}")
    print("")

    if box_ante:
        # Layout de 5 máquinas (com máquina ante-montante antes de B1) - espaçamento uniforme de 14 colunas por buffer
        gap = " " * 14
        print(f" {box_ante[0]}{gap}{box_dpl[0]}{gap}{cyan}{box_ech[0]}{rst}{gap}{box_pz[0]}{gap}{box_epc[0]}")
        print(f" {box_ante[1]}    ──B1─>    {box_dpl[1]}    ──B2─>    {cyan}{box_ech[1]}{rst}    ──B3─>    {box_pz[1]}    ──B4─>    {box_epc[1]}")
        print(f" {box_ante[2]} {b1_bar} {box_dpl[2]} {b2_bar} {cyan}{box_ech[2]}{rst} {b3_bar} {box_pz[2]} {b4_bar} {box_epc[2]}")
        print(f" {box_ante[3]}{gap}{box_dpl[3]}{gap}{cyan}{box_ech[3]}{rst}{gap}{box_pz[3]}{gap}{box_epc[3]}")
        sp_pad = " " * 68
        box_pad = " " * 57
    else:
        # Layout padrão de 4 máquinas (B1 entra antes da primeira caixa)
        print(f"  {dim}[B1]{rst} {b1_bar} ─> {box_dpl[0]}          {cyan}{box_ech[0]}{rst}          {box_pz[0]}          {box_epc[0]}")
        print(f"               {box_dpl[1]}   ──B2─>   {cyan}{box_ech[1]}{rst}   ──B3─>   {box_pz[1]}   ──B4─>   {box_epc[1]}")
        print(f"               {box_dpl[2]} {b2_bar} {cyan}{box_ech[2]}{rst} {b3_bar} {box_pz[2]} {b4_bar} {box_epc[2]}")
        print(f"               {box_dpl[3]}          {cyan}{box_ech[3]}{rst}          {box_pz[3]}          {box_epc[3]}")
        sp_pad = " " * 48
        box_pad = " " * 37

    # Setpoint Box apontando para baixo da Enchedora
    print(f"{sp_pad}│")
    print(f"{sp_pad}▼")
    print(f"{box_pad}┌─────────────────────┐")
    print(f"{box_pad}│ {bold}{cyan}SETPOINT V4 RECOM.{rst}   │")
    print(f"{box_pad}│ {bold}{vel_calculada:>8,.0f} CPH ({perc:5.1f}%){rst} │")
    print(f"{box_pad}└─────────────────────┘")

    cor_hab = green if segue_habilitado else yellow
    hab_txt = "HABILITADO NO CLP" if segue_habilitado else "BYPASS NO CLP (Comutação no Ladder)"

    print("-" * len(sep))
    txt_sc = f" | Sem Controle: {bold}{v_sem_controle:,.0f} CPH{rst}" if v_sem_controle is not None else ""
    print(f" 📊 {bold}COMPARAÇÃO:{rst} Setpoint V4: {bold}{vel_calculada:,.0f} CPH{rst}  vs  Real no CLP: {v_atual:,.0f} CPH{txt_sc}  ({bold}Diferença SP-Real:{rst} {diff_cph:+,.0f} CPH)")
    print(f" 🔍 {bold}CAUSA-RAIZ:{rst} Máquina: {motivo_info.get('maquina_causadora')} ({motivo_info.get('localizacao_linha')}) | Status no CLP: {cor_hab}{hab_txt}{rst} | Watchdog HB: {hb_status}")
    if trava_entrada is not None:
        trava_txt = f"{red}{bold}TRAVADA (1){rst}" if trava_entrada else f"{green}{bold}ABERTA (0){rst}"
    else:
        trava_txt = f"{dim}Não Monitorada{rst}"
    hab_cmd_txt = f" | Comando Habilitar: {cyan}{bold}{habilitar_segue_status}{rst}" if habilitar_segue_status and habilitar_segue_status != "Inativo" else ""
    print(f" 🔒 {bold}ESTRELA DE ENTRADA:{rst} Trava de Entrada: {trava_txt}{hab_cmd_txt}")
    if telemetria_status:
        print(f" 📡 {bold}TELEMETRIA INFLUXDB:{rst} {telemetria_status}")
    if telemetria_motivo_falha:
        print(f" ⚠️  {yellow}{bold}MOTIVO FALHA INFLUXDB:{rst} {telemetria_motivo_falha}")
    if modo_sombra:
        print(f" ⚠️  {yellow}{bold}AVISO:{rst} Setpoint NÃO gravado no CLP pois o MODO SOMBRA está ativo.")
    elif not segue_habilitado:
        print(f" ℹ️  {yellow}{bold}INFO:{rst} Setpoint escrito no CLP com sucesso na tag ({vel_calculada:,.0f} CPH). A comutação de controle é gerenciada pelo ladder do CLP.")
    else:
        print(f" ⚡ {green}{bold}STATUS:{rst} Setpoint gravado no CLP com sucesso ({vel_calculada:,.0f} CPH) e modulação ATIVA.")
    print(sep + "\n")


class ClienteOPCV4:
    def __init__(
        self,
        caminho_config: str,
        modo_sombra: Optional[bool] = None,
        escrever_hb_sombra: Optional[bool] = None,
        telemetria_override: Optional[Dict[str, Any]] = None
    ):
        self.caminho_config = caminho_config
        self.config = self._carregar_config(caminho_config)
        
        # 1. Configuração do Gerenciador Geométrico de Buffers
        self.gerenciador_buffers = GerenciadorBuffers()
        self.gerenciador_buffers.configurar_a_partir_do_dict(self.config)

        # Suporte automático para carregar variáveis de arquivo .env local caso exista (zero dependências)
        for dir_busca in [DIRETORIO_ATUAL, os.getcwd(), os.path.dirname(DIRETORIO_ATUAL)]:
            caminho_env = os.path.join(dir_busca, ".env")
            if os.path.isfile(caminho_env):
                try:
                    with open(caminho_env, "r", encoding="utf-8") as fe:
                        for linha in fe:
                            linha = linha.strip()
                            if not linha or linha.startswith("#") or "=" not in linha:
                                continue
                            k, v_val = linha.split("=", 1)
                            k = k.strip()
                            v_val = v_val.strip().strip("'\"")
                            if k not in os.environ:
                                os.environ[k] = v_val
                    break
                except Exception:
                    pass

        # 2. Configuração do Controlador V4
        cfg_ctrl = dict(self.config.get("controle", {}))

        # Função auxiliar para buscar variável de ambiente (case-insensitive e múltiplos apelidos)
        def _get_env(*keys: str) -> Optional[str]:
            for key in keys:
                if key.upper() in os.environ:
                    return os.environ[key.upper()]
                if key.lower() in os.environ:
                    return os.environ[key.lower()]
                if key in os.environ:
                    return os.environ[key]
            return None

        # Suporte a variáveis de ambiente individuais (tanto MAIÚSCULAS quanto minúsculas, aceita sinônimos)
        v = _get_env("CICLO_CONTROLE_S")
        if v is not None:
            cfg_ctrl["ciclo_controle_s"] = float(v)
        v = _get_env("TEMPO_RAMPA_SUBIDA_S")
        if v is not None:
            cfg_ctrl["tempo_rampa_subida_s"] = float(v)
        v = _get_env("TEMPO_RAMPA_DESCIDA_S")
        if v is not None:
            cfg_ctrl["tempo_rampa_descida_s"] = float(v)
        v = _get_env("BANDA_MORTA_CPH")
        if v is not None:
            cfg_ctrl["banda_morta_cph"] = float(v)
        v = _get_env("FATOR_SPRINT")
        if v is not None:
            cfg_ctrl["fator_sprint"] = float(v)
        v = _get_env("MARGEM_SPRINT_B2_LIGA")
        if v is not None:
            cfg_ctrl["margem_sprint_b2_liga"] = float(v)
        v = _get_env("MARGEM_SPRINT_B2_DESLIGA")
        if v is not None:
            cfg_ctrl["margem_sprint_b2_desliga"] = float(v)
        v = _get_env("TEMPO_MINIMO_SPRINT_S")
        if v is not None:
            cfg_ctrl["tempo_minimo_sprint_s"] = float(v)
        v = _get_env("ALPHA_EWMA")
        if v is not None:
            cfg_ctrl["alpha_ewma"] = float(v)
        v = _get_env("MODO_SOMBRA", "SOMBRA")
        if v is not None:
            cfg_ctrl["modo_sombra"] = v.strip().lower() in ["true", "1", "yes", "ativado", "sim"]
        v = _get_env(
            "ESCREVER_HEARTBEAT_MODO_SOMBRA",
            "ESCREVER_HB_MODO_SOMBRA",
            "HEARTBEAT_MODO_SOMBRA",
            "HB_MODO_SOMBRA",
            "ESCREVER_HEARTBEAT",
            "HABILITAR_HEARTBEAT"
        )
        if v is not None:
            cfg_ctrl["escrever_heartbeat_modo_sombra"] = v.strip().lower() in ["true", "1", "yes", "ativado", "sim"]

        cfg_maq = self.config.get("maquinas", {})

        # Herança automática do Otimizador já rodado (parametros_controle_v4.json)
        params_ia = {}
        caminho_params_otimizador = os.path.join(DIRETORIO_ATUAL, "parametros_controle_v4.json")
        if os.path.exists(caminho_params_otimizador):
            try:
                with open(caminho_params_otimizador, "r", encoding="utf-8") as fp:
                    params_ia = json.load(fp)
            except Exception as e:
                logger.warning(f"Não foi possível carregar {caminho_params_otimizador}: {e}")

        # Prioridade da Velocidade Nominal: 1) config_opc_v4.json; 2) Otimizador; 3) 94.500 padrão
        vel_config = cfg_maq.get("velocidade_nominal")
        vel_otimizador = params_ia.get("velocidade_nominal_calculada")
        if vel_config is not None and float(vel_config) > 0:
            self.vel_nom = float(vel_config)
        elif vel_otimizador is not None and float(vel_otimizador) > 0:
            self.vel_nom = float(vel_otimizador)
            logger.info(f"Velocidade nominal herdada do Otimizador: {self.vel_nom:,.0f} CPH")
        else:
            self.vel_nom = 94500.0

        # Herança de rampas e banda morta caso não estejam no config_opc_v4.json ou ENV
        rampa_sub_ia = params_ia.get("tempo_rampa_subida_s", 10.0)
        rampa_desc_ia = params_ia.get("tempo_rampa_descida_s", 8.0)
        banda_morta_ia = params_ia.get("banda_morta_cph", 300.0)

        self.ciclo_controle_s = float(cfg_ctrl.get("ciclo_controle_s", 10.0))
        self.arquivo_eventos = os.path.join(DIRETORIO_ATUAL, cfg_ctrl.get("arquivo_eventos_json", "eventos_motivos_live_v4.json"))

        # Modo Sombra (Segurança operacional Fail-Safe: True por padrão)
        cfg_sombra = bool(cfg_ctrl.get("modo_sombra", True))
        if modo_sombra is not None:
            self.modo_sombra = bool(modo_sombra)
        else:
            self.modo_sombra = cfg_sombra

        v_forcar_hab = _get_env("FORCAR_SEGUE_HABILITADO", "FORCAR_HABILITADO", "IGNORAR_BOTAO_CLP")
        self.forcar_segue_habilitado = v_forcar_hab is not None and v_forcar_hab.strip().lower() in ["true", "1", "yes", "sim"]
        if self.forcar_segue_habilitado:
            logger.info("⚡ FORCAR_SEGUE_HABILITADO ativo via ENV: chave de bypass do CLP será ignorada e escrita autorizada.")

        cfg_hb_sombra = bool(cfg_ctrl.get("escrever_heartbeat_modo_sombra", False))
        if escrever_hb_sombra is not None:
            self.escrever_hb_sombra = bool(escrever_hb_sombra)
        else:
            self.escrever_hb_sombra = cfg_hb_sombra

        fator_sprint_cfg = float(cfg_ctrl.get("fator_sprint", params_ia.get("fator_sprint", 1.050011)))
        vel_sprint_cfg = cfg_ctrl.get("velocidade_sprint_cph", params_ia.get("velocidade_sprint_cph"))
        if vel_sprint_cfg is not None and float(vel_sprint_cfg) > 0 and self.vel_nom > 0:
            vel_sprint_cph = float(vel_sprint_cfg)
            fator_sprint_cfg = vel_sprint_cph / self.vel_nom
        else:
            vel_sprint_cph = self.vel_nom * fator_sprint_cfg
        margem_liga = float(cfg_ctrl.get("margem_sprint_b2_liga", params_ia.get("margem_sprint_b2_liga", 15.0)))
        margem_desliga = float(cfg_ctrl.get("margem_sprint_b2_desliga", params_ia.get("margem_sprint_b2_desliga", 5.0)))
        t_min_sprint = float(cfg_ctrl.get("tempo_minimo_sprint_s", 30.0))

        rampa_sub = float(cfg_ctrl.get("tempo_rampa_subida_s", rampa_sub_ia))
        rampa_desc = float(cfg_ctrl.get("tempo_rampa_descida_s", rampa_desc_ia))
        banda_morta = float(cfg_ctrl.get("banda_morta_cph", banda_morta_ia))

        alpha_ewma_cfg = float(cfg_ctrl.get("alpha_ewma", params_ia.get("alpha_ewma", 0.25)))
        hab_mod_profunda = bool(cfg_ctrl.get("habilitar_modulacao_profunda", True))
        min_mod_profundo_cfg = cfg_ctrl.get("min_mod_profundo", None)
        min_mod_profundo = float(min_mod_profundo_cfg) if min_mod_profundo_cfg is not None else 0.722
        limiar_b3_profundo_cfg = cfg_ctrl.get("limiar_b3_ativacao_profunda", None)
        limiar_b3_profundo = float(limiar_b3_profundo_cfg) if limiar_b3_profundo_cfg is not None else None

        try:
            self.controlador = ControladorVelocidadeV4(
                velocidade_nominal=self.vel_nom,
                tempo_rampa_subida_s=rampa_sub,
                tempo_rampa_descida_s=rampa_desc,
                banda_morta_cph=banda_morta,
                fator_sprint=fator_sprint_cfg,
                velocidade_sprint_cph=vel_sprint_cph,
                margem_sprint_b2_liga=margem_liga,
                margem_sprint_b2_desliga=margem_desliga,
                tempo_minimo_sprint_s=t_min_sprint,
                alpha_ewma=alpha_ewma_cfg,
                min_mod_profundo=min_mod_profundo,
                habilitar_modulacao_profunda=hab_mod_profunda,
                limiar_b3_ativacao_profunda=limiar_b3_profundo
            )
        except TypeError:
            self.controlador = ControladorVelocidadeV4(
                velocidade_nominal=self.vel_nom,
                tempo_rampa_subida_s=rampa_sub,
                tempo_rampa_descida_s=rampa_desc,
                banda_morta_cph=banda_morta,
                fator_sprint=fator_sprint_cfg,
                velocidade_sprint_cph=vel_sprint_cph,
                margem_sprint_b2_liga=margem_liga,
                margem_sprint_b2_desliga=margem_desliga,
                tempo_minimo_sprint_s=t_min_sprint
            )
        # Verifica se B1 e B4 possuem setores físicos cadastrados
        tem_b1_cfg = bool(self.gerenciador_buffers.buffers.get("b1") and self.gerenciador_buffers.buffers["b1"].setores)
        if hasattr(self.controlador, "tem_b1"):
            self.controlador.tem_b1 = tem_b1_cfg
            if not tem_b1_cfg:
                logger.info("ℹ️ Buffer B1 sem setores físicos cadastrados: Regra de B1 desativada no Controlador V4.")

        tem_b4_cfg = bool(self.gerenciador_buffers.buffers.get("b4") and self.gerenciador_buffers.buffers["b4"].setores)
        if hasattr(self.controlador, "tem_b4"):
            self.controlador.tem_b4 = tem_b4_cfg
            if not tem_b4_cfg:
                logger.info("ℹ️ Buffer B4 sem setores físicos cadastrados: Regra de B4 desativada no Controlador V4.")

        logger.info(
            f"⚙️ Parâmetros de controle ativos: ciclo={self.ciclo_controle_s}s, "
            f"rampa_sub={rampa_sub}s, rampa_desc={rampa_desc}s, banda_morta={banda_morta:.0f} CPH, "
            f"sprint={vel_sprint_cph:.0f} CPH (fator={fator_sprint_cfg:.6f}), b2_liga=+{margem_liga:.1f}%, b2_desliga=+{margem_desliga:.1f}%, "
            f"t_min_sprint={t_min_sprint:.1f}s, alpha_ewma={alpha_ewma_cfg:.2f}, modo_sombra={self.modo_sombra}, hb_sombra={self.escrever_hb_sombra}"
        )

        # 3. Estado interno compartilhado
        self.estado = EstadoLinha(self.vel_nom)
        if self.forcar_segue_habilitado:
            self.estado.segue_habilitado = True
        self.mapa_nos_para_tags: Dict[str, str] = {}
        self.client: Optional[Client] = None
        self.running = False

        # 4. Configuração do Comando 'habilitar_segue' (pulso de 15s ou manutenção enquanto em 1)
        cfg_hab_segue = dict(self.config.get("habilitar_segue", {}))

        env_hab_ativar = _get_env("HABILITAR_SEGUE_ATIVAR", "HABILITAR_SEGUE", "HABILITAR_SEGUE_CMD", "ATIVAR_HABILITAR_SEGUE")
        if env_hab_ativar is not None:
            self.habilitar_segue_ativo = env_hab_ativar.strip().lower() in ["true", "1", "yes", "ativado", "sim"]
        else:
            self.habilitar_segue_ativo = bool(cfg_hab_segue.get("ativo", False))

        # Tag de Force Enable: exclusivamente configurada via ENV (não herda do JSON)
        env_hab_tag = _get_env("HABILITAR_SEGUE_TAG_OPC", "HABILITAR_SEGUE_TAG", "TAG_HABILITAR_SEGUE")
        if env_hab_tag:
            self.habilitar_segue_tag = env_hab_tag.strip()
            cfg_hab_segue["tag"] = self.habilitar_segue_tag
            logger.info(f"⚡ [ENV] Tag de Force Enable definida via HABILITAR_SEGUE_TAG_OPC: '{self.habilitar_segue_tag}' (exclusiva via ENV)")
        else:
            self.habilitar_segue_tag = ""
            if self.habilitar_segue_ativo:
                logger.warning("⚠️ HABILITAR_SEGUE_ATIVAR=1, mas nenhuma tag informada em HABILITAR_SEGUE_TAG_OPC. Rotina não será acionada (não herda do JSON).")

        env_hab_tempo = _get_env("HABILITAR_SEGUE_TEMPO_S", "HABILITAR_SEGUE_DURACAO_S", "TEMPO_HABILITAR_SEGUE_S")
        if env_hab_tempo is not None:
            self.habilitar_segue_tempo_s = max(0.5, float(env_hab_tempo))
            cfg_hab_segue["tempo_s"] = self.habilitar_segue_tempo_s
        else:
            self.habilitar_segue_tempo_s = max(0.5, float(cfg_hab_segue.get("tempo_s", 15.0)))

        # Valor enviado ao acionar e valor enviado ao repousar/liberar após o tempo configurado
        env_hab_val = _get_env("HABILITAR_SEGUE_VALOR", "VALOR_HABILITAR_SEGUE")
        if env_hab_val is not None:
            self.habilitar_segue_valor = env_hab_val.strip()
        else:
            self.habilitar_segue_valor = str(cfg_hab_segue.get("valor", "1")).strip()

        env_hab_val_rep = _get_env("HABILITAR_SEGUE_VALOR_REPOUSO", "VALOR_REPOUSO_HABILITAR_SEGUE")
        if env_hab_val_rep is not None:
            self.habilitar_segue_valor_repouso = env_hab_val_rep.strip()
        else:
            self.habilitar_segue_valor_repouso = str(cfg_hab_segue.get("valor_repouso", "0")).strip()

        if self.habilitar_segue_ativo and self.habilitar_segue_tag:
            logger.info(
                f"⚡ Comando 'habilitar_segue' (Temporizado) ATIVADO em memória: Tag='{self.habilitar_segue_tag}', "
                f"Duração={self.habilitar_segue_tempo_s}s, ValorAtivo='{self.habilitar_segue_valor}', "
                f"ValorRepouso='{self.habilitar_segue_valor_repouso}'"
            )

        # 5. Tag de Trava de Entrada de garrafas (telemetria cadastrada no config_opc_v4.json)
        self.tag_trava_entrada = str(cfg_maq.get("tag_trava_entrada", "")).strip()
        env_trava_inv = _get_env("TRAVA_ENTRADA_INVERTIDA")
        if env_trava_inv is not None and env_trava_inv.strip() != "":
            self.trava_entrada_invertida = env_trava_inv.strip().lower() in ["true", "1", "yes", "sim"]
        else:
            cfg_tel_tmp = self.config.get("telemetria_influx", self.config.get("telemetria_grafana", {}))
            sinal_trava_aberta = cfg_tel_tmp.get("sinal_trava_aberta", 0)
            try:
                trava_aberta_1 = int(sinal_trava_aberta) == 1
            except (TypeError, ValueError):
                trava_aberta_1 = str(sinal_trava_aberta).strip().lower() in ["true", "1", "yes", "sim"]
            self.trava_entrada_invertida = bool(cfg_maq.get("trava_entrada_invertida", False)) or trava_aberta_1
        cfg_maq["trava_entrada_invertida"] = self.trava_entrada_invertida
        if self.tag_trava_entrada:
            pol_txt = "INVERTIDA (1=Aberta, 0=Fechada -> normaliza p/ 0=Aberta)" if self.trava_entrada_invertida else "PADRÃO (0=Aberta, 1=Fechada)"
            logger.info(f"🔒 Telemetria de 'Trava de Entrada' configurada via JSON na tag: '{self.tag_trava_entrada}' | Polaridade: {pol_txt}")

        # 6. Telemetria e Gravação no InfluxDB (Porta 8086 / localhost, substitui CSV)
        id_linha = self.config.get("identificacao_linha", {})
        cfg_telemetria = dict(self.config.get("telemetria_influx", self.config.get("telemetria_grafana", {})))
        if "unidade" not in cfg_telemetria:
            cfg_telemetria["unidade"] = id_linha.get("fabrica", id_linha.get("unidade", "Equatorial"))
        if "linha" not in cfg_telemetria:
            cfg_telemetria["linha"] = id_linha.get("linha", "512")
        if telemetria_override:
            for k, v in telemetria_override.items():
                if v is not None:
                    cfg_telemetria[k] = v
        self.gravador_grafana = GravadorGrafanaV4(cfg_telemetria)
        self.gravador_medidor: Optional[GravadorGrafanaV4] = None
        self.medidor_ganho = None
        if self.gravador_grafana.habilitado:
            alvo = f"Influx: {self.gravador_grafana.influx_url} (DB: {self.gravador_grafana.database})" if self.gravador_grafana.influx_url else f"Grafana: {self.gravador_grafana.grafana_url}"
            logger.info(
                f"[Telemetria InfluxDB] Ativa: Destino Medição='{self.gravador_grafana.measurement_destino}' "
                f"no DB='{self.gravador_grafana.database}' ({alvo})"
            )
            if MedidorGanhoContinuoV4 is not None:
                cfg_medidor = dict(cfg_telemetria)
                med_dest_cfg = str(cfg_telemetria.get("measurement_medidor", "")).strip()
                cfg_medidor["measurement_destino"] = med_dest_cfg if med_dest_cfg else f"{self.gravador_grafana.measurement_destino}_medidor"
                self.gravador_medidor = GravadorGrafanaV4(cfg_medidor)
                env_lim_med = _get_env("MEDIDOR_LIMIAR_PARADA_CPH")
                cfg_lim_med = cfg_telemetria.get("velocidade_quando_trava_acionada", cfg_telemetria.get("limiar_parada_cph"))
                lim_parada_med = float(env_lim_med) if env_lim_med else (float(cfg_lim_med) if cfg_lim_med is not None else None)
                delta_min_med = float(_get_env("MEDIDOR_DELTA_MIN_GF") or 1.0)
                taxa_risco_cfg = cfg_telemetria.get("taxa_risco_zona_parada")
                if taxa_risco_cfg is None:
                    taxa_risco_cfg = params_ia.get("taxa_risco_zona_parada", 0.12)
                custo_parada_cfg = cfg_telemetria.get("custo_medio_parada_gf")
                if custo_parada_cfg is None:
                    custo_parada_cfg = params_ia.get("custo_medio_parada_gf", 1500.0)
                taxa_risco_med = float(taxa_risco_cfg)
                custo_parada_med = float(custo_parada_cfg)
                self.medidor_ganho = MedidorGanhoContinuoV4(
                    b2_lim=float(getattr(self.controlador, "b2_lim", 25.0) or 25.0),
                    b3_lim=float(getattr(self.controlador, "b3_lim", 87.04) or 87.04),
                    vel_nom=self.vel_nom,
                    limiar_parada_cph=lim_parada_med,
                    delta_minimo_emissao_gf=delta_min_med,
                    taxa_risco_zona_parada=taxa_risco_med,
                    custo_medio_parada_gf=custo_parada_med,
                    arquivo_estado=os.path.join(DIRETORIO_ATUAL, "estado_medidor_v4.json"),
                )
                logger.info(
                    f"[Medidor Contínuo V4] Ativo: Destino='{self.gravador_medidor.measurement_destino}' "
                    f"(limiar_parada={self.medidor_ganho.limiar_parada_cph:.0f} CPH | "
                    f"delta_min={delta_min_med:.1f} gf)"
                )
            try:
                from gravador_grafana_v4 import sincronizar_dashboards_grafana
                med_med_sync = self.gravador_medidor.measurement_destino if self.gravador_medidor else f"{self.gravador_grafana.measurement_destino}_medidor"
                sincronizar_dashboards_grafana(DIRETORIO_ATUAL, self.gravador_grafana.measurement_destino, med_med_sync)
            except Exception as e_dash:
                logger.debug(f"[Dashboards Grafana] Sincronização ignorada: {e_dash}")
        else:
            logger.info("[Telemetria InfluxDB] Desativada por configuração.")

    def _carregar_config(self, caminho: str) -> Dict[str, Any]:
        if not os.path.exists(caminho):
            raise FileNotFoundError(f"Arquivo de configuração não encontrado: {caminho}")
        with open(caminho, "r", encoding="utf-8") as f:
            return json.load(f)

    async def _conectar_e_inscrever(self):
        """Conecta ao servidor OPC UA e registra todas as assinaturas (Subscription)."""
        cfg_srv = self.config.get("servidor_opc", {})
        url = cfg_srv.get("url", "opc.tcp://127.0.0.1:4840/freeopcua/server/")
        timeout = float(cfg_srv.get("timeout_s", 5.0))
        pub_interval = float(cfg_srv.get("publishing_interval_ms", 500))

        logger.info(f"Conectando ao servidor OPC UA: {url} (Timeout: {timeout}s)...")
        self.client = Client(url=url, timeout=timeout)

        usuario = cfg_srv.get("usuario") or os.environ.get("OPC_USER")
        senha = cfg_srv.get("senha") or os.environ.get("OPC_PASSWORD")
        if usuario:
            self.client.set_user(usuario)
            if senha:
                self.client.set_password(senha)
            logger.info(f"Autenticação OPC UA: Usuário '{usuario}' configurado.")
        else:
            logger.info("Autenticação OPC UA: Anônima (None).")

        await self.client.connect()
        logger.info("Conexão OPC UA estabelecida com sucesso!")

        # Mapeamento e criação do Subscription
        handler = SubscricaoHandler(
            self.gerenciador_buffers,
            self.estado,
            self.mapa_nos_para_tags,
            self.config.get("maquinas", {}),
            forcar_segue_habilitado=self.forcar_segue_habilitado
        )
        subscription = await self.client.create_subscription(pub_interval, handler)

        nos_para_inscrever = []

        # 1. Tags dos sensores de buffer
        tags_sensores = self.gerenciador_buffers.obter_todas_as_tags_sensores()
        for tag in tags_sensores:
            try:
                node = self.client.get_node(tag)
                # Lê valor inicial síncrono
                val_ini = await node.read_value()
                self.gerenciador_buffers.atualizar_valor_sensor(tag, val_ini)
                self.mapa_nos_para_tags[node.nodeid.to_string()] = tag
                nos_para_inscrever.append(node)
            except Exception as e:
                logger.warning(f"Não foi possível ler/inscrever tag de sensor '{tag}': {e}")

        # 2. Tags de velocidades das máquinas
        cfg_maq = self.config.get("maquinas", {})
        for chave in ["tag_velocidade_montante", "tag_velocidade_atual", "tag_velocidade_jusante", "tag_velocidade_sem_controle"]:
            tag_maq = cfg_maq.get(chave, "").strip()
            if tag_maq:
                try:
                    node = self.client.get_node(tag_maq)
                    val_ini = await node.read_value()
                    if chave == "tag_velocidade_montante": self.estado.v_in = float(val_ini)
                    elif chave == "tag_velocidade_atual": self.estado.v_atual = float(val_ini)
                    elif chave == "tag_velocidade_jusante": self.estado.v_out = float(val_ini)
                    elif chave == "tag_velocidade_sem_controle": self.estado.v_sem_controle = float(val_ini)
                    self.mapa_nos_para_tags[node.nodeid.to_string()] = tag_maq
                    nos_para_inscrever.append(node)
                except Exception as e:
                    logger.warning(f"Não foi possível ler/inscrever tag de máquina '{tag_maq}': {e}")

        # 3. Tag de habilitação do Segue no CLP
        tag_hab = "" if self.forcar_segue_habilitado else cfg_maq.get("tag_segue_habilitado", "").strip()
        if self.forcar_segue_habilitado:
            self.estado.segue_habilitado = True
            logger.info("⚡ FORCAR_SEGUE_HABILITADO ativo via ENV: chave de bypass do CLP ignorada (escrita autorizada).")
        elif tag_hab:
            try:
                node = self.client.get_node(tag_hab)
                val_ini = await node.read_value()
                self.estado.segue_habilitado = bool(val_ini)
                self.mapa_nos_para_tags[node.nodeid.to_string()] = tag_hab
                nos_para_inscrever.append(node)
                logger.info(f"Status inicial de 'Segue Habilitado' no CLP: {self.estado.segue_habilitado}")
            except Exception as e:
                self.estado.segue_habilitado = False
                logger.warning(f"Não foi possível ler/inscrever tag_segue_habilitado '{tag_hab}': {e} -> Mantendo segue_habilitado=False")
        else:
            # Se a tag de intertravamento de habilitação não foi configurada, assume habilitado (governado por modo_sombra)
            self.estado.segue_habilitado = True
            logger.info("Tag 'tag_segue_habilitado' não configurada no JSON: modulação considerada habilitada (governada por modo_sombra).")

        # 4. Tag de status operacional da máquina no CLP (LMS)
        tag_status = cfg_maq.get("tag_status_maquina", "").strip()
        if tag_status:
            try:
                node = self.client.get_node(tag_status)
                val_ini = await node.read_value()
                try:
                    cod_ini = int(val_ini) if val_ini is not None else 128
                except Exception:
                    cod_ini = 128 if bool(val_ini) else 0
                self.estado.status_maquina_codigo = cod_ini
                self.estado.status_maquina = bool(cod_ini == 128 or cod_ini > 0)
                self.mapa_nos_para_tags[node.nodeid.to_string()] = tag_status
                nos_para_inscrever.append(node)
                logger.info(f"Status inicial de 'Status da Máquina' no CLP: {cod_ini}")
            except Exception as e:
                self.estado.status_maquina = True
                self.estado.status_maquina_codigo = 128
                logger.warning(f"Não foi possível ler/inscrever tag_status_maquina '{tag_status}': {e} -> Mantendo status_maquina_codigo=128")
        else:
            self.estado.status_maquina = True
            self.estado.status_maquina_codigo = 128

        # 5. Tag de trava de entrada de garrafas no CLP (normalizada: 0=Aberta, 1=Fechada)
        tag_trava = self.tag_trava_entrada
        if tag_trava:
            try:
                node = self.client.get_node(tag_trava)
                val_ini = await node.read_value()
                if val_ini is None:
                    self.estado.trava_entrada = None
                else:
                    b_ini = bool(val_ini)
                    self.estado.trava_entrada = (not b_ini) if self.trava_entrada_invertida else b_ini
                self.mapa_nos_para_tags[node.nodeid.to_string()] = tag_trava
                nos_para_inscrever.append(node)
                logger.info(f"Status inicial de 'Trava de Entrada' no CLP: {self.estado.trava_entrada} (0=Aberta, 1=Fechada)")
            except Exception as e:
                self.estado.trava_entrada = None
                logger.warning(f"Não foi possível ler/inscrever tag_trava_entrada '{tag_trava}': {e}")

        self._subscription = subscription
        self._nos_pendentes_subscricao: list[Node] = []
        if nos_para_inscrever:
            self._nos_pendentes_subscricao = await self._inscrever_nos(nos_para_inscrever, inicial=True)
        else:
            logger.warning("Nenhuma tag válida encontrada para subscrição.")

    async def _inscrever_nos(self, nos: list[Node], inicial: bool = False) -> list[Node]:
        """Assina uma lista de nós OPC UA e retorna apenas os que falharam para retentativa."""
        if not self._subscription or not nos:
            return []
        resultados_sub = await self._subscription.subscribe_data_change(nos)
        pendentes: list[Node] = []
        if isinstance(resultados_sub, (list, tuple)):
            for no_sub, res_sub in zip(nos, resultados_sub):
                if isinstance(res_sub, Exception) or (hasattr(res_sub, "is_good") and not res_sub.is_good()):
                    tag_nome = self.mapa_nos_para_tags.get(no_sub.nodeid.to_string(), no_sub.nodeid.to_string())
                    pendentes.append(no_sub)
                    logger.error(f"[OPC SUBSCRIBER ERRO] Falha ao assinar tag '{tag_nome}': {res_sub} (ficará tentando)")
        ok_sub = len(nos) - len(pendentes)
        if inicial:
            logger.info(f"Subscrição (DataChange) ativada: {ok_sub}/{len(nos)} tags assinadas com sucesso.")
        elif ok_sub > 0:
            logger.info(f"[OPC SUBSCRIBER] {ok_sub}/{len(nos)} tag(s) pendente(s) re-assinada(s) com sucesso.")
        return pendentes

    async def _escrever_valor_node(self, node, val: ua.Variant):
        """
        Escreve o valor no nó OPC UA de forma compatível com CLPs e servidores industriais.
        Evita o erro 'BadWriteNotSupported' enviando puramente o atributo Valor
        (sem timestamps nem StatusCode, já que o CLP não aceita timestamp de clientes).
        """
        try:
            dv = ua.DataValue(Value=val)
            await node.write_attribute(ua.AttributeIds.Value, dv)
        except Exception as e:
            if "BadWriteNotSupported" in str(e) or "BadWrite" in str(e) or "StatusCode" in str(e) or "AttributeId" in str(e):
                await node.write_value(val)
            else:
                raise

    async def _loop_heartbeat(self):
        """Loop paralelo e independente para manter o watchdog do CLP vivo."""
        cfg_hb = self.config.get("heartbeat", {})
        tag_hb = cfg_hb.get("tag", "").strip()
        intervalo = max(0.2, float(cfg_hb.get("intervalo_s", 1.0)))
        modo = cfg_hb.get("modo", "pulse_one").lower()

        if not tag_hb:
            logger.info("Watchdog de Heartbeat desativado (tag não configurada).")
            return

        if self.modo_sombra and not self.escrever_hb_sombra:
            logger.info("Modo Sombra ativo: Escrita de Heartbeat no CLP desativada (Apenas Leitura).")
            while self.running:
                await asyncio.sleep(intervalo)
            return

        logger.info(f"Iniciando Watchdog Heartbeat na tag '{tag_hb}' a cada {intervalo}s (Modo: {modo}).")
        tipo_hb_cache = None
        falhas_consecutivas = 0

        while self.running:
            try:
                if self.client:
                    node_hb = self.client.get_node(tag_hb)
                    if tipo_hb_cache is None:
                        try:
                            dv = await node_hb.read_data_value()
                            if dv and dv.Value and dv.Value.VariantType:
                                tipo_hb_cache = dv.Value.VariantType
                        except Exception:
                            tipo_hb_cache = ua.VariantType.Int16

                    if modo == "counter":
                        self.estado.heartbeat_counter = (self.estado.heartbeat_counter + 1) % 32767
                        vtype = tipo_hb_cache if tipo_hb_cache in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.UInt16, ua.VariantType.UInt32] else ua.VariantType.Int16
                        val_escrever = ua.Variant(self.estado.heartbeat_counter, vtype)
                    elif modo == "toggle":
                        self.estado.heartbeat_val = not self.estado.heartbeat_val
                        val_escrever = ua.Variant(bool(self.estado.heartbeat_val), ua.VariantType.Boolean)
                    else:
                        # Modo padrão industrial: 'pulse_one' (Sempre escreve 1 e o CLP zera)
                        self.estado.heartbeat_counter += 1
                        self.estado.heartbeat_val = 1
                        if tipo_hb_cache in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.UInt16, ua.VariantType.UInt32]:
                            val_escrever = ua.Variant(1, tipo_hb_cache)
                        elif tipo_hb_cache == ua.VariantType.Boolean:
                            val_escrever = ua.Variant(True, ua.VariantType.Boolean)
                        else:
                            val_escrever = ua.Variant(1, ua.VariantType.Int16)

                    await self._escrever_valor_node(node_hb, val_escrever)
                    falhas_consecutivas = 0
            except (ConnectionError, BrokenPipeError, OSError, asyncio.TimeoutError) as e:
                logger.error(f"Conexão perdida durante envio do Heartbeat: {e}")
                raise
            except Exception as e:
                falhas_consecutivas += 1
                logger.warning(f"Falha na escrita do Heartbeat ({falhas_consecutivas}/3): {e}")
                if falhas_consecutivas >= 3:
                    raise ConnectionError(f"Heartbeat falhou 3 vezes consecutivas: {e}")
            await asyncio.sleep(intervalo)

    async def _loop_habilitar_segue(self):
        """
        Rotina assíncrona para acionamento e retenção temporizada (15s ou enquanto em 1)
        da tag de habilitação do Segue no CLP ('habilitar_segue').
        Executa em segundo plano desacoplada da malha de controle e do watchdog.
        Possui salvaguarda Fail-Safe para garantir desligamento (0/False) ao encerrar.
        """
        tag = self.habilitar_segue_tag
        if not tag or not self.habilitar_segue_ativo:
            self.estado.habilitar_segue_status = "Inativo"
            logger.info("Comando 'habilitar_segue' inativo (tag vazia ou HABILITAR_SEGUE_ATIVAR=0).")
            while self.running:
                await asyncio.sleep(2.0)
            return

        if self.modo_sombra:
            logger.info(f"[MODO SOMBRA] Comando 'habilitar_segue' na tag '{tag}' ignorado (Escrita bloqueada).")
            self.estado.habilitar_segue_status = "Bloqueado (Modo Sombra)"
            while self.running:
                await asyncio.sleep(2.0)
            return

        tempo_s = self.habilitar_segue_tempo_s
        logger.info(
            f"⚡ Iniciando rotina 'habilitar_segue': Tag='{tag}', Duração={tempo_s}s, "
            f"ValorAtivo='{self.habilitar_segue_valor}', ValorRepouso='{self.habilitar_segue_valor_repouso}'"
        )

        node = None
        val_inativo = None
        try:
            if not self.client:
                return

            node = self.client.get_node(tag)
            tipo_tag = ua.VariantType.Boolean
            try:
                dv = await node.read_data_value()
                if dv and dv.Value and dv.Value.VariantType:
                    tipo_tag = dv.Value.VariantType
            except Exception:
                tipo_tag = ua.VariantType.Boolean

            def _converter_valor(raw_val: str, vtype: ua.VariantType):
                try:
                    if vtype == ua.VariantType.Boolean:
                        b = raw_val.strip().lower() in ["1", "true", "yes", "sim", "ativo"]
                        return ua.Variant(b, ua.VariantType.Boolean)
                    elif vtype in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.UInt16, ua.VariantType.UInt32]:
                        return ua.Variant(int(float(raw_val)), vtype)
                    elif vtype in [ua.VariantType.Float, ua.VariantType.Double]:
                        return ua.Variant(float(raw_val), vtype)
                    else:
                        return ua.Variant(int(float(raw_val)), ua.VariantType.Int16)
                except Exception:
                    return ua.Variant(True, ua.VariantType.Boolean) if vtype == ua.VariantType.Boolean else ua.Variant(1, ua.VariantType.Int16)

            val_ativo = _converter_valor(self.habilitar_segue_valor, tipo_tag)
            val_inativo = _converter_valor(self.habilitar_segue_valor_repouso, tipo_tag)

            # Aciona a tag para o valor ativo configurado
            logger.info(f"⚡ [CLP] Acionando tag 'habilitar_segue' ('{tag}') para valor {val_ativo.Value} ({tipo_tag.name})...")
            await self._escrever_valor_node(node, val_ativo)
            self.estado.habilitar_segue_status = f"Ativo ({tempo_s:.0f}s)"

            # Aguarda o tempo exato (ex: 15 segundos) de forma não-bloqueante
            await asyncio.sleep(tempo_s)

            # Retorna a tag para o valor de repouso configurado
            logger.info(f"⚡ [CLP] Retornando tag 'habilitar_segue' ('{tag}') para repouso ({val_inativo.Value}) após {tempo_s}s...")
            await self._escrever_valor_node(node, val_inativo)
            self.estado.habilitar_segue_status = f"Repouso ({val_inativo.Value})"
            logger.info(f"✅ [CLP] Comando 'habilitar_segue' temporizado concluído com sucesso na tag '{tag}'.")

            # Mantém a task viva sem escritas redundantes
            while self.running:
                await asyncio.sleep(2.0)

        except (asyncio.CancelledError, KeyboardInterrupt):
            logger.info("Rotina 'habilitar_segue' interrompida por encerramento.")
        except Exception as e:
            logger.error(f"Erro na rotina 'habilitar_segue' para a tag '{tag}': {e}")
            self.estado.habilitar_segue_status = f"Erro: {e}"
        finally:
            # Salvaguarda Fail-Safe industrial: assegura que a tag volte a 0 no CLP ao sair
            if node is not None and val_inativo is not None and not self.modo_sombra:
                try:
                    logger.info(f"🛡️ [CLP Fail-Safe] Garantindo desativação da tag 'habilitar_segue' ('{tag}') para 0...")
                    await self._escrever_valor_node(node, val_inativo)
                    self.estado.habilitar_segue_status = "Liberado (0 - Fail-Safe)"
                except Exception as ex_fs:
                    logger.warning(f"Não foi possível desativar tag 'habilitar_segue' no fail-safe: {ex_fs}")

    async def _escrever_setpoint_plc(self, velocidade_cph: float):
        """Escreve o setpoint otimizado no CLP adaptando automaticamente o tipo de dado."""
        pct_calc = (velocidade_cph / max(1.0, self.vel_nom)) * 100.0
        if self.modo_sombra:
            logger.debug(f"[MODO SOMBRA] Setpoint {pct_calc:.2f}% ({velocidade_cph:.0f} CPH) calculado (Escrita no CLP ignorada).")
            return

        cfg_maq = self.config.get("maquinas", {})
        tag_sp = cfg_maq.get("tag_escrita_setpoint", "").strip()
        if not tag_sp or not self.client:
            return

        unidade_sp = str(cfg_maq.get("unidade_escrita_setpoint", "percentual")).strip().lower()
        if unidade_sp in ["percentual", "pct", "%"]:
            val_escrever_num = pct_calc
            texto_unidade = f"{val_escrever_num:.2f}% ({velocidade_cph:.0f} CPH)"
        else:
            val_escrever_num = velocidade_cph
            texto_unidade = f"{velocidade_cph:.0f} CPH"

        try:
            node_sp = self.client.get_node(tag_sp)
            if not hasattr(self, "_tipo_sp_cache") or self._tipo_sp_cache is None:
                try:
                    dv = await node_sp.read_data_value()
                    if dv and dv.Value and dv.Value.VariantType:
                        self._tipo_sp_cache = dv.Value.VariantType
                    else:
                        self._tipo_sp_cache = ua.VariantType.Double
                except Exception:
                    self._tipo_sp_cache = ua.VariantType.Double

            vtype = self._tipo_sp_cache
            if vtype in [ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.Int64, ua.VariantType.UInt16, ua.VariantType.UInt32]:
                val_escrever = ua.Variant(int(round(val_escrever_num)), vtype)
            elif vtype == ua.VariantType.Float:
                val_escrever = ua.Variant(float(round(val_escrever_num, 3)), ua.VariantType.Float)
            else:
                val_escrever = ua.Variant(float(round(val_escrever_num, 3)), ua.VariantType.Double)

            await self._escrever_valor_node(node_sp, val_escrever)
            logger.info(f"[CLP] Setpoint escrito com sucesso: {texto_unidade} na tag '{tag_sp}'")
        except (ConnectionError, BrokenPipeError, OSError, asyncio.TimeoutError) as e:
            logger.error(f"Erro fatal de conexão ao escrever Setpoint de velocidade: {e}")
            raise
        except Exception as e:
            logger.error(f"Erro ao escrever Setpoint de velocidade '{texto_unidade}' na tag '{tag_sp}': {e}")
            raise

    async def _loop_controle(self):
        """Loop principal de controle: lê buffers acumulados, calcula velocidade e escreve setpoint."""
        logger.info(f"Iniciando Loop de Otimização e Controle V4 (Ciclo: {self.ciclo_controle_s}s)...")

        while self.running:
            try:
                if self.estado.subscricao_falhou:
                    motivo_sub = self.estado.motivo_falha_subscricao or "StatusChange ruim"
                    self.estado.subscricao_falhou = False
                    self.estado.motivo_falha_subscricao = ""
                    raise ConnectionError(f"Subscrição OPC UA falhou ({motivo_sub}). Reiniciando conexão...")

                if getattr(self, "_nos_pendentes_subscricao", None):
                    self._nos_pendentes_subscricao = await self._inscrever_nos(self._nos_pendentes_subscricao)

                inicio_ciclo = asyncio.get_event_loop().time()
                agora_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                # 1. Calcula o nível percentual consolidado de cada buffer a partir dos sensores
                niveis = self.gerenciador_buffers.calcular_todos_os_niveis()
                b1, b2, b3, b4 = niveis["b1"], niveis["b2"], niveis["b3"], niveis["b4"]

                # 2. Obtém velocidades atuais das máquinas vizinhas e da enchedora
                vin = self.estado.v_in
                vout = self.estado.v_out
                vatual = self.estado.v_atual

                # Atualização ativa da Trava de Entrada (Estrela) caso a subscrição demore ou não tenha disparado
                if self.tag_trava_entrada and self.client:
                    try:
                        node_trava = self.client.get_node(self.tag_trava_entrada)
                        v_trava = await node_trava.read_value()
                        if v_trava is not None:
                            b_tr = bool(v_trava)
                            self.estado.trava_entrada = (not b_tr) if self.trava_entrada_invertida else b_tr
                    except Exception:
                        pass

                # 3. Invoca o algoritmo e modelo do Controlador V4 (incluindo Trava de Segurança do Sprint por v_atual)
                vel_calculada, motivo_id = self.controlador.calcular_velocidade(
                    b1=b1, b2=b2, b3=b3, b4=b4,
                    v_in=vin, v_out=vout, v_atual=vatual,
                    delta_t_s=self.ciclo_controle_s,
                    retornar_motivo=True,
                    timestamp=agora_str,
                    registrar_evento=True,
                    arquivo_json=self.arquivo_eventos
                )
                self.estado.v_setpoint_calculado = vel_calculada
                self.estado.ultimo_motivo_id = motivo_id

                # Nota operacional: status_maquina é mantido estritamente para diagnóstico e telemetria (Grafana/InfluxDB).
                # O setpoint calculado permanece pronto e disponível no CLP para que a enchedora parta imediatamente sem atrasos.

                # 4. Escreve o setpoint de velocidade no CLP
                await self._escrever_setpoint_plc(vel_calculada)

                info_motivo = self.controlador.obter_motivo(motivo_id)

                # 4.1 Determina status do Heartbeat Watchdog
                if self.modo_sombra and not self.escrever_hb_sombra:
                    hb_status = "Desativado (Modo Sombra)"
                elif self.config.get("heartbeat", {}).get("modo", "pulse_one").lower() == "counter":
                    hb_status = f"{self.estado.heartbeat_counter}"
                elif self.config.get("heartbeat", {}).get("modo", "pulse_one").lower() == "toggle":
                    hb_status = f"{self.estado.heartbeat_val}"
                else:
                    hb_status = f"1 (Pulso #{self.estado.heartbeat_counter})"

                # 4.2 Gravação de Telemetria no Grafana / InfluxDB (em medição dedicada, substituindo CSV)
                def _nivel_para_telemetria(buf_id: str, val_calc: float) -> float:
                    buf = self.gerenciador_buffers.buffers.get(buf_id)
                    return val_calc if (buf and buf.setores) else 0.0

                b1_tel = _nivel_para_telemetria("b1", b1)
                b2_tel = _nivel_para_telemetria("b2", b2)
                b3_tel = _nivel_para_telemetria("b3", b3)
                b4_tel = _nivel_para_telemetria("b4", b4)

                if self.gravador_grafana.habilitado:
                    ponto_lp = self.gravador_grafana.preparar_ponto_ciclo(
                        linha_info=self.config.get("identificacao_linha", {}),
                        b1=b1_tel, b2=b2_tel, b3=b3_tel, b4=b4_tel,
                        v_in=vin, v_atual=self.estado.v_atual, v_out=vout,
                        v_setpoint=vel_calculada, vel_nom=self.vel_nom,
                        motivo_id=motivo_id, motivo_info=info_motivo,
                        modo_sombra=self.modo_sombra,
                        segue_habilitado=self.estado.segue_habilitado,
                        hb_status=hb_status,
                        heartbeat_counter=self.estado.heartbeat_counter,
                        total_eventos_opc=self.estado.total_eventos_recebidos,
                        status_maquina=self.estado.status_maquina,
                        status_maquina_codigo=self.estado.status_maquina_codigo,
                        v_sem_controle=self.estado.v_sem_controle,
                        trava_entrada=self.estado.trava_entrada
                    )
                    # Envio não-bloqueante em background: nunca atrasa o loop de controle nem o watchdog do CLP
                    asyncio.create_task(self.gravador_grafana.enviar_ponto_async(ponto_lp))

                if self.medidor_ganho is not None and self.gravador_medidor is not None and self.gravador_medidor.habilitado:
                    try:
                        pacote_med = self.medidor_ganho.atualizar_e_verificar_emissao(
                            v_atual=self.estado.v_atual,
                            v_setpoint=vel_calculada,
                            v_sem_controle=self.estado.v_sem_controle,
                            segue_habilitado=self.estado.segue_habilitado,
                            trava_entrada=self.estado.trava_entrada,
                            b1=b1_tel, b2=b2_tel, b3=b3_tel, b4=b4_tel,
                            v_in=vin, v_out=vout,
                            status_maquina_codigo=self.estado.status_maquina_codigo,
                            dt_s=self.ciclo_controle_s,
                        )
                        pacotes_para_enviar = list(self.medidor_ganho.consumir_fechamentos_pendentes())
                        if pacote_med is not None:
                            pacotes_para_enviar.append(pacote_med)
                        if pacotes_para_enviar:
                            linha_info_med = self.config.get("identificacao_linha", {})
                            for pac_env in pacotes_para_enviar:
                                tags_med = {
                                    "linha": linha_info_med.get("linha", "512"),
                                    "fabrica": linha_info_med.get("fabrica", "Equatorial"),
                                    "maquina": linha_info_med.get("nome_principal", "ECH512001"),
                                    **pac_env["tags"],
                                }
                                lp_med = self.gravador_medidor.formatar_line_protocol(
                                    measurement=self.gravador_medidor.measurement_destino,
                                    tags=tags_med,
                                    fields=pac_env["fields"],
                                    timestamp_s=pac_env.get("timestamp_s"),
                                )
                                asyncio.create_task(self.gravador_medidor.enviar_ponto_async(lp_med))
                                f_med = pac_env["fields"]
                                prefixo_log = "[MEDIDOR FECHAMENTO HORA" if "timestamp_s" in pac_env else "[MEDIDOR"
                                logger.info(
                                    f"{prefixo_log} -> {self.gravador_medidor.measurement_destino}] "
                                    f"GanhoTotal={f_med['ganho_total_garrafas_gf']:+,.0f} gf "
                                    f"(Vel={f_med['saldo_ritmo_vs_nominal_gf']:+,.0f} + ParadasEvit=+{f_med['gf_ganhas_paradas_evitadas']:,.0f}) | "
                                    f"ParadasEvitadas={f_med['defesas_sucesso_total']}/{f_med['incursoes_criticas_total']} ({f_med['taxa_sobrevivencia_critica_pct']:.1f}%) | "
                                    f"Ocorridas={f_med['eventos_evitaveis']}ev ({f_med['paradas_evitaveis_por_hora']:.2f}/h)"
                                )
                    except Exception as e_med:
                        logger.warning(f"[Medidor Contínuo V4] Erro não-crítico no cálculo/envio: {e_med}")

                # 5. Apresentação e diagnóstico operacional via Fluxograma Sinótico no Terminal

                motivo_falha = None
                if self.gravador_grafana.habilitado:
                    st_envio = self.gravador_grafana.ultimo_status_envio
                    alvo_host = self.gravador_grafana.influx_url or self.gravador_grafana.grafana_url
                    telemetria_info = (
                        f"Medição: '{self.gravador_grafana.measurement_destino}' ({self.gravador_grafana.database}) | "
                        f"Alvo: {alvo_host} | "
                        f"Status: {st_envio} | Gravados: {self.gravador_grafana.total_enviados} | "
                        f"Falhas: {self.gravador_grafana.total_falhas}"
                    )
                    if self.gravador_grafana.falhas_consecutivas > 0 and self.gravador_grafana.ultimo_motivo_falha:
                        motivo_falha = self.gravador_grafana.ultimo_motivo_falha
                else:
                    telemetria_info = "Desativada (Configuração)"

                buffers_ativos = {
                    "b1": bool(self.gerenciador_buffers.buffers.get("b1") and self.gerenciador_buffers.buffers["b1"].setores),
                    "b2": bool(self.gerenciador_buffers.buffers.get("b2") and self.gerenciador_buffers.buffers["b2"].setores),
                    "b3": bool(self.gerenciador_buffers.buffers.get("b3") and self.gerenciador_buffers.buffers["b3"].setores),
                    "b4": bool(self.gerenciador_buffers.buffers.get("b4") and self.gerenciador_buffers.buffers["b4"].setores),
                }

                linha_info = self.config.get("identificacao_linha", {})
                desenhar_fluxograma_terminal(
                    timestamp=agora_str,
                    linha_info=linha_info,
                    b1=b1_tel, b2=b2_tel, b3=b3_tel, b4=b4_tel,
                    v_in=vin, v_atual=self.estado.v_atual, v_out=vout,
                    vel_calculada=vel_calculada, vel_nom=self.vel_nom,
                    motivo_info=info_motivo,
                    modo_sombra=self.modo_sombra,
                    hb_status=hb_status,
                    segue_habilitado=self.estado.segue_habilitado,
                    telemetria_status=telemetria_info,
                    telemetria_motivo_falha=motivo_falha,
                    buffers_ativos=buffers_ativos,
                    v_sem_controle=self.estado.v_sem_controle,
                    trava_entrada=self.estado.trava_entrada,
                    habilitar_segue_status=self.estado.habilitar_segue_status
                )

                # Log formal estruturado (visível em docker logs e sistemas de monitoramento)
                status_hab = "SIM" if self.estado.segue_habilitado else "NAO_BYPASS"
                trava_str = "1" if self.estado.trava_entrada is True else ("0" if self.estado.trava_entrada is False else "N/A")
                pct_calc = round((vel_calculada / self.vel_nom) * 100.0, 1)
                med_str = self.gravador_grafana.measurement_destino if self.gravador_grafana.habilitado else "N/A"
                logger.info(
                    f"[CICLO] SP={vel_calculada:,.0f} CPH ({pct_calc}%) | Real={self.estado.v_atual:,.0f} CPH | "
                    f"Sem_Ctrl={self.estado.v_sem_controle:,.0f} CPH | "
                    f"Segue_Hab={status_hab} | TravaEntrada={trava_str} | HabSegue={self.estado.habilitar_segue_status} | "
                    f"Sombra={self.modo_sombra} | Medicao_Influx={med_str} | Motivo={info_motivo.get('codigo', 'N/A')}"
                )

                tempo_gasto = asyncio.get_event_loop().time() - inicio_ciclo
                tempo_espera = max(0.1, self.ciclo_controle_s - tempo_gasto)
                await asyncio.sleep(tempo_espera)

            except (ConnectionError, BrokenPipeError, OSError, asyncio.TimeoutError) as e:
                logger.error(f"Conexão perdida durante ciclo de controle: {e}")
                raise
            except Exception as e:
                logger.error(f"Erro durante execução do ciclo de controle: {e}")
                raise

    async def executar(self):
        """Gerencia o ciclo de vida completo da aplicação, incluindo reconexão automática."""
        self.running = True
        cfg_srv = self.config.get("servidor_opc", {})
        reconectar_delay = float(cfg_srv.get("reconectar_delay_s", 3.0))

        if self.modo_sombra:
            logger.info("=" * 60)
            logger.info("   INICIANDO EM MODO SOMBRA (SHADOW MODE)")
            logger.info("   Leitura e cálculos ativos, escrita no CLP bloqueada.")
            logger.info("=" * 60)

        while self.running:
            try:
                self._tipo_sp_cache = None
                self.estado.subscricao_falhou = False
                self.estado.motivo_falha_subscricao = ""
                self.mapa_nos_para_tags.clear()
                await self._conectar_e_inscrever()

                # Dispara as três tarefas concorrentes: Watchdog, Loop de Controle e Habilitar Segue
                task_hb = asyncio.create_task(self._loop_heartbeat())
                task_ctrl = asyncio.create_task(self._loop_controle())
                task_hab_segue = asyncio.create_task(self._loop_habilitar_segue())

                done, pending = await asyncio.wait(
                    [task_hb, task_ctrl, task_hab_segue],
                    return_when=asyncio.FIRST_EXCEPTION
                )
                for task in pending:
                    task.cancel()
                for task in done:
                    exc = task.exception()
                    if exc:
                        raise exc

            except (asyncio.CancelledError, KeyboardInterrupt):
                logger.info("Encerrando execução do cliente OPC UA...")
                break
            except Exception as e:
                logger.error(f"Queda na comunicação OPC UA: {e}. Tentando reconectar em {reconectar_delay}s...")
                try:
                    if self.client:
                        await self.client.disconnect()
                except Exception:
                    pass
                self.client = None
                await asyncio.sleep(reconectar_delay)

        self.parar()

    def parar(self):
        """Finalização segura do processo e gravação final de eventos."""
        self.running = False
        agora_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.controlador.finalizar_eventos(timestamp=agora_str, arquivo_json=self.arquivo_eventos)
        logger.info(f"Cliente finalizado. Eventos salvos em '{self.arquivo_eventos}'.")


def main():
    parser = argparse.ArgumentParser(description="Cliente OPC UA Subscription e Controle V4")
    parser.add_argument("--unidade", default=os.environ.get("UNIDADE"), help="Nome da cervejaria/unidade (ex: Equatorial, Jaguariuna)")
    parser.add_argument("--linha", default=os.environ.get("LINHA"), help="Número ou identificador da linha (ex: 512, 501)")
    parser.add_argument("--config", default=os.path.join(DIRETORIO_ATUAL, "config_opc_v4.json"), help="Caminho do arquivo config_opc_v4.json")
    parser.add_argument("--modo-sombra", "--sombra", "--shadow", "--dry-run", action="store_true", default=None, help="Força execução em modo sombra (apenas leitura, sem escrever no CLP)")
    parser.add_argument("--modo-ativo", "--ativo", action="store_true", default=False, help="Executa em modo ativo de produção (habilita escrita de setpoint no CLP)")
    parser.add_argument("--measurement", default=None, help="Sobrescreve a measurement de gravação no InfluxDB (ex: 512_v4)")
    parser.add_argument("--influx-url", default=None, help="Sobrescreve a URL base do InfluxDB direto (ex: http://localhost:8086)")
    parser.add_argument("--database", "--bucket", default=None, help="Sobrescreve o banco/database do InfluxDB (ex: Segue)")
    parser.add_argument("--grafana-url", default=None, help="Sobrescreve a URL base do Grafana (fallback secundário)")
    parser.add_argument("--escrever-hb-sombra", "--escrever-heartbeat-sombra", "--hb-sombra", "--habilitar-hb", action="store_true", default=None, help="Habilita escrita de watchdog heartbeat no CLP mesmo em modo sombra")
    parser.add_argument("--sem-influx", "--sem-grafana", "--sem-telemetria", dest="sem_telemetria", action="store_true", default=False, help="Desativa o envio de telemetria")
    parser.add_argument("--habilitar-segue-ativar", action="store_true", default=None, help="Habilita comando de acionamento da tag de habilitação do Segue no CLP")
    parser.add_argument("--habilitar-segue-tag", default=None, help="Endereço da tag de habilitação no CLP (ex: ns=2;s=..._SG_EN_BT)")
    parser.add_argument("--habilitar-segue-tempo", type=float, default=None, help="Tempo de retenção em segundos (padrão: 15s)")
    parser.add_argument("--habilitar-segue-modo", default=None, choices=["pulso_15s", "pulso", "manter_enquanto_1", "hold"], help="Modo do comando: pulso_15s ou manter_enquanto_1")
    args = parser.parse_args()

    if not TEM_ASYNCUA:
        print("\n❌ ERRO: A biblioteca 'asyncua' não está instalada no ambiente.")
        print("Instale executando:")
        print("   pip install asyncua\n")
        sys.exit(1)

    if args.modo_ativo:
        modo_sombra = False
    elif args.modo_sombra is True:
        modo_sombra = True
    else:
        modo_sombra = None  # Respeita ENV MODO_SOMBRA ou config_opc_v4.json (default True)

    telemetria_override = {}
    if args.measurement:
        telemetria_override["measurement_destino"] = args.measurement
    if args.influx_url:
        telemetria_override["influx_url"] = args.influx_url
    if args.database:
        telemetria_override["database"] = args.database
    if args.grafana_url:
        telemetria_override["grafana_url"] = args.grafana_url
    if getattr(args, "sem_telemetria", False):
        telemetria_override["habilitado"] = False

    caminho_config = args.config
    if args.config == os.path.join(DIRETORIO_ATUAL, "config_opc_v4.json") and (args.unidade or args.linha):
        u = args.unidade or "Equatorial"
        l = args.linha or "512"
        l_tag = f"L{l}" if not str(l).startswith("L") else str(l)
        cfg_perfil = os.path.join(DIRETORIO_ATUAL, "perfis", u, l_tag, "entrada", "config_opc_v4.json")
        if os.path.exists(cfg_perfil):
            caminho_config = cfg_perfil
            logger.info(f"Carregando configuração do perfil: {u} (Linha {l}) -> {caminho_config}")

    cliente = ClienteOPCV4(
        caminho_config=caminho_config,
        modo_sombra=modo_sombra,
        escrever_hb_sombra=args.escrever_hb_sombra,
        telemetria_override=telemetria_override if telemetria_override else None
    )

    # Sobrescritas diretas via CLI
    if args.habilitar_segue_ativar is not None:
        cliente.habilitar_segue_ativo = True
    if args.habilitar_segue_tag:
        cliente.habilitar_segue_tag = args.habilitar_segue_tag.strip()
    if args.habilitar_segue_tempo is not None:
        cliente.habilitar_segue_tempo_s = max(0.5, float(args.habilitar_segue_tempo))
    if args.habilitar_segue_modo:
        cliente.habilitar_segue_modo = args.habilitar_segue_modo.strip().lower()
    try:
        asyncio.run(cliente.executar())
    except KeyboardInterrupt:
        cliente.parar()
        print("\nSessão encerrada pelo operador.")


if __name__ == "__main__":
    main()
