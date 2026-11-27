import pandas as pd
import numpy as np

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]
df['Time'] = pd.to_datetime(df['Time'])

# Divide em antes das 11:00 e depois das 11:00
df_pre11 = df[df['Time'] < '2026-11-25 11:00:00'].copy()
df_pos11 = df[df['Time'] >= '2026-11-25 11:00:00'].copy()

print(f"Pre-11h: {len(df_pre11)} linhas ({df_pre11['Time'].min()} ate {df_pre11['Time'].max()})")
print(f"Pos-11h: {len(df_pos11)} linhas ({df_pos11['Time'].min()} ate {df_pos11['Time'].max()})")

print("\n--- MOTIVOS PRE-11h ---")
print(df_pre11['motivo_codigo'].value_counts())

print("\n--- MOTIVOS POS-11h ---")
print(df_pos11['motivo_codigo'].value_counts())

print("\n--- MINIMO E MAXIMO DE V_SETPOINT_CPH ---")
print(f"Pre-11h: min={df_pre11['v_setpoint_cph'].min():.0f}, max={df_pre11['v_setpoint_cph'].max():.0f}")
print(f"Pos-11h: min={df_pos11['v_setpoint_cph'].min():.0f}, max={df_pos11['v_setpoint_cph'].max():.0f}")

# Checar valores de setpoint abaixo de 81000 pos-11h
abaixo_81k = df_pos11[df_pos11['v_setpoint_cph'] < 80990]
print(f"\nAmostras pos-11h com v_setpoint < 81000 CPH: {len(abaixo_81k)}")
if len(abaixo_81k) > 0:
    print(abaixo_81k[['Time', 'b2_pct', 'b3_pct', 'v_atual_cph', 'v_out_cph', 'v_setpoint_cph', 'trava_entrada_int', 'motivo_codigo']].head(15).to_string())

# Analise da hora 11 e 12
df_11 = df[df['Time'].dt.hour == 11]
df_12 = df[df['Time'].dt.hour == 12]

print("\n--- HORA 11 ---")
print(f"V Real Media: {df_11['v_atual_cph'].mean():.0f} CPH")
print(f"V Setpoint Media: {df_11['v_setpoint_cph'].mean():.0f} CPH")
print(f"Trava Fechada: {(df_11['trava_entrada_int'] == 1).mean()*100:.1f}%")
print(df_11['motivo_codigo'].value_counts())

print("\n--- HORA 12 ---")
print(f"V Real Media: {df_12['v_atual_cph'].mean():.0f} CPH")
print(f"V Setpoint Media: {df_12['v_setpoint_cph'].mean():.0f} CPH")
print(f"Trava Fechada: {(df_12['trava_entrada_int'] == 1).mean()*100:.1f}%")
print(df_12['motivo_codigo'].value_counts())
