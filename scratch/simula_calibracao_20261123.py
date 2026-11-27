import sys
sys.path.append('Controle_Velocidade_4')
import pandas as pd
import numpy as np
from funcao_controle_v4 import ControladorVelocidadeV4

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])

ctrl_calibrado = ControladorVelocidadeV4()

# Reset initial filter states
ctrl_calibrado.b2_f = float(df['b2_pct'].iloc[0])
ctrl_calibrado.b3_f = float(df['b3_pct'].iloc[0])
ctrl_calibrado.b4_f = float(df['b4_pct'].iloc[0])
ctrl_calibrado.v_atual = 92000.0

v_simulada = []
motivo_ids = []

for idx, row in df.iterrows():
    v_sug, m_id = ctrl_calibrado.calcular_velocidade(
        b1=row['b1_pct'],
        b2=row['b2_pct'],
        b3=row['b3_pct'],
        b4=row['b4_pct'],
        v_in=row['v_in_cph'],
        v_out=row['v_out_cph'],
        delta_t_s=10.0,
        retornar_motivo=True
    )
    v_simulada.append(v_sug)
    motivo_ids.append(m_id)

df['v_v4_calibrado_92k'] = v_simulada
df['motivo_id_calibrado'] = motivo_ids

motivo_map = {int(k): v['codigo'] for k, v in ctrl_calibrado.mapa_motivos.items()}
df['motivo_calibrado'] = df['motivo_id_calibrado'].map(motivo_map)

print("=== COMPARAÇÃO DE VELOCIDADES (TODO O DATASET) ===")
print("Real Mean:", df['velocidade_real_cph'].mean())
print("V4 Live (90k/0.85) Mean:", df['velocidade_v4_cph'].mean())
print("V4 Calibrado (92k/0.90) Mean:", df['v_v4_calibrado_92k'].mean())

print("\n=== COMPARAÇÃO EM CRUZEIRO (V_Real >= 75k CPH, 6976 amostras) ===")
cruzeiro = df['velocidade_real_cph'] >= 75000
df_cruz = df[cruzeiro]
prod_real = (df_cruz['velocidade_real_cph'] * 10 / 3600).sum()
prod_v4_live = (df_cruz['velocidade_v4_cph'] * 10 / 3600).sum()
prod_v4_calib = (df_cruz['v_v4_calibrado_92k'] * 10 / 3600).sum()

print(f"Amostras em Cruzeiro: {len(df_cruz)} ({len(df_cruz)*10/3600:.2f} h)")
print(f"Real Média: {df_cruz['velocidade_real_cph'].mean():.1f} CPH | Prod Real: {prod_real:,.0f} gf")
print(f"V4 Live (90k) Média: {df_cruz['velocidade_v4_cph'].mean():.1f} CPH | Prod V4 Live: {prod_v4_live:,.0f} gf | Saldo vs Real: {prod_v4_live - prod_real:,.0f} gf")
print(f"V4 Calibrado (92k) Média: {df_cruz['v_v4_calibrado_92k'].mean():.1f} CPH | Prod V4 Calibrado: {prod_v4_calib:,.0f} gf | Saldo vs Real: {prod_v4_calib - prod_real:,.0f} gf")

print("\nMotivos do V4 Calibrado em Cruzeiro:")
print(df_cruz['motivo_calibrado'].value_counts())

print("\n=== COMPARAÇÃO NO TEMPO ATIVO (V_Real > 1.000 CPH, 13.998 amostras) ===")
ativo = df['velocidade_real_cph'] > 1000
df_ativo = df[ativo]
prod_real_at = (df_ativo['velocidade_real_cph'] * 10 / 3600).sum()
prod_v4_live_at = (df_ativo['velocidade_v4_cph'] * 10 / 3600).sum()
prod_v4_calib_at = (df_ativo['v_v4_calibrado_92k'] * 10 / 3600).sum()

print(f"Amostras Ativas: {len(df_ativo)} ({len(df_ativo)*10/3600:.2f} h)")
print(f"Real Média: {df_ativo['velocidade_real_cph'].mean():.1f} CPH | Prod Real: {prod_real_at:,.0f} gf")
print(f"V4 Live (90k) Média: {df_ativo['velocidade_v4_cph'].mean():.1f} CPH | Prod V4 Live: {prod_v4_live_at:,.0f} gf | Saldo: {prod_v4_live_at - prod_real_at:,.0f} gf")
print(f"V4 Calibrado (92k) Média: {df_ativo['v_v4_calibrado_92k'].mean():.1f} CPH | Prod V4 Calibrado: {prod_v4_calib_at:,.0f} gf | Saldo: {prod_v4_calib_at - prod_real_at:,.0f} gf")
