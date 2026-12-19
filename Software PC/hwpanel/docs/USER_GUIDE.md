# Guia do Usuário — HwPanel

O **HwPanel** é um painel unificado para Windows que reúne **monitoramento de hardware** (CPU, GPU e RAM), **iluminação RGB reativa à temperatura** e **overlay em jogos (OSD)** em uma única interface leve.

---

## 1. Pré-requisitos

Antes de usar o HwPanel, verifique os itens abaixo:

1. **Sistema Operacional:** Windows 10 ou Windows 11 **64 bits**.
2. **Privilégio de Administrador:** O HwPanel solicita elevação (prompt UAC) ao abrir. Isso é necessário para que o **LibreHardwareMonitor** leia os sensores térmicos da CPU e da placa-mãe.
3. **DLLs do LibreHardwareMonitor (obrigatório para sensores):**
   - Baixe a release oficial (build **.NET Framework 4.7.2 / `net472`** recomendada) em:
     `https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases`
   - Copie `LibreHardwareMonitorLib.dll` e `HidSharp.dll` para a pasta `libs/` dentro do diretório do HwPanel.
   - Clique com o botão direito em cada DLL → **Propriedades** → marque **Desbloquear** (ou execute `Unblock-File .\libs\*.dll` no PowerShell).
4. **OpenRGB (opcional — necessário apenas para controle RGB):**
   - Instale o [OpenRGB](https://openrgb.org/) e abra-o **como Administrador** ao menos na primeira vez para detectar seus componentes (ex.: RAM XPG D35 e GPU Gigabyte RX 7600).
   - Na aba **SDK Server** do OpenRGB, clique em **Start Server** na porta **`6742`** (ou inicie com `OpenRGB.exe --server --server-port 6742`).
   - Feche softwares RGB proprietários concorrentes (*XPG Prime*, *Gigabyte Control Center / RGB Fusion*, *MSI Center / Mystic Light*).
5. **RivaTuner Statistics Server — RTSS (opcional — necessário apenas para OSD em jogos):**
   - Instale e mantenha o **RTSS** aberto na bandeja do sistema.
   - O HwPanel respeita o **slot 0** (usado pelo MSI Afterburner) e usa automaticamente um slot próprio (`HwPanel`).

> **Nota:** Todos os módulos são independentes. Se o OpenRGB ou o RTSS estiverem fechados, o HwPanel continua exibindo o Dashboard normalmente e reconecta automaticamente assim que você abrir esses programas.

---

## 2. Aviso Importante sobre Anti-Cheat de Kernel

> **ATENÇÃO — LEIA ANTES DE ABRIR JOGOS ONLINE COMPETITIVOS:**
>
> O HwPanel utiliza dois componentes que interagem com camadas sensíveis do Windows:
> 1. **LibreHardwareMonitor:** carrega um driver de modo kernel (`WinRing0` ou `PawnIO`) para leitura de sensores de hardware.
> 2. **RivaTuner Statistics Server (RTSS):** injeta hooks gráficos (DirectX/Vulkan/OpenGL) para desenhar o overlay OSD sobre jogos.
>
> **Jogos com anti-cheat em nível de kernel** — como **Riot Vanguard** (*Valorant*, *League of Legends*), **Easy Anti-Cheat (EAC)**, **BattlEye**, **EA Javelin** e **Ricochet** — podem:
> - Bloquear o overlay do RTSS;
> - Impedir a abertura do jogo enquanto drivers de monitoramento estiverem carregados; ou
> - Sinalizar ferramentas de monitoramento/overlay durante partidas competitivas.
>
> **Boas práticas obrigatórias:**
> - **Feche o HwPanel** (e o RTSS, se necessário) antes de iniciar jogos competitivos protegidos por anti-cheat de kernel.
> - Para testar o OSD com segurança, utilize a área de trabalho, benchmarks (*3DMark*, *Unigine Superposition/Heaven*) ou **jogos single-player offline sem anti-cheat**.
> - O HwPanel **não** injeta código em jogos e **não** modifica memória de processos de jogos; ainda assim, a política de cada anti-cheat é controlada exclusivamente pela desenvolvedora do jogo.

---

## 3. Instalação e Primeiro Acesso

### Versão Empacotada (`HwPanel.exe`)
1. Extraia ou instale o HwPanel preferencialmente em `C:\Program Files\HwPanel\`.
2. Verifique se `LibreHardwareMonitorLib.dll` e `HidSharp.dll` estão presentes em `C:\Program Files\HwPanel\libs\`.
3. Dê duplo clique em `HwPanel.exe` e confirme o prompt de Administrador (UAC).
4. Suas configurações e logs são salvos automaticamente em:
   - Configuração: `%APPDATA%\HwPanel\config.json`
   - Logs: `%APPDATA%\HwPanel\logs\hwpanel.log`

---

## 4. Conhecendo as 5 Telas do HwPanel

A navegação principal fica na barra lateral esquerda.

### 4.1 Dashboard
Exibe em tempo real (atualização padrão de 1 segundo):
- **CPU:** Temperatura (`°C`), Carga (`%`) e Potência (`W`).
- **GPU Dedicada (ex.: Radeon RX 7600):** Temperatura Core (`°C`), Hotspot (`°C`), Carga (`%`), Clock (`MHz`) e Potência (`W`).
  - *Nota:* Em sistemas com APU (como Ryzen 7 5700G), a placa integrada Radeon Vega é filtrada automaticamente para não substituir os dados da RX 7600.
- **Memória RAM:** Uso físico atual em `GB` (ignorando memória virtual/paginação).

Campos indisponíveis (por exemplo, sem privilégio Admin ou sensor ausente) exibem `N/A`.

### 4.2 RGB
Controla os LEDs dos dispositivos detectados pelo OpenRGB (**RAM** e **GPU**; a placa-mãe não é alterada):
- **Dispositivos Detectados:** Mostra a lista de dispositivos atualmente conectados via OpenRGB.
- **Modos de Operação:**
  - **Desligado (`Off`):** Apaga os LEDs (`RGB 0, 0, 0`).
  - **Cor Estática (`Static`):** Aplica uma cor fixa escolhida nos controles de Vermelho (R), Verde (G) e Azul (B).
  - **Gradiente Térmico (`Temp Gradient`):** Altera a cor automaticamente do **azul (frio)** ao **vermelho (quente)** conforme a temperatura monitorada.
- **Faixa Térmica (`T_min` / `T_max`):** Define a temperatura mínima (azul puro, padrão `40 °C`) e máxima (vermelho puro, padrão `85 °C`).

### 4.3 OSD (Overlay em Jogos)
Configura o texto enviado em tempo real ao RivaTuner Statistics Server (RTSS):
- **Ativar/Desativar OSD:** Liga ou desliga o envio do texto ao RTSS. Quando desligado, o slot do HwPanel é limpo imediatamente.
- **Seleção de Métricas:** Marque exatamente o que deseja ver na tela:
  - CPU: Temperatura, Carga, Potência
  - GPU: Temperatura, Hotspot, Carga, Clock, Potência
  - RAM: Uso em GB
- **Prévia ao Vivo:** Mostra exatamente a linha de texto puro que está sendo enviada ao RTSS (ex.: `CPU 55C 25% | GPU 62C (HS 74C) 80% | RAM 12.4GB`).

### 4.4 Status e Diagnóstico
Mostra a saúde operacional de cada subsistema:
- **Sensores (LHM):** `OK`, `STARTING`, `DISCONNECTED` ou `ERROR`, com mensagem de diagnóstico.
- **RGB (OpenRGB):** Estado da conexão com `127.0.0.1:6742` e número de reconexões automáticas.
- **OSD (RTSS):** Estado da memória compartilhada `RTSSSharedMemoryV2` e número de reconexões.
- **Privilégio Admin:** Indica se o processo está rodando elevado.
- **Aviso Anti-Cheat:** Lembrete permanente sobre jogos competitivos.

### 4.5 Configurações
Permite personalizar o comportamento geral e persistir suas preferências:
- **Intervalo de Atualização:** Frequência de leitura e atualização em segundos (padrão `1.0s`; aumente para `2.0s` se notar sensibilidade no barramento SMBus da RAM RGB).
- **Habilitar/Desabilitar Backends:** Liga ou desliga individualmente Sensores, RGB e OSD.
- **Integração OpenRGB:** Caminho opcional do `OpenRGB.exe` e opção para iniciar o servidor SDK automaticamente junto com o HwPanel.
- **Comportamento da Janela e Bandeja (Tray):**
  - *Iniciar minimizado*
  - *Minimizar para a bandeja do sistema (System Tray)*
- **Aparência e Unidade:** Tema (**Sistema**, **Claro** ou **Escuro**) e unidade de temperatura (**`°C`** ou **`°F`**).
- **Atalhos Globais e Perfis:** Personalização de combinações de teclas e gerenciamento dos perfis (**Desktop**, **Jogo** ou personalizados).
- **Assistente Inicial (Wizard):** Botão para reabrir o Wizard de verificação de pré-requisitos a qualquer momento.
- **Iniciar com o Windows (Autostart):** Configura a inicialização automática no login do Windows.
- **Salvar Configurações:** Grava permanentemente em `%APPDATA%\HwPanel\config.json`.
- **Restaurar Padrões:** Retorna todas as opções aos valores de fábrica.

---

## 5. Recursos de Produtividade e Experiência de Uso (Fase 7)

### 5.1 Assistente de Primeira Execução (Wizard)
Na primeira vez em que você abre o HwPanel (ou quando `"first_run_done": false`), o **Wizard de Primeira Execução** é exibido automaticamente para guiar a configuração inicial:
1. **Verificação de Pré-requisitos:** Checa automaticamente privilégio de Administrador, presença das DLLs do LibreHardwareMonitor em `libs/`, disponibilidade do servidor SDK do OpenRGB (`127.0.0.1:6742`) e status do RTSS.
2. **Detecção de Conflitos RGB:** Avisa caso algum software RGB proprietário concorrente (*XPG Prime*, *Gigabyte Control Center / RGB Fusion*, *MSI Center / Mystic Light*, *Armoury Crate*, *iCUE*, *SignalRGB*) esteja rodando em segundo plano.
3. **Preferências Iniciais:** Permite confirmar tema, unidade de temperatura e perfil inicial antes de entrar no Dashboard.

Após concluir o Wizard, ele não será aberto novamente nas próximas execuções. Para executá-lo outra vez (por exemplo, após trocar de GPU ou instalar o OpenRGB), acesse **Configurações** → **Executar Assistente Inicial**.

### 5.2 Bandeja do Sistema (System Tray)
Com a opção **Minimizar para a bandeja** ativa em **Configurações**, clicar no botão `X` da janela principal oculta o HwPanel na área de notificação do Windows mantendo sensores, RGB, OSD e atalhos funcionando em segundo plano.

Clicando com o botão direito no ícone do HwPanel na bandeja, você acessa ações rápidas com **checkmarks dinâmicos** que refletem o estado atual em tempo real:
- **Abrir / Ocultar HwPanel:** Restaura ou oculta a janela principal.
- **OSD (RTSS):** Liga ou desliga o overlay em jogos (com checkmark indicando se está ativo).
- **Overlay Compacto:** Exibe ou oculta o widget flutuante de métricas.
- **Perfis (`Desktop` / `Jogo` / personalizados):** Alterna instantaneamente de perfil (com checkmark no perfil ativo).
- **Desligar RGB:** Apaga os LEDs imediatamente.
- **Sair:** Encerra o HwPanel de forma limpa (limpando o slot do RTSS e apagando os LEDs se `rgb_off_on_exit` estiver ativo).

### 5.3 Atalhos Globais (Hotkeys)
O HwPanel suporta atalhos globais do Windows que funcionam mesmo com a janela minimizada na bandeja ou com outros aplicativos/jogos em foco:

| Ação | Atalho Padrão | Descrição |
| :--- | :--- | :--- |
| **Alternar OSD (`toggle_osd`)** | `Ctrl+Alt+O` | Liga ou desliga o texto do HwPanel no RTSS. |
| **Alternar Overlay Compacto (`toggle_compact`)** | `Ctrl+Alt+C` | Mostra ou oculta a janela flutuante compacta. |
| **Desligar RGB (`rgb_off`)** | *(desativado por padrão)* | Apaga os LEDs RGB imediatamente. |

**Como alterar ou desativar um atalho:**
1. Abra **Configurações** → seção **Atalhos Globais**.
2. Informe a nova combinação desejada (formato `Modificador+Tecla`, ex.: `Ctrl+Alt+R`, `Ctrl+Shift+F9`) ou deixe o campo em branco para desativar o atalho.
3. Clique em **Salvar Configurações**.
   - Se a combinação já estiver reservada por outro programa (como *AMD Adrenalin* ou *GeForce/NVIDIA App*), o HwPanel exibirá um aviso sem travar — basta escolher outra combinação livre.

### 5.4 Perfis (Desktop e Jogo)
Perfis permitem alternar com um clique entre conjuntos completos de **modo RGB + estado e métricas do OSD**:
- **Desktop (padrão):** RGB em cor estática azul (`0, 120, 255`) e OSD desligado.
- **Jogo:** RGB em gradiente térmico (`40 °C` → `85 °C`) e OSD ligado exibindo `CPU Temp`, `GPU Temp` e `GPU Load`.

**Como alternar ou criar perfis:**
- Para **alternar**, selecione o perfil desejado no seletor de perfis da interface principal ou pelo menu da **bandeja do sistema**.
- Para **salvar um perfil**, ajuste o RGB e o OSD do jeito que preferir, informe o nome do perfil (novo ou existente) e clique em **Salvar Perfil**, seguido de **Salvar Configurações** para gravar em `%APPDATA%\HwPanel\config.json`.

### 5.5 Tema (Claro / Escuro / Sistema) e Unidade de Temperatura (`°C` / `°F`)
Em **Configurações**, você pode personalizar:
- **Tema da Interface:**
  - **Sistema (`system`):** Acompanha automaticamente o modo claro/escuro do Windows.
  - **Claro (`light`)** ou **Escuro (`dark`):** Fixa a paleta de cores em toda a interface, incluindo os gráficos/medidores em Canvas.
- **Unidade de Temperatura:**
  - **`°C` (Celsius, padrão)** ou **`°F` (Fahrenheit):** A troca atualiza instantaneamente o **Dashboard**, os gráficos **Canvas**, o **Overlay Compacto** e o texto enviado ao **OSD do RTSS**.

### 5.6 Overlay Compacto
O **Overlay Compacto** é uma pequena janela flutuante e sempre visível que exibe métricas essenciais (por padrão `CPU Temp`, `GPU Temp` e `GPU Load`) diretamente na área de trabalho ou em um **2º monitor**.

- **Como abrir/fechar:** Pressione **`Ctrl+Alt+C`**, clique na opção correspondente na barra/bandeja ou habilite em **Configurações**.
- **Personalização:**
  - **Posição:** Arraste a janela para qualquer ponto do monitor principal ou secundário; a posição `(x, y)` é salva automaticamente. Se o 2º monitor for desconectado, o HwPanel reposiciona o overlay automaticamente para a área visível do monitor principal.
  - **Opacidade:** Ajustável entre `20%` (`0.2`) e `100%` (`1.0`, padrão `0.9`).
  - **Sempre no topo (`Always on Top`):** Mantém o widget acima das janelas comuns.
  - **Click-Through (atravessar cliques):** Quando ativo, os cliques do mouse atravessam o overlay para a janela abaixo dele. Para voltar a arrastá-lo, desative o *Click-Through* pela bandeja ou pelas Configurações.
  - **Métricas exibidas:** Escolha exatamente quais sensores aparecem no widget.

> **Limitação conhecida — Jogos em Tela Cheia Exclusiva (*Exclusive Fullscreen*):**
> O Overlay Compacto é uma janela flutuante do Windows (sem injeção gráfica em DirectX/Vulkan). Por isso, ele aparece sobre a área de trabalho e sobre jogos em modo **Janela** ou **Janela sem Bordas (*Borderless Windowed*)**, mas **não** consegue se sobrepor a jogos executados em modo **Tela Cheia Exclusiva (*Exclusive Fullscreen*)**. Para ver métricas sobre jogos em Tela Cheia Exclusiva, utilize o **OSD via RTSS** (tela **OSD**).

---

## 6. Como Configurar o Autostart (Iniciar com o Windows)

1. Abra a tela **Configurações** no HwPanel (executando como Administrador).
2. Ative a opção **Iniciar com o Windows**.
3. Clique em **Salvar Configurações**.

O HwPanel cria uma tarefa no **Agendador de Tarefas do Windows** (*Task Scheduler*) configurada para executar no logon com privilégios elevados, evitando que o prompt UAC bloqueie a inicialização automática. Para desativar, basta desmarcar a opção e salvar novamente.

---

## 7. Precisa de Ajuda?

Consulte o guia de solução de problemas em [`docs/TROUBLESHOOTING.md`](TROUBLESHOOTING.md) ou verifique os registros detalhados em `%APPDATA%\HwPanel\logs\hwpanel.log`.
