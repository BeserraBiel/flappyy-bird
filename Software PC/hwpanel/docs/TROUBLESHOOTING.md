# Guia de Solução de Problemas (Troubleshooting) — HwPanel

Este guia segue o formato **Sintoma → Causa Provável → Solução** para os problemas mais comuns na instalação e operação do **HwPanel** no Windows 10/11 (64 bits).

> **Dica inicial:** Em caso de dúvida, abra o arquivo de log em `%APPDATA%\HwPanel\logs\hwpanel.log` (ou verifique a tela **Status** na interface gráfica) para ler a mensagem exata do backend afetado.

---

## 1. DLL do LibreHardwareMonitor Ausente ou Bloqueada (`Zone.Identifier`)

- **Sintoma:**
  - Status `sensors=ERROR` com mensagem `LibreHardwareMonitorLib.dll não encontrada` ou `System.IO.FileLoadException` / `Operation is not supported (0x80131515)`.
  - Todos os valores de CPU/GPU/RAM aparecem como `N/A`.
- **Causa Provável:**
  - As DLLs do LibreHardwareMonitor ainda não foram copiadas para a pasta `libs/`; ou
  - O Windows marcou as DLLs baixadas da internet com o fluxo NTFS *Mark of the Web* (`Zone.Identifier`), fazendo o .NET CLR recusar o carregamento.
- **Solução:**
  1. Baixe a release oficial (**build `.NET Framework 4.7.2` / `net472`** recomendada) em `https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases`.
  2. Extraia `LibreHardwareMonitorLib.dll` e `HidSharp.dll` para a pasta `libs/` do HwPanel.
  3. Desbloqueie as DLLs no PowerShell dentro da pasta do HwPanel:
     ```powershell
     Unblock-File .\libs\*.dll
     ```
  4. Reinicie o HwPanel como Administrador.

---

## 2. Runtime .NET Ausente ou Incompatível (`netfx` vs `coreclr`)

- **Sintoma:**
  - Erro ao inicializar `pythonnet` / `clr` (ex.: `Failed to load assembly`, `BadImageFormatException` ou falha ao encontrar runtime .NET).
- **Causa Provável:**
  - Foi baixada a build **.NET 8+** do LibreHardwareMonitor, mas o `pythonnet` está tentando carregar com o runtime padrão `.NET Framework` (`netfx`), ou o `.NET Desktop Runtime 8+` não está instalado; ou
  - Arquitetura incompatível (Python 32 bits em vez de 64 bits).
- **Solução:**
  1. **Caminho mais simples (recomendado):** use a build **.NET Framework 4.7.2 (`net472`)** do LibreHardwareMonitor — já inclusa nativamente no Windows 10/11.
  2. Se quiser usar a build **.NET 8+**, instale o *.NET Desktop Runtime 8 (x64)* da Microsoft e defina antes de abrir o HwPanel:
     ```powershell
     $env:HWPANEL_DOTNET_RUNTIME = "coreclr"
     ```
  3. No modo desenvolvimento, confirme que o Python é **64 bits**:
     ```powershell
     .\.venv\Scripts\python.exe -c "import platform; print(platform.architecture())"
     ```

---

## 3. Erro de Privilégio de Administrador

- **Sintoma:**
  - O HwPanel encerra com código `2` (ou exibe diálogo *Privilégio de Administrador Necessário*); ou
  - Em modo `--allow-non-admin`, a temperatura da CPU (`Core (Tctl/Tdie)`) aparece como `N/A`.
- **Causa Provável:**
  - O driver de modo kernel do LibreHardwareMonitor exige elevação de Administrador para ler registradores MSR da CPU e sensores SuperIO da placa-mãe.
- **Solução:**
  1. No executável `HwPanel.exe`, aceite o prompt UAC ao abrir (ou clique com botão direito → **Executar como administrador**).
  2. No modo desenvolvimento, abra o **Windows PowerShell como Administrador** antes de executar `python app.py`.
  3. Para testar apenas a interface/RGB/OSD sem elevação (com sensores degradados), use `python app.py --allow-non-admin`.

---

## 4. GPU Errada Detectada (iGPU Vega do Ryzen 5700G em vez da RX 7600) ou Campos GPU `N/A`

- **Sintoma:**
  - Temperaturas/clocks da GPU aparecem como `N/A` mesmo com a RX 7600 instalada; ou
  - Você trocou de placa de vídeo e o filtro padrão não corresponde ao novo modelo.
- **Causa Provável:**
  - O HwPanel aplica o filtro `gpu_name_filter = "RX 7600"` (*case-insensitive*) para ignorar deliberadamente a iGPU `AMD Radeon(TM) Graphics` (Vega) do Ryzen 7 5700G. Se o nome reportado pelo LHM for diferente (ou se o PC tiver outra GPU), nenhum dispositivo casa com o filtro.
