# Aster Native

Launcher experimental para **Green Lantern: Rise of the Manhunters (Xbox 360)**.

Extraia a imagem do disco (.iso) ou a pasta com `default.xex`, selecione no launcher, clique em **Gerar port/Atualizar port** e depois em **Jogar**.

---

## 📸 Capturas de tela

<div align="center">
  <img src="https://raw.githubusercontent.com/Akimitsu76/Lantern-Recomp/main/docs/screenshots/launcher-graphics.png" width="700" alt="Aba Gráficos do launcher">
  <p><b>Figura 1.</b> Aba Gráficos — presets (Baixa/Média/Alta/Ultra/Personalizada) e alvos de FPS (30/60/120/240).</p>
</div>

<div align="center" style="margin-top: 30px;">
  <img src="https://raw.githubusercontent.com/Akimitsu76/Lantern-Recomp/main/docs/screenshots/gameplay-240fps.png" width="700" alt="Gameplay rodando a 240 FPS">
  <p><b>Figura 2.</b> Gameplay rodando a 240 FPS com VSync desligado.</p>
</div>

---

## 🚀 Como usar

| Passo | Ação |
|-------|------|
| 1 | Baixe o [AppImage Linux](https://github.com/Akimitsu76/Lantern-Recomp/releases/latest/download/AsterNative-linux-x86_64.AppImage) ou o [EXE Windows](https://github.com/Akimitsu76/Lantern-Recomp/releases/latest/download/AsterNative-windows-x64.exe) |
| 2 | Dê permissão de execução: `chmod +x AsterNative-linux-x86_64.AppImage` |
| 3 | Execute o AppImage: `./AsterNative-linux-x86_64.AppImage` <br>Se aparecer erro de FUSE, use: `APPIMAGE_EXTRACT_AND_RUN=1 ./AsterNative-linux-x86_64.AppImage` |
| 4 | Abra o launcher e selecione a pasta com `default.xex` (dump do Xbox 360) |
| 5 | Clique em **Gerar port/Atualizar port** |
| 6 | Ajuste preset, FPS e outras opções na aba Gráficos |
| 7 | Clique em **Jogar** |

---

## 📦 Releases

| Versão | Tipo | Baixar |
|--------|------|--------|
| **v0.1.4-rc.18** | Pré-release | [AppImage Linux](https://github.com/Akimitsu76/Lantern-Recomp/releases/download/v0.1.4-rc.18/AsterNative-linux-x86_64.AppImage) · [EXE Windows](https://github.com/Akimitsu76/Lantern-Recomp/releases/download/v0.1.4-rc.18/AsterNative-windows-x64.exe) |
| **v0.1.4-rc.17** | Pré-release | [AppImage Linux](https://github.com/Akimitsu76/Lantern-Recomp/releases/download/v0.1.4-rc.17/AsterNative-linux-x86_64.AppImage) · [EXE Windows](https://github.com/Akimitsu76/Lantern-Recomp/releases/download/v0.1.4-rc.17/AsterNative-windows-x64.exe) |

Verifique os arquivos com `sha256sum -c SHA256SUMS`.

---

## ⚙️ Requisitos

- **Linux:** distribuição suportada, PolicyKit, drivers Vulkan
- **Windows:** WinGet, drivers Vulkan (testado via Wine)
- **Jogo:** imagem de disco (.iso) ou pasta extraída com `default.xex` (EUA ou Europa)

---

## 📚 Documentação

- [Instalação detalhada](docs/PORTABLE_BUILD.md)
- [Notas do launcher](docs/LAUNCHER.md)
- [Atualizações do launcher](docs/LAUNCHER_UPDATES.md)
- [Texturas HD](docs/HD_TEXTURES.md)
- [Preparação de shaders](docs/SHADER_PREPARATION.md)
- [SDK espacial Windows](docs/WINDOWS_SPATIAL_SDK.md)

---

## ⚠️ Limitações

- Executáveis **não assinados** digitalmente
- O **jogo não está incluído** — use **Gerar port/Atualizar port** no launcher
- Windows testado via Wine; Windows real não validado
- Pré-release experimental: use com cautela em perfis de produção

---

<div align="center">
  <sub>Desenvolvido por <b>Akimitsu76</b> · <a href="https://github.com/Akimitsu76/Lantern-Recomp/releases">Ver todas as releases</a></sub>
</div>
