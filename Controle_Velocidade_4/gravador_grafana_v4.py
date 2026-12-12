#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Módulo de Telemetria e Gravação no Grafana / InfluxDB - Controlador V4
Envia métricas de processo e controle de cada ciclo para uma medição (measurement)
dedicada no InfluxDB via proxy da API do Grafana (ou direto no InfluxDB),
substituindo o uso de arquivos CSV locais e permitindo visualização em tempo real.
"""

import os
import sys
import time
import datetime
import logging
import base64
from typing import Dict, Any, Optional, List
import requests

logger = logging.getLogger("GravadorGrafanaV4")


def normalizar_nome_tabela(unidade: str, linha: str, sufixo: str = "") -> str:
    """
    Padroniza o nome da tabela (measurement) no InfluxDB/Grafana como <unidade>_<linha><sufixo>.
    Exemplo: normalizar_nome_tabela("Equatorial", "512", "_v4") -> "equatorial_512_v4"
    """
    import unicodedata
    import re
    u = unicodedata.normalize('NFKD', str(unidade or "fabrica")).encode('ASCII', 'ignore').decode('utf-8')
    u = re.sub(r'[^a-zA-Z0-9_]', '_', u).strip('_').lower()
    l = unicodedata.normalize('NFKD', str(linha or "000")).encode('ASCII', 'ignore').decode('utf-8')
    l = re.sub(r'[^a-zA-Z0-9_]', '_', l).strip('_').lower()
    return f"{u}_{l}{sufixo}"


class GravadorGrafanaV4:
    """
    Cliente de envio de telemetria industrial para o InfluxDB via API do Grafana.
    Suporta:
    - Gravação em medição (measurement) dedicada para isolar métricas de controle V4.
    - Autenticação via Grafana Service Account Token (Bearer) ou Basic Auth.
    - Formatação estrita em InfluxDB Line Protocol (com suporte a v1 e v2).
    - Modo assíncrono / não-bloqueante para não afetar o ciclo de controle do CLP.
    - Ring buffer local para reenvio caso haja oscilações transitórias de rede.
    - Gravação opcional de CSV de contingência caso configurado pelo operador.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        cfg = config or {}

        self.habilitado = bool(cfg.get("habilitado", True))
        
        # 1. Configuração Direta do InfluxDB (Prioridade Máxima - porta 8086 / localhost / InfluxQL)
        self.influx_url = str(cfg.get("influx_url", cfg.get("influx_url_direta", "http://localhost:8086"))).rstrip("/")
        self.database = str(cfg.get("database", cfg.get("bucket", "Segue"))).strip()
        self.bucket = self.database
        self.usuario = str(cfg.get("usuario", cfg.get("grafana_user", ""))).strip()
        self.senha = str(cfg.get("senha", cfg.get("grafana_password", ""))).strip()
        self.influx_token = str(cfg.get("influx_token", cfg.get("influx_token_direto", ""))).strip()
        self.org = str(cfg.get("org", "ABinbev")).strip()
        unidade_cfg = cfg.get("unidade", cfg.get("fabrica", ""))
        linha_cfg = cfg.get("linha", "")
        if "measurement_destino" in cfg and cfg["measurement_destino"]:
            self.measurement_destino = str(cfg["measurement_destino"]).strip()
        elif unidade_cfg and linha_cfg:
            self.measurement_destino = normalizar_nome_tabela(unidade_cfg, linha_cfg, "_v4")
        else:
            self.measurement_destino = str(cfg.get("measurement_destino", "512_v4")).strip()
        self.timeout_envio_s = float(cfg.get("timeout_envio_s", 2.0))

        # 2. Configuração do Grafana (Fallback secundário caso InfluxDB direto não responda)
        self.grafana_url = str(cfg.get("grafana_url", "")).rstrip("/")
        self.grafana_user = self.usuario
        self.grafana_password = self.senha
        self.grafana_token = str(cfg.get("grafana_token", "")).strip()
        self.datasource_selector = str(cfg.get("datasource_selector", "17")).strip()

        # Sessão HTTP dedicada sem proxy do sistema
        self.session = requests.Session()
        self.session.trust_env = False

        # Cache de metadados do Datasource Grafana
        self.ds_id: Optional[str] = self.datasource_selector if self.datasource_selector.isdigit() else None
        self.ds_uid: Optional[str] = self.datasource_selector if (self.datasource_selector and not self.datasource_selector.isdigit()) else None
        self.ds_database: Optional[str] = self.bucket
        self.bearer_token: Optional[str] = self.grafana_token if self.grafana_token else None
        self.basic_auth_header: str = ""
        self._tempo_ultima_descoberta: float = 0.0

        # Estatísticas operacionais
        self.total_enviados = 0
        self.total_falhas = 0
        self.falhas_consecutivas = 0
        self.ultimo_status_envio = "Não inicializado"

        # Buffer de contingência em memória (até 120 pontos = ~20 min em ciclo de 10s)
        self._buffer_contingencia: List[str] = []
        self._max_buffer = 120
        self._url_direta_sucesso: Optional[str] = None
        self.ultimo_motivo_falha: str = ""

        self._configurar_autenticacao()
        if self.habilitado:
            self._descobrir_datasource()

    def _configurar_autenticacao(self):
        """Prepara os cabeçalhos de autenticação para o Grafana."""
        if self.grafana_user and self.grafana_password:
            usr_pass = f"{self.grafana_user}:{self.grafana_password}".encode("utf-8")
            b64_val = base64.b64encode(usr_pass).decode("utf-8")
            self.basic_auth_header = f"Basic {b64_val}"

    def _obter_headers_grafana(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "text/plain; charset=utf-8",
            "Accept": "application/json"
        }
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        elif self.basic_auth_header:
            headers["Authorization"] = self.basic_auth_header
        return headers

    def _descobrir_datasource(self):
        """Descobre o UID e ID do datasource InfluxDB no Grafana."""
        if not self.grafana_url:
            return
        self._tempo_ultima_descoberta = time.time()

        headers = self._obter_headers_grafana()
        ds_url = f"{self.grafana_url}/api/datasources"
        try:
            r = self.session.get(ds_url, headers=headers, timeout=self.timeout_envio_s)
            if r.status_code == 200:
                ds_list = r.json()
                influx_ds = [ds for ds in ds_list if ds.get("type") == "influxdb"]

                target_ds = None
                if self.datasource_selector:
                    for ds in influx_ds:
                        if str(ds.get("id")) == self.datasource_selector or str(ds.get("name", "")).lower() == self.datasource_selector.lower():
                            target_ds = ds
                            break
                        if str(ds.get("uid", "")).lower() == self.datasource_selector.lower():
                            target_ds = ds
                            break

                if target_ds is None and influx_ds:
                    target_ds = influx_ds[0]

                if target_ds:
                    self.ds_id = str(target_ds.get("id"))
                    self.ds_uid = str(target_ds.get("uid", ""))
                    db_name = target_ds.get("database")
                    if db_name:
                        self.ds_database = str(db_name)
                    logger.info(
                        f"[Telemetria Grafana] Datasource InfluxDB selecionado: "
                        f"Nome='{target_ds.get('name')}', ID={self.ds_id}, UID={self.ds_uid}, DB='{self.ds_database}'"
                    )
            else:
                logger.warning(
                    f"[Telemetria Grafana] Não foi possível consultar datasources (Status {r.status_code}): {r.text[:100]}"
                )
        except Exception as e:
            logger.warning(f"[Telemetria Grafana] Falha ao conectar ao Grafana para listar datasources: {e}")

    @staticmethod
    def _escapar_tag(val: Any) -> str:
        """Escapa caracteres reservados em tags e measurement do InfluxDB Line Protocol."""
        s = str(val).replace("\\", "\\\\").replace(",", "\\,").replace(" ", "\\ ").replace("=", "\\=")
        return s if s else "desconhecido"

    @staticmethod
    def _escapar_campo_string(val: Any) -> str:
        """Escapa strings para valores de campos (fields) no Line Protocol."""
        s = str(val).replace("\\", "\\\\").replace('"', '\\"')
        return f'"{s}"'

    def formatar_line_protocol(
        self,
        measurement: str,
        tags: Dict[str, Any],
        fields: Dict[str, Any],
        timestamp_s: Optional[int] = None
    ) -> str:
        """
        Gera uma linha válida no formato InfluxDB Line Protocol.
        Exemplo:
        512_v4,fabrica=Uberlandia,linha=512,maquina=ECH512001 b1=50.0,b2=55.2,v_sp=94500.0,motivo_id=0i 1727500000
        """
        medicao_esc = self._escapar_tag(measurement or self.measurement_destino)

        # Tags ordenadas alfabeticamente (recomendação de performance do InfluxDB)
        tags_formatadas = []
        for k in sorted(tags.keys()):
            v = tags[k]
            if v is not None and str(v).strip() != "":
                k_esc = self._escapar_tag(k)
                v_esc = self._escapar_tag(v)
                tags_formatadas.append(f"{k_esc}={v_esc}")

        tag_str = f",{','.join(tags_formatadas)}" if tags_formatadas else ""

        # Fields
        fields_formatados = []
        for k, v in fields.items():
            if v is None:
                continue
            k_esc = self._escapar_tag(k)
            if isinstance(v, bool):
                fields_formatados.append(f"{k_esc}={'t' if v else 'f'}")
            elif isinstance(v, int):
                fields_formatados.append(f"{k_esc}={v}i")
            elif isinstance(v, float):
                # Proteção contra NaN / Inf
                if v != v or v == float('inf') or v == float('-inf'):
                    continue
                fields_formatados.append(f"{k_esc}={v:.4f}")
            else:
                fields_formatados.append(f"{k_esc}={self._escapar_campo_string(v)}")

        if not fields_formatados:
            return ""

        field_str = ",".join(fields_formatados)

        # Timestamp em segundos UTC
        ts = int(timestamp_s) if timestamp_s is not None else int(time.time())
        return f"{medicao_esc}{tag_str} {field_str} {ts}"

    def preparar_ponto_ciclo(
        self,
        linha_info: Dict[str, str],
        b1: float, b2: float, b3: float, b4: float,
        v_in: float, v_atual: float, v_out: float,
        v_setpoint: float, vel_nom: float,
        motivo_id: int, motivo_info: Dict[str, Any],
        modo_sombra: bool,
        segue_habilitado: bool,
        hb_status: str = "N/A",
        heartbeat_counter: int = 0,
        total_eventos_opc: int = 0,
        limiar_parada_cph: float = 10000.0,
        timestamp_s: Optional[int] = None,
        status_maquina: bool = True,
        status_maquina_codigo: Optional[int] = None,
        v_sem_controle: Optional[float] = None,
        trava_entrada: Optional[bool] = None
    ) -> str:
        """Monta o registro completo do ciclo do Controlador V4 no Line Protocol."""
        linha = linha_info.get("linha", "512")
        fabrica = linha_info.get("fabrica", "Uberlandia")
        maquina = linha_info.get("nome_principal", "ECH512001")

        pct_nominal = round((v_setpoint / vel_nom) * 100.0, 2) if vel_nom > 0 else 0.0
        delta_cph = round(v_setpoint - v_atual, 1)

        # Determina status operacional da linha
        if pct_nominal > 100.0:
            status_mod = "SOBREMARCHA_SPRINT"
        elif pct_nominal == 100.0:
            status_mod = "DESATIVADA_NOMINAL"
        else:
            status_mod = "ATIVA_MODULACAO"

        maquina_rodando = bool(v_atual >= limiar_parada_cph)

        tags = {
            "linha": linha,
            "fabrica": fabrica,
            "maquina": maquina,
            "modo_sombra": "true" if modo_sombra else "false",
            "segue_habilitado": "true" if segue_habilitado else "false",
            "motivo_codigo": motivo_info.get("codigo", "NORMAL_FULL"),
            "maquina_causadora": motivo_info.get("maquina_causadora", "Nenhuma"),
            "status_modulacao": status_mod,
            "status_operacional": "RODANDO" if maquina_rodando else "PARADA"
        }

        # Trava de Entrada de Garrafas (um único nome padronizado: trava_entrada)
        val_trava_int = 1 if trava_entrada is True else 0
        tags["trava_entrada"] = "1" if val_trava_int == 1 else "0"

        # Status Operacional da Máquina (LMS / PackML: 8=FALTA, 16=ACUMULO, 128=RODANDO, 1024=FALHA)
        st_cod = int(status_maquina_codigo) if status_maquina_codigo is not None else (128 if status_maquina else 0)
        if st_cod == 8 or (st_cod & 8):
            st_desc = "FALTA"
        elif st_cod == 16 or (st_cod & 16):
            st_desc = "ACUMULO"
        elif st_cod == 1024 or (st_cod & 1024):
            st_desc = "FALHA"
        elif st_cod == 128 or (st_cod & 128):
            st_desc = "RODANDO"
        else:
            st_desc = "OUTRO"
        tags["status_maquina_desc"] = st_desc

        fields = {
            "b1_pct": float(b1),
            "b2_pct": float(b2),
            "b3_pct": float(b3),
            "b4_pct": float(b4),
            "v_in_cph": float(v_in),
            "v_atual_cph": float(v_atual),
            "v_out_cph": float(v_out),
            "v_setpoint_cph": float(v_setpoint),
            "v_nominal_cph": float(vel_nom),
            "percentual_nominal": float(pct_nominal),
            "setpoint_percentual": float(pct_nominal),
            "delta_setpoint_real_cph": float(delta_cph),
            "velocidade_real_cph": float(v_atual),
            "velocidade_v4_cph": float(v_setpoint),
            "motivo_id": int(motivo_id),
            "motivo_descricao": str(motivo_info.get("descricao", "")),
            "acao_recomendada": str(motivo_info.get("acao_recomendada", "")),
            "maquina_ligada": maquina_rodando,
            "status_maquina": bool(status_maquina),
            "status_maquina_int": int(st_cod),
            "status_maquina_desc": str(st_desc),
            "heartbeat_counter": int(heartbeat_counter),
            "total_eventos_opc": int(total_eventos_opc),
            "hb_status": str(hb_status),
            "trava_entrada": val_trava_int,
            "trava_entrada_int": val_trava_int
        }

        # Velocidade nativa/projeto da máquina sem o controle do Segue (puramente informativa)
        if v_sem_controle is not None:
            val_sc = float(v_sem_controle)
            fields["velocidade_maquina_sem_controle"] = val_sc
            fields["velocidade_maquina_sem_controle_cph"] = val_sc

        return self.formatar_line_protocol(
            measurement=self.measurement_destino,
            tags=tags,
            fields=fields,
            timestamp_s=timestamp_s
        )

    def enviar_ponto_sync(self, linha_protocolo: str) -> bool:
        """
        Executa o envio síncrono de uma ou mais linhas no InfluxDB via Grafana Proxy ou direto.
        Retorna True em caso de sucesso, False caso contrário.
        """
        if not self.habilitado:
            return False

        if not linha_protocolo.strip():
            return False

        # Adiciona ponto atual à lista de linhas a enviar (incluindo buffer de contingência)
        linhas_a_enviar = list(self._buffer_contingencia)
        linhas_a_enviar.append(linha_protocolo.strip())
        corpo_envio = "\n".join(linhas_a_enviar)

        enviado = False
        ultimo_erro = None

        # 1. Tentativa Direta no InfluxDB (Prioridade Máxima: porta 8086 / localhost / InfluxQL)
        urls_influx_direto = []
        if self._url_direta_sucesso:
            urls_influx_direto.append(self._url_direta_sucesso)

        if self.influx_url:
            from urllib.parse import urlparse
            parsed = urlparse(self.influx_url)
            scheme = parsed.scheme or "http"
            host = parsed.hostname or "localhost"
            porta_cfg = parsed.port or 8086
            
            # Testa a porta configurada e automaticamente a porta irmã (8089 <-> 8086)
            portas_a_testar = [porta_cfg]
            if porta_cfg == 8086 and 8089 not in portas_a_testar:
                portas_a_testar.append(8089)
            elif porta_cfg == 8089 and 8086 not in portas_a_testar:
                portas_a_testar.append(8086)

            for p in portas_a_testar:
                u_v1 = f"{scheme}://{host}:{p}/write?db={self.database}&precision=s"
                u_v2 = f"{scheme}://{host}:{p}/api/v2/write?bucket={self.database}&org={self.org}&precision=s"
                # Na porta 8086 prioriza InfluxQL (SQL / v1); na porta 8089 prioriza Flux (v2)
                ordem_port = [u_v1, u_v2] if p == 8086 else [u_v2, u_v1]
                for u_cand in ordem_port:
                    if u_cand not in urls_influx_direto:
                        urls_influx_direto.append(u_cand)

            # Se a URL for loopback ou container interno, adiciona alternativas de rede
            if any(h in self.influx_url for h in ["localhost", "127.0.0.1", "segue-influxdb", "influxdb"]):
                for host_alt in ["localhost", "127.0.0.1", "influxdb", "segue-influxdb", "host.docker.internal"]:
                    for porta_alt in [8086, 8089]:
                        u_v1_alt = f"http://{host_alt}:{porta_alt}/write?db={self.database}&precision=s"
                        u_v2_alt = f"http://{host_alt}:{porta_alt}/api/v2/write?bucket={self.database}&org={self.org}&precision=s"
                        ordem_alt = [u_v1_alt, u_v2_alt] if porta_alt == 8086 else [u_v2_alt, u_v1_alt]
                        for u_cand_alt in ordem_alt:
                            if u_cand_alt not in urls_influx_direto:
                                urls_influx_direto.append(u_cand_alt)

        erro_principal = None
        for i, u_dir in enumerate(urls_influx_direto):
            headers_dir = {"Content-Type": "text/plain; charset=utf-8"}
            if self.influx_token:
                headers_dir["Authorization"] = f"Token {self.influx_token}"

            # Tenta envio (primeiro sem autenticação ou com credenciais básicas se configuradas)
            auth_tuple = (self.usuario, self.senha) if (self.usuario and self.senha) else None
            try:
                r = self.session.post(u_dir, data=corpo_envio.encode("utf-8"), headers=headers_dir, auth=auth_tuple, timeout=self.timeout_envio_s)
                if r.status_code in [200, 204]:
                    enviado = True
                    self._url_direta_sucesso = u_dir
                    break
                elif auth_tuple and r.status_code in [401, 403]:
                    # Tenta sem auth caso a instância local não utilize autenticação
                    r_noauth = self.session.post(u_dir, data=corpo_envio.encode("utf-8"), headers=headers_dir, timeout=self.timeout_envio_s)
                    if r_noauth.status_code in [200, 204]:
                        enviado = True
                        self._url_direta_sucesso = u_dir
                        break
                    else:
                        ultimo_erro = f"HTTP {r_noauth.status_code} em {u_dir.split('?')[0]}"
                elif r.status_code == 404:
                    # 1. Tenta auto-criar o banco via query (recurso nativo do InfluxDB v1)
                    try:
                        base_host = "/".join(u_dir.split('/')[:3])
                        q_url = f"{base_host}/query"
                        r_create = self.session.post(
                            q_url,
                            data={"q": f'CREATE DATABASE "{self.database}"'},
                            headers={"Accept": "application/json"},
                            auth=auth_tuple,
                            timeout=self.timeout_envio_s
                        )
                        if r_create.status_code in [200, 204]:
                            r_retry = self.session.post(u_dir, data=corpo_envio.encode("utf-8"), headers=headers_dir, auth=auth_tuple, timeout=self.timeout_envio_s)
                            if r_retry.status_code in [200, 204]:
                                enviado = True
                                self._url_direta_sucesso = u_dir
                                logger.info(f"[Telemetria InfluxDB] Banco '{self.database}' criado com sucesso e ponto gravado!")
                                break
                    except Exception:
                        pass

                    # 2. Tenta variação em minúsculo (ex: 'segue' vs 'Segue')
                    if self.database != self.database.lower():
                        u_lower = u_dir.replace(f"db={self.database}", f"db={self.database.lower()}")
                        try:
                            r_lower = self.session.post(u_lower, data=corpo_envio.encode("utf-8"), headers=headers_dir, auth=auth_tuple, timeout=self.timeout_envio_s)
                            if r_lower.status_code in [200, 204]:
                                enviado = True
                                self.database = self.database.lower()
                                self._url_direta_sucesso = u_lower
                                logger.info(f"[Telemetria InfluxDB] Banco localizado em minúsculo: '{self.database}'. Ajustado automaticamente.")
                                break
                        except Exception:
                            pass

                    ultimo_erro = f"HTTP 404 (Banco/Bucket '{self.database}' não encontrado) em {u_dir.split('?')[0]}"
                elif r.status_code in [401, 403]:
                    ultimo_erro = f"HTTP {r.status_code} (Autenticação rejeitada) em {u_dir.split('?')[0]}"
                else:
                    resp_snip = r.text.strip().replace('\n', ' ')[:50] if r.text else ''
                    ultimo_erro = f"HTTP {r.status_code} ({resp_snip}) em {u_dir.split('?')[0]}"
            except requests.exceptions.ConnectionError as e:
                err_msg = str(e)
                if "Connection refused" in err_msg or "Errno 111" in err_msg:
                    partes = u_dir.split('/')
                    host_porta = partes[2] if len(partes) > 2 else "localhost:8086"
                    ultimo_erro = f"Conexão recusada em {host_porta} (Porta fechada ou InfluxDB offline)"
                elif "Name or service not known" in err_msg or "nodename nor servname" in err_msg:
                    host_str = u_dir.split('/')[2].split(':')[0]
                    ultimo_erro = f"Host '{host_str}' não encontrado (DNS/Rede)"
                else:
                    ultimo_erro = f"Falha de conexão em {u_dir.split('?')[0]}: {type(e).__name__}"
            except requests.exceptions.Timeout:
                ultimo_erro = f"Timeout ({self.timeout_envio_s}s) ao contatar {u_dir.split('?')[0]}"
            except Exception as e:
                ultimo_erro = f"Erro em {u_dir.split('?')[0]}: {e}"

            if i == 0 and ultimo_erro:
                erro_principal = ultimo_erro

        if not enviado and erro_principal:
            ultimo_erro = erro_principal

        # 2. Tentativa via Proxy do Grafana (Fallback caso InfluxDB direto não responda)
        if not enviado and self.grafana_url:
            agora_ts = time.time()
            if self.ds_uid is None and (agora_ts - self._tempo_ultima_descoberta) > 30.0:
                self._descobrir_datasource()

            headers = self._obter_headers_grafana()
            bucket_usar = self.ds_database or self.bucket

            # Candidatos de endpoints de escrita através do Grafana
            urls_candidatas = []

            # 2.1 Por UID descoberto ou do seletor
            uids = [self.ds_uid] if self.ds_uid else []
            if self.datasource_selector and not self.datasource_selector.isdigit() and self.datasource_selector not in uids:
                uids.append(self.datasource_selector)

            for uid in uids:
                urls_candidatas.append(
                    f"{self.grafana_url}/api/datasources/uid/{uid}/resources/api/v2/write?bucket={bucket_usar}&org={self.org}&precision=s"
                )
                urls_candidatas.append(
                    f"{self.grafana_url}/api/datasources/uid/{uid}/resources/write?db={bucket_usar}&precision=s"
                )

            # 2.2 Por ID numérico descoberto ou do seletor
            ids = [self.ds_id] if self.ds_id else []
            if self.datasource_selector and self.datasource_selector.isdigit() and self.datasource_selector not in ids:
                ids.append(self.datasource_selector)

            for did in ids:
                urls_candidatas.append(
                    f"{self.grafana_url}/api/datasources/proxy/{did}/api/v2/write?bucket={bucket_usar}&org={self.org}&precision=s"
                )
                urls_candidatas.append(
                    f"{self.grafana_url}/api/datasources/proxy/{did}/write?db={bucket_usar}&precision=s"
                )

            # 2.3 Fallback direto no InfluxDB no mesmo host (portas 8086 / 8089)
            try:
                from urllib.parse import urlparse
                host = urlparse(self.grafana_url).hostname
                if host and host not in ["localhost", "127.0.0.1"]:
                    for porta in [8086, 8089]:
                        urls_candidatas.append(f"http://{host}:{porta}/api/v2/write?bucket={bucket_usar}&org={self.org}&precision=s")
                        urls_candidatas.append(f"http://{host}:{porta}/write?db={bucket_usar}&precision=s")
            except Exception:
                pass

            if not urls_candidatas:
                ultimo_erro = f"Nenhum datasource disponível (selector: '{self.datasource_selector}')"

            for url in urls_candidatas:
                try:
                    r = self.session.post(url, data=corpo_envio.encode("utf-8"), headers=headers, timeout=self.timeout_envio_s)
                    if r.status_code in [200, 204]:
                        enviado = True
                        break
                    else:
                        resp_txt = r.text.strip().replace('\n', ' ')[:40] if r.text else ''
                        ultimo_erro = f"HTTP {r.status_code} ({resp_txt})"
                except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                    ultimo_erro = f"Conexão/Timeout ({type(e).__name__})"
                except Exception as e:
                    ultimo_erro = f"Erro ({e})"

        if enviado:
            qtd_enviada = len(linhas_a_enviar)
            self.total_enviados += qtd_enviada
            self.falhas_consecutivas = 0
            self.ultimo_motivo_falha = ""
            endpoint_usado = self._url_direta_sucesso or "HTTP"
            proto = "SQL" if "/write?" in endpoint_usado else "Flux"
            self.ultimo_status_envio = f"OK [{proto}] ({self.measurement_destino} - {qtd_enviada} pt)"
            logger.debug(f"[Telemetria InfluxDB] {qtd_enviada} ponto(s) gravado(s) com sucesso na medição '{self.measurement_destino}' via {endpoint_usado.split('?')[0]}.")
            return True
        else:
            self.total_falhas += 1
            self.falhas_consecutivas += 1
            if not ultimo_erro:
                ultimo_erro = "Nenhum endpoint InfluxDB acessível ou respondendo"
            self.ultimo_motivo_falha = ultimo_erro
            self.ultimo_status_envio = f"Falha: {ultimo_erro}"

            # Armazena linha no ring buffer de contingência para reenvio posterior
            if len(self._buffer_contingencia) < self._max_buffer:
                self._buffer_contingencia.append(linha_protocolo.strip())

            # Loga aviso apenas em falhas pontuais para não inundar o log industrial
            if self.falhas_consecutivas in [1, 5, 20, 50]:
                logger.warning(
                    f"[Telemetria Grafana] Falha ao gravar na medição '{self.measurement_destino}' "
                    f"(Falhas consecutivas: {self.falhas_consecutivas}): {ultimo_erro}"
                )
            return False

    async def enviar_ponto_async(self, linha_protocolo: str) -> bool:
        """
        Despacha o envio síncrono para uma thread separada do event loop.
        Garante que o loop de controle e o Heartbeat do CLP nunca sejam bloqueados.
        """
        import asyncio
        loop = asyncio.get_event_loop()
        try:
            return await loop.run_in_executor(None, self.enviar_ponto_sync, linha_protocolo)
        except Exception as e:
            logger.error(f"[Telemetria Grafana] Erro na execução assíncrona: {e}")
            return False


