import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])
df = df.sort_values('Time').reset_index(drop=True)
df['dt_s'] = df['Time'].diff().dt.total_seconds().fillna(10.0)

# Paradas e rastejos
parada = df['velocidade_real_cph'] <= 1000
rastejo = (df['velocidade_real_cph'] > 1000) & (df['velocidade_real_cph'] < 20000)
baixa = (df['velocidade_real_cph'] >= 20000) & (df['velocidade_real_cph'] < 75000)
cruzeiro = df['velocidade_real_cph'] >= 75000

print("=== DISTRIBUIÇÃO OPERACIONAL DA MÁQUINA ===")
total_horas = (df['Time'].iloc[-1] - df['Time'].iloc[0]).total_seconds() / 3600.0
print(f"Duração total: {total_horas:.2f} horas ({len(df)} amostras)")

def print_bucket(nome, mask):
    horas = (mask.sum() * 10.0) / 3600.0
    pct = (mask.sum() / len(df)) * 100
    mean_v_real = df.loc[mask, 'velocidade_real_cph'].mean()
    mean_v_v4 = df.loc[mask, 'velocidade_v4_cph'].mean()
    mean_b2 = df.loc[mask, 'b2_pct'].mean()
    mean_b3 = df.loc[mask, 'b3_pct'].mean()
    prod_real = (df.loc[mask, 'velocidade_real_cph'] * (df.loc[mask, 'dt_s'] / 3600.0)).sum()
    print(f"• {nome}: {mask.sum()} amostras ({horas:.2f} h | {pct:.1f}%) | V_Real Méd: {mean_v_real:,.0f} CPH | V_V4 Méd: {mean_v_v4:,.0f} CPH | B2: {mean_b2:.1f}% | B3: {mean_b3:.1f}% | Prod Real: {prod_real:,.0f} gf")

print_bucket("Parada Total (<= 1.000 CPH)", parada)
print_bucket("Rastejo (1.000 a 20.000 CPH)", rastejo)
print_bucket("Modulação Intermediária (20k a 75k CPH)", baixa)
print_bucket("Cruzeiro / Alta Velocidade (>= 75k CPH)", cruzeiro)

# Análise de Paradas: Agrupamento em blocos contínuos de parada
df['is_parada'] = parada.astype(int)
df['bloco_parada'] = (df['is_parada'] != df['is_parada'].shift()).cumsum()
blocos_parada = df[df['is_parada'] == 1].groupby('bloco_parada').agg(
    inicio=('Time', 'first'),
    fim=('Time', 'last'),
    duracao_s=('dt_s', 'sum'),
    amostras=('Time', 'count'),
    b2_ini=('b2_pct', 'first'),
    b3_ini=('b3_pct', 'first'),
    b2_med=('b2_pct', 'mean'),
    b3_med=('b3_pct', 'mean'),
    motivo_frequente=('motivo_codigo', lambda x: x.mode()[0] if len(x) > 0 else 'N/A'),
    maq_causadora=('maquina_causadora', lambda x: x.mode()[0] if len(x) > 0 else 'N/A')
)

print("\n=== ESTATÍSTICAS DE EVENTOS DE PARADA ===")
print(f"Total de eventos distintos de parada: {len(blocos_parada)}")
print(f"Duração média de parada: {blocos_parada['duracao_s'].mean() / 60.0:.1f} min")
print(f"Duração mediana de parada: {blocos_parada['duracao_s'].median() / 60.0:.1f} min")
print(f"Maior parada: {blocos_parada['duracao_s'].max() / 60.0:.1f} min")
print("Top 5 maiores paradas:")
print(blocos_parada.sort_values('duracao_s', ascending=False)[['inicio', 'fim', 'duracao_s', 'b2_med', 'b3_med', 'maq_causadora']].head(5))

# Paradas curtas (micro-paradas <= 1 min) vs médias (1-5 min) vs longas (> 5 min)
micro = blocos_parada[blocos_parada['duracao_s'] <= 60]
medias = blocos_parada[(blocos_parada['duracao_s'] > 60) & (blocos_parada['duracao_s'] <= 300)]
longas = blocos_parada[blocos_parada['duracao_s'] > 300]
print(f"Micro-paradas (<= 1 min): {len(micro)} eventos ({micro['duracao_s'].sum()/60:.1f} min)")
print(f"Paradas médias (1 a 5 min): {len(medias)} eventos ({medias['duracao_s'].sum()/60:.1f} min)")
print(f"Paradas longas (> 5 min): {len(longas)} eventos ({longas['duracao_s'].sum()/60:.1f} min)")

# Rastejos contínuos
df['is_rastejo'] = rastejo.astype(int)
df['bloco_rastejo'] = (df['is_rastejo'] != df['is_rastejo'].shift()).cumsum()
blocos_rastejo = df[df['is_rastejo'] == 1].groupby('bloco_rastejo').agg(
    inicio=('Time', 'first'),
    fim=('Time', 'last'),
    duracao_s=('dt_s', 'sum'),
    amostras=('Time', 'count'),
    b2_med=('b2_pct', 'mean'),
    b3_med=('b3_pct', 'mean'),
    trava_med=('trava_entrada_int', 'mean')
)
print("\n=== ESTATÍSTICAS DE EVENTOS DE RASTEJO (1k-20k CPH) ===")
print(f"Total de eventos de rastejo: {len(blocos_rastejo)}")
print(f"Duração total em rastejo: {blocos_rastejo['duracao_s'].sum()/3600:.2f} h ({blocos_rastejo['duracao_s'].sum()/60:.1f} min)")
print(f"Tempo médio de cada evento de rastejo: {blocos_rastejo['duracao_s'].mean()/60:.1f} min")
print(f"Média do buffer B2 durante rastejo: {blocos_rastejo['b2_med'].mean():.1f}%")
print(f"Média do buffer B3 durante rastejo: {blocos_rastejo['b3_med'].mean():.1f}%")
print(f"Média da trava durante rastejo: {blocos_rastejo['trava_med'].mean():.2f}")

# Análise de motivos do V4 quando em Cruzeiro
print("\n=== MOTIVOS DO V4 EM CRUZEIRO (V_Real >= 75k) ===")
print(df[cruzeiro]['motivo_codigo'].value_counts())
print(df[cruzeiro].groupby('motivo_codigo')[['velocidade_real_cph', 'velocidade_v4_cph', 'b2_pct', 'b3_pct']].mean())

# Simulação Contrafactual: Se V4 estivesse com a calibração de 20/11 (Nominal 92.000 e Min_Modulacao 0.88)
# Vamos ver como ficaria a velocidade de V4 reescalada para 92k e piso 0.88
# No V4 atual (base 90k, 0.85):
# Sprint = 94.500 (105% de 90k)
# Nominal = 90.000
# Modulação variava de 76.500 a 89.900
# Com a nova calibração (Nominal 92k, Min 0.88):
# Piso = 92000 * 0.88 = 80.960
# Sprint = 94.500
# Vamos rodar uma projeção comparativa no tempo de cruzeiro e no tempo ativo!