- **Solução:**
  1. Execute o diagnóstico de sensores como Administrador:
     ```powershell
     .\.venv\Scripts\python.exe tools\dump_sensors.py
     ```
  2. Verifique o nome exato listado em `HardwareType=GpuAmd` (ou `GpuNvidia` / `GpuIntel`).
  3. Ajuste `"gpu_name_filter"` no arquivo `%APPDATA%\HwPanel\config.json` para uma substring que identifique unicamente sua GPU dedicada.

---

## 5. OpenRGB Não Detecta a RAM (XPG D35) ou a GPU (RX 7600)

- **Sintoma:**
  - O status `rgb` está `OK` (ou `DISCONNECTED`), mas a lista de dispositivos na tela **RGB** está vazia ou mostra apenas a GPU sem a RAM (ou vice-versa).
- **Causa Provável:**
  - O OpenRGB foi aberto sem privilégio de Administrador (impedindo acesso ao barramento SMBus/I2C);
  - O servidor SDK (`127.0.0.1:6742`) não foi iniciado; ou
  - Os dispositivos não aparecem na própria aba *Devices* do OpenRGB.
- **Solução:**
  1. Feche completamente o OpenRGB e abra `OpenRGB.exe` **como Administrador**.
  2. Verifique na aba **Devices** do OpenRGB se a RAM e a GPU aparecem e respondem a mudança manual de cor.
     - *Importante:* se o próprio OpenRGB não detectar o dispositivo, o HwPanel não conseguirá controlá-lo.
  3. Na aba **SDK Server**, confirme a porta **`6742`** e clique em **Start Server** (status *Online*).
  4. Teste no terminal:
     ```powershell
     .\.venv\Scripts\python.exe tools\rgb_test.py --list
     ```

---

## 6. Conflito de Barramento SMBus (Cintilação de LEDs ou Falhas Intermitentes)

- **Sintoma:**
  - LEDs da RAM piscam (*flickering*), voltam para a cor anterior sozinhos, travam em uma cor ou geram erros intermitentes no log do OpenRGB/LHM.
- **Causa Provável:**
  - Conflito de acesso simultâneo ao barramento SMBus/I2C com softwares RGB proprietários (**XPG Prime**, **Gigabyte Control Center / RGB Fusion**, **MSI Center / Mystic Light**, **Armoury Crate**, **iCUE**, **SignalRGB**); ou
  - Polling muito rápido simultâneo entre LHM e OpenRGB.
- **Solução:**
  1. Feche e desative os serviços em segundo plano de todos os softwares RGB proprietários concorrentes (*XPG Prime*, *GCC/RGB Fusion*, *MSI Center/Mystic Light*).
  2. Em **Configurações** no HwPanel, aumente o **Intervalo de Atualização** de `1.0s` para **`2.0s`** e clique em **Salvar**.
  3. Evite rodar HWiNFO64 com *SMBus Support* ativo ao mesmo tempo que o OpenRGB e o HwPanel.

---

## 7. RTSS Não Exibe Texto ou Conflito com Slot 0 (MSI Afterburner)

- **Sintoma:**
  - O jogo está aberto, mas o texto do HwPanel não aparece na tela; ou `osd=DISCONNECTED` / `osd=ERROR`.
- **Causa Provável:**
  - O **RivaTuner Statistics Server (RTSS)** não está aberto;
  - A opção **Show On-Screen Display** está desligada no RTSS;
  - Todos os slots livres (`1..7`) estão ocupados por outros programas (o HwPanel nunca invade o slot `0` reservado ao MSI Afterburner); ou
  - O jogo usa anti-cheat de kernel que bloqueia o hook do RTSS.
- **Solução:**
  1. Confirme que o RTSS está em execução na bandeja do sistema e que **Show On-Screen Display** está em **ON**.
  2. Na tela **OSD** do HwPanel, confirme que o OSD está habilitado e ao menos uma métrica está marcada.
  3. Inspecione os slots ocupados no RTSS:
     ```powershell
     .\.venv\Scripts\python.exe tools\osd_test.py --inspect
     ```
  4. Teste em um benchmark ou jogo single-player sem anti-cheat (consulte o aviso de Anti-Cheat no [`docs/USER_GUIDE.md`](USER_GUIDE.md)).

---

## 8. Bloqueio por Antivírus, Windows Defender ou SmartScreen

- **Sintoma:**
  - Windows SmartScreen exibe *"O Windows protegeu o computador"* ao abrir `HwPanel.exe`; ou
  - Windows Defender bloqueia o carregamento do driver `WinRing0x64.sys` do LibreHardwareMonitor (*Vulnerable Driver Blocklist* / HVCI).
