import pandas as pd

csv_path = "Panel Title-data-2026-11-25 14_11_28.csv"
df = pd.read_csv(csv_path)
df.columns = [c.replace('\ufeff', '').strip() for c in df.columns]
df['Time'] = pd.to_datetime(df['Time'])

df_14 = df[df['Time'].dt.hour == 14].copy()
print(f"Hora 14 - Amostras: {len(df_14)}")
print(f"V Real Media: {df_14['v_atual_cph'].mean():.0f} CPH")
print(f"V Setpoint Media: {df_14['v_setpoint_cph'].mean():.0f} CPH")
print(f"V Pasteurizador (v_out): {df_14['v_out_cph'].mean():.0f} CPH")
print(f"B3 Medio: {df_14['b3_pct'].mean():.1f}%")
print(f"Trava Fechada: {(df_14['trava_entrada_int'] == 1).mean()*100:.1f}%")
print("\nMotivos na Hora 14:")
print(df_14['motivo_codigo'].value_counts())

print("\nUltimas 15 linhas do dataset:")
print(df[['Time', 'segue_habilitado', 'v_atual_cph', 'v_setpoint_cph', 'v_out_cph', 'b2_pct', 'b3_pct', 'trava_entrada_int', 'motivo_codigo']].tail(15).to_string())
