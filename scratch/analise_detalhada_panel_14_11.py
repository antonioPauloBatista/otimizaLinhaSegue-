import pandas as pd
import numpy as np

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]
df['Time'] = pd.to_datetime(df['Time'])
df['segue_on'] = df['segue_habilitado'].astype(str).str.lower().isin(['true', '1', '1.0', 't'])
df['trava'] = pd.to_numeric(df['trava_entrada_int'], errors='coerce')

# Analise das 118 ocorrencias de GARGALO_CRITICO_JUSANTE_ESTAGIO2
df_est2 = df[df['motivo_codigo'] == 'GARGALO_CRITICO_JUSANTE_ESTAGIO2']
print(f"Total amostras Estagio 2: {len(df_est2)}")
if len(df_est2) > 0:
    print(f"Inicio Estagio 2: {df_est2['Time'].min()} | Fim: {df_est2['Time'].max()}")
    print("Resumo Estagio 2:")
    print(df_est2[['Time', 'b2_pct', 'b3_pct', 'v_atual_cph', 'v_out_cph', 'v_setpoint_cph', 'trava_entrada_int']].head(20).to_string())

# Analise de producao:
# Quando o Segue estava ligado (08:20 a 09:50):
df_on = df[df['segue_on']].copy()
df_off = df[~df['segue_on']].copy()

print("\n--- COMPARATIVO REAL GERAL (SEGUE ON vs OFF) ---")
print(f"Segue ON: {len(df_on)} amostras ({len(df_on)*10/60:.1f} min)")
print(f"  V Real Media: {df_on['v_atual_cph'].mean():.0f} CPH")
print(f"  V Real Ativa (>15k): {df_on.loc[df_on['v_atual_cph']>15000, 'v_atual_cph'].mean():.0f} CPH")
print(f"  % Trava Fechada: {(df_on['trava'] == 1).mean()*100:.1f}%")
print(f"  % Parada (<=15k): {(df_on['v_atual_cph'] <= 15000).mean()*100:.1f}%")

print(f"\nSegue OFF: {len(df_off)} amostras ({len(df_off)*10/60:.1f} min)")
print(f"  V Real Media: {df_off['v_atual_cph'].mean():.0f} CPH")
print(f"  V Real Ativa (>15k): {df_off.loc[df_off['v_atual_cph']>15000, 'v_atual_cph'].mean():.0f} CPH")
print(f"  % Trava Fechada: {(df_off['trava'] == 1).mean()*100:.1f}%")
print(f"  % Parada (<=15k): {(df_off['v_atual_cph'] <= 15000).mean()*100:.1f}%")

# Agora hora 13 especificamente
df_13 = df[df['Time'].dt.hour == 13].copy()
print(f"\n--- HORA 13:00 as 13:59 (OPERACAO MANUAL SEM SEGUE) ---")
print(f"Amostras: {len(df_13)}")
print(f"V Real Media: {df_13['v_atual_cph'].mean():.0f} CPH")
print(f"V Setpoint V4 (Calculado em sombra): {df_13['v_setpoint_cph'].mean():.0f} CPH")
print(f"V Pasteurizador (v_out): {df_13['v_out_cph'].mean():.0f} CPH")
print(f"B3 Medio: {df_13['b3_pct'].mean():.1f}% | B3 Max: {df_13['b3_pct'].max():.1f}%")
print(f"Trava Fechada (tempo total): {(df_13['trava'] == 1).sum() * 10 / 60:.1f} minutos ({(df_13['trava'] == 1).mean()*100:.1f}%)")
print(f"Tempo em rastejo/parada (<= 15k): {(df_13['v_atual_cph'] <= 15000).sum() * 10 / 60:.1f} minutos")

# Verificando a producao integrada na hora 13
dt_h = 10.0 / 3600.0
prod_real_13 = (df_13['v_atual_cph'] * dt_h).sum()
prod_v4_sombra_13 = (df_13['v_setpoint_cph'] * dt_h).sum()
print(f"Producao Real Entregue pelo Operador: {prod_real_13:,.0f} garrafas")
print(f"Producao que o Setpoint V4 pretendia: {prod_v4_sombra_13:,.0f} garrafas")
print(f"Delta: {prod_v4_sombra_13 - prod_real_13:+,.0f} garrafas")

# Analise por blocos na hora 13:
# O que aconteceu minuto a minuto na hora 13?
df_13['minuto'] = df_13['Time'].dt.minute // 10 * 10
res_13_bloco = df_13.groupby('minuto').agg(
    v_real=('v_atual_cph', 'mean'),
    v_sp=('v_setpoint_cph', 'mean'),
    v_out=('v_out_cph', 'mean'),
    b3=('b3_pct', 'mean'),
    trava_pct=('trava', lambda x: (x == 1).mean() * 100),
    motivos=('motivo_codigo', lambda x: x.value_counts().index[0] if len(x) > 0 else '')
)
print("\nHora 13 a cada 10 minutos:")
print(res_13_bloco.to_string())
