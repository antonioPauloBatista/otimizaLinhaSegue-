import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])

print("=== RELATION BETWEEN TRAVA_ENTRADA AND REAL SPEED ===")
print("When trava_entrada == 0:")
print(df[df['trava_entrada_int'] == 0]['velocidade_real_cph'].describe())
print("\nWhen trava_entrada == 1:")
print(df[df['trava_entrada_int'] == 1]['velocidade_real_cph'].describe())

print("\n=== SPEED BUCKETS BY TRAVA ===")
for trava_val in [0, 1]:
    sub = df[df['trava_entrada_int'] == trava_val]
    p_0 = (sub['velocidade_real_cph'] <= 1000).sum()
    p_rastejo = ((sub['velocidade_real_cph'] > 1000) & (sub['velocidade_real_cph'] < 20000)).sum()
    p_baixa = ((sub['velocidade_real_cph'] >= 20000) & (sub['velocidade_real_cph'] < 75000)).sum()
    p_cruzeiro = (sub['velocidade_real_cph'] >= 75000).sum()
    print(f"Trava {trava_val} (Total {len(sub)} samples):")
    print(f"  Parada (<=1k): {p_0} ({p_0/len(sub)*100:.1f}%)")
    print(f"  Rastejo (1k-20k): {p_rastejo} ({p_rastejo/len(sub)*100:.1f}%)")
    print(f"  Baixa (20k-75k): {p_baixa} ({p_baixa/len(sub)*100:.1f}%)")
    print(f"  Cruzeiro (>=75k): {p_cruzeiro} ({p_cruzeiro/len(sub)*100:.1f}%)")

print("\n=== BUFFERS BY TRAVA ===")
print(df.groupby('trava_entrada_int')[['b2_pct', 'b3_pct', 'b4_pct', 'velocidade_real_cph', 'velocidade_v4_cph']].mean())

