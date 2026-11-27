#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
teste_status_lms.py - Teste de validação da nova variável de status da máquina (LMS / CLP)
e sua aplicação na auditoria de paradas evitáveis do Segue V4, incluindo buffers B1/B4 e
máquinas vizinhas (isolamento de causas externas inevitáveis).
"""

import unittest
import os
import sys
import pandas as pd
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from auditor_paradas import AuditorParadasEvitaveis


class TesteStatusMaquinaLMS(unittest.TestCase):
    def setUp(self):
        self.auditor = AuditorParadasEvitaveis(
            lim_b3=70.0,
            lim_b2=30.0,
            lim_b1=10.0,
            lim_b4=85.0,
            lim_rastejo=15050.0,
            lim_parada=1000.0,
            max_duracao_evitavel_min=15.0,
            col_v="v_atual_cph",
            col_tr="trava_entrada_int",
            col_sp="v_setpoint_cph",
            col_b1="b1_pct",
            col_b2="b2_pct",
            col_b3="b3_pct",
            col_b4="b4_pct",
            col_v_in="v_in_cph",
            col_v_out="v_out_cph",
            col_status="status_maquina_int"
        )

    def test_parada_acumulo_lms_16(self):
        """Valida se status=16 (Acúmulo) com vizinhos rodando é classificado como evitável pelo Segue."""
        # Amostras rodando normal (status 128)
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50, "b4_pct": 30, "v_out_cph": 85000})
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50, "b4_pct": 30, "v_out_cph": 85000})
        
        # Máquina trava por acúmulo (status 16, trava=1, vel=0) enquanto a jusante continua rodando
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 16, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 75, "b4_pct": 35, "v_out_cph": 85000})
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 16, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 75, "b4_pct": 35, "v_out_cph": 85000})
        
        # Máquina retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50, "b4_pct": 30, "v_out_cph": 85000})

        resumo = self.auditor.obter_resumo()
        self.assertEqual(resumo["total_eventos_evitaveis"], 1)
        self.assertGreater(resumo["gf_evitaveis_total"], 0)
        self.assertIn("ACUMULO (LMS 16 / Buffer Saída)", resumo["por_causa"])

    def test_parada_falta_lms_8(self):
        """Valida se status=8 (Falta) com vizinhos rodando é classificado como evitável pelo Segue."""
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 50, "b2_pct": 50, "b3_pct": 50, "v_in_cph": 85000})
        
        # Máquina trava por falta (status 8) enquanto montante continua mandando garrafa
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 8, "v_setpoint_cph": 90000, "b1_pct": 50, "b2_pct": 20, "b3_pct": 50, "v_in_cph": 85000})
        
        # Máquina retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 50, "b2_pct": 50, "b3_pct": 50, "v_in_cph": 85000})

        resumo = self.auditor.obter_resumo()
        self.assertEqual(resumo["total_eventos_evitaveis"], 1)
        self.assertIn("FALTA (LMS 8 / Buffer Entrada)", resumo["por_causa"])

    def test_parada_falha_mecanica_lms_1024_descartada(self):
        """Valida se status=1024 (Falha Mecânica/Elétrica) é descartado imediatamente (não evitável)."""
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50})
        
        # Máquina trava com falha própria da enchedora (status 1024)
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 1024, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50})
        
        # Máquina retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50})

        resumo = self.auditor.obter_resumo()
        self.assertEqual(resumo["total_eventos_evitaveis"], 0)
        self.assertEqual(resumo["gf_evitaveis_total"], 0.0)
        self.assertIn("FALHA_INTERNA (LMS 1024)", resumo["paradas_externas_descartadas"])

    def test_parada_externa_jusante_empacotadora_parou_b4_lotado(self):
        """
        Valida que se a Empacotadora/PZ parou (Vout=0) ou B4 lotou (>=85%),
        a parada é atribuída à máquina à frente e DESCARTADA do ganho do Segue.
        """
        # Rodando normal com B4 ativo (50%)
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b3_pct": 50, "b4_pct": 50, "v_out_cph": 85000})
        
        # Empacotadora para de vez (Vout=0) e B4 satura em 92%
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 16, "v_setpoint_cph": 90000, "b3_pct": 88, "b4_pct": 92, "v_out_cph": 0})
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 16, "v_setpoint_cph": 90000, "b3_pct": 95, "b4_pct": 95, "v_out_cph": 0})
        
        # Retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b3_pct": 50, "b4_pct": 50, "v_out_cph": 85000})

        resumo = self.auditor.obter_resumo()
        # Não pode computar como ganho evitável do Segue!
        self.assertEqual(resumo["total_eventos_evitaveis"], 0)
        self.assertEqual(resumo["gf_evitaveis_total"], 0.0)
        self.assertIn("EXTERNA_JUSANTE (Máquina da frente / B4)", resumo["paradas_externas_descartadas"])
        self.assertEqual(resumo["paradas_externas_descartadas"]["EXTERNA_JUSANTE (Máquina da frente / B4)"]["qtd"], 1)

    def test_parada_externa_montante_despaletizadora_parou_b1_seco(self):
        """
        Valida que se a Despaletizadora/Lavadora parou (Vin=0) ou B1 secou (<=10%),
        a parada é atribuída à máquina de trás e DESCARTADA do ganho do Segue.
        """
        # Rodando normal com B1 ativo (60%)
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 60, "b2_pct": 50, "v_in_cph": 85000})
        
        # Despaletizadora parou (Vin=0) e B1 secou para 5%
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 8, "v_setpoint_cph": 90000, "b1_pct": 5, "b2_pct": 10, "v_in_cph": 0})
        
        # Retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 60, "b2_pct": 50, "v_in_cph": 85000})

        resumo = self.auditor.obter_resumo()
        self.assertEqual(resumo["total_eventos_evitaveis"], 0)
        self.assertEqual(resumo["gf_evitaveis_total"], 0.0)
        self.assertIn("EXTERNA_MONTANTE (Máquina de trás / B1)", resumo["paradas_externas_descartadas"])
        self.assertEqual(resumo["paradas_externas_descartadas"]["EXTERNA_MONTANTE (Máquina de trás / B1)"]["qtd"], 1)

    def test_b1_inativo_nao_gera_falso_positivo_montante(self):
        """
        Valida que na Linha 512 (onde B1=0 sempre por não existir), o medidor detecta
        que B1 está inativo e NÃO gera falso positivo de 'EXTERNA_MONTANTE'.
        """
        # Linha 512: B1 sempre 0.0, mas enchedora rodando normal
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 0.0, "b2_pct": 50, "b3_pct": 50})
        
        # Enchedora correu demais e secou B2 (B2=15%), mas B1 continua 0.0 (inativo)
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 8, "v_setpoint_cph": 90000, "b1_pct": 0.0, "b2_pct": 15, "b3_pct": 50})
        
        # Retoma
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 128, "v_setpoint_cph": 90000, "b1_pct": 0.0, "b2_pct": 50, "b3_pct": 50})

        resumo = self.auditor.obter_resumo()
        # B1 inativo não pode bloquear a classificação de Falta Evitável do Segue!
        self.assertFalse(resumo["sensores_ativos"]["b1"])
        self.assertEqual(resumo["total_eventos_evitaveis"], 1)
        self.assertIn("FALTA (LMS 8 / Buffer Entrada)", resumo["por_causa"])

    def test_fallback_por_buffer_quando_status_zero(self):
        """Valida que quando status não está mapeado (status=0), a heurística de buffer continua funcionando."""
        self.auditor.processar_ponto({"v_atual_cph": 94500, "trava_entrada_int": 0, "status_maquina_int": 0, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 85})
        self.auditor.processar_ponto({"v_atual_cph": 0, "trava_entrada_int": 1, "status_maquina_int": 0, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 88})
        self.auditor.processar_ponto({"v_atual_cph": 90000, "trava_entrada_int": 0, "status_maquina_int": 0, "v_setpoint_cph": 90000, "b2_pct": 50, "b3_pct": 50})

        resumo = self.auditor.obter_resumo()
        self.assertEqual(resumo["total_eventos_evitaveis"], 1)
        self.assertIn("B3_LOTOU (Buffer Saída)", resumo["por_causa"])


if __name__ == "__main__":
    unittest.main()
