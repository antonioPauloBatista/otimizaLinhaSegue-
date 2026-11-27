import pandas as pd

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]
df['Time'] = pd.to_datetime(df['Time'])
df['segue_on'] = df['segue_habilitado'].astype(str).str.lower().isin(['true', '1', '1.0', 't'])
df['trava'] = pd.to_numeric(df['trava_entrada_int'], errors='coerce')

# Recorte exato:
# Periodo 1: Segue LIGADO (08:20:53 a 09:50:34)
p_on = df[(df['Time'] >= '2026-11-25 08:20:53') & (df['Time'] <= '2026-11-25 09:50:34')]

# Periodo 2: Segue DESLIGADO (09:50:44 a 14:11:16)
p_off = df[(df['Time'] >= '2026-11-25 09:50:44') & (df['Time'] <= '2026-11-25 14:11:16')]

dt_h = 10.0 / 3600.0

def stats(sub, nome):
    dur_min = len(sub) * 10 / 60
    prod = (sub['v_atual_cph'] * dt_h).sum()
    v_media = sub['v_atual_cph'].mean()
    v_ativa = sub.loc[sub['v_atual_cph'] > 15000, 'v_atual_cph'].mean()
    pct_trava = (sub['trava'] == 1).mean() * 100
    pct_parada = (sub['v_atual_cph'] <= 15000).mean() * 100
    b2_m = sub['b2_pct'].mean()
    b3_m = sub['b3_pct'].mean()
    v_out_m = sub['v_out_cph'].mean()
    print(f"\n=== {nome} ({dur_min:.1f} minutos | {len(sub)} amostras) ===")
    print(f"  Producao Total: {prod:,.0f} garrafas")
    print(f"  Velocidade Media Real: {v_media:,.0f} CPH")
    print(f"  Velocidade Rodando (>15k): {v_ativa:,.0f} CPH")
    print(f"  % Tempo Trava Fechada: {pct_trava:.1f}% ({len(sub[sub['trava']==1])*10/60:.1f} min)")
    print(f"  % Tempo Rastejo/Parada (<=15k): {pct_parada:.1f}% ({len(sub[sub['v_atual_cph']<=15000])*10/60:.1f} min)")
    print(f"  Buffer Entrada B2 Medio: {b2_m:.1f}%")
    print(f"  Buffer Saida B3 Medio: {b3_m:.1f}%")
    print(f"  Velocidade Pasteurizador (v_out): {v_out_m:,.0f} CPH")

stats(p_on, "PERIODO 1: SEGUE LIGADO (08:20 a 09:50)")
stats(p_off, "PERIODO 2: SEGUE DESLIGADO / MANUAL (09:50 a 14:11)")