- **Causa Provável:**
  - Executáveis PyInstaller sem certificado digital comercial acionam o SmartScreen em PCs novos.
  - Versões mais antigas do LibreHardwareMonitor usam `WinRing0x64.sys`, listado na *Vulnerable Driver Blocklist* do Windows 11.
- **Solução:**
  1. **SmartScreen (apenas para executáveis compilados por você ou de fonte confiável):** clique em **Mais informações** → **Executar assim mesmo**.
  2. **Driver do LHM bloqueado pelo Defender/HVCI:** baixe uma release recente do LibreHardwareMonitor (`>= 0.9.4+` com suporte a `PawnIO`) e substitua as DLLs em `libs/`.
  3. **Nunca** desative permanentemente o Windows Defender; se necessário para build local, crie uma exclusão apenas para a pasta `C:\Program Files\HwPanel`.

---

## 9. Arquivo de Configuração Corrompido (`config.json`)

- **Sintoma:**
  - Banner de aviso na interface informando *"Configuração corrompida ou inválida em ... Usando valores padrão de segurança"*.
- **Causa Provável:**
  - Edição manual com erro de sintaxe JSON, tipo inválido ou queda de energia durante gravação externa.
- **Solução:**
  1. O HwPanel continua funcionando normalmente usando valores padrão seguros.
  2. Para limpar o aviso, ajuste suas preferências na tela **Configurações** e clique em **Salvar Configurações** (isso sobrescreve atomicamente `%APPDATA%\HwPanel\config.json` com um JSON válido).
  3. Alternativamente, feche o HwPanel e apague `%APPDATA%\HwPanel\config.json`.

---

## 10. Interface Borrada ou Cortada (DPI / Múltiplos Monitores)

- **Sintoma:**
  - Fontes levemente borradas ou elementos apertados em monitores 1440p/4K com escala 125% ou 150%.
- **Causa Provável:**
  - Mudança de monitor com escalas DPI diferentes em tempo real ou configuração de compatibilidade de DPI do Windows sobrescrevendo o app.
- **Solução:**
  1. Clique com o botão direito em `HwPanel.exe` → **Propriedades** → aba **Compatibilidade** → **Alterar configurações de DPI alto**.
  2. Certifique-se de que nenhuma substituição forçada de escala (*Sistema (Avançado)*) esteja quebrando a renderização nativa, ou teste marcar **Substituir o ajuste de DPI alto → Aplicativo**.
  3. Redimensione a janela ou reinicie o HwPanel após alterar a escala do monitor no Windows.

---

## 11. Atalho Global em Conflito ou Não Responde (Fase 7)

- **Sintoma:**
  - Ao salvar ou iniciar o HwPanel, aparece um aviso indicando falha ao registrar um atalho global (ex.: `Ctrl+Alt+O` ou `Ctrl+Alt+C`); ou
  - Pressionar o atalho não alterna o OSD / Overlay Compacto.
- **Causa Provável:**
  - Outro aplicativo do Windows já registrou exatamente a mesma combinação de teclas via Win32 `RegisterHotKey` (muito comum com **AMD Software: Adrenalin Edition**, **NVIDIA App / GeForce Experience**, **Discord** ou utilitários de captura de tela);
  - Duas ações do HwPanel foram configuradas com o mesmo atalho; ou
  - O formato digitado não corresponde a um atalho válido (ex.: sem modificador ou tecla desconhecida).
- **Solução:**
  1. Abra **Configurações** → **Atalhos Globais**.
  2. Troque a combinação em conflito por outra livre (por exemplo, `Ctrl+Alt+F9`, `Ctrl+Shift+O` ou `Ctrl+Alt+F10`) — ou deixe o campo em branco para desativar esse atalho.
  3. Clique em **Salvar Configurações** e confirme que o aviso desapareceu.
  4. Verifique `%APPDATA%\HwPanel\logs\hwpanel.log` caso queira ver qual combinação específica foi rejeitada pelo Windows.

---

## 12. Ícone na Bandeja do Sistema (System Tray) Não Aparece ou `pystray` Indisponível

- **Sintoma:**
  - A opção de bandeja está ativa, mas o ícone do HwPanel não aparece perto do relógio do Windows; ou
  - O log registra aviso sobre `pystray` / `Pillow` indisponível e o botão `X` encerra a janela diretamente.
- **Causa Provável:**
  - O Windows ocultou o ícone na seta **`^`** (*Mostrar ícones ocultos*) da barra de tarefas; ou
  - No modo desenvolvimento, os pacotes `pystray` ou `pillow` não estão instalados na `.venv` (nesse caso o HwPanel faz fallback seguro para janela normal sem travar).
