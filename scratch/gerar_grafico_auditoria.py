import os
os.environ['MPLCONFIGDIR'] = '/tmp'
import matplotlib.pyplot as plt
import pandas as pd
import numpy as np

file_path = "Panel Title-data-2026-11-23 10_02_33.csv"
df = pd.read_csv(file_path)
df['Time'] = pd.to_datetime(df['Time'])
df = df.sort_values('Time').reset_index(drop=True)

# Resample or downsample for plotting cleanly (10s cadence over 48h is 17278 points)
# We can do rolling averages or plot a 1-minute resample
df_res = df.set_index('Time').resample('1min').agg({
    'velocidade_real_cph': 'mean',
    'velocidade_v4_cph': 'mean',
    'b2_pct': 'mean',
    'b3_pct': 'mean',
    'trava_entrada_int': 'mean'
}).reset_index()

fig, axs = plt.subplots(3, 1, figsize=(14, 10), sharex=True, gridspec_kw={'height_ratios': [2, 1, 1]})

# Subplot 1: Velocidades
axs[0].plot(df_res['Time'], df_res['velocidade_real_cph'], label='Velocidade Real (CPH)', color='#2b5c8f', alpha=0.85, linewidth=1.2)
axs[0].plot(df_res['Time'], df_res['velocidade_v4_cph'], label='Setpoint V4 Sombra (90k Base)', color='#e26d5c', linestyle='--', linewidth=1.5)
axs[0].axhline(90000, color='gray', linestyle=':', label='Nominal Antiga (90k)')
axs[0].axhline(92000, color='green', linestyle=':', label='Nominal Calibrada (92k)')
axs[0].axhline(15000, color='purple', linestyle=':', alpha=0.6, label='Faixa de Rastejo (15k)')
axs[0].set_ylabel('Velocidade (CPH)', fontsize=11, fontweight='bold')
axs[0].set_title('Auditoria Controlador V4: Linha 512 / ECH512001 (48 Horas: 21 a 23/11/2026)', fontsize=13, fontweight='bold')
axs[0].legend(loc='upper right', framealpha=0.9, fontsize=9)
axs[0].grid(True, linestyle='--', alpha=0.5)

# Subplot 2: Buffers
axs[1].plot(df_res['Time'], df_res['b2_pct'], label='Buffer Entrada B2 (%)', color='#38b000', linewidth=1.2)
axs[1].plot(df_res['Time'], df_res['b3_pct'], label='Buffer Saída B3 (%)', color='#d90429', linewidth=1.2)
axs[1].axhline(30, color='#38b000', linestyle='--', alpha=0.7, label='Limiar Crítico B2 (30%)')
axs[1].axhline(75, color='#d90429', linestyle='--', alpha=0.7, label='Limiar Crítico B3 (75%)')
axs[1].set_ylabel('Ocupação Buffer (%)', fontsize=11, fontweight='bold')
axs[1].set_ylim(-5, 105)
axs[1].legend(loc='upper right', framealpha=0.9, fontsize=9)
axs[1].grid(True, linestyle='--', alpha=0.5)

# Subplot 3: Trava / Interlock
axs[2].fill_between(df_res['Time'], 0, df_res['trava_entrada_int'], label='Trava de Entrada / Interlock Ativo', color='#ff9f1c', alpha=0.5)
axs[2].set_ylabel('Interlock (0 ou 1)', fontsize=11, fontweight='bold')
axs[2].set_xlabel('Data e Hora', fontsize=11, fontweight='bold')
axs[2].set_ylim(-0.1, 1.1)
axs[2].legend(loc='upper right', framealpha=0.9, fontsize=9)
axs[2].grid(True, linestyle='--', alpha=0.5)

plt.tight_layout()
out_dir = "/home/antonio/.gemini/antigravity/brain/271b4677-edde-4fe4-91c2-ff98e2178e5e"
os.makedirs(out_dir, exist_ok=True)
out_path = os.path.join(out_dir, "auditoria_v4_20261123.png")
plt.savefig(out_path, dpi=150)
print(f"Gráfico gerado com sucesso em: {out_path}")
