#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Testes Unitários do MedidorGanhoContinuoV4 e Paridade com Dashboard Grafana
"""

import json
import os
import re
import sys
import tempfile
import unittest

DIR_ATUAL = os.path.dirname(os.path.abspath(__file__))
if DIR_ATUAL not in sys.path:
    sys.path.insert(0, DIR_ATUAL)

from medidor_ganho_continuo_v4 import MedidorGanhoContinuoV4


class TestMedidorGanhoContinuoV4(unittest.TestCase):

    def test_sprint_vs_nominal_imune_a_velocidade_projeto(self):
        """Com SEGUE.Velocidade_Projeto em 94.500, Sprint real acima de 90k segue positivo."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        for _ in range(36):  # 360 s = 0.1 h
            pac = med.atualizar_e_verificar_emissao(
                v_atual=94501.0,
                v_setpoint=94501.0,
                v_sem_controle=94500.0,
                segue_habilitado=True,
                trava_entrada=False,
                b1=0.0, b2=60.0, b3=15.0, b4=50.0,
                v_in=100000.0, v_out=94500.0,
                status_maquina_codigo=128,
                dt_s=10.0,
            )
        self.assertIsNotNone(pac)
        f = pac["fields"]
        self.assertAlmostEqual(f["horas_ativas_trava_aberta"], 0.1, places=3)
        self.assertAlmostEqual(f["ganho_sprint_gf"], 450.1, places=1)
        self.assertAlmostEqual(f["saldo_ritmo_vs_nominal_gf"], 450.1, places=1)
        self.assertEqual(f["minutos_em_sprint"], 6.0)

    def test_parada_evitavel_inclui_rampa_e_descarta_externa(self):
        """Parada B2 evitável inclui perda na rampa até >=85% nominal; LMS 1024 é descartado."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        # 1) Ciclo normal pré-parada
        med.atualizar_e_verificar_emissao(
            v_atual=90000.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=24.0, b3=20.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        # 2) Bloqueio LMS 8 por 20s com v_atual=0
        for _ in range(2):
            med.atualizar_e_verificar_emissao(
                v_atual=0.0, v_setpoint=76500.0, v_sem_controle=90000.0,
                segue_habilitado=True, trava_entrada=True,
                b1=0.0, b2=5.0, b3=15.0, b4=50.0,
                v_in=100000.0, v_out=90000.0, status_maquina_codigo=8, dt_s=10.0,
            )
        # 3) Rampa de retorno: 10s a 45.000 (<85% de 90k = 76.500), depois 10s a 85.000
        med.atualizar_e_verificar_emissao(
            v_atual=45000.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=30.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        pac = med.atualizar_e_verificar_emissao(
            v_atual=85000.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=40.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        self.assertIsNotNone(pac)
        f = pac["fields"]
        self.assertEqual(f["eventos_evitaveis"], 1)
        # 20s a 0 CPH = 500 gf + 10s a 45.000 CPH = 125 gf -> 625 gf total
        self.assertAlmostEqual(f["gf_evitaveis_recuperaveis"], 625.0, places=1)
        self.assertEqual(f["eventos_descartados_externos"], 0)

        # 4) Falha mecânica LMS 1024 deve ser descartada
        med.atualizar_e_verificar_emissao(
            v_atual=0.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=True,
            b1=0.0, b2=50.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=1024, dt_s=10.0,
        )
        pac2 = med.atualizar_e_verificar_emissao(
            v_atual=90000.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=50.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        self.assertIsNotNone(pac2)
        self.assertEqual(pac2["fields"]["eventos_evitaveis"], 1)
        self.assertEqual(pac2["fields"]["eventos_descartados_externos"], 1)

    def test_defesas_zona_critica_b2_e_b3(self):
        """Contabiliza parada evitada e garrafas salvas ao sair de zona de parada sem travar."""
        med = MedidorGanhoContinuoV4(
            b2_lim=25.0, b3_lim=85.0, vel_nom=90000.0,
            taxa_risco_zona_parada=0.12, custo_medio_parada_gf=1500.0,
        )
        # Entrada em zona de parada B2 <= 25% recuperada sem trava (180 gf salvas = 1 * 0.12 * 1500)
        for b2_val in (22.0, 18.0, 28.0):
            pac = med.atualizar_e_verificar_emissao(
                v_atual=94500.0 if b2_val > 25 else 76500.0,
                v_setpoint=76500.0, v_sem_controle=90000.0,
                segue_habilitado=True, trava_entrada=False,
                b1=0.0, b2=b2_val, b3=20.0, b4=50.0,
                v_in=110000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
            )
        self.assertEqual(pac["fields"]["defesas_sucesso_total"], 1)
        self.assertEqual(pac["fields"]["incursoes_criticas_total"], 1)
        self.assertEqual(pac["fields"]["taxa_sobrevivencia_critica_pct"], 100.0)
        self.assertAlmostEqual(pac["fields"]["gf_ganhas_paradas_evitadas"], 180.0, places=1)
        self.assertAlmostEqual(
            pac["fields"]["ganho_total_garrafas_gf"],
            pac["fields"]["saldo_ritmo_vs_nominal_gf"] + 180.0,
            places=1,
        )

        # Entrada em zona de parada B3 >= 85% que falhou (trava fechada)
        for b3_val, trava, st in ((86.0, False, 128), (90.0, True, 16), (70.0, False, 128)):
            pac = med.atualizar_e_verificar_emissao(
                v_atual=90000.0 if not trava else 15000.0,
                v_setpoint=76500.0, v_sem_controle=90000.0,
                segue_habilitado=True, trava_entrada=trava,
                b1=0.0, b2=50.0, b3=b3_val, b4=50.0,
                v_in=100000.0, v_out=90000.0, status_maquina_codigo=st, dt_s=10.0,
            )
        self.assertEqual(pac["fields"]["defesas_sucesso_total"], 1)
        self.assertEqual(pac["fields"]["incursoes_criticas_total"], 2)
        self.assertEqual(pac["fields"]["taxa_sobrevivencia_critica_pct"], 50.0)

    def test_modo_sombra_oportunidade_sprint(self):
        """Em MODO_SOMBRA, registra oportunidade de Sprint não aproveitada abaixo do setpoint V4."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        for _ in range(18):  # 180s = 0.05h
            pac = med.atualizar_e_verificar_emissao(
                v_atual=90000.0, v_setpoint=94501.0, v_sem_controle=90000.0,
                segue_habilitado=False, trava_entrada=False,
                b1=0.0, b2=60.0, b3=15.0, b4=50.0,
                v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
            )
        self.assertEqual(pac["tags"]["modo_medicao"], "MODO_SOMBRA")
        self.assertAlmostEqual(pac["fields"]["ganho_sprint_gf"], 225.05, places=1)
        self.assertAlmostEqual(pac["fields"]["saldo_ritmo_vs_nominal_gf"], -225.05, places=1)
        self.assertAlmostEqual(pac["fields"]["ganho_total_garrafas_gf"], -225.05, places=1)

    def test_paridade_estrita_campos_dashboard_grafana(self):
        """Todos os campos emitidos pelo medidor existem no dashboard Grafana e vice-versa."""
        med = MedidorGanhoContinuoV4(vel_nom=90000.0)
        pac = med.atualizar_e_verificar_emissao(
            v_atual=94501.0, v_setpoint=94501.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=60.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        campos_medidor = set(pac["fields"].keys())

        dash_path = os.path.join(DIR_ATUAL, "dashboards_grafana", "dashboard_segue_v4_ganho_medidor.json")
        with open(dash_path, "r", encoding="utf-8") as f:
            dash = json.load(f)

        campos_grafana = set()
        for panel in dash.get("panels", []):
            for tgt in panel.get("targets", []):
                q = tgt.get("query", "")
                campos_grafana.update(re.findall(r'last\("([a-zA-Z0-9_]+)"\)', q))

        # Campos de razão horária são mantidos no medidor para consulta direta,
        # enquanto o dashboard calcula a razão ponderada exata sobre $timeFilter.
        campos_derivados_no_painel = {"taxa_sobrevivencia_critica_pct", "paradas_evitaveis_por_hora"}
        self.assertEqual(
            campos_medidor - campos_derivados_no_painel,
            campos_grafana,
            "Campos emitidos pelo medidor devem bater com o dashboard Grafana!",
        )

    def test_persistencia_estado_ignora_chaves_legadas(self):
        """Carregamento tolera estado legado sem hora_bucket e inicia balde horário limpo."""
        with tempfile.TemporaryDirectory() as tmpdir:
            arq = os.path.join(tmpdir, "estado_medidor_v4.json")
            with open(arq, "w", encoding="utf-8") as f:
                json.dump({"ganho_regime_estavel_gf": 999.0, "horas_on": 50.0, "total_emissoes": 30}, f)
            med = MedidorGanhoContinuoV4(vel_nom=90000.0, arquivo_estado=arq)
            pac = med.atualizar_e_verificar_emissao(
                v_atual=94501.0, v_setpoint=94501.0, v_sem_controle=90000.0,
                segue_habilitado=True, trava_entrada=False,
                b1=0.0, b2=60.0, b3=15.0, b4=50.0,
                v_in=100000.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
            )
            self.assertIsNotNone(pac)
            self.assertAlmostEqual(pac["fields"]["horas_ativas_trava_aberta"], 10.0 / 3600.0, places=4)
            with open(arq, "r", encoding="utf-8") as f:
                salvo = json.load(f)
            self.assertNotIn("ganho_regime_estavel_gf", salvo)
            self.assertIn("hora_bucket", salvo)
            self.assertIn("defesas_sucesso_b2", salvo)

    def test_reset_horario_com_flush_e_preservacao_de_estado(self):
        """Na virada da hora cheia, faz flush com timestamp HH:59:59, zera acumuladores e preserva parada aberta."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        hora_base = 472222
        ts_h1 = hora_base * 3600 + 3500  # 58m20s dentro da hora_base

        # 360s (0.1h) de sprint em 94.501 CPH na hora_base
        for i in range(6):
            med.atualizar_e_verificar_emissao(
                v_atual=94501.0, v_setpoint=94501.0, v_sem_controle=90000.0,
                segue_habilitado=True, trava_entrada=False,
                b1=0.0, b2=24.0, b3=15.0, b4=50.0,
                v_in=100000.0, v_out=90000.0, status_maquina_codigo=128,
                dt_s=10.0, timestamp_s=ts_h1 + i * 10,
            )

        # Inicia uma parada B2 nos últimos 10s da hora_base (ainda em andamento ao virar a hora)
        med.atualizar_e_verificar_emissao(
            v_atual=0.0, v_setpoint=76500.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=True,
            b1=0.0, b2=5.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=8,
            dt_s=10.0, timestamp_s=ts_h1 + 60,
        )

        # Vira para a hora seguinte (hora_base + 1) e retoma operação normal
        ts_h2 = (hora_base + 1) * 3600 + 5
        pac_h2 = med.atualizar_e_verificar_emissao(
            v_atual=90000.0, v_setpoint=90000.0, v_sem_controle=90000.0,
            segue_habilitado=True, trava_entrada=False,
            b1=0.0, b2=40.0, b3=15.0, b4=50.0,
            v_in=100000.0, v_out=90000.0, status_maquina_codigo=128,
            dt_s=10.0, timestamp_s=ts_h2,
        )

        fechamentos = med.consumir_fechamentos_pendentes()
        self.assertEqual(len(fechamentos), 1)
        fech = fechamentos[0]
        self.assertEqual(fech["timestamp_s"], (hora_base + 1) * 3600 - 1)
        self.assertAlmostEqual(fech["fields"]["ganho_sprint_gf"], 75.02, places=1)
        self.assertEqual(fech["fields"]["eventos_evitaveis"], 1)

        # Na nova hora, sprint foi zerado e a parada que cruzou a virada foi finalizada aqui
        self.assertIsNotNone(pac_h2)
        self.assertEqual(pac_h2["fields"]["ganho_sprint_gf"], 0.0)
        self.assertEqual(pac_h2["fields"]["eventos_evitaveis"], 1)
        self.assertAlmostEqual(pac_h2["fields"]["horas_ativas_trava_aberta"], 10.0 / 3600.0, places=4)

    def test_modo_sombra_colapso_1024_em_buffer_critico_e_contabilizado_como_perda(self):
        """Em MODO_SOMBRA, falha 1024 após esvaziar B2 (sem bloqueio externo) contabiliza perda evitável."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        # Máquina ignora redução do V4 e segue a 94.501 com B2 crítico
        med.atualizar_e_verificar_emissao(
            v_atual=94501.0, v_setpoint=85000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=16.7, b3=15.0, b4=20.0,
            v_in=113684.0, v_out=94500.0, status_maquina_codigo=128, dt_s=10.0,
        )
        # Colapso para 15.027 CPH (LMS 1024) com B2 em 7.14% e v_out depois caindo por falta de alimentação
        for v_out_val in (94500.0, 47250.0, 0.0):
            med.atualizar_e_verificar_emissao(
                v_atual=15027.0, v_setpoint=76500.0, v_sem_controle=94500.0,
                segue_habilitado=False, trava_entrada=False,
                b1=0.0, b2=7.14, b3=10.0, b4=30.0,
                v_in=113684.0, v_out=v_out_val, status_maquina_codigo=1024, dt_s=10.0,
            )
        # Retomada
        pac = med.atualizar_e_verificar_emissao(
            v_atual=90000.0, v_setpoint=90000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=45.0, b3=10.0, b4=35.0,
            v_in=113684.0, v_out=90000.0, status_maquina_codigo=128, dt_s=10.0,
        )
        self.assertIsNotNone(pac)
        f = pac["fields"]
        self.assertEqual(pac["tags"]["modo_medicao"], "MODO_SOMBRA")
        self.assertEqual(f["eventos_evitaveis"], 1)
        self.assertEqual(f["eventos_descartados_externos"], 0)
        # 30s a 15.027 CPH vs 90.000 CPH = (90000 - 15027) * (30/3600) = 624.775 gf
        self.assertAlmostEqual(f["gf_evitaveis_recuperaveis"], 624.78, places=1)
        self.assertLess(f["ganho_total_garrafas_gf"], -620.0)

    def test_zona_critica_falha_1024_ao_sair_da_zona_contabiliza_incursao_como_falha(self):
        """Se falhou dentro de B2/B3 e no ciclo seguinte saiu da zona com LMS 1024, conta falha na zona."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0)
        # Aquecimento normal
        med.atualizar_e_verificar_emissao(
            v_atual=94501.0, v_setpoint=94501.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=45.0, b3=15.0, b4=40.0,
            v_in=115000.0, v_out=94500.0, status_maquina_codigo=128, dt_s=10.0,
        )
        # Entra em B2 crítico e desarma (trava=True, LMS 1024)
        med.atualizar_e_verificar_emissao(
            v_atual=15027.0, v_setpoint=85000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=True,
            b1=0.0, b2=16.7, b3=15.0, b4=40.0,
            v_in=115000.0, v_out=94500.0, status_maquina_codigo=1024, dt_s=10.0,
        )
        # No ciclo seguinte B2 já sobe >25% ainda com LMS 1024 ativo — deve encerrar e emitir a falha na zona
        pac = med.atualizar_e_verificar_emissao(
            v_atual=34000.0, v_setpoint=90000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=True,
            b1=0.0, b2=34.6, b3=15.0, b4=40.0,
            v_in=115000.0, v_out=94500.0, status_maquina_codigo=1024, dt_s=10.0,
        )
        self.assertIsNotNone(pac)
        f = pac["fields"]
        self.assertEqual(f["incursoes_criticas_total"], 1)
        self.assertEqual(f["defesas_sucesso_total"], 0)
        self.assertEqual(f["taxa_sobrevivencia_critica_pct"], 0.0)

    def test_zona_critica_b3_ignora_vout_zero_pontual_quando_b4_saudavel(self):
        """Com B4 ativo e <85%, v_out=0 pré-entrada não mascara incursão nem parada em B3."""
        med = MedidorGanhoContinuoV4(b2_lim=25.0, b3_lim=87.04, vel_nom=90000.0, lim_b4=85.0)
        # B4 ativo (50% < 85%) com v_out=0 pontual antes de B3 cruzar 87.04%
        med.atualizar_e_verificar_emissao(
            v_atual=94501.0, v_setpoint=90000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=45.0, b3=84.3, b4=50.0,
            v_in=100000.0, v_out=94500.0, status_maquina_codigo=128, dt_s=10.0,
        )
        med.atualizar_e_verificar_emissao(
            v_atual=94501.0, v_setpoint=90000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=45.0, b3=84.3, b4=50.0,
            v_in=100000.0, v_out=0.0, status_maquina_codigo=128, dt_s=10.0,
        )
        # B3 estoura e fecha trava (LMS 16) com saída rodando e B4 saudável
        med.atualizar_e_verificar_emissao(
            v_atual=17000.0, v_setpoint=82000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=True,
            b1=0.0, b2=50.0, b3=100.0, b4=55.0,
            v_in=100000.0, v_out=94500.0, status_maquina_codigo=16, dt_s=10.0,
        )
        pac = med.atualizar_e_verificar_emissao(
            v_atual=90000.0, v_setpoint=90000.0, v_sem_controle=94500.0,
            segue_habilitado=False, trava_entrada=False,
            b1=0.0, b2=55.0, b3=66.0, b4=50.0,
            v_in=100000.0, v_out=94500.0, status_maquina_codigo=128, dt_s=10.0,
        )
        self.assertIsNotNone(pac)
        f = pac["fields"]
        self.assertEqual(f["incursoes_criticas_total"], 1)
        self.assertEqual(f["defesas_sucesso_total"], 0)
        self.assertEqual(f["taxa_sobrevivencia_critica_pct"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