def _extrair_buffers_ativos_opc(cfg_opc: Dict[str, Any]) -> List[str]:
    """Retorna a lista ordenada de buffers ativos (entre B1, B2, B3, B4) definidos no config_opc_v4."""
    buffers_cfg = cfg_opc.get("buffers", {}) if isinstance(cfg_opc, dict) else {}
    ativos: List[str] = []
    for nome_buf in ("B1", "B2", "B3", "B4"):
        bloco = buffers_cfg.get(nome_buf)
        if not isinstance(bloco, dict):
            continue
        setores = bloco.get("setores", [])
        if any(isinstance(s, dict) and s.get("habilitado", True) for s in setores):
            ativos.append(nome_buf)
    return ativos or ["B2", "B3"]


def _criar_painel_buffer_sinoptico(
    panel_id: int,
    titulo: str,
    campo: str,
    thresholds_steps: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Cria um painel bargauge padronizado para o sinóptico horizontal do Grafana."""
    return {
        "id": panel_id,
        "type": "bargauge",
        "title": titulo,
        "datasource": {"type": "influxdb", "uid": "${DS_INFLUXDB}"},
        "gridPos": {"x": 0, "y": 3, "w": 3, "h": 4},
        "targets": [
            {
                "refId": "A",
                "datasource": {"type": "influxdb", "uid": "${DS_INFLUXDB}"},
                "rawQuery": True,
                "query": f'SELECT last("{campo}") FROM "$measurement" WHERE $timeFilter',
                "resultFormat": "time_series",
            }
        ],
        "options": {
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "orientation": "horizontal",
            "displayMode": "lcd",
            "valueMode": "color",
            "showUnfilled": True,
            "minVizWidth": 0,
            "minVizHeight": 10,
        },
        "fieldConfig": {
            "defaults": {
                "min": 0,
                "max": 100,
                "unit": "percent",
                "decimals": 0,
                "thresholds": {"mode": "absolute", "steps": thresholds_steps},
            },
            "overrides": [],
        },
    }


def _adaptar_dashboard_operacao_por_opc(dash: Dict[str, Any], cfg_opc: Dict[str, Any]) -> bool:
    """
    Adapta o dashboard de operação (sinóptico, nomes de máquinas e buffers ativos)
    de acordo com identificacao_linha e buffers do config_opc_v4.json.
    """
    import copy
    import re

    paineis = dash.get("panels")
    if not isinstance(paineis, list):
        return False

    ident = cfg_opc.get("identificacao_linha", {}) if isinstance(cfg_opc, dict) else {}
    linha = str(ident.get("linha") or "512").strip()
    nome_uip = str(ident.get("nome_montante") or f"UIP{linha}001").strip()
    nome_ech = str(ident.get("nome_principal") or f"ECH{linha}001").strip()
    nome_pz = str(ident.get("nome_jusante") or f"PZ{linha}001").strip()
    nome_pos = str(ident.get("nome_pos_jusante") or f"EPC{linha}001").strip()
    buffers_ativos = _extrair_buffers_ativos_opc(cfg_opc)

    paineis_por_id = {p.get("id"): p for p in paineis if isinstance(p, dict) and "id" in p}
    alterado = False

    # 1. Atualiza o label da linha no painel Trava/Linha (id=1)
    p_trava = paineis_por_id.get(1)
    if p_trava:
        mappings = p_trava.get("fieldConfig", {}).get("defaults", {}).get("mappings", [])
        for mp in mappings:
            opts = mp.get("options", {}) if isinstance(mp, dict) else {}
            for k in ("0", "1"):
                if k in opts and isinstance(opts[k], dict) and "text" in opts[k]:
                    novo_txt = re.sub(r"^L[A-Za-z0-9_]+\s*\|", f"L{linha} |", str(opts[k]["text"]))
                    if novo_txt != opts[k]["text"]:
                        opts[k]["text"] = novo_txt
                        alterado = True

    # 2. Monta a linha do sinóptico (y=3, h=4) apenas com os buffers ativos + máquinas
    sinoptico_ids = {10, 11, 12, 13, 14, 15, 16, 17}
    modelos_maquinas = {
        11: (f"{nome_uip} (Entrada)", "v_in_cph"),
        13: (f"{nome_ech} (Real CPH)", "v_atual_cph"),
        15: (f"{nome_pz} (Saída)", "v_out_cph"),
        17: (f"{nome_pos} (Nominal)", "v_nominal_cph"),
    }
    for mid, (mtitulo, _) in modelos_maquinas.items():
        if mid in paineis_por_id and paineis_por_id[mid].get("title") != mtitulo:
            paineis_por_id[mid]["title"] = mtitulo
            alterado = True

    steps_entrada = [
        {"color": "red", "value": None},
        {"color": "yellow", "value": 20},
        {"color": "green", "value": 32},
    ]
    steps_saida = [
        {"color": "green", "value": None},
        {"color": "yellow", "value": 60},
        {"color": "red", "value": 75},
    ]
    steps_pos = [
        {"color": "green", "value": None},
        {"color": "yellow", "value": 70},
        {"color": "red", "value": 85},
    ]
    configs_buffers = {
        "B1": (10, "B1 Pré-Entrada (🔴 <20% Falta)", "b1_pct", steps_entrada),
        "B2": (12, "B2 Entrada (🔴 <20% Falta)", "b2_pct", steps_entrada),
        "B3": (14, "B3 Saída (🔴 >=75% Acúmulo)", "b3_pct", steps_saida),
        "B4": (16, "B4 Pós-Saída (🔴 >=85% Alerta)", "b4_pct", steps_pos),
    }

    def _obter_ou_criar_buffer(nome_buf: str) -> Dict[str, Any]:
        bid, btit, bcampo, bsteps = configs_buffers[nome_buf]
        if bid in paineis_por_id:
            painel = copy.deepcopy(paineis_por_id[bid])
            painel["title"] = btit
            return painel
        return _criar_painel_buffer_sinoptico(bid, btit, bcampo, bsteps)

    sequencia: List[tuple] = []
    if "B1" in buffers_ativos:
        sequencia.append((False, _obter_ou_criar_buffer("B1")))
    if 11 in paineis_por_id:
        sequencia.append((True, copy.deepcopy(paineis_por_id[11])))
    if "B2" in buffers_ativos:
        sequencia.append((False, _obter_ou_criar_buffer("B2")))
    if 13 in paineis_por_id:
        sequencia.append((True, copy.deepcopy(paineis_por_id[13])))
    if "B3" in buffers_ativos:
        sequencia.append((False, _obter_ou_criar_buffer("B3")))
    if 15 in paineis_por_id:
        sequencia.append((True, copy.deepcopy(paineis_por_id[15])))
    if "B4" in buffers_ativos:
        sequencia.append((False, _obter_ou_criar_buffer("B4")))
    if 17 in paineis_por_id:
        sequencia.append((True, copy.deepcopy(paineis_por_id[17])))

    if sequencia:
        n = len(sequencia)
        largura_base = 24 // n
        resto = 24 % n
        larguras = [largura_base] * n
        for idx, (eh_maq, _) in enumerate(sequencia):
            if resto <= 0:
                break
            if eh_maq:
                larguras[idx] += 1
                resto -= 1
        for idx in range(n):
            if resto <= 0:
                break
            larguras[idx] += 1
            resto -= 1

        novos_sinoptico: List[Dict[str, Any]] = []
        x_atual = 0
        for (_, painel), w in zip(sequencia, larguras):
            painel["gridPos"] = {"x": x_atual, "y": 3, "w": w, "h": 4}
            x_atual += w
            novos_sinoptico.append(painel)

        antigos_sinoptico = [p for p in paineis if isinstance(p, dict) and p.get("id") in sinoptico_ids]
        if novos_sinoptico != antigos_sinoptico:
            outros = [p for p in paineis if not (isinstance(p, dict) and p.get("id") in sinoptico_ids)]
            idx_insert = next((i for i, p in enumerate(outros) if p.get("id", 0) > 17), len(outros))
            dash["panels"] = outros[:idx_insert] + novos_sinoptico + outros[idx_insert:]
            paineis = dash["panels"]
            paineis_por_id = {p.get("id"): p for p in paineis if isinstance(p, dict) and "id" in p}
            alterado = True

    # 3. Atualiza painel 21 (Dinâmica dos Pulmões) apenas com os buffers ativos
    p_pulmoes = paineis_por_id.get(21)
    if p_pulmoes and p_pulmoes.get("targets"):
        campos_sel = ", ".join(
            f'last("{b.lower()}_pct") AS "{b.lower()}_pct"' for b in buffers_ativos
        )
        nova_query = f'SELECT {campos_sel} FROM "$measurement" WHERE $timeFilter GROUP BY time($__interval) fill(previous)'
        if p_pulmoes["targets"][0].get("query") != nova_query:
            p_pulmoes["targets"][0]["query"] = nova_query
            alterado = True

    return alterado


def sincronizar_dashboards_grafana(
    base_dir: str,
    measurement_destino: str,
    measurement_medidor: Optional[str] = None,
    pasta_saida: Optional[str] = None,
    cfg_opc: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Atualiza as variáveis de measurement ('measurement' e 'measurement_medidor')
    e adapta o sinóptico/buffers do dashboard de operação nos arquivos JSON em
    <base_dir>/dashboards_grafana para refletir o perfil ativo.
    Se pasta_saida for informada, salva também cópias atualizadas em <pasta_saida>/dashboards_grafana.
    """
    import json

    med_base = str(measurement_destino or "").strip()
    if not med_base:
        return []
    med_medidor = str(measurement_medidor or "").strip() or f"{med_base}_medidor"

    if cfg_opc is None:
        caminho_opc = os.path.join(base_dir, "config_opc_v4.json")
        if os.path.exists(caminho_opc):
            try:
                with open(caminho_opc, "r", encoding="utf-8") as f_opc:
                    cfg_opc = json.load(f_opc)
            except Exception:
                cfg_opc = None

    pasta_dash = os.path.join(base_dir, "dashboards_grafana")
    if not os.path.isdir(pasta_dash):
        return []

    mapa_vars = {
        "measurement": med_base,
        "measurement_medidor": med_medidor,
    }
    pasta_dash_saida = os.path.join(pasta_saida, "dashboards_grafana") if pasta_saida else None
    if pasta_dash_saida:
        os.makedirs(pasta_dash_saida, exist_ok=True)

    atualizados: List[str] = []
    for nome_arq in sorted(os.listdir(pasta_dash)):
        if not nome_arq.endswith(".json"):
            continue
        caminho_arq = os.path.join(pasta_dash, nome_arq)
        try:
            with open(caminho_arq, "r", encoding="utf-8") as f:
                dash = json.load(f)
        except Exception as e:
            logger.warning(f"[Dashboards Grafana] Erro ao ler '{caminho_arq}': {e}")
            continue

        alterado = False
        templating = dash.get("templating", {})
        lista_vars = templating.get("list", []) if isinstance(templating, dict) else []
        for var in lista_vars:
            if not isinstance(var, dict):
                continue
            nome_var = var.get("name")
            if nome_var not in mapa_vars:
                continue
            novo_val = mapa_vars[nome_var]
            cur = var.get("current") if isinstance(var.get("current"), dict) else {}
            if var.get("query") != novo_val or cur.get("text") != novo_val or cur.get("value") != novo_val:
                var["query"] = novo_val
                var["current"] = {"text": novo_val, "value": novo_val}
                alterado = True

        if nome_arq == "dashboard_segue_v4_operacao.json" and isinstance(cfg_opc, dict):
            if _adaptar_dashboard_operacao_por_opc(dash, cfg_opc):
                alterado = True

        if alterado:
            with open(caminho_arq, "w", encoding="utf-8") as f:
                json.dump(dash, f, indent=2, ensure_ascii=False)
                f.write("\n")
            atualizados.append(nome_arq)

        if pasta_dash_saida:
            caminho_saida = os.path.join(pasta_dash_saida, nome_arq)
            with open(caminho_saida, "w", encoding="utf-8") as f:
                json.dump(dash, f, indent=2, ensure_ascii=False)
                f.write("\n")

    return atualizados

