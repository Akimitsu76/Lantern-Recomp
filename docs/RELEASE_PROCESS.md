# Versionamento, build e publicação

Este é o procedimento atual para novas releases. Notas `RELEASE_v*.md` e relatórios
antigos são históricos: suas versões e hashes não devem ser reescritos.

## Fonte única de versão

- `__version__.py` contém a versão visível do launcher, sem o prefixo `v` da tag.
- `native_port/__init__.py` importa esse valor; nenhum outro módulo redefine a versão.
- `pyproject.toml` obtém dinamicamente o mesmo valor e o normaliza para PEP 440.
  Exemplo: `0.1.4-rc.18` no launcher e `0.1.4rc18` no pacote Python.
- `uv.lock` não fixa outra versão para o projeto editável.
- O bloco `VERSAO_ATUAL` do `README.md` é atualizado pelo mesmo comando.
- A tag é sempre `v` seguida da versão do launcher, por exemplo `v0.1.4-rc.18`.

Não edite versões separadamente em `native_port`, `pyproject.toml`, `uv.lock` ou README.

## 1. Preparar a versão

Na raiz do projeto:

```sh
# Próxima release candidate: rc.18 -> rc.19
python3 scripts/release.py bump rc

# Ou definir um valor exato
python3 scripts/release.py set 0.1.4-rc.19

# Conferir código, metadados, README e tag pretendida
python3 scripts/release.py check --tag v0.1.4-rc.19
```

Também existem `bump patch`, `bump minor`, `bump major` e `bump stable`.
O incremento é uma ação explícita de preparação: **cada build não muda a versão
automaticamente**, pois builds repetidos da mesma revisão precisam continuar na mesma tag.

Antes de construir, revise o diff, rode a suíte de testes e faça commit de todas as
mudanças. O build deve partir do commit que será publicado.

```sh
python3 -m unittest discover -s tests -v
# Com display virtual, quando disponível, para incluir os testes de GUI:
xvfb-run -a -s '-screen 0 1440x900x24' python3 -m unittest discover -s tests -v
```

## 2. Construir Linux e Windows

Use o Python/PyInstaller da plataforma de destino. O subcomando `build` chama
`scripts/package_launcher.py --single-file`, executa o binário produzido com
`--version` em um perfil temporário e só então grava uma evidência ligada ao SHA-256
desse arquivo. Também registra o commit de origem e se a árvore Git estava limpa.

Linux:

```sh
python3 scripts/release.py build --output dist/v0.1.4-rc.19 -- \
  --cmake-data /caminho/cmake \
  --ninja /caminho/ninja \
  --tk-runtime-prefix /caminho/tk-runtime \
  --appimagetool /caminho/appimagetool \
  --appimage-runtime /caminho/runtime-x86_64
```

Windows:

```powershell
py scripts/release.py build --output dist/v0.1.4-rc.19 -- `
  --cmake-data C:\caminho\cmake `
  --ninja C:\caminho\ninja.exe
```

Os argumentos depois de `--` são os mesmos de `package_launcher.py`. Consulte
`PORTABLE_BUILD.md` para os requisitos portáteis. O AppImage Linux requer os dois
argumentos AppImage e o runtime Tk auditado quando aplicável. O AppImage usa
SquashFS gzip fixado pelo empacotador, compatível com a execução sem FUSE.

Se os sistemas forem máquinas diferentes, reúna em uma única pasta:

- `AsterNative-linux-x86_64.AppImage`;
- `AsterNative-windows-x64.exe`;
- os ZIPs `LanternRecomp-v<versão>-<plataforma>.zip`, quando oferecidos;
- cada arquivo `<asset>.verification.json` produzido junto do respectivo binário.

Não copie apenas o executável e descarte sua evidência. Não renomeie assets nem
reutilize evidências de outro build. O teste `--version` verifica a versão embutida,
mas não substitui o smoke gráfico, os testes funcionais ou a validação do jogo.

Se o Python Windows estiver sob Wine e não tiver Git para Windows, o host Linux
pode fornecer a evidência antes de chamar o mesmo comando de build:

```sh
export ASTER_RELEASE_SOURCE_COMMIT="$(git rev-parse HEAD)"
if test -z "$(git status --porcelain)"; then
  export ASTER_RELEASE_SOURCE_TREE_CLEAN=1
else
  export ASTER_RELEASE_SOURCE_TREE_CLEAN=0
fi
```

Essas variáveis valem somente para o build. A publicação sempre consulta o Git do
host e exige que os dois binários tenham evidência desse mesmo commit limpo.

## 3. Fechar e verificar os assets

Depois de reunir os dois builds e, opcionalmente, `LEIA-ME-ATUALIZACAO.md`:

```sh
python3 scripts/release.py checksums --directory dist/v0.1.4-rc.19
python3 scripts/release.py verify --directory dist/v0.1.4-rc.19 --tag v0.1.4-rc.19
```

A verificação falha se:

- faltar AppImage, EXE ou `SHA256SUMS`;
- a tag, código, PEP 440 ou bloco atual do README divergirem;
- um hash não corresponder ao arquivo;
- faltar evidência de `--version` de uma plataforma;
- a evidência pertencer a outra versão ou a outro conteúdo binário;
- na publicação, o binário pertencer a outro commit ou a uma árvore com alterações
  não commitadas;
- um ZIP do RecompLauncher incluído usar o nome de outra versão.

`SHA256SUMS` deve ser gerado **depois** do último build/cópia. Nunca copie hashes de
notas antigas nem atualize o checksum separadamente de seus binários.

## 4. Publicar

Crie notas específicas da versão, por exemplo `docs/RELEASE_v0.1.4-rc.19.md`, e
publique somente após commit/push do código e conclusão das validações. Não copie
hashes de assets para essas notas: o publicador anexa automaticamente uma seção
com o `SHA256SUMS` verificado. Execute:

```sh
python3 scripts/release.py publish \
  --directory dist/v0.1.4-rc.19 \
  --notes docs/RELEASE_v0.1.4-rc.19.md \
  --title 'AsterNative 0.1.4-rc.19 — resumo da mudança'
```

O comando exige GitHub CLI autenticado e árvore Git limpa. Ele:

1. repete todas as verificações locais e exige evidências do mesmo `HEAD`, geradas
   com a árvore limpa;
2. usa o `HEAD` como `--target`, sem aceitar um commit avulso;
3. cria a tag/release como pré-release quando houver alpha/beta/rc;
4. anexa às notas o `SHA256SUMS` verificado e envia esse arquivo junto dos assets
   em uma única operação;
5. consulta a release publicada e exige que os digests remotos SHA-256 sejam
   idênticos aos arquivos locais, inclusive o do próprio `SHA256SUMS`.

O comando não apaga nem sobrescreve uma release existente. Se a publicação falhar,
não tente corrigir assets individualmente: preserve os logs, reúna novamente o
conjunto e trate qualquer substituição de release já pública como uma operação
extraordinária e explicitamente autorizada.

## Verificação rápida no checkout

```sh
python3 scripts/release.py show
python3 -m native_port --version
```

As duas saídas devem indicar a mesma versão visível. `show` também informa a forma
PEP 440 e a tag esperada.
