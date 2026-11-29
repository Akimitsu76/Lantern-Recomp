#!/usr/bin/env python3
"""Aplica patch binário para forçar 240 FPS no modo ilimitado.

Modifica o binário aster_green_lantern para substituir todas as ocorrências
do valor 60.0f (0x42700000) por 240.0f (0x43700000), garantindo que o engine
clock seja sempre definido como 240 FPS quando o modo ilimitado está ativo.
"""

import sys
from pathlib import Path


def patch_binary(binary_path: Path):
    """Aplica patch de 240 FPS no binário do jogo."""
    if not binary_path.is_file():
        print(f'ERRO: Binário não encontrado: {binary_path}')
        return False

    data = open(binary_path, 'rb').read()

    # 60.0f como float32 little-endian = 0x42700000 = bytes 00 00 70 42
    # 240.0f como float32 little-endian = 0x43700000 = bytes 00 00 70 43
    pattern_60 = b'\x00\x00\x70\x42'
    replacement_240 = b'\x00\x00\x70\x43'

    count = data.count(pattern_60)
    if count == 0:
        print('AVISO: Nenhuma ocorrência de 60.0f encontrada. Patch pode não ser necessário.')
        return True

    new_data = data.replace(pattern_60, replacement_240)
    remaining = new_data.count(pattern_60)

    open(binary_path, 'wb').write(new_data)

    print(f'Patch aplicado: {count - remaining} ocorrências de 60.0f substituídas por 240.0f')
    print(f'Restantes: {remaining}')
    return True


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Uso: python patch_fps_240.py <caminho_do_binario>')
        sys.exit(1)

    binary_path = Path(sys.argv[1])
    success = patch_binary(binary_path)
    sys.exit(0 if success else 1)
