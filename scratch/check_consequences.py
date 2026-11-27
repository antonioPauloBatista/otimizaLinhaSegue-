import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])
df['dt_s'] = df['Time'].diff().dt.total_seconds().fillna(10.0)

# Operator forcing speed when buffers are stressed
forced_dry_b2 = (df['velocidade_real_cph'] >= 75000) & (df['b2_pct'] < 25.0)
forced_full_b3 = (df['velocidade_real_cph'] >= 75000) & (df['b3_pct'] > 70.0)

print("=== OPERAÇÃO FORÇADA EM CONDIÇÕES CRÍTICAS DE BUFFER ===")
print(f"Forçando >= 75k CPH com B2 crítico (< 25%): {forced_dry_b2.sum()} amostras ({forced_dry_b2.sum()*10/60:.1f} minutos)")
print(f"  Velocidade média nessas amostras: {df.loc[forced_dry_b2, 'velocidade_real_cph'].mean():.1f} CPH")
print(f"  V4 setpoint médio nessas amostras: {df.loc[forced_dry_b2, 'velocidade_v4_cph'].mean():.1f} CPH (modulando preventivamente!)")

print(f"\nForçando >= 75k CPH com B3 crítico (> 70%): {forced_full_b3.sum()} amostras ({forced_full_b3.sum()*10/60:.1f} minutos)")
print(f"  Velocidade média nessas amostras: {df.loc[forced_full_b3, 'velocidade_real_cph'].mean():.1f} CPH")
print(f"  V4 setpoint médio nessas amostras: {df.loc[forced_full_b3, 'velocidade_v4_cph'].mean():.1f} CPH (modulando preventivamente!)")

# Look at what happened 1 to 5 samples (10 to 50 seconds) AFTER these forced conditions
# Does it lead to parada or rastejo?
consequences = []
for idx in df[forced_dry_b2].index:
    # check within next 6 samples (60s)
    future = df.iloc[idx+1:min(len(df), idx+7)]
    has_stop = (future['velocidade_real_cph'] <= 1000).any()
    has_rastejo = ((future['velocidade_real_cph'] > 1000) & (future['velocidade_real_cph'] < 20000)).any()
    consequences.append({'idx': idx, 'stop': has_stop, 'rastejo': has_rastejo})

df_cons_b2 = pd.DataFrame(consequences)
print(f"Após forçar com B2 seco: {df_cons_b2['stop'].mean()*100:.1f}% levaram a parada em até 60s; {(df_cons_b2['stop'] | df_cons_b2['rastejo']).mean()*100:.1f}% levaram a parada/rastejo.")

consequences_b3 = []
for idx in df[forced_full_b3].index:
    future = df.iloc[idx+1:min(len(df), idx+7)]
    has_stop = (future['velocidade_real_cph'] <= 1000).any()
    has_rastejo = ((future['velocidade_real_cph'] > 1000) & (future['velocidade_real_cph'] < 20000)).any()
    consequences_b3.append({'idx': idx, 'stop': has_stop, 'rastejo': has_rastejo})

df_cons_b3 = pd.DataFrame(consequences_b3)
print(f"Após forçar com B3 cheio: {df_cons_b3['stop'].mean()*100:.1f}% levaram a parada em até 60s; {(df_cons_b3['stop'] | df_cons_b3['rastejo']).mean()*100:.1f}% levaram a parada/rastejo.")

