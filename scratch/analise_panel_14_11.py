import pandas as pd
import numpy as np

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)

# Limpa BOM se houver
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]

print(f"Total de linhas: {len(df)}")
df['Time'] = pd.to_datetime(df['Time'])
print(f"Inicio: {df['Time'].min()} | Fim: {df['Time'].max()} | Duracao: {df['Time'].max() - df['Time'].min()}")

# Checa colunas relevantes
print("\nColunas no dataset:")
print(df.columns.tolist())

# Valores unicos de segue_habilitado
print("\nsegue_habilitado value counts:")
print(df['segue_habilitado'].value_counts(dropna=False))

# Converte segue_habilitado para bool
df['segue_on'] = df['segue_habilitado'].astype(str).str.lower().isin(['true', '1', '1.0', 't'])

# Trava entrada
df['trava'] = pd.to_numeric(df['trava_entrada_int'], errors='coerce')
print("\nTrava entrada value counts:")
print(df['trava'].value_counts(dropna=False))

# Motivos
if 'motivo_codigo' in df.columns:
    print("\nMotivos de modulacao (top 10):")
    print(df['motivo_codigo'].value_counts().head(10))

# Periodos Segue ON vs OFF
print("\nPeriodos Segue ON:")
df['mudanca_segue'] = df['segue_on'] != df['segue_on'].shift(1)
blocos = df[df['mudanca_segue']].copy()
for idx, row in blocos.iterrows():
    print(f"  {row['Time']} -> segue_on = {row['segue_on']}")

# Vamos analisar por horas
df['hora'] = df['Time'].dt.hour
resumo_hora = df.groupby('hora').agg(
    n=('Time', 'count'),
    pct_segue_on=('segue_on', lambda x: (x == True).mean() * 100),
    v_real_media=('v_atual_cph', 'mean'),
    v_real_rodando=('v_atual_cph', lambda x: x[x > 15000].mean()),
    v_setpoint_media=('v_setpoint_cph', 'mean'),
    pct_trava_fechada=('trava', lambda x: (x == 1).mean() * 100),
    pct_parada=('v_atual_cph', lambda x: (x <= 15000).mean() * 100),
    b3_medio=('b3_pct', 'mean'),
    v_out_medio=('v_out_cph', 'mean')
)
print("\nResumo por Hora:")
print(resumo_hora.to_string())
