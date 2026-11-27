import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])
df['dt_s'] = df['Time'].diff().dt.total_seconds().fillna(10.0)

# Identify stops: v_real <= 1000 CPH
df['is_parada'] = (df['velocidade_real_cph'] <= 1000).astype(int)
df['bloco_parada'] = (df['is_parada'] != df['is_parada'].shift()).cumsum()

# Group stops
paradas = df[df['is_parada'] == 1].groupby('bloco_parada').agg(
    inicio=('Time', 'first'),
    fim=('Time', 'last'),
    duracao_s=('dt_s', 'sum'),
    amostras=('Time', 'count'),
    idx_ini=('Time', lambda x: x.index[0]),
    b2_min=('b2_pct', 'min'),
    b2_med=('b2_pct', 'mean'),
    b3_max=('b3_pct', 'max'),
    b3_med=('b3_pct', 'mean'),
    v_in_med=('v_in_cph', 'mean'),
    v_out_med=('v_out_cph', 'mean')
).reset_index()

# For each stop, look at pre-stop conditions (10 to 60s before stop: 1 to 6 samples before idx_ini)
stop_classifications = []
for _, row in paradas.iterrows():
    idx = row['idx_ini']
    dur_min = row['duracao_s'] / 60.0
    
    # Pre-window
    pre_window = df.iloc[max(0, idx-6):idx]
    
    if len(pre_window) == 0:
        cat = "INICIO_GRAVACAO"
        evitavel = False
        explicacao = "Início do arquivo"
    else:
        v_pre_mean = pre_window['velocidade_real_cph'].mean()
        b2_pre = pre_window['b2_pct'].iloc[-1]
        b2_pre_trend = pre_window['b2_pct'].iloc[-1] - pre_window['b2_pct'].iloc[0]
        b3_pre = pre_window['b3_pct'].iloc[-1]
        b3_pre_trend = pre_window['b3_pct'].iloc[-1] - pre_window['b3_pct'].iloc[0]
        v_in_pre = pre_window['v_in_cph'].mean()
        v_out_pre = pre_window['v_out_cph'].mean()
        
        # Classification
        if dur_min > 15.0:
            # Long breakdown / maintenance / CIP
            cat = "PARADA_LONGA_INEVITAVEL"
            evitavel = False
            explicacao = f"Parada longa ({dur_min:.1f} min): manutenção, quebra externa ou CIP"
        elif b2_pre <= 25.0 or (b2_pre_trend < -20.0 and b2_pre < 40.0):
            cat = "BUFFER_B2_SECOU"
            # Evitável se curta (< 5 min) e v_in ainda existia ou se modulação daria tempo de recomposição
            if dur_min <= 5.0:
                evitavel = True
                explicacao = f"Mesa B2 secou ({b2_pre:.1f}%). Modulação V4 para 83k teria preservado o pulmão"
            else:
                evitavel = False
                explicacao = f"Desabastecimento prolongado da ECI ({dur_min:.1f} min)"
        elif b3_pre >= 75.0 or (b3_pre_trend > 20.0 and b3_pre > 60.0):
            cat = "BUFFER_B3_LOTOU"
            if dur_min <= 5.0:
                evitavel = True
                explicacao = f"Buffer B3 entupiu ({b3_pre:.1f}%). Modulação V4 teria evitado o choque de garrafas"
            else:
                evitavel = False
                explicacao = f"Pasteurizador travado por longo período ({dur_min:.1f} min)"
        elif v_pre_mean > 75000 and (row['b2_min'] <= 15.0 or row['b3_max'] >= 85.0):
            cat = "CHOQUE_OPERACIONAL_BUFFER"
            evitavel = True
            explicacao = "Operador a > 75k CPH sem modular até o desarme do CLP"
        else:
            cat = "FALHA_LOCAL_ENCHEDORA"
            evitavel = False
            explicacao = "Parada pontual mecânica/operador (ex: caco, tampa, porta)"
            
    stop_classifications.append({
        'bloco': row['bloco_parada'],
        'inicio': row['inicio'],
        'fim': row['fim'],
        'duracao_min': dur_min,
        'categoria': cat,
        'evitavel': evitavel,
        'explicacao': explicacao
    })

df_stops = pd.DataFrame(stop_classifications)
print("=== CLASSIFICAÇÃO DOS 149 EVENTOS DE PARADA ===")
print(df_stops['categoria'].value_counts())
print("\nTempo total por categoria (minutos):")
print(df_stops.groupby('categoria')['duracao_min'].sum().round(1))

print("\n=== PARADAS EVITÁVEIS PELO SEGUE ===")
evit = df_stops[df_stops['evitavel']]
print(f"Total de paradas evitáveis: {len(evit)} eventos ({len(evit)/len(df_stops)*100:.1f}% dos eventos)")
print(f"Tempo total de paradas evitáveis: {evit['duracao_min'].sum():.1f} minutos ({evit['duracao_min'].sum()/60:.2f} horas)")
print(f"Volume de garrafas recuperável nessas paradas (a 92k CPH): {evit['duracao_min'].sum() * (92000/60):,.0f} garrafas")

print("\n=== PARADAS INEVITÁVEIS (QUEBRAS LONGAS / MANUTENÇÃO) ===")
inevit = df_stops[~df_stops['evitavel']]
print(f"Total de paradas inevitáveis: {len(inevit)} eventos ({inevit['duracao_min'].sum():.1f} min | {inevit['duracao_min'].sum()/60:.2f} h)")
print(inevit['categoria'].value_counts())