- **Solução:**
  1. Clique na seta **`^`** ao lado do relógio do Windows e arraste o ícone do **HwPanel** para a barra visível (ou ative-o em **Configurações do Windows → Personalização → Barra de tarefas → Outros ícones da bandeja do sistema**).
  2. No modo desenvolvimento, verifique se `pystray` e `pillow` estão presentes:
     ```powershell
     .\.venv\Scripts\python.exe -c "import pystray, PIL; print('OK')"
     ```
  3. Caso estejam ausentes no ambiente dev, reinstale as dependências do projeto (`pip install -r requirements.txt`) e reinicie o HwPanel.

---

## 13. Overlay Compacto Sumiu Após Desconectar Monitor ou Não Aparece em Jogo Tela Cheia

- **Sintoma:**
  - O Overlay Compacto foi movido para um 2º monitor e, após desconectar esse monitor, não aparece na tela; ou
  - O Overlay Compacto funciona na área de trabalho, mas desaparece ao abrir um jogo.
- **Causa Provável:**
  - As coordenadas `(x, y)` salvas em `compact` apontavam para um monitor que não está mais conectado; ou
  - O jogo está rodando em modo **Tela Cheia Exclusiva (*Exclusive Fullscreen*)**, que o Windows coloca acima de qualquer janela flutuante comum.
- **Solução:**
  1. **Monitor desconectado:** O HwPanel detecta coordenadas fora da área virtual ativa e reposiciona o overlay automaticamente no monitor principal ao reabrir ou alternar com `Ctrl+Alt+C`. Se necessário, feche o HwPanel, edite `%APPDATA%\HwPanel\config.json` definindo `"x": null` e `"y": null` dentro de `"compact"`, e reabra.
  2. **Jogos em Tela Cheia:** Altere o jogo para modo **Janela sem Bordas (*Borderless Windowed*)** se quiser usar o Overlay Compacto, ou utilize o **OSD via RTSS** (tela **OSD**), que suporta Tela Cheia Exclusiva.

---

## 14. Não Consigo Arrastar ou Clicar no Overlay Compacto (*Click-Through* Ativo)

- **Sintoma:**
  - O mouse passa direto pelo Overlay Compacto e clica na janela que está atrás dele, impedindo reposicioná-lo.
- **Causa Provável:**
  - A opção **Click-Through** (*atravessar cliques*) do Overlay Compacto está habilitada — comportamento intencional para não atrapalhar o uso de janelas/jogos por baixo do widget.
- **Solução:**
  1. Clique com o botão direito no ícone do **HwPanel na bandeja do sistema** (ou abra a janela principal em **Configurações → Overlay Compacto**).
  2. Desmarque **Click-Through**.
  3. Arraste o Overlay Compacto para a posição desejada e, se preferir, reative o **Click-Through** depois.

---

## 15. Valores Inválidos da Fase 7 no `config.json` (Fallback Automático)

- **Sintoma:**
  - Após editar `%APPDATA%\HwPanel\config.json` manualmente, um campo da Fase 7 (como `theme`, `temp_unit`, `hotkeys`, `active_profile`, `profiles` ou `compact.opacity`) voltou automaticamente ao valor padrão e apareceu um `WARNING` no log.
- **Causa Provável:**
  - Foi informado um valor fora do contrato suportado — por exemplo: `theme="neon"` (aceita apenas `"system"`, `"light"`, `"dark"`), `temp_unit="K"` (aceita apenas `"C"` ou `"F"`), `active_profile` inexistente, `profiles={}` vazio ou `compact.opacity` fora da faixa `0.2` a `1.0`.
- **Solução:**
  1. O HwPanel trata esses valores de forma resiliente, aplicando o padrão seguro sem travar a inicialização.
  2. Ajuste a opção desejada diretamente pela tela **Configurações** da GUI e clique em **Salvar Configurações** para gravar um `config.json` 100% válido.

---

## 16. Wizard de Primeira Execução Detectou Software RGB Conflitante

- **Sintoma:**
  - Durante o Wizard de primeira execução (ou ao reabri-lo em **Configurações**), é exibido um alerta de **software RGB conflitante em execução** (ex.: *XPG Prime*, *Gigabyte Control Center / RGB Fusion*, *MSI Center / Mystic Light*, *Armoury Crate*, *iCUE* ou *SignalRGB*).
- **Causa Provável:**
  - Softwares RGB proprietários acessam diretamente o barramento SMBus/I2C da RAM e da GPU, disputando controle com o OpenRGB e causando cintilação, travamento de cores ou falhas de detecção.
- **Solução:**
  1. Feche o software proprietário indicado (inclusive o ícone na bandeja do sistema).
  2. Para evitar conflitos recorrentes, desative a inicialização automática desse software no Windows (ou desabilite apenas o módulo de iluminação RGB dentro dele).
  3. Clique em **Reverificar** no Wizard e confirme que o aviso de conflito desapareceu antes de iniciar o SDK Server do OpenRGB.
