import pandas as pd
import numpy as np
import json

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)

print(f"Total rows: {len(df)}")
df['Time'] = pd.to_datetime(df['Time'])
df = df.sort_values('Time').reset_index(drop=True)

start_time = df['Time'].iloc[0]
end_time = df['Time'].iloc[-1]
total_duration_hours = (end_time - start_time).total_seconds() / 3600.0

print(f"Time range: {start_time} to {end_time} ({total_duration_hours:.2f} hours)")

# Check nominal speed in dataset
print("v_nominal_cph unique:", df['v_nominal_cph'].unique())
print("v_setpoint_cph describe:\n", df['v_setpoint_cph'].describe())
print("velocidade_v4_cph describe:\n", df['velocidade_v4_cph'].describe())
print("velocidade_real_cph describe:\n", df['velocidade_real_cph'].describe())

# Trava values
print("trava_entrada counts:\n", df['trava_entrada'].value_counts(dropna=False))
print("trava_entrada_1 counts:\n", df['trava_entrada_1'].value_counts(dropna=False))
print("trava_entrada_int counts:\n", df['trava_entrada_int'].value_counts(dropna=False))

# Modulacao status
print("status_modulacao:\n", df['status_modulacao'].value_counts(dropna=False))
print("motivo_codigo:\n", df['motivo_codigo'].value_counts(dropna=False))
print("maquina_causadora:\n", df['maquina_causadora'].value_counts(dropna=False))

# Operational status
print("status_operacional:\n", df['status_operacional'].value_counts(dropna=False))
print("status_maquina:\n", df['status_maquina'].value_counts(dropna=False))
print("maquina_ligada:\n", df['maquina_ligada'].value_counts(dropna=False))
print("modo_sombra:\n", df['modo_sombra'].value_counts(dropna=False))
print("segue_habilitado:\n", df['segue_habilitado'].value_counts(dropna=False))

# Real speed categories
# Parada: v_real <= 1000
# Rastejo: 1000 < v_real < 20000
# Baixa: 20000 <= v_real < 75000
# Cruzeiro: v_real >= 75000
parada = df['velocidade_real_cph'] <= 1000
rastejo = (df['velocidade_real_cph'] > 1000) & (df['velocidade_real_cph'] < 20000)
baixa = (df['velocidade_real_cph'] >= 20000) & (df['velocidade_real_cph'] < 75000)
cruzeiro = df['velocidade_real_cph'] >= 75000

print(f"Parada (<= 1k): {parada.sum()} ({parada.mean()*100:.1f}%) - {parada.sum()*10/60:.1f} min")
print(f"Rastejo (1k - 20k): {rastejo.sum()} ({rastejo.mean()*100:.1f}%) - {rastejo.sum()*10/60:.1f} min")
print(f"Baixa modulação manual (20k - 75k): {baixa.sum()} ({baixa.mean()*100:.1f}%) - {baixa.sum()*10/60:.1f} min")
print(f"Cruzeiro (>= 75k): {cruzeiro.sum()} ({cruzeiro.mean()*100:.1f}%) - {cruzeiro.sum()*10/60:.1f} min")

# Production calculation: dt between rows
df['dt_s'] = df['Time'].diff().dt.total_seconds().fillna(10.0)
# Cap dt_s to reasonable values (e.g. median if outliers)
print("dt_s describe:\n", df['dt_s'].describe())

df['prod_real_gf'] = df['velocidade_real_cph'] * (df['dt_s'] / 3600.0)
df['prod_v4_gf'] = df['velocidade_v4_cph'] * (df['dt_s'] / 3600.0)

print(f"Total Real Bottles produced: {df['prod_real_gf'].sum():,.0f}")
print(f"Total V4 Bottles projected (raw): {df['prod_v4_gf'].sum():,.0f}")

# Active production (when machine is running > 1000 CPH)
df_active = df[df['velocidade_real_cph'] > 1000].copy()
print(f"Active Real Bottles: {df_active['prod_real_gf'].sum():,.0f}")
print(f"Active Real Mean Speed: {df_active['velocidade_real_cph'].mean():.1f} CPH")
print(f"Active V4 Mean Speed: {df_active['velocidade_v4_cph'].mean():.1f} CPH")
print(f"Active V4 Bottles: {df_active['prod_v4_gf'].sum():,.0f}")

# Cruzeiro active (when v_real >= 75000)
df_cruzeiro = df[cruzeiro].copy()
print(f"Cruzeiro Real Mean: {df_cruzeiro['velocidade_real_cph'].mean():.1f} CPH")
print(f"Cruzeiro V4 Mean: {df_cruzeiro['velocidade_v4_cph'].mean():.1f} CPH")
print(f"Cruzeiro Real Bottles: {df_cruzeiro['prod_real_gf'].sum():,.0f}")
print(f"Cruzeiro V4 Bottles: {df_cruzeiro['prod_v4_gf'].sum():,.0f}")
print(f"Cruzeiro Diff (V4 - Real): {df_cruzeiro['prod_v4_gf'].sum() - df_cruzeiro['prod_real_gf'].sum():,.0f} gf")

