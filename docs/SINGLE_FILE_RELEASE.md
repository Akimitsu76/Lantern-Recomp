# Arquivos únicos para Releases

Os assets executáveis obrigatórios de uma release são:

- `AsterNative-windows-x64.exe` — executável Windows com recursos embutidos;
- `AsterNative-linux-x86_64.AppImage` — AppImage Linux com recursos embutidos;
- `SHA256SUMS` — checksums de todos os assets da mesma revisão.

Também podem ser publicados os ZIPs `LanternRecomp-v<versão>-<plataforma>.zip`
para instalação pelo RecompLauncher e `LEIA-ME-ATUALIZACAO.md`. Os ZIPs contêm o
mesmo executável da plataforma e `recomplauncher.json` na raiz. Não misture assets
ou checksums de tags diferentes.

Launchers anteriores à aba **Atualizações** precisam ser substituídos manualmente
uma vez. Depois disso, releases compatíveis podem ser instalados pela interface,
que preserva dump, saves e preferências. O `.exe` único não depende de `app` ou
`_internal` ao lado. Os arquivos não são assinados digitalmente e o jogo não está
incluído.

O primeiro uso instala recursos públicos em `%LOCALAPPDATA%/AsterNative/app`
(Windows) ou `${XDG_DATA_HOME:-~/.local/share}/aster-native/app` (Linux). Os dados
persistentes ficam em `.aster` dentro dessa pasta. `ASTER_DATA_HOME` permite
escolher uma pasta de dados distinta.

## Procedimento atual

Use [RELEASE_PROCESS.md](RELEASE_PROCESS.md) como fonte do procedimento de versão,
build, checksum, verificação e publicação. O comando central é:

```sh
python3 scripts/release.py --help
```

Em resumo, acrescente `--single-file` a `scripts/package_launcher.py` por meio de
`scripts/release.py build`. Esse wrapper também executa o artefato com `--version`
e vincula a evidência ao hash do arquivo. A publicação exige evidências dos dois
sistemas e confere os digests remotos após o upload.

No Linux, forneça `--appimagetool` e `--appimage-runtime`, além do Python portátil,
CMake/Ninja e runtime Tk exigidos pelo empacotamento. O arquivo
`appimage-runtime-LICENSE` deve estar ao lado do runtime. Os binários oficiais
AppImage usados originalmente foram verificados com:

- AppImage/appimagetool, continuous, x86_64: SHA-256
  `95cbe7cce9717fce90c484e34052ee7c7f1d7635b33c12525b4776826a7d29b6`;
- AppImage/type2-runtime, continuous, runtime-x86_64: SHA-256
  `617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46`.

A tag `continuous` pode mudar: confira sempre os hashes das ferramentas de build.
Esses hashes identificam dependências de empacotamento, não os launchers publicados.

O empacotamento fixa SquashFS **gzip**, compatível com o runtime AppImage usado
pelo projeto. Não use Zstandard com esse runtime: ele impede a extração sem FUSE.
O AppImage pode ser aberto com FUSE ou com:

```sh
APPIMAGE_EXTRACT_AND_RUN=1 ./AsterNative-linux-x86_64.AppImage
```

Workers usam extração automática para evitar depender de uma montagem antiga.

## Escopo e validação

A distribuição usa uma lista explícita de fontes/recursos públicos. `.aster`, dumps,
saves, texturas extraídas/HD, código gerado do jogo e builds locais nunca entram no
pacote. `PACKAGE.json` contém os hashes dos arquivos distribuídos. Consulte
`LICENSES` e `THIRD_PARTY_NOTICES.md`.

Trocar apenas o executável não atualiza o backend compilado. O usuário deve usar
**Gerar port/Atualizar port**; saves e cache são preservados e o build anterior fica
em outra pasta. Atalhos/Steam também precisam apontar para o launcher novo.

Testes de interface sob Wine não certificam o jogo em Windows real. Smoke de versão,
smoke gráfico, testes automatizados e validação de gameplay são evidências distintas
e devem ser descritos sem extrapolação nas notas da release. Hashes e resultados de
releases antigas permanecem apenas em seus documentos históricos.
