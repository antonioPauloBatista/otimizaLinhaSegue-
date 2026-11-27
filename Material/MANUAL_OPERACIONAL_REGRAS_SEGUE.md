# Guia Operacional: Como Funcionam as Regras do Segue

Este material foi preparado para operadores, técnicos e líderes de linha. Ele explica de forma simples, prática e direta como o sistema Segue toma decisões na linha de envase, o que são os buffers e o que significa cada prioridade na prática.

---

## 1. O que é o Segue e qual o objetivo dele na Linha?

Em uma linha de envase, a **Enchedora (LLE / ECH)** é o coração do processo e a máquina mais nobre da produção.

* **Sem o Segue:** Quando falta garrafa na entrada ou acumula na saída, a enchedora bate no limite do sensor e **para no seco**. Paradas bruscas provocam espuma no carrossel, perda de gás, quebra de garrafas, desgaste mecânico e perda de eficiência.
* **Com o Segue:** O sistema funciona como um "motorista prudente". Em vez de acelerar tudo e frear bruscamente, ele monitora os pulmões de esteira (buffers) e **reduz a velocidade de forma suave e antecipada**, dando tempo para as máquinas vizinhas se recuperarem sem que a enchedora precise parar.

```
 [ Despaletizadora ] ──> [ BUFFER ENTRADA ] ──> [ ENCHEDORA ] ──> [ BUFFER SAÍDA ] ──> [ Pasteurizador ]
       (DSP)                 (dsp_to_lle)           (LLE)             (lle_to_pz)              (PZ)
```

---

## 2. O que é o "Buffer" (Pulmão da Linha)?

O **Buffer** nada mais é do que o trecho de esteiras acumuladoras entre duas máquinas. Ele funciona como uma "bateria" ou "amortecedor" de garrafas.

### Como o Segue sabe a porcentagem (%) do Buffer?
Ao longo da esteira existem sensores ópticos em sequência (veja o arquivo `explicacao_buffer_sensores_ihm.svg` nesta mesma pasta):
* Cada sensor cobre uma fatia física da esteira (ex: 20%, 40%, 60%, 80%, 100%).
* Se as garrafas cobrirem os primeiros sensores, o CLP calcula o nível atual do pulmão (ex: **26%** ou **70%**).
* **Por que medimos em porcentagem (%) e não em garrafas?** Porque a porcentagem padroniza a lógica para qualquer tamanho de garrafa ou lata (300ml, 600ml, lata 350ml).

---

## 3. O que são as Prioridades (Por que existem números de 1 a 7)?

O Segue avalia várias regras ao mesmo tempo. Para evitar conflito (exemplo: a saída quer parar e a entrada quer rodar), existe a **Hierarquia de Prioridades (1 a 7)**:

> **Regra de Ouro:** Quanto **menor o número, maior o poder de mando**.
> A **Prioridade 1** manda mais que a Prioridade 5, que por sua vez manda mais que a Prioridade 7.

---

## 4. Detalhamento das Regras da Linha

```
  ┌────────────────────────────────────────────────────────┐
  │  PRIORIDADE 1: Controle em Cascata (Partida do PZ)     │ ◄─── MÁXIMA PRIORIDADE
  └───────────────────────────┬────────────────────────────┘
                              │
  ┌───────────────────────────▼────────────────────────────┐
  │  PRIORIDADE 5: Falta na Entrada (dsp_to_lle < 26%)     │ ◄─── Evita Secar a Enchedora
  └───────────────────────────┬────────────────────────────┘
                              │
  ┌───────────────────────────▼────────────────────────────┐
  │  PRIORIDADE 6: Buffer Intermediário / Pré-Lavadora     │ ◄─── Nível Intermediário
  └───────────────────────────┬────────────────────────────┘
                              │
  ┌───────────────────────────▼────────────────────────────┐
  │  PRIORIDADE 7: Acúmulo na Saída (lle_to_pz > 82%)      │ ◄─── Evita Bater Garrafas
  └────────────────────────────────────────────────────────┘
```

---

### PRIORIDADE 1: Controle em Cascata (Quando o Pasteurizador Parte)
*(Referência: `Prioridade1.png` e `prioridade.png`)*

O Pasteurizador (PZ) não pode ficar parado com produto dentro por muito tempo (para não queimar/superpasteurizar a cerveja). Quando o PZ consegue partir ou acelerar, ele precisa puxar garrafas imediatamente.

* **Quando essa regra entra (Gatilho de Início):**
  1. O Pasteurizador começa a rodar (**`PZ = Corriendo`**) e atinge velocidade mínima (**`PZ > 30.000 CPH`**).
  2. O buffer de saída tem garrafas prontas esperando (**`lle_to_pz >= 70%`**).
  3. O sensor de parada por acúmulo da enchedora estava atuado (**`True`**).
  4. A enchedora está parada ou travada (**`LLE = Bloqueada, Faltada ou Detenida`**).
* **O que o Segue faz:**
  * Ele força a coordenação entre as máquinas para "destravar" o fluxo, garantindo que o Pasteurizador receba o colchão de garrafas sem vacilar.
* **Quando ela desliga (Gatilho de Fim):**
  * Se o PZ parar novamente; ou
  * Se o sensor de parada por acúmulo desarmar (**`False`**); ou
  * Por segurança, após um tempo máximo de **30 segundos** (**`Tiempo Máximo = 30 s`**).

