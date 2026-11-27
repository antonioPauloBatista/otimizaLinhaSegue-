import pandas as pd
import numpy as np

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]
df['Time'] = pd.to_datetime(df['Time'])

# Recorte estrito pos-11h (11:00:04 a 14:11:16)
df_pos11 = df[df['Time'] >= '2026-11-25 11:00:00'].copy()
duracao_h = len(df_pos11) * 10.0 / 3600.0

dt_h = 10.0 / 3600.0

# 1. Producao bruta por integracao de velocidade:
prod_real_bruta = (df_pos11['v_atual_cph'] * dt_h).sum()
prod_v4_bruta = (df_pos11['v_setpoint_cph'] * dt_h).sum()
delta_bruto = prod_v4_bruta - prod_real_bruta

print(f"=== AUDITORIA DO PERIODO POS-11h (11:00 as 14:11) ===")
print(f"Duracao total: {duracao_h:.2f} horas ({len(df_pos11)} amostras de 10s)")
print(f"\n1. PRODUCAO BRUTA INTEGRADA (Velocidade Pura):")
print(f"   Real entregue pelo Operador: {prod_real_bruta:,.0f} garrafas (Media: {prod_real_bruta/duracao_h:,.0f} CPH)")
print(f"   Calculada pelo Setpoint Segue V4: {prod_v4_bruta:,.0f} garrafas (Media: {prod_v4_bruta/duracao_h:,.0f} CPH)")
print(f"   Saldo Bruto: {delta_bruto:+,.0f} garrafas ({delta_bruto/duracao_h:+,.0f} CPH | {delta_bruto/prod_real_bruta*100:+.2f}%)")

# 2. Analise por hora:
print("\n2. SALDO HORA A HORA:")
df_pos11['hora'] = df_pos11['Time'].dt.hour
for h, g in df_pos11.groupby('hora'):
    dur_h_sub = len(g) * dt_h
    p_real = (g['v_atual_cph'] * dt_h).sum()
    p_v4 = (g['v_setpoint_cph'] * dt_h).sum()
    d_gf = p_v4 - p_real
    v_r_med = g['v_atual_cph'].mean()
    v_sp_med = g['v_setpoint_cph'].mean()
    trava_pct = (g['trava_entrada_int'] == 1).mean() * 100
    print(f"   Hora {h:02d} ({dur_h_sub:.2f}h): Real = {p_real:,.0f} gf ({v_r_med:,.0f} CPH) | Segue = {p_v4:,.0f} gf ({v_sp_med:,.0f} CPH) | Saldo = {d_gf:+,.0f} gf ({d_gf/dur_h_sub:+,.0f} CPH | {d_gf/p_real*100:+.1f}%) | Trava = {trava_pct:.1f}%")

# 3. Analise com e sem trava:
# Quando Trava == 0 (Aberta)
df_aberta = df_pos11[df_pos11['trava_entrada_int'] == 0]
p_real_aberta = (df_aberta['v_atual_cph'] * dt_h).sum()
p_v4_aberta = (df_aberta['v_setpoint_cph'] * dt_h).sum()
d_aberta = p_v4_aberta - p_real_aberta
dur_aberta = len(df_aberta) * dt_h

# Quando Trava == 1 (Fechada)
df_fechada = df_pos11[df_pos11['trava_entrada_int'] == 1]
dur_fechada = len(df_fechada) * dt_h
p_real_fechada = (df_fechada['v_atual_cph'] * dt_h).sum()
p_v4_fechada = (df_fechada['v_setpoint_cph'] * dt_h).sum()

print("\n3. SEPARACAO POR CONDICAO DA TRAVA:")
print(f"   Trava Aberta ({dur_aberta:.2f}h - {len(df_aberta)/len(df_pos11)*100:.1f}% do tempo):")
print(f"     Real = {p_real_aberta:,.0f} gf ({p_real_aberta/dur_aberta:,.0f} CPH) | Segue = {p_v4_aberta:,.0f} gf ({p_v4_aberta/dur_aberta:,.0f} CPH) | Saldo = {d_aberta:+,.0f} gf ({d_aberta/dur_aberta:+,.0f} CPH)")
print(f"   Trava Fechada ({dur_fechada:.2f}h - {len(df_fechada)/len(df_pos11)*100:.1f}% do tempo):")
print(f"     Real = {p_real_fechada:,.0f} gf ({p_real_fechada/dur_fechada:,.0f} CPH) | Setpoint Sombra = {p_v4_fechada:,.0f} gf")

# 4. Auditoria Realista de Processo:
# O Segue teria evitado as travas?
# Na hora 13, das 13:16 as 13:30 (antes do pasteurizador morrer):
df_13_pre_morte = df_pos11[(df_pos11['Time'] >= '2026-11-25 13:00:00') & (df_pos11['Time'] < '2026-11-25 13:35:00')]
print("\n4. ANALISE CIRURGICA DA HORA 13 (Antes da quebra total do pasteurizador):")
p_real_13_pre = (df_13_pre_morte['v_atual_cph'] * dt_h).sum()
p_v4_13_pre = (df_13_pre_morte['v_setpoint_cph'] * dt_h).sum()
print(f"   13:00 as 13:35: Real = {p_real_13_pre:,.0f} gf | Segue = {p_v4_13_pre:,.0f} gf | Saldo = {p_v4_13_pre - p_real_13_pre:+,.0f} gf")
