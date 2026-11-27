import matplotlib.pyplot as plt
import matplotlib.animation as animation
import matplotlib.patches as patches
import numpy as np
import os

out_dir = '/home/antonio/Projetos/OtimizadorSegue/Material'
os.makedirs(out_dir, exist_ok=True)

fig, ax = plt.subplots(figsize=(15, 8.5), dpi=100)
fig.patch.set_facecolor('#0b0f19')

total_frames = 200

def draw_frame(frame):
    ax.clear()
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis('off')
    
    # Roteiro das Fases:
    # 0  a 45:   FASE 1 - Operação Normal (Prioridade 0 / 100% Nominal)
    # 45 a 95:   FASE 2 - Prioridade 5 (Falta DSP-LLE: Buffer entrada cai < 26%, enchedora modula para 70%)
    # 95 a 145:  FASE 3 - Prioridade 7 (Acúmulo LLE-PZ: Buffer saída sobe > 82%, enchedora modula para 70%)
    # 145 a 190: FASE 4 - Prioridade 1 (Cascata PZ: PZ parte > 30k CPH, sincroniza enchedora por 30s)
    # 190 a 200: Retorno suave para o início
    
    if frame < 45:
        # FASE 1: Normal
        bloco_nome = "Nominal Speed"
        prioridade_num = 0
        setpoint_pct = 100.0
        cph_atual = 80000
        buf_in_pct = 50.0 + 3.0 * np.sin(frame * 0.2)
        buf_out_pct = 45.0 + 3.0 * np.cos(frame * 0.2)
        banner_title = "OPERAÇÃO NOMINAL (Prioridade 0): Linha Equilibrada a 100%"
        banner_sub = "Esteiras estáveis. Segue mantendo velocidade máxima nominal sem cortes."
        banner_color = "#065F46"
        banner_border = "#10B981"
        dsp_status = "Corriendo"
        pz_status = "Corriendo"
        
    elif frame < 95:
        # FASE 2: P5 - Falta Entrada
        prog = (frame - 45) / 50.0
        bloco_nome = "Velocidade Baixa - Falta DSP-LLE"
        prioridade_num = 5
        # Buffer de entrada despenca para 18% e depois recupera para 35%
        if prog < 0.5:
            buf_in_pct = 50.0 - (50.0 - 18.0) * (prog / 0.5)
            setpoint_pct = 100.0 - (100.0 - 95.0) * min(1.0, prog / 0.2)
            dsp_status = "Detenida (Troca Pallet)"
        else:
            buf_in_pct = 18.0 + (35.0 - 18.0) * ((prog - 0.5) / 0.5)
            # Só volta a 100% quando passa de 32% (histerese)
            setpoint_pct = 95.0 if buf_in_pct < 32.0 else 100.0
            dsp_status = "Corriendo"
            
        cph_atual = int(80000 * (setpoint_pct / 100.0))
        buf_out_pct = 35.0
        banner_title = "PRIORIDADE 5 ATIVA: Falta na Entrada (dsp_to_lle < 26%)"
        banner_sub = "Enchedora reduz suavemente para 95% para economizar garrafas e NÃO PARAR no seco!"
        banner_color = "#854D0E"
        banner_border = "#FACC15"
        pz_status = "Corriendo"

    elif frame < 145:
        # FASE 3: P7 - Acúmulo Saída
        prog = (frame - 95) / 50.0
        bloco_nome = "Velocidade Baixa - Acúmulo LLE-PZ"
        prioridade_num = 7
        buf_in_pct = 55.0
        dsp_status = "Corriendo"
        
        # Buffer de saída sobe para 88% e depois alivia para 72%
        if prog < 0.5:
            buf_out_pct = 40.0 + (88.0 - 40.0) * (prog / 0.5)
            setpoint_pct = 100.0 - (100.0 - 95.0) * min(1.0, prog / 0.2)
            pz_status = "Lento / Obstruído"
        else:
            buf_out_pct = 88.0 - (88.0 - 72.0) * ((prog - 0.5) / 0.5)
            # Só volta a 100% quando baixa de 76% (histerese)
            setpoint_pct = 95.0 if buf_out_pct > 76.0 else 100.0
            pz_status = "Corriendo"
            
        cph_atual = int(80000 * (setpoint_pct / 100.0))
        banner_title = "PRIORIDADE 7 ATIVA: Acúmulo na Saída (lle_to_pz > 82%)"
        banner_sub = "Enchedora reduz suavemente para 95% para não quebrar garrafas na esteira do Pasteurizador!"
        banner_color = "#9A3412"
        banner_border = "#FB923C"

    else:
        # FASE 4: P1 - Cascata Pasteurizador
        prog = (frame - 145) / 45.0
        bloco_nome = "Controle em Cascata"
        prioridade_num = 1
        dsp_status = "Corriendo"
        pz_status = "Partindo (> 30.000 CPH)"
        buf_in_pct = 60.0
        buf_out_pct = 74.0 - 15.0 * prog
        setpoint_pct = 95.0
        cph_atual = int(80000 * (setpoint_pct / 100.0))
        banner_title = "PRIORIDADE 1 ATIVA: Partida do Pasteurizador (Controle em Cascata)"
        banner_sub = "Pasteurizador partiu! Segue destrava saída e alinha o fluxo (Duração máx: 30s)."
        banner_color = "#991B1B"
        banner_border = "#F87171"

    # =========================================================================
    # 1. CABEÇALHO SUPERIOR
    # =========================================================================
    ax.text(50, 96.5, "DINÂMICA DE CONTROLE INDUSTRIAL: COMO O SEGUE OPERA NA LINHA", 
            fontsize=14, fontweight='bold', color='#FFFFFF', ha='center', va='center')

    # Banner do Cenário Atual
    banner = patches.FancyBboxPatch((4, 88.5), 92, 5.5, boxstyle='round,pad=0.3', 
                                    facecolor=banner_color, edgecolor=banner_border, lw=2)
    ax.add_patch(banner)
    ax.text(50, 92.5, banner_title, fontsize=11, fontweight='bold', color='#FFFFFF', ha='center')
    ax.text(50, 89.8, banner_sub, fontsize=9, color='#E2E8F0', ha='center')

    # =========================================================================
    # 2. CARTÕES DAS MÁQUINAS E BUFFERS (LAYOUT INDUSTRIAL)
    # =========================================================================
    
    # A) DESPALETIZADORA (DSP) - Esquerda
    dsp_box = patches.FancyBboxPatch((4, 52), 16, 26, boxstyle='round,pad=0.4', facecolor='#1E293B', edgecolor='#475569', lw=1.5)
    ax.add_patch(dsp_box)
    ax.text(12, 74, "DESPALETIZADORA", fontsize=9, fontweight='bold', color='#93C5FD', ha='center')
    ax.text(12, 70.5, "(DSP)", fontsize=8, color='#64748B', ha='center')
    # Ícone Pallet
    ax.add_patch(patches.Rectangle((7, 58), 10, 8, facecolor='#334155', edgecolor='#64748B'))
    dsp_cor = '#22C55E' if 'Corriendo' in dsp_status else '#EF4444'
    ax.text(12, 54.5, dsp_status, fontsize=8, fontweight='bold', color=dsp_cor, ha='center')

    # B) BUFFER DE ENTRADA (dsp_to_lle)
    buf_in_box = patches.FancyBboxPatch((22, 52), 22, 26, boxstyle='round,pad=0.4', facecolor='#0F172A', edgecolor='#334155', lw=1.5)
    ax.add_patch(buf_in_box)
    ax.text(33, 74, "BUFFER ENTRADA", fontsize=9, fontweight='bold', color='#38BDF8', ha='center')
    ax.text(33, 71, "(dsp_to_lle)", fontsize=7.5, color='#64748B', ha='center')
    
    # Barra de Nível Buffer Entrada
    buf_cor_in = '#EF4444' if buf_in_pct < 26.0 else ('#22C55E' if buf_in_pct <= 80.0 else '#F97316')
    ax.add_patch(patches.Rectangle((25, 60), 16, 6, facecolor='#1E293B', edgecolor='#475569'))
    ax.add_patch(patches.Rectangle((25, 60), 16 * (buf_in_pct / 100.0), 6, facecolor=buf_cor_in))
    ax.text(33, 63, f"{buf_in_pct:.0f}%", fontsize=11, fontweight='bold', color='#FFFFFF', ha='center', va='center')
    
    # Limites de disparo visíveis
    ax.plot([25 + 16 * 0.26, 25 + 16 * 0.26], [58, 68], color='#EF4444', lw=1.5, ls='--')
    ax.text(25 + 16 * 0.26, 56.5, "Gatilho P5: 26%", fontsize=6.5, color='#FCA5A5', ha='center')

    # C) ENCHEDORA (LLE) - Centro (A Estrela do Processo)
    ench_bg = '#1E3A8A' if setpoint_pct > 80 else '#78350F'
    ench_border = '#60A5FA' if setpoint_pct > 80 else '#FACC15'
    ench_box = patches.FancyBboxPatch((46, 48), 24, 32, boxstyle='round,pad=0.5', facecolor=ench_bg, edgecolor=ench_border, lw=2.5)
    ax.add_patch(ench_box)
    ax.text(58, 76.5, "ENCHEDORA (LLE)", fontsize=11, fontweight='bold', color='#FFFFFF', ha='center')
    
    # Carrossel / Estrela girando
    star_center = (58, 64)
    star_r = 6.5
    ax.add_patch(patches.Circle(star_center, star_r, facecolor='#0F172A', edgecolor='#93C5FD', lw=1.5))
    spin_angle = frame * (0.25 * (cph_atual / 80000.0))
    for i in range(6):
        a = spin_angle + i * (2 * np.pi / 6)
        dx = star_r * np.cos(a)
        dy = star_r * np.sin(a)
        ax.plot([star_center[0], star_center[0] + dx], [star_center[1], star_center[1] + dy], color='#60A5FA', lw=1.5)
        ax.plot(star_center[0] + dx, star_center[1] + dy, marker='o', markersize=5, color='#38BDF8')
    ax.plot(star_center[0], star_center[1], marker='o', markersize=6, color='#FFFFFF')
    
    # Placa de Velocidade da Enchedora
    ax.text(58, 54, f"{cph_atual:,} CPH".replace(',', '.'), fontsize=13, fontweight='bold', color='#38BDF8', ha='center')
    ax.text(58, 50.5, f"Setpoint Segue: {setpoint_pct:.0f}%", fontsize=8.5, fontweight='bold', 
            color='#34D399' if setpoint_pct == 100 else '#FBBF24', ha='center')

    # D) BUFFER DE SAÍDA (lle_to_pz)
    buf_out_box = patches.FancyBboxPatch((72, 52), 22, 26, boxstyle='round,pad=0.4', facecolor='#0F172A', edgecolor='#334155', lw=1.5)
    ax.add_patch(buf_out_box)
    ax.text(83, 74, "BUFFER SAÍDA", fontsize=9, fontweight='bold', color='#38BDF8', ha='center')
    ax.text(83, 71, "(lle_to_pz)", fontsize=7.5, color='#64748B', ha='center')
    
    # Barra de Nível Buffer Saída
    buf_cor_out = '#F97316' if buf_out_pct > 82.0 else '#22C55E'
    ax.add_patch(patches.Rectangle((75, 60), 16, 6, facecolor='#1E293B', edgecolor='#475569'))
    ax.add_patch(patches.Rectangle((75, 60), 16 * (buf_out_pct / 100.0), 6, facecolor=buf_cor_out))
    ax.text(83, 63, f"{buf_out_pct:.0f}%", fontsize=11, fontweight='bold', color='#FFFFFF', ha='center', va='center')
    
    # Limites de disparo visíveis
    ax.plot([75 + 16 * 0.82, 75 + 16 * 0.82], [58, 68], color='#F97316', lw=1.5, ls='--')
    ax.text(75 + 16 * 0.82, 56.5, "Gatilho P7: 82%", fontsize=6.5, color='#FDBA74', ha='center')

    # E) PASTEURIZADOR (PZ) - Direita
    pz_box = patches.FancyBboxPatch((96, 52), 16, 26, boxstyle='round,pad=0.4', facecolor='#1E293B', edgecolor='#475569', lw=1.5)
    ax.add_patch(pz_box)
    ax.text(104, 74, "PASTEURIZADOR", fontsize=8.5, fontweight='bold', color='#FDBA74', ha='center')
    ax.text(104, 70.5, "(PZ)", fontsize=8, color='#64748B', ha='center')
    pz_cor = '#22C55E' if 'Corriendo' in pz_status else ('#EF4444' if 'Obstruído' in pz_status else '#38BDF8')
    ax.text(104, 54.5, pz_status[:12], fontsize=8, fontweight='bold', color=pz_cor, ha='center')

    # =========================================================================
    # 3. ESTEIRAS TRANSPORTADORAS & GARRAFAS ANIMADAS
    # =========================================================================
    ax.text(50, 42.5, "FLUXO FÍSICO DE GARRAFAS AO LONGO DAS ESTEIRAS", fontsize=10, fontweight='bold', color='#94A3B8', ha='center')
    
    # Esteira contínua
    ax.add_patch(patches.FancyBboxPatch((4, 25), 92, 14, boxstyle='round,pad=0.3', facecolor='#1E293B', edgecolor='#475569', lw=1.5))
    
    # Desenho dos Rolos da Esteira
    for rx in range(6, 95, 6):
        ax.plot([rx, rx], [26, 38], color='#334155', lw=1)
        
    # Garrafas em Movimento
    # A densidade e velocidade das garrafas dependem do cenário
    v_speed = (cph_atual / 80000.0) * 1.5
    n_bottles = 16
    for b in range(n_bottles):
        bx = ((frame * v_speed) + b * (88 / n_bottles)) % 88 + 6
        
        # Cor da garrafa: verde normal, amarela se diminuindo, laranja se acumulando
        if prioridade_num == 5:
            b_color = '#EAB308' if bx < 50 else '#22C55E'
        elif prioridade_num == 7:
            b_color = '#22C55E' if bx < 50 else '#F97316'
        elif prioridade_num == 1:
            b_color = '#38BDF8'
        else:
            b_color = '#22C55E'
            
        # Não desenha garrafa na entrada se o buffer de entrada estiver vazio (< 26%)
        if prioridade_num == 5 and bx < 45 and (b % 2 == 0):
            continue
            
        # Garrafa: corpo + gargalo
        ax.add_patch(patches.Rectangle((bx - 1.0, 27), 2.0, 6.5, facecolor=b_color, edgecolor='#0F172A', lw=0.8))
        ax.add_patch(patches.Rectangle((bx - 0.5, 33.5), 1.0, 3.0, facecolor=b_color, edgecolor='#0F172A', lw=0.5))

    # =========================================================================
    # 4. PAINEL DE TELEMETRIA INFLUXDB / GRAFANA (RODAPÉ)
    # =========================================================================
    tele_box = patches.FancyBboxPatch((4, 3), 92, 17, boxstyle='round,pad=0.4', facecolor='#0F172A', edgecolor='#334155', lw=1.5)
    ax.add_patch(tele_box)
    
    ax.text(8, 16.5, "TELEMETRIA DO INFLUXDB (O que o Segue grava e o Grafana mostra):", fontsize=9, fontweight='bold', color='#38BDF8')
    
    # Campo 1: actual_control_block
    ax.text(8, 12, "actual_control_block:", fontsize=8.5, color='#94A3B8')
    ax.text(25, 12, f"'{bloco_nome}'", fontsize=8.5, fontweight='bold', color='#FFFFFF')
    
    # Campo 2: priority
    ax.text(8, 8, "priority (Tag):", fontsize=8.5, color='#94A3B8')
    p_color = '#22C55E' if prioridade_num == 0 else ('#EF4444' if prioridade_num == 1 else '#FACC15')
    ax.text(25, 8, f"{prioridade_num}", fontsize=9, fontweight='bold', color=p_color)
    
    # Campo 3: setpoint
    ax.text(48, 12, "setpoint (Tag):", fontsize=8.5, color='#94A3B8')
    ax.text(62, 12, f"{setpoint_pct:.1f} %", fontsize=8.5, fontweight='bold', color='#34D399' if setpoint_pct == 100 else '#FBBF24')
    
    # Campo 4: Ação Recomendada Operador
    if prioridade_num == 0:
        acao_op = "OPERADOR: Linha estável. Manter ritmo e monitorar abastecimento."
        acao_bg = '#064E3B'
        acao_border = '#10B981'
    elif prioridade_num == 5:
        acao_op = "OPERADOR: ALERTA NA DESPALETIZADORA! Abastecer pallet urgente para encher buffer."
        acao_bg = '#78350F'
        acao_border = '#FACC15'
    elif prioridade_num == 7:
        acao_op = "OPERADOR: ALERTA NO PASTEURIZADOR! Desobstruir esteira de saída e dar vazão."
        acao_bg = '#7C2D12'
        acao_border = '#FB923C'
    else:
        acao_op = "OPERADOR: Sincronização de partida com PZ ativa. Não intervir manualmente."
        acao_bg = '#7F1D1D'
        acao_border = '#F87171'
        
    ax.add_patch(patches.FancyBboxPatch((46, 5.5), 48, 5, boxstyle='round,pad=0.2', facecolor=acao_bg, edgecolor=acao_border, lw=1))
    ax.text(70, 7.8, acao_op, fontsize=8, fontweight='bold', color='#FFFFFF', ha='center', va='center')

anim = animation.FuncAnimation(fig, draw_frame, frames=total_frames, interval=80)

# 1. Salva em GIF
gif_file = f'{out_dir}/animacao_regras_segue_dinamica.gif'
print(f"Gerando GIF em: {gif_file}...")
anim.save(gif_file, writer='pillow', fps=12)

# 2. Salva em MP4
mp4_file = f'{out_dir}/animacao_regras_segue_dinamica.mp4'
print(f"Gerando MP4 em: {mp4_file}...")
anim.save(mp4_file, writer='ffmpeg', fps=12, extra_args=['-vcodec', 'libx264'])

plt.close()
print("Animações concluídas com sucesso!")
