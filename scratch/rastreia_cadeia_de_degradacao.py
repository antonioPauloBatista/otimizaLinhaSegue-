import sys
sys.path.append('.')
import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])

# Look at how many times the machine went into rastejo (15k CPH) or stop (0 CPH)
# And look at the condition when it fell below 75k CPH!
from scratch.check_drop_causes import df_exits

print("=== CADEIA DE EVENTOS: O QUE DERRUBOU A MÁQUINA DE CRUZEIRO? ===")
print("Total de saídas de cruzeiro:", len(df_exits))
print(df_exits['cause'].value_counts())

# Now let's trace each exit: how long until it recovered to cruise, or did it go to full stop?
exit_outcomes = []
for idx, row in df_exits.iterrows():
    start_idx = row['idx']
    # follow the next 60 samples (10 minutes)
    sub = df.iloc[start_idx:min(len(df), start_idx+60)]
    went_to_zero = (sub['velocidade_real_cph'] <= 1000).any()
    time_below_75k_s = 0
    for s_idx in range(start_idx, min(len(df), start_idx+120)):
        if df.loc[s_idx, 'velocidade_real_cph'] >= 75000:
            break
        time_below_75k_s += 10
    
    exit_outcomes.append({
        'idx': start_idx,
        'cause': row['cause'],
        'v_drop_to': row['v_drop_to'],
        'b2_at': row['b2_at'],
        'b3_at': row['b3_at'],
        'went_to_zero': went_to_zero,
        'time_degraded_s': time_below_75k_s
    })

df_outcomes = pd.DataFrame(exit_outcomes)
print("\n=== DESTINO DAS SAÍDAS DE CRUZEIRO ===")
print(f"Total de saídas que desaguaram em PARADA TOTAL (0 CPH): {df_outcomes['went_to_zero'].sum()} de {len(df_outcomes)} ({df_outcomes['went_to_zero'].mean()*100:.1f}%)")
print("\nPor causa raiz:")
print(df_outcomes.groupby('cause')['went_to_zero'].agg(['count', 'sum', lambda x: f'{x.mean()*100:.1f}%']))

print("\nTempo degradado acumulado (em horas) gerado por cada causa de saída:")
print((df_outcomes.groupby('cause')['time_degraded_s'].sum() / 3600.0).round(2))
