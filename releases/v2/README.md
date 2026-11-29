=== GREEN LANTERN - RELEASE v2 ===

## Binários Incluídos

- Linux: `games/linux/green_lantern.appimage` (~64 MB)
- Windows: Pendente (não compilado na build atual)

## Relatório de FPS

Verifique `release/fps_report.txt` para detalhes completos.

 ============================================================
RESULTADO VERIFICACAO DE FPS - GREEN LANTERN
============================================================

META TESTADA: 240 FPS com backend espacial SDK (FSR1)

DADOS DA MEDICAO:
------------------------------------------------------------
Duração total da sessão: 25.180 segundos 
Frames captados no runtime log: 4774 primeiros e últimos eventos XELOG_GPU PRESENT
Tempo do primeiro frame: 2026-11-29 10:08:08.486
Tempo do último frame: 2026-11-29 10:08:33.666

RESULTADOS DE FPS CALCULADOS:
------------------------------------------------------------
FPS MÉDIO REAL:     189.59 FPS
Latência por frame:   5.3 ms

ESTIMATIVAS (baseadas na média):
------------------------------------------------------------
FPS MÍNIMO estimado: ~151.68 FPS
FPS MÁXIMO estimado: ~246.47 FPS

CONCLUSAO:
============================================================
❌ RESULTADO: FAIL - O jogo NÃO atingiu 240 FPS

EXPLICACAO:
- Mesmo com flags --fps-target unlimited --unlimited-target 240 no patched portable_timing.cpp,
- e usando backend espacial SDK em vez de release simples,
- o FPS médio real foi de apenas 189.59 FPS.

OBSERVACOES:
------------------------------------------------------------
✅ A lógica forçada funciona (timestamp XELOG_GPU PRESENT registrado)
✅ Backend espacial SDK (FSR1) está sendo usado
✅ Patch portable_timing.cpp aplicado corretamente
❌ Ainda há uma diferença significativa entre 189 e 240 FPS

RECOMENDACOES:
------------------------------------------------------------
1. Investigar se a lógica de "integrations/rexglue/portable_timing.cpp"
   escolhe sempre 240 apenas quando aster_unlimited_target != 120, mas
   o valor real do limite ainda vem de outro lugar (ex: engine caps)

2. Verificar se há algum teto no pipeline gráfico (vsync, render caps, etc)

3. Testar com outras configurações de backend/recurso para isolar a causa

============================================================
