# Guia de Configuração e Operação RGB (OpenRGB) — HwPanel

Este documento descreve os pré-requisitos manuais, o escopo de dispositivos controlados, os riscos de barramento SMBus/I2C e os comandos de diagnóstico do subsistema RGB do **HwPanel**.

---

## 1. Escopo de Hardware

O backend `OpenRgbBackend` (`backends/rgb_openrgb.py`) comunica-se via TCP com o **OpenRGB SDK Server** (`127.0.0.1:6742`) utilizando a biblioteca `openrgb-python`.

| Componente | Tipo no OpenRGB | Ação do HwPanel |
| :--- | :--- | :--- |
| **RAM XPG D35** | `DeviceType.DRAM` | **Controlado** (recebe cor térmica / comandos) |
| **Gigabyte Radeon RX 7600** | `DeviceType.GPU` | **Controlado** (recebe cor térmica / comandos) |
| **Placa-mãe MSI B450** | `DeviceType.MOTHERBOARD` | **Ignorado** (nunca alterado pelo HwPanel) |
| Outros periféricos | Demais `DeviceType` | **Ignorados** |

---

## 2. Pré-requisito Manual Obrigatório (OpenRGB)

Antes de utilizar o controle RGB no HwPanel, siga estes passos no Windows:

1. **Execute o OpenRGB como Administrador** (especialmente na primeira detecção):
   - Clique com o botão direito em `OpenRGB.exe` → **Executar como administrador**.
   - Isso é indispensável para que o driver de baixo nível do OpenRGB consiga enumerar os barramentos **SMBus/I2C** da memória RAM e da placa de vídeo.
2. **Confirme os dispositivos na aba _Devices_ da GUI do OpenRGB:**
   - Verifique se **RAM (XPG D35)** e **GPU (Gigabyte Radeon RX 7600)** aparecem listadas na aba **Devices**.
   - Teste manualmente alterar a cor de ambos pela própria interface do OpenRGB pelo menos uma vez.

> **Importante:** Se a RAM XPG D35 ou a RX 7600 **não aparecerem na GUI do OpenRGB**, **nenhum código Python conseguirá contornar isso**. O `openrgb-python` não acessa registradores de hardware diretamente — ele apenas envia comandos via socket ao servidor SDK para dispositivos que o próprio OpenRGB já detectou.

3. **Inicie o Servidor SDK na porta `6742`:**
   - **Pela interface gráfica:** abra a aba **SDK Server**, confirme a porta `6742` e clique em **Start Server** (o status mudará para *Online*).
   - **Pela linha de comando / atalho de inicialização:**
     ```powershell
     OpenRGB.exe --server --server-port 6742
     ```
     *(Opcional: adicione `--startminimized` para iniciar minimizado na bandeja do sistema.)*

---

## 3. Riscos Conhecidos e Conflitos de Barramento (SMBus / I2C)

### 3.1. Softwares RGB proprietários concorrentes
Aplicativos de fabricantes acessam os mesmos controladores SMBus/I2C da RAM, GPU e placa-mãe, podendo causar conflito direto com o OpenRGB:
- **XPG Prime** (RAM XPG)
- **Gigabyte Control Center (GCC) / RGB Fusion** (GPU Gigabyte RX 7600)
- **MSI Center / Mystic Light** (Placa-mãe MSI B450)

**Sintomas de conflito:** dispositivos ausentes no OpenRGB, cores travadas, cintilação (*flickering*) de LEDs ou erros intermitentes de escrita.
**Recomendação:** feche esses utilitários e desative seus serviços residentes em segundo plano antes de iniciar o OpenRGB e o HwPanel.

### 3.2. Contenção de SMBus com LibreHardwareMonitor (LHM)
O **LibreHardwareMonitor** (usado pelo HwPanel para telemetria térmica) e o **OpenRGB** acessam barramentos SMBus/I2C na mesma máquina.
- Embora ambos respeitem mutexes globais de sincronização de SMBus no Windows (como `Global\Access_SMBUS.HTP.Method`), leituras e escritas simultâneas em frequência muito alta podem gerar pequenos atrasos ou falha pontual em um controlador isolado.
- **Mitigações no HwPanel:**
  - Seleção de modo (`Direct` / fallback `Static`) feita apenas uma vez por sessão de conexão, evitando reconfigurar o modo a cada atualização de cor.
  - Isolamento de falhas por dispositivo (uma falha transitória na GPU não impede a atualização da RAM e vice-versa).
  - Reconexão automática com *backoff* escalonado (`1s → 2s → 5s → máx. 10s`) caso o servidor OpenRGB seja reiniciado.

---

## 4. Diagnóstico e Validação via CLI (`tools/rgb_test.py`)

Com o ambiente virtual ativado (ou chamando `.venv\Scripts\python.exe`) a partir da pasta `hwpanel/`:

1. **Listar dispositivos e modos reais detectados pelo OpenRGB:**
   ```powershell
   .\.venv\Scripts\python.exe tools\rgb_test.py --list
   ```
   *(Use a saída deste comando para confirmar os nomes exatos dos modos suportados pela XPG D35 e pela Gigabyte RX 7600.)*

2. **Aplicar uma cor fixa em hexadecimal (`RRGGBB` ou `#RRGGBB`) apenas em `DRAM` e `GPU`:**
   ```powershell
   .\.venv\Scripts\python.exe tools\rgb_test.py --color ff0000
   .\.venv\Scripts\python.exe tools\rgb_test.py --color "#0000ff"
   ```

3. **Demonstrar o gradiente térmico (`40 °C` azul → `85 °C` vermelho):**
   ```powershell
   .\.venv\Scripts\python.exe tools\rgb_test.py --gradient-demo
   ```

4. **Apagar os LEDs de `DRAM` e `GPU` (`RGB(0, 0, 0)`):**
   ```powershell
   .\.venv\Scripts\python.exe tools\rgb_test.py --off
   ```
