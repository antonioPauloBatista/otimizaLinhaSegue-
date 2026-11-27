import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])

# Flag drops: from v_real >= 75000 to v_real < 75000
df['in_cruise'] = df['velocidade_real_cph'] >= 75000
df['cruise_exit'] = (df['in_cruise'].shift(1) == True) & (df['in_cruise'] == False)

exit_indices = df[df['cruise_exit']].index
print(f"Total de saídas de velocidade de cruzeiro (> 75k CPH): {len(exit_indices)}")

exit_causes = []
for idx in exit_indices:
    # Look at window before exit (idx-3 to idx) and at exit (idx to idx+3)
    pre = df.iloc[max(0, idx-3):idx]
    post = df.iloc[idx:min(len(df), idx+4)]
    
    b2_pre = pre['b2_pct'].mean()
    b3_pre = pre['b3_pct'].mean()
    b2_at = df.loc[idx, 'b2_pct']
    b3_at = df.loc[idx, 'b3_pct']
    v_drop_to = df.loc[idx, 'velocidade_real_cph']
    v_in = df.loc[idx, 'v_in_cph']
    v_out = df.loc[idx, 'v_out_cph']
    trava = df.loc[idx, 'trava_entrada_int']
    
    # Classify cause
    if b2_at <= 15.0 or (b2_pre < 25.0 and b2_at < b2_pre):
        cause = "FALTA_B2_ENTRADA (Mesa Secando)"
    elif b3_at >= 70.0 or (b3_pre > 60.0 and b3_at > b3_pre):
        cause = "ACUMULO_B3_SAIDA (Linha Engarrafando)"
    elif v_in == 0 and b2_at < 40.0:
        cause = "PARADA_MONTANTE_ECI"
    elif v_out == 0 and b3_at > 50.0:
        cause = "PARADA_JUSANTE_PASTEURIZADOR"
    elif trava == 1:
        cause = "INTERLOCK_TRAVA_ENTRADA"
    else:
        cause = "OUTRO_OPERACIONAL"
        
    exit_causes.append({
        'idx': idx,
        'time': df.loc[idx, 'Time'],
        'v_drop_to': v_drop_to,
        'b2_at': b2_at,
        'b3_at': b3_at,
        'trava': trava,
        'cause': cause
    })

df_exits = pd.DataFrame(exit_causes)
print("\n=== CAUSA RAIZ DAS SAÍDAS DE CRUZEIRO ===")
print(df_exits['cause'].value_counts())
print("\nPercentual das causas:")
print(df_exits['cause'].value_counts(normalize=True) * 100)

print("\nPara onde foi a velocidade logo na saída?")
print(pd.cut(df_exits['v_drop_to'], bins=[-1, 1000, 20000, 75000], labels=['Parada Direta', 'Rastejo (15k)', 'Modulação Intermediária']).value_counts())
