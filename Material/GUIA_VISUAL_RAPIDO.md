# 📋 GUIA RÁPIDO: REGRAS DO SEGUE (1 PÁGINA)

> **Lição Ponto a Ponto (LPP) para Operação e Chão de Fábrica**  
> 🎮 **[Clique aqui para abrir o SIMULADOR INTERATIVO com botões](SIMULADOR_INTERATIVO_REGRAS_SEGUE.html)**

![Animação Dinâmica das Regras do Segue](animacao_regras_segue_dinamica.gif)

---

## 1. O que é o Buffer?

O **Buffer** é a esteira que serve de "amortecedor" de garrafas entre as máquinas:

```
[ Despaletizadora ] ──► [ BUFFER ENTRADA ] ──► [ ENCHEDORA ] ──► [ BUFFER SAÍDA ] ──► [ Pasteurizador ]
      (DSP)                  (0% a 100%)            (LLE)             (0% a 100%)             (PZ)
```

* **0% a 25%:** Esteira secando (Perigo de faltar garrafas).
* **26% a 80%:** Faixa ideal de trabalho (Linha equilibrada).
* **81% a 100%:** Esteira lotando (Perigo de bater e parar a máquina).

---

## 2. As 3 Regras Principais em 3 Passos

| Prioridade | 👀 O que aconteceu na esteira? | ⚙️ O que o Segue faz? | 🛠️ O que o Operador deve fazer? |
|:---|:---|:---|:---|
| **🔴 P1**<br>*(Cascata / Partida)* | O Pasteurizador acabou de ligar e acelerar (**> 30.000 CPH**), com garrafas prontas na esteira. | **Destrava a saída por até 30 segundos** para alimentar o pasteurizador sem hesitar. | **Não mexer!** É uma sincronização automática entre as máquinas. |
| **🟡 P5**<br>*(Falta Entrada)* | A esteira antes da enchedora secou (**caiu abaixo de 26%**). A despaletizadora parou. | **Reduz a velocidade da Enchedora para 95%** para economizar garrafas e não parar no seco. | **Correr na Despaletizadora (DSP)!** Alimentar pallet ou destravar esteira. |
| **🟠 P7**<br>*(Acúmulo Saída)* | A esteira depois da enchedora encheu (**subiu acima de 82%**). O pasteurizador empacou. | **Reduz a velocidade da Enchedora para 95%** para aliviar a pressão e não colidir garrafas. | **Correr no Pasteurizador (PZ)!** Desobstruir entrada e esteiras de descarga. |

---

## 3. Por que a máquina não acelera na mesma hora? (Margem de 6%)

O Segue não acelera a máquina assim que o nível sobe 1%. Ele espera uma **folga de estabilidade de 6%**:

* **Na Entrada (P5):** Reduz em **26%** ➔ Só volta a acelerar quando passar de **32%**.
* **Na Saída (P7):** Reduz em **82%** ➔ Só volta a acelerar quando baixar de **76%**.

> 💡 **Por que isso existe?** Para a enchedora não ficar acelerando e freiando feito louca a cada segundo ("efeito sanfona"), protegendo os motores e evitando quebra de garrafas.