---

### PRIORIDADE 5: Velocidade Baixa por Falta na Entrada (`Falta DSP-LLE`)
*(Referência: `prioridades5_e_6.png`)*

Esta regra cuida do **buffer ANTES da enchedora** (entre a Despaletizadora e a Enchedora).

* **O Problema:** A despaletizadora atrasou a troca de pallet ou parou por falha mecânica. A esteira está esvaziando.
* **Quando essa regra entra:**
  * Assim que o nível do pulmão cai abaixo de **26%** (**`dsp_to_lle < 26%`**).
* **O que o Segue faz:**
  * Reduz a velocidade da Enchedora suavemente para **95%** (ex: de 80.000 para 76.000 CPH).
  * **Objetivo:** Fazer as poucas garrafas restantes durarem mais tempo, dando preciosos minutos para o operador da Despaletizadora colocar o pallet e retomar o fluxo sem derrubar a enchedora a zero.
* **Quando ela desliga e volta para 100%:**
  * A Despaletizadora já voltou a rodar (**`DSP = Corriendo`**) **E**
  * O nível do buffer voltou a subir para mais de **32%** (**`dsp_to_lle > 32%`**).

---

### PRIORIDADE 6: Subvelocidade por Buffer Intermediário (`Pre-ECI / Intermediário`)
*(Referência: `prioridades5_e_6.png`)*

* **O que monitora:** Esteiras ou pulmões auxiliares anteriores (como saída de lavadora/desencaixotadora ou buffers intermediários de vasilhame).
* **Objetivo:** Se a linha possui uma lavadora ou esteira intermediária que começa a esvaziar, o Segue atua como um segundo degrau preventivo antes que a falta chegue ao pulmão imediato da enchedora.

---

### PRIORIDADE 7: Velocidade Baixa por Acúmulo na Saída (`Acúmulo LLE-PZ`)
*(Referência: `prioridades5_e_6.png`)*

Esta regra cuida do **buffer DEPOIS da enchedora** (entre a Enchedora e o Pasteurizador).

* **O Problema:** O Pasteurizador reduziu a marcha ou as esteiras de entrada do túnel estão empacando garrafas. A esteira de saída da enchedora está lotando.
* **Quando essa regra entra:**
  * Assim que o nível do pulmão atinge mais de **82%** (**`lle_to_pz > 82%`**).
* **O que o Segue faz:**
  * Reduz a velocidade da Enchedora suavemente para **95%** para aliviar a pressão nas esteiras de descarga.
  * **Objetivo:** Evitar choque de garrafas, tombamentos na saída do carrossel e impedir que a enchedora bata no intertravamento de segurança de esteira cheia (100%).
* **Quando ela desliga e volta para 100%:**
  * O Pasteurizador está rodando normalmente (**`PZ = Corriendo`**) **E**
  * O buffer esvaziou para menos de **76%** (**`lle_to_pz < 76%`**).

---

## 5. Por que a velocidade não volta na mesma hora? (O Conceito de Histerese)

Uma dúvida comum dos operadores é:
> *"A esteira de entrada subiu de 25% para 27%, por que a enchedora não acelerou imediatamente?"*

Isso acontece por causa da **Histerese (Faixa de Estabilidade)**:

| Bloco | Gatilho para REDUZIR velocidade | Gatilho para VOLTAR a 100% | Faixa de Folga |
|:---|:---:|:---:|:---:|
| **Prioridade 5 (Entrada)** | Caiu abaixo de **26%** | Só volta se passar de **32%** | **6% de margem** |
| **Prioridade 7 (Saída)** | Subiu acima de **82%** | Só volta se baixar de **76%** | **6% de margem** |

### Por que essa folga existe?
Se o limite fosse um número único (ex: 26% para frear e 26% para acelerar), qualquer garrafa oscilando no sensor faria a enchedora frear e acelerar a cada segundo. Essa oscilação ("efeito sanfona") estressaria os motores elétricos, queimaria inversores de frequência e quebraria garrafas. A folga garante que a máquina só acelera quando o processo realmente estabilizou.

---

## 6. Guia Prático para o Operador no Chão de Fábrica

Quando o operador olhar para a tela do Segue ou para a Timeline do Grafana e vir um bloco ativo:

| O que você vê no painel | O que significa fisicamente | Onde o operador deve agir |
|:---|:---|:---|
| **0 - Nominal Speed** | Linha livre e desimpedida (100%). | Operação normal. Nenhuma ação necessária. |
| **P1 - Controle em Cascata** | O Pasteurizador acabou de partir e está chamando garrafas. | Normal durante retomadas. Dura no máximo 30 segundos. |
| **P5 - Falta DSP-LLE** | A enchedora está passando fome (Buffer de entrada < 26%). | **Focar na Despaletizadora (DSP):** Agilizar abastecimento de pallet, destravar grade ou esteiras de entrada. |
| **P7 - Acúmulo LLE-PZ** | A enchedora está engasgada (Buffer de saída > 82%). | **Focar no Pasteurizador (PZ):** Verificar esteiras de descarga, desobstruir tombamentos ou conferir fim de linha. |
