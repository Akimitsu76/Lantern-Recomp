"""Tk desktop launcher for the local Green Lantern port.

The launcher only stores its own preferences. Game saves, cache and runtime
data share one per-user profile under .aster/runtime; graphics choices are
translated to command-line CVars and never written into the game profile.
"""
from __future__ import annotations

import json
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from games.green_lantern import GreenLantern
from . import __version__, launcher_update
from . import graphics, save_manager, session_stats, settings
from .controls_ui import ControlsPanel
from .ui_languages import LanguageControls
from .native_build import build_native, read_install, backend_update_reason
from .paths import project_root, python_command, external_env
from .diagnostics import diagnostics
from .errors import PortError
from .portal_theme import PortalTheme, discover as discover_theme
from .portal_shell import PortalShell, apply_palette
from .flat_buttons import flat_button
from .pipeline import prepare
from .sources import inspect_source
from .tasks import Cancellation
from .workspace import Workspace

PROJECT = project_root(__file__)

# A paleta é exportada pela base (``PortalShell``). O tema escolhido em
# ``Launcher.__init__`` reaplica estas mesmas constantes neste módulo, para que
# o código específico da distro continue legível sem duplicar cores.
apply_palette(PortalTheme().validate(), apply_to=globals())
MONO = 'DejaVu Sans Mono'

MODE_FILES = {
    '30': ('.aster/build/rex-green/aster_green_lantern',
           '.aster/reports/rexglue-runtime-probe.json'),
    '60': ('.aster/build/rex-fps-validation-v9/aster_green_lantern',
           '.aster/reports/rexglue-runtime-probe-60fps.json'),
    'unlimited': ('.aster/build/rex-fps-unlimited-v10/aster_green_lantern',
                  '.aster/reports/rexglue-runtime-probe-unlimited.json'),
}
PROFILE_FILES = {
    '30': '.aster/runtime/green-lantern',
    '60': '.aster/runtime/green-lantern',
    'unlimited': '.aster/runtime/green-lantern',
}
TARGET_TITLES = {
    '30': 'Jogar 30 fps',
    '60': 'Jogar 60 fps experimental',
    'unlimited': 'Jogar em alto FPS experimental',
}
ANISO_LABELS = dict(graphics.ANISOTROPIC_LABELS)
ANISO_BY_LABEL = {label: value for value, label in ANISO_LABELS.items()}
TEXTURE_BY_LABEL = {label: value for value, label in graphics.TEXTURE_QUALITY_LABELS.items()}
BUILD_STAGES = (
    ('dump', 'Conferir o dump', 'Identidade e integridade dos arquivos'),
    ('tools', 'Preparar ferramentas', 'SDK e ambiente de compilação'),
    ('cache', 'Preparar gráficos', 'Cache e bibliotecas da plataforma'),
    ('codegen', 'Gerar código nativo', 'Traduzir o executável para este PC'),
    ('compile', 'Compilar o port', 'Construir o executável e seus componentes'),
    ('verify', 'Verificar instalação', 'Conferir os arquivos gerados'),
)


class Launcher(PortalShell):
    """Distro Green Lantern: páginas e regras do jogo sobre a base comum."""

    PAGES = (
        ('play_tab', 'INÍCIO', '_build_play_tab'),
        ('graphics_tab', 'GRÁFICOS', '_build_graphics_tab'),
        ('controls_tab', 'CONTROLES', None),
        ('build_tab', 'PREPARAR', '_build_generation_tab'),
        ('game_tab', 'JOGO', '_build_game_tab'),
        ('diag_tab', 'DIAGNÓSTICO', '_build_diag_tab'),
        ('update_tab', 'ATUALIZAÇÕES', '_build_update_tab'),
    )

    def __init__(self, root):
        from .launcher_fonts import load_fonts
        load_fonts()
        try:
            theme = discover_theme(PROJECT)
        except Exception as exc:
            theme = PortalTheme().validate()
            theme_error = str(exc)
        else:
            theme_error = None
        self.attach(root, theme, title=f'{theme.game} · {theme.subtitle}',
                    apply_to=globals())
        self.theme_error = theme_error
        self.queue, self.events = queue.Queue(), []
        self.busy, self.cancel = False, Cancellation()
        self.last_result, self.last_environment = None, None
        self.selected_folder = None
        self.closed = False
        self.update_release = None
        self.update_running = False
        self.update_installing = False
        self.update_cancel = Cancellation()
        self.update_helper = None
        self.update_plan = None
        self.update_started = None
        self.experimental_process = None
        self.experimental_lock = threading.Lock()
        self.session_started = None
        self._session_tick = None
        self.settings_warning = None
        self._syncing = False
        self._vsync_preference = True
        try:
            cfg = settings.load(PROJECT)
        except PortError as exc:
            cfg, self.settings_warning = settings.defaults(PROJECT), exc.as_dict()
        self.cfg = cfg
        self.source = tk.StringVar(value=cfg['source'])
        self.workspace = tk.StringVar(value=cfg['workspace'])
        self.build_type = tk.StringVar(value=cfg['build_type'])
        self.jobs = tk.IntVar(value=cfg['jobs'])
        self.hd_texture_pack = tk.StringVar(value=cfg['hd_texture_pack'])
        self.hd_texture_catalog = tk.StringVar(value=cfg['hd_texture_catalog'])
        self.lightweight = tk.BooleanVar(value=cfg['lightweight'])
        self.hd_status = tk.StringVar(value='Texturas originais · nenhum pacote selecionado')
        self.hd_material_count = None
        self.hd_running = False
        self.graphics_preset = tk.StringVar(value=cfg['graphics']['preset'])
        self.fps_target = tk.StringVar(value=cfg['graphics']['fps_target'])
        self.unlimited_target = tk.StringVar(value=graphics.UNLIMITED_TARGET_LABELS[cfg['graphics']['unlimited_target']])
        self.vsync = tk.BooleanVar(value=cfg['graphics']['vsync'])
        self.shader_mode = tk.StringVar(value=cfg['graphics']['shader_mode'])
        self.shader_preload = tk.BooleanVar(value=cfg['graphics']['shader_preload'])
        self.antialiasing = tk.StringVar(value=graphics.ANTIALIASING_LABELS[cfg['graphics']['antialiasing']])
        self.upscaler = tk.StringVar(value=graphics.UPSCALER_LABELS[cfg['graphics']['upscaler']])
        self.output_resolution = tk.StringVar(value=cfg['graphics']['output_resolution'])
        self.fullscreen = tk.BooleanVar(value=cfg['graphics']['fullscreen'])
        self.fsr_sharpness = tk.IntVar(value=cfg['graphics']['fsr_sharpness'])
        self.custom_render_scale = tk.IntVar(value=cfg['graphics']['render_scale'])
        self.custom_msaa = tk.BooleanVar(value=cfg['graphics']['msaa_2x'])
        self.custom_aniso = tk.StringVar(value=ANISO_LABELS.get(cfg['graphics']['anisotropic'],
                                                               ANISO_LABELS[3]))
        self.custom_texture = tk.StringVar(
            value=graphics.TEXTURE_QUALITY_LABELS.get(cfg['graphics']['texture_quality'], 'Padrão'))
        self.custom_dither = tk.BooleanVar(value=cfg['graphics']['present_dither'])
        self._vsync_preference = bool(cfg['graphics']['vsync'])
        self.status = tk.StringVar(value='Pronto para selecionar o dump e revisar as opções gráficas.')
        self.status_display = tk.StringVar(value=self.status.get())
        self.status.trace_add('write', self._status_changed)
        self.environment_status = tk.StringVar(value='Ambiente / diagnóstico não executado')
        self.source_status = tk.StringVar(value='Jogo / entrada ainda não validada')
        self.output_status = tk.StringVar(value='Artefato / compilação integral ainda não validada')
        self.engine_status = tk.StringVar(value='Build local: verificando…')
        self.graphics_summary = tk.StringVar(value='')
        self.warning_text = tk.StringVar(value='')
        self.quick_target = tk.StringVar(value='')
        self.quick_graphics = tk.StringVar(value='')
        self.quick_profile = tk.StringVar(value='')
        self.home_preset = tk.StringVar()
        self.home_fps = tk.StringVar()
        self.home_display = tk.StringVar()
        self.play_stats = session_stats.load(PROJECT)
        self.hours_played = tk.StringVar(
            value=session_stats.format_total(self.play_stats['total_seconds']))
        self.last_played = tk.StringVar(
            value=session_stats.format_last(self.play_stats['last_played']))
        self.session_summary = tk.StringVar(value=session_stats.summary(self.play_stats))
        self.task_progress = tk.DoubleVar(value=0)
        self.update_progress = tk.DoubleVar(value=0)
        self.update_message = tk.StringVar(value='Consulte os releases publicados do projeto.')
        self.update_version = tk.StringVar(value='Nenhuma consulta realizada')
        self.update_prerelease = tk.BooleanVar(value=True)
        self.build_percent = tk.StringVar(value='0%')
        self.report_path = tk.StringVar(value='Relatórios ficam dentro do diretório de trabalho.')
        self.preset_buttons, self.target_buttons = {}, {}
        self.stage_states = {key: 'pending' for key, *_ in BUILD_STAGES}
        self.active_stage = None
        self.build_heading = tk.StringVar(value='Seu dump. Uma versão para o seu PC.')
        self.build_detail = tk.StringVar(value='Selecione a pasta do jogo no Início para começar.')
        self.build_count = tk.StringVar(value='0 de 6 etapas concluídas')
        self.build_measure = tk.StringVar(value='Aguardando início')
        self.build_elapsed = tk.StringVar(value='00:00')
        self.build_running = False
        self.task_started = time.monotonic()
        self._build_style()
        self._build_shell()
        self._set_graphics_vars(cfg['graphics'])
        self._refresh_graphics_ui()
        self._refresh_engine_status()
        self._refresh_play_state()
        self.status.set(self._idle_status())
        self.workspace.trace_add('write', lambda *_: self.refresh_paths())
        self.source.trace_add('write', lambda *_: self._refresh_play_state())
        for variable in (self.custom_render_scale, self.custom_msaa,
                         self.custom_aniso, self.custom_texture, self.custom_dither):
            variable.trace_add('write', lambda *_: self._on_custom_changed())
        self.fsr_sharpness.trace_add('write', lambda *_: self._refresh_graphics_ui() if not self._syncing else None)
        self.fps_target.trace_add('write', lambda *_: self._on_target_changed())
        self.unlimited_target.trace_add('write', lambda *_: self._refresh_graphics_ui() if not self._syncing else None)
        self.vsync.trace_add('write', lambda *_: self._on_vsync_changed())
        self.refresh_paths()
        if self.settings_warning:
            self.log({'task': 'Carregar configuração', 'error': self.settings_warning})
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.after_id = root.after(50, self.poll)

    # ------------------------------------------- ponte com a base (kernel)
    def _build_style(self):
        super().build_style()

    def _card(self, parent, **pack_options):
        return super().card(parent, **pack_options)

    def _caps(self, parent, text, bg=None):
        return super().caps(parent, text, bg)

    @staticmethod
    def _auto_wrap(label, parent, margin=24):
        """Mantém o ``wraplength`` igual à largura útil do pai.

        Evita texto cortado quando o card encolhe (janela menor) ou cresce.
        """
        def resize(event, widget=label, gap=margin):
            try:
                widget.configure(wraplength=max(120, event.width - gap))
            except tk.TclError:
                pass
        parent.bind('<Configure>', resize, add='+')
        try:
            label.configure(wraplength=max(120, parent.winfo_width() - margin))
        except tk.TclError:
            pass
        return label

    def _build_footer(self, footer, actions, status):
        """Botões específicos da distro; o shell já criou status e progresso."""
        # Dicas e versão abaixo do status, como na coluna esquerda do rodapé.
        hint = tk.Label(status, bg=BG, fg=MUTED, font=(FONT, 8), anchor='w', justify='left',
                        text='F11 ou Alt+Enter no jogo: tela cheia · saves e cache ficam no perfil do usuário')
        hint.pack(fill='x')
        self._auto_wrap(hint, status, margin=8)
        tk.Label(status, text=f'v{__version__} · recompilação XBOX 360 → PC', bg=BG, fg=MUTED,
                 font=(FONT, 8), anchor='w').pack(fill='x', pady=(2, 0))

        self.cancel_button = flat_button(actions, text='Cancelar', style='Ghost.TButton',
                                        state='disabled', command=self.stop_experimental)
        self.stop_experimental_button = flat_button(actions, text='Encerrar jogo',
            style='Danger.TButton', state='disabled', command=self.stop_experimental)
        self.quick_save_button = flat_button(actions, text='Salvar', style='Secondary.TButton',
                                            font=('DejaVu Sans', 10, 'bold'),
                                            command=self.save_settings)
        self.quick_save_button.pack(side='left', padx=(0, 20))
        self.play_button = flat_button(actions, text='JOGAR', style='Accent.TButton',
                                      font=('DejaVu Sans Condensed', 15, 'bold'),
                                      padx=50, pady=19, command=self.play,
                                      reserve_text='GERAR PORT NATIVO')
        self.play_button.pack(side='right')
        self.launch_button = self.experimental_button = self.play_button

    def _build_shell(self):
        super().build_shell(self.PAGES, footer=self._build_footer)
        for _attr, _title, builder in self.PAGES:
            if builder:
                getattr(self, builder)()
        self.controls_panel = ControlsPanel(self.controls_tab, self.cfg['controls'], self.theme)
        self.controls_panel.pack(fill='both', expand=True)
        self._navigation_changed()
        self.root.bind('<Control-o>', lambda _: self.select_folder() if not self.busy and not self.update_installing else None)
        self.root.bind('<Control-s>', lambda _: self.save_settings() if not self.busy and not self.update_installing else None)
        self.widgets = [self.folder_button, self.select_button, self.inspect_button,
                        self.prepare_button, self.cancel_button, self.compile_button,
                        self.stop_experimental_button, self.open_profile_button,
                        self.import_save_button, self.export_save_button, self.play_button,
                        self.source_entry, self.work_entry, self.jobs_spin, self.save_button,
                        self.quick_save_button, self.doctor_button, self.clear_button, self.export_button,
                        self.copy_button, self.restore_graphics_button,
                        self.hd_select_button, self.hd_original_button, self.hd_catalog_button,
                        self.hd_prepare_button, self.hd_auto_button, self.fullscreen_check,
                        self.sharpness_spin, *self.sharpness_preset_buttons, self.shader_preload_check,
                        self.lightweight_check]
        self._readonly_widgets = [self.build_combo, self.shader_combo, self.output_combo,
            self.upscaler_combo, self.antialiasing_combo, *self.home_combos]

    def _build_update_tab(self):
        tk.Label(self.update_tab, text='Atualizações do launcher', bg=BG, fg=INK,
                 font=(FONT, 22, 'bold')).pack(anchor='w')
        tk.Label(self.update_tab, text=f'Versão instalada: {__version__}  ·  Linux e Windows',
                 bg=BG, fg=MUTED, font=(FONT, 10)).pack(anchor='w', pady=(6, 18))
        card = self._card(self.update_tab, fill='x')
        tk.Label(card, textvariable=self.update_version, bg=CARD, fg=ACCENT,
                 font=(FONT, 16, 'bold')).pack(anchor='w', padx=20, pady=(18, 10))
        update_message_label = tk.Label(card, textvariable=self.update_message, bg=CARD,
                                        fg=MUTED, justify='left', font=(FONT, 10))
        update_message_label.pack(anchor='w', padx=20)
        self._auto_wrap(update_message_label, card)
        ttk.Progressbar(card, variable=self.update_progress, maximum=100).pack(
            fill='x', padx=20, pady=16)
        actions = tk.Frame(card, bg=CARD)
        actions.pack(fill='x', padx=20, pady=(0, 18))
        self.update_check_button = flat_button(actions, text='Verificar agora',
            style='Secondary.TButton', command=self.check_updates)
        self.update_check_button.pack(side='left')
        self.update_install_button = flat_button(actions, text='Baixar e instalar',
            style='Accent.TButton', state='disabled', command=self.install_launcher_update)
        self.update_install_button.pack(side='left', padx=12)
        self.update_cancel_button = flat_button(actions, text='Cancelar download',
            style='Ghost.TButton', state='disabled', command=lambda: self.update_cancel.cancel())
        self.update_cancel_button.pack(side='left')
        ttk.Checkbutton(self.update_tab, text='Incluir versões de teste (pré-releases)',
            variable=self.update_prerelease).pack(anchor='w', pady=(16, 10))
        update_note = tk.Label(self.update_tab,
            text='O download é conferido pelo SHA-256 publicado no release. '
                 'O launcher reinicia após instalar e mantém somente a versão nova. '
                 'Se a nova interface falhar ao abrir, a versão anterior é restaurada e reaberta. '
                 'Saves, cache, preferências e dump continuam na pasta do usuário.',
            bg=BG, fg=MUTED, font=(FONT, 10), justify='left')
        update_note.pack(anchor='w', pady=(0, 16))
        self._auto_wrap(update_note, self.update_tab)
        self.update_notes = tk.Text(self.update_tab, bg=PANEL, fg=INK, relief='flat',
            font=(FONT, 10), wrap='word', height=6, padx=16, pady=14, state='disabled')
        self.update_notes.pack(fill='both', expand=True)
        result = launcher_update.previous_result()
        if isinstance(result, dict):
            self.update_message.set(f"Atualização concluída: {result.get('version', '')}" if result.get('success')
                                    else 'A última atualização não foi concluída: ' + str(result.get('error', 'Tente novamente.')))

    def check_updates(self):
        if self.update_running or self.closed:
            return
        self.update_running = True
        include = self.update_prerelease.get()
        self.update_check_button.configure(state='disabled')
        self.update_install_button.configure(state='disabled')
        self.update_message.set('Consultando os releases do GitHub…')
        def query():
            try:
                self.queue.put(('update-checked', '', launcher_update.check_release(include)))
            except Exception as exc:
                self.queue.put(('update-error', '', str(exc)))
        threading.Thread(target=query, daemon=True).start()

    def install_launcher_update(self):
        if self.update_running or self.busy or not self.update_release:
            return
        target = launcher_update.installed_executable()
        if not target:
            self.update_message.set('A instalação automática funciona no EXE e AppImage oficiais. '
                                    'Abra um desses arquivos para atualizar por aqui.')
            return
        if not self.save_settings(quiet=True):
            self.update_message.set('Não foi possível salvar as preferências; instalação cancelada.')
            return
        self.update_running = True
        self.update_installing = True
        self._set_busy_controls(False)
        self.update_cancel = Cancellation()
        self.update_progress.set(0)
        self.update_check_button.configure(state='disabled')
        self.update_install_button.configure(state='disabled')
        self.update_cancel_button.configure(state='normal')
        self.update_message.set('Baixando a nova versão… O launcher reiniciará quando terminar.')
        release = dict(self.update_release)
        def download():
            try:
                result = launcher_update.download_release(release, self.update_cancel,
                    emit=lambda event: self.queue.put(('update-progress', '', event)))
                self.update_cancel.check()
                self.queue.put(('update-downloaded', '', (result, target)))
            except Exception as exc:
                self.queue.put(('update-error', '', str(exc)))
        threading.Thread(target=download, daemon=True).start()

    def _update_event(self, state, value):
        if state == 'update-progress':
            self.update_progress.set(value['completed'] / value['total'] * 100)
            self.update_message.set(f"Baixando: {value['completed']/1048576:.1f} de {value['total']/1048576:.1f} MB")
            return
        if state == 'update-downloaded':
            self.update_cancel_button.configure(state='disabled')
            try:
                self.update_cancel.check()
                self.update_plan, self.update_helper = launcher_update.stage_install(*value)
                self.update_started = time.monotonic()
                self.update_message.set('Download verificado. Preparando reinicialização…')
            except Exception as exc:
                self._update_event('update-error', str(exc))
            return
        self.update_running = False
        if self.update_installing:
            self.update_installing = False
            self._set_busy_controls(not self.busy)
        self.update_check_button.configure(state='normal')
        self.update_cancel_button.configure(state='disabled')
        if state == 'update-checked':
            self.update_release = value
            title = f"Nova versão: {value['tag']}" if value else 'Você está na versão mais recente disponível'
            self.update_version.set(title)
            self.update_message.set('Clique em Baixar e instalar para atualizar e reiniciar o launcher.' if value
                                    else 'Nenhum release mais novo e compatível foi encontrado.')
            self.nav_buttons[str(self.update_tab)].configure(
                text='↻  ATUALIZAÇÕES ●' if value else '↻  ATUALIZAÇÕES')
            self.update_notes.configure(state='normal')
            self.update_notes.delete('1.0', 'end')
            self.update_notes.insert('end', (value['notes'] if value else ''))
            self.update_notes.configure(state='disabled')
        else:
            self.update_message.set('Atualização não concluída: ' + str(value))
        self.update_install_button.configure(state='normal' if self.update_release and not self.busy else 'disabled')

    def _poll_update_helper(self):
        if not self.update_helper:
            return False
        ready = self.update_plan.parent / 'ready.json'
        if ready.is_file():
            try:
                data = json.loads(ready.read_text(encoding='utf8'))
                plan = json.loads(self.update_plan.read_text(encoding='utf8'))
                if data.get('nonce') == plan['nonce']:
                    self.close()
                    return True
            except (OSError, ValueError, KeyError):
                pass
        if self.update_helper.poll() is not None or time.monotonic() - self.update_started > 45:
            launcher_update.stop_child(self.update_helper)
            self.update_helper = None
            self._update_event('update-error', 'Não foi possível iniciar o instalador. A versão atual foi mantida.')
        return False

    def _build_play_tab(self):
        from .launcher_artwork import LanternHero
        # Arte em tela cheia: ocupa todo o espaço livre da aba, como uma capa.
        self.hero = LanternHero(self.play_tab, self.theme)
        self.hero.pack(side='top', fill='both', expand=True)

        # Painel de configurações rápidas ancorado no rodapé, sobre a arte.
        panel = tk.Frame(self.play_tab, bg=PANEL)
        panel.pack(side='bottom', fill='x')
        tk.Frame(panel, bg=LINE, height=1).pack(fill='x')
        body = tk.Frame(panel, bg=PANEL, padx=20, pady=8)
        body.pack(fill='x')

        # Aviso de modo experimental, entre a pasta e as configurações.
        self.warning_frame = tk.Frame(body, bg=WARN_BG,
                                      highlightthickness=1, highlightbackground='#5c4b24')
        self.warning_label = tk.Label(self.warning_frame, textvariable=self.warning_text,
            bg=WARN_BG, fg=WARN, font=(FONT, 8), anchor='w', justify='left',
            padx=10, pady=5)
        self.warning_label.pack(fill='x')
        self._auto_wrap(self.warning_label, self.warning_frame, margin=26)

        head = tk.Frame(body, bg=PANEL)
        head.pack(fill='x')
        tk.Label(head, text='CONFIGURAÇÕES RÁPIDAS', bg=PANEL, fg=INK,
                 font=(FONT, 12, 'bold')).pack(side='left')
        session_short = tk.Label(head, textvariable=self.hours_played, bg=PANEL,
                                 fg=MUTED, font=(FONT, 8), wraplength=220,
                                 justify='right')
        session_short.pack(side='right')
        self._auto_wrap(session_short, head, margin=40)

        # Pasta do jogo: entrada e ações compactas dentro do painel.
        self.source_card = tk.Frame(body, bg=PANEL)
        self.source_card.pack(fill='x', pady=(6, 0))
        source_head = tk.Frame(self.source_card, bg=PANEL)
        source_head.pack(fill='x')
        self._caps(source_head, 'Pasta do jogo', PANEL).pack(side='left')
        tk.Label(source_head, textvariable=self.engine_status, bg=PANEL, fg=MUTED,
                 font=(FONT, 8)).pack(side='right')
        row = tk.Frame(self.source_card, bg=PANEL)
        row.pack(fill='x', pady=(3, 0))
        self.source_entry = ttk.Entry(row, textvariable=self.source)
        self.source_entry.pack(side='left', fill='x', expand=True)
        self.folder_button = flat_button(row, text='Escolher…', style='Secondary.TButton',
                                         command=self.select_folder)
        self.folder_button.pack(side='left', padx=(10, 0))
        self.select_button = flat_button(row, text='ISO / XEX…', style='Ghost.TButton', command=self.select)
        self.select_button.pack(side='left', padx=(8, 0))
        actions = tk.Frame(self.source_card, bg=PANEL)
        actions.pack(fill='x', pady=(4, 0))
        self.inspect_button = flat_button(actions, text='Conferir arquivos', style='Ghost.TButton', command=self.inspect)
        self.inspect_button.pack(side='left')
        self.prepare_button = flat_button(actions, text='Análise avançada', style='Ghost.TButton', command=self.prepare)
        self.prepare_button.pack(side='left', padx=(8, 0))
        self.open_profile_button = flat_button(actions, text='Abrir pasta', style='Ghost.TButton',
                                              command=self.open_profile)
        self.open_profile_button.pack(side='left', padx=(8, 0))
        self.import_save_button = flat_button(actions, text='Importar save', style='Ghost.TButton',
                                             command=self.import_save)
        self.import_save_button.pack(side='left', padx=(8, 0))
        self.export_save_button = flat_button(actions, text='Exportar save', style='Ghost.TButton',
                                             command=self.export_save)
        self.export_save_button.pack(side='left', padx=(8, 0))
        flat_button(actions, text='Ver preparação  →', style='Ghost.TButton',
                   command=lambda: self.tabs.select(self.build_tab)).pack(side='right')

        # CONFIGURAÇÕES RÁPIDAS: quatro escolhas em linha, rótulo acima do combo.
        self.quick_config = tk.Frame(body, bg=PANEL)
        self.quick_config.pack(fill='x', pady=(6, 0))
        grid = tk.Frame(self.quick_config, bg=PANEL)
        grid.pack(fill='x')
        self.home_combos = []
        fields = [
            ('Qualidade', self.home_preset, list(graphics.PRESET_LABELS.values()),
             lambda: self.choose_preset(next(k for k, v in graphics.PRESET_LABELS.items()
                                             if v == self.home_preset.get()))),
            ('Resolução', self.output_resolution,
             ['Automática', *graphics.OUTPUT_RESOLUTIONS[1:]], self._refresh_graphics_ui),
            ('Limite de quadros', self.home_fps,
             [graphics.fps_choice_label(c) for c in graphics.FPS_CHOICES],
             lambda: self.choose_target(next(c for c in graphics.FPS_CHOICES
                                             if graphics.fps_choice_label(c) == self.home_fps.get()))),
            ('Exibição', self.home_display, ['Em janela', 'Tela cheia'],
             self._home_display_changed),
        ]
        for index, (title, variable, values, callback) in enumerate(fields):
            grid.columnconfigure(index, weight=1, uniform='quick')
            cell = tk.Frame(grid, bg=PANEL)
            cell.grid(row=0, column=index, sticky='ew',
                      padx=(0 if index == 0 else 14, 0))
            tk.Label(cell, text=title, bg=PANEL, fg=MUTED, font=(FONT, 8, 'bold'),
                     anchor='w').pack(fill='x')
            combo = ttk.Combobox(cell, textvariable=variable, values=values,
                                 state='readonly', width=18)
            combo.pack(fill='x')
            combo.bind('<<ComboboxSelected>>', lambda _, cb=callback: cb())
            self.home_combos.append(combo)

    def _refresh_session_stats(self):
        try:
            self.play_stats = session_stats.load(PROJECT)
        except (OSError, PortError):
            return
        self.hours_played.set(session_stats.format_total(self.play_stats['total_seconds']))
        self.last_played.set(session_stats.format_last(self.play_stats['last_played']))
        self.session_summary.set(session_stats.summary(self.play_stats))

    def _status_changed(self, *_):
        message = self.status.get()
        self.status_display.set(message if len(message) <= 190 else message[:187] + '…')

    def _home_display_changed(self):
        self.fullscreen.set(self.home_display.get() == 'Tela cheia')
        self._refresh_graphics_ui()

    def _build_generation_tab(self):
        tk.Label(self.build_tab, text='Do seu dump ao PC', bg=BG, fg=INK,
                 font=(FONT, 22, 'bold')).pack(anchor='w')
        tk.Label(self.build_tab, text='Acompanhe cada etapa. Você pode sair desta aba sem interromper a geração.',
                 bg=BG, fg=MUTED, font=(FONT, 10)).pack(anchor='w', pady=(4, 10))
        columns = tk.Frame(self.build_tab, bg=BG)
        columns.pack(fill='both', expand=True)
        left = tk.Frame(columns, bg=BG)
        left.pack(side='left', fill='both', expand=True)
        side = tk.Frame(columns, bg=PANEL, width=245, padx=20, pady=20)
        side.pack(side='right', fill='y', padx=(16, 0))
        side.pack_propagate(False)
        self._caps(side, 'Durante a geração', PANEL).pack(anchor='w')
        tk.Label(side, text='Tudo acontece\nno seu PC.', bg=PANEL, fg=INK,
                 font=(FONT, 17, 'bold'), justify='left').pack(anchor='w', pady=(12, 16))
        for title, body in [('Seu dump é preservado', 'Os arquivos originais são apenas lidos.'),
                            ('Continue depois', 'Se cancelar, o que já foi compilado fica disponível para retomar.'),
                            ('Progresso da etapa', 'Downloads mostram MB transferidos. Compilações mostram tarefas concluídas.')]:
            tk.Label(side, text=title, bg=PANEL, fg=ACCENT, font=(FONT, 9, 'bold')).pack(anchor='w', pady=(12, 4))
            body_label = tk.Label(side, text=body, bg=PANEL, fg=MUTED, font=(FONT, 9),
                                  justify='left')
            body_label.pack(anchor='w')
            self._auto_wrap(body_label, side, margin=40)
        card = self._card(left, fill='x')
        head = tk.Frame(card, bg=CARD)
        head.pack(fill='x', padx=18, pady=(10, 5))
        tk.Label(head, textvariable=self.build_count, bg=CARD, fg=ACCENT,
                 font=(FONT, 9, 'bold')).pack(side='left')
        tk.Label(head, textvariable=self.build_percent, bg=CARD, fg=ACCENT,
                 font=(FONT, 19, 'bold')).pack(side='right', padx=(10, 0))
        tk.Label(head, textvariable=self.build_elapsed, bg=CARD, fg=MUTED,
                 font=(MONO, 10)).pack(side='right')
        heading_label = tk.Label(card, textvariable=self.build_heading, bg=CARD, fg=INK,
                                 font=(FONT, 15, 'bold'), anchor='w', justify='left')
        heading_label.pack(fill='x', padx=18)
        self._auto_wrap(heading_label, card, margin=36)
        detail_label = tk.Label(card, textvariable=self.build_detail, bg=CARD, fg=MUTED,
                                font=(FONT, 9), anchor='w', justify='left')
        detail_label.pack(fill='x', padx=18, pady=(6, 8))
        self._auto_wrap(detail_label, card, margin=36)
        self.overall_progress = ttk.Progressbar(card, variable=self.task_progress, maximum=100)
        self.overall_progress.pack(fill='x', padx=18, pady=(0, 8))
        self.progress = ttk.Progressbar(card, mode='determinate', value=0)
        self.progress.pack(fill='x', padx=18)
        tk.Label(card, textvariable=self.build_measure, bg=CARD, fg=MUTED,
                 font=(FONT, 9), anchor='w').pack(fill='x', padx=18, pady=(6, 10))
        steps = self._card(left, fill='x', pady=(12, 0))
        self.stage_widgets = {}
        for index, (key, title, detail) in enumerate(BUILD_STAGES):
            row = tk.Frame(steps, bg=CARD)
            row.pack(fill='x', padx=16, pady=1)
            number = tk.Label(row, text=f'{index+1:02}', bg=CARD_ALT, fg=MUTED,
                              font=(MONO, 10, 'bold'), padx=8, pady=4)
            number.pack(side='left', padx=(0, 12))
            label = tk.Label(row, text=title, bg=CARD, fg=MUTED, font=(FONT, 10), anchor='w')
            label.pack(side='left')
            state = tk.Label(row, text='Aguardando', bg=CARD, fg=MUTED, font=(FONT, 9))
            state.pack(side='right')
            self.stage_widgets[key] = (number, label, state)
        actions = tk.Frame(left, bg=BG)
        actions.pack(side='bottom', fill='x', pady=(10, 0), before=card)
        self.build_cancel_button = flat_button(actions, text='Cancelar geração', style='Ghost.TButton', state='disabled', command=self.stop_experimental)
        self.build_cancel_button.pack(side='left', padx=8)
        flat_button(actions, text='Ver logs', style='Ghost.TButton', command=lambda: self.tabs.select(self.diag_tab)).pack(side='right')

    def _paint_build_steps(self):
        for key, widgets in self.stage_widgets.items():
            state = self.stage_states[key]
            color = ACCENT if state in ('running', 'completed') else DANGER if state == 'failed' else WARN if state == 'cancelled' else MUTED
            number, label, badge = widgets
            number.configure(fg=color, bg=ACCENT_DARK if state == 'running' else CARD_ALT)
            label.configure(fg=INK if state in ('running', 'completed') else MUTED)
            badge.configure(fg=color, text={'pending': 'Aguardando', 'running': 'Em andamento',
                            'completed': 'Concluída', 'failed': 'Falhou', 'cancelled': 'Cancelada'}[state])
        completed = sum(state == 'completed' for state in self.stage_states.values())
        self.build_count.set(f'{completed} de 6 etapas concluídas')
        fraction = 0
        if (self.active_stage and self.stage_states[self.active_stage] == 'running' and
                str(self.progress['mode']) == 'determinate'):
            fraction = max(0, min(1, float(self.progress['value']) / 100))
        overall = (completed + fraction) / len(BUILD_STAGES) * 100
        self.task_progress.set(overall)
        self.build_percent.set(f'{int(overall)}%')
        self.footer_progress.stop()
        self.footer_progress.configure(mode='determinate')

    def _build_event(self, event):
        if event.get('task') == 'Port já compilado':
            self.build_reused = True
        key = event.get('stage')
        if key not in self.stage_states or not self.build_running:
            return
        state = event.get('state', 'running')
        self.stage_states[key] = state
        if state == 'running':
            if self.active_stage != key:
                self.active_stage = key
                self.progress.stop()
                self.progress.configure(mode='indeterminate', value=0)
                self.progress.start(18)
                self.build_measure.set('Em andamento · duração ainda não estimada')
            self.build_heading.set(next(title for stage, title, _ in BUILD_STAGES if stage == key))
            self.build_detail.set(event.get('message') or next(detail for stage, _, detail in BUILD_STAGES if stage == key))
            completed, total = event.get('completed', 0), event.get('total', 0)
            if total > 0:
                self.progress.stop()
                self.progress.configure(mode='determinate', value=min(100, completed / total * 100))
            if event.get('unit') == 'bytes':
                amount = f'{completed / 1048576:.1f} MB'
                if total > 0:
                    amount += f' de {total / 1048576:.1f} MB'
                self.build_measure.set('Download · ' + amount)
            elif event.get('unit') == 'targets' and total > 0:
                self.build_measure.set(f'Etapa atual · {completed} de {total} tarefas ({min(100, completed*100//total)}%)')
        elif state == 'completed':
            self.progress.stop()
            self.progress.configure(mode='determinate', value=100)
            self.build_measure.set('Etapa concluída')
        self._paint_build_steps()

    # ---------------------------------------------------------- graphics tab
    def _build_graphics_tab(self):
        from .portal_widgets import RoundedCard
        top = tk.Frame(self.graphics_tab, bg=BG)
        top.pack(fill='x')
        tk.Label(top, text='Gráficos', bg=BG, fg=INK, font=(FONT, 22, 'bold')).pack(side='left')
        self.restore_graphics_button = flat_button(top, text='Restaurar padrão', style='Ghost.TButton', command=self.restore_graphics)
        self.restore_graphics_button.pack(side='right')
        tk.Label(self.graphics_tab, text='Escolha um preset ou ajuste cada opção. As alterações valem para a próxima sessão.',
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(anchor='w', pady=(4, 10))
        preset_frame = tk.Frame(self.graphics_tab, bg=BG)
        preset_frame.pack(fill='x', pady=(0, 8))
        preset_text = {'low': 'BAIXA\nOriginais · leve', 'default': 'MÉDIA\nOriginais · equilíbrio',
                       'high': 'ALTA\n1440p · HD 2x', 'ultra': 'ULTRA\n4K · HD 4x',
                       'custom': 'PERSONALIZADA\najuste fino'}
        for index, name in enumerate(graphics.PRESETS):
            preset_frame.columnconfigure(index, weight=1, uniform='preset')
            button = flat_button(preset_frame, text=preset_text[name], style='Preset.TButton',
                                 padx=30, pady=24, command=lambda n=name: self.choose_preset(n))
            button.grid(row=0, column=index, sticky='nsew', padx=(0 if index == 0 else 4, 0))
            self.preset_buttons[name] = button
        target_frame = tk.Frame(self.graphics_tab, bg=BG)
        target_frame.pack(fill='x', pady=(0, 10))
        for index, choice in enumerate(graphics.FPS_CHOICES):
            target_frame.columnconfigure(index, weight=1, uniform='target')
            suffix = ' · padrão' if choice == '30' else (' · sem VSync' if choice in ('120', '240') else ' · experimental')
            button = flat_button(target_frame, text=graphics.fps_choice_label(choice) + suffix,
                                style='Preset.TButton', padx=30, pady=24,
                                command=lambda c=choice: self.choose_target(c))
            button.grid(row=0, column=index, sticky='nsew', padx=(0 if index == 0 else 4, 0))
            self.target_buttons[choice] = button
        # Compatibilidade: ``target_buttons['unlimited']`` aponta para o botão
        # numérico ativo (120 ou 240), como esperam abas e testes existentes.
        self.target_buttons['unlimited'] = self.target_buttons[graphics.DEFAULT_UNLIMITED_TARGET]
        self.target_note = tk.Label(self.graphics_tab, text='', bg=BG, fg=MUTED,
                                    font=(FONT, 9), justify='left')
        self.target_note.pack(anchor='w', pady=(5, 10))
        self._auto_wrap(self.target_note, self.graphics_tab)

        viewport = tk.Frame(self.graphics_tab, bg=BG)
        viewport.pack(fill='both', expand=True)
        self.graphics_canvas = tk.Canvas(viewport, bg=BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(viewport, orient='vertical', command=self.graphics_canvas.yview)
        scrollbar.pack(side='right', fill='y')
        self.graphics_canvas.pack(side='left', fill='both', expand=True)
        self.graphics_canvas.configure(yscrollcommand=scrollbar.set)
        body = tk.Frame(self.graphics_canvas, bg=BG)
        body.columnconfigure(0, weight=1, uniform='graphics')
        body.columnconfigure(1, weight=1, uniform='graphics')
        body_window = self.graphics_canvas.create_window((0, 0), window=body, anchor='nw')
        body.bind('<Configure>', lambda _: self.graphics_canvas.configure(scrollregion=self.graphics_canvas.bbox('all')))
        self.graphics_canvas.bind('<Configure>', lambda e: self.graphics_canvas.itemconfigure(body_window, width=e.width))
        def scroll(event):
            delta = -1 if getattr(event, 'num', None) == 4 else 1 if getattr(event, 'num', None) == 5 else -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
            self.graphics_canvas.yview_scroll(delta * 3, 'units')
            return 'break'
        def section(title, row, col):
            card = RoundedCard(body, fill=CARD, outline=LINE, radius=10,
                               border=1, padx=14, pady=12)
            card.grid(row=row, column=col, sticky='nsew', padx=(0 if col == 0 else 8, 0), pady=(0, 8))
            self._caps(card, title).pack(anchor='w', pady=(0, 8))
            return card
        def combo(parent, title, variable, values, attr, custom=False):
            line = tk.Frame(parent, bg=CARD)
            line.pack(fill='x', pady=4)
            tk.Label(line, text=title, bg=CARD, fg=MUTED, font=(FONT, 9), width=19, anchor='w').pack(side='left')
            widget = ttk.Combobox(line, textvariable=variable, values=values, state='readonly', width=25)
            widget.pack(side='right', fill='x', expand=True)
            if custom:
                widget.bind('<<ComboboxSelected>>', lambda _: self._on_custom_changed())
            setattr(self, attr, widget)
            return widget
        def note(parent, text):
            label = tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=(FONT, 9),
                             justify='left')
            label.pack(anchor='w', pady=(7, 0))
            self._auto_wrap(label, parent)

        display = section('TELA', 0, 0)
        combo(display, 'Resolução de saída', self.output_resolution, ['Automática', *graphics.OUTPUT_RESOLUTIONS[1:]], 'output_combo')
        self.fullscreen_check = ttk.Checkbutton(display, text='Tela cheia', variable=self.fullscreen)
        self.fullscreen_check.pack(anchor='w', pady=4)
        self.vsync_check = ttk.Checkbutton(display, text='Sincronização vertical (VSync)', variable=self.vsync)
        self.vsync_check.pack(anchor='w', pady=4)
        note(display, '1920x1080 é Full HD. A resolução de saída e a resolução interna são independentes. Alta renderiza em 1440p; Ultra em 4K, inclusive quando a saída é Full HD.')

        image = section('IMAGEM', 0, 1)
        combo(image, 'Escala interna (1–3x)', self.custom_render_scale, [1, 2, 3], 'render_scale_spin', True)
        combo(image, 'Ampliação', self.upscaler, [graphics.UPSCALER_LABELS[k] for k in graphics.COMMON_UPSCALERS], 'upscaler_combo', True)
        combo(image, 'Antisserrilhado', self.antialiasing, list(graphics.ANTIALIASING_LABELS.values()), 'antialiasing_combo', True)
        sharp_row = tk.Frame(image, bg=CARD)
        sharp_row.pack(fill='x', pady=4)
        tk.Label(sharp_row, text='Nitidez FSR/CAS (0–100)', bg=CARD, fg=MUTED, font=(FONT, 9), width=19, anchor='w').pack(side='left')
        self.sharpness_spin = ttk.Spinbox(sharp_row, from_=0, to=100, textvariable=self.fsr_sharpness, width=7)
        self.sharpness_spin.pack(side='left')
        # Presets em linha própria: antes eram esmagados ao lado do spinbox.
        preset_row = tk.Frame(image, bg=CARD)
        preset_row.pack(fill='x', pady=(0, 2))
        self.sharpness_preset_buttons = []
        for index, preset in enumerate(('soft', 'balanced', 'sharp')):
            button = flat_button(preset_row, text=graphics.FSR_PRESET_LABELS[preset],
                                 style='Ghost.TButton',
                                 command=lambda value=graphics.FSR_PRESET_SHARPNESS[preset]:
                                 self.fsr_sharpness.set(value))
            button.pack(side='left', padx=(0 if index == 0 else 8, 0))
            self.sharpness_preset_buttons.append(button)
        note(image, 'FSR 1 amplia a imagem; CAS aplica nitidez adaptativa; FXAA reduz serrilhados. '
                    'FSR 2/3 e DLSS não estão disponíveis nesta compilação (exigem FidelityFX/Streamline e '
                    'vetores de movimento por quadro). MSAA preserva o comportamento original do jogo.')

        textures = section('TEXTURAS', 1, 0)
        combo(textures, 'Qualidade', self.custom_texture, list(graphics.TEXTURE_QUALITY_LABELS.values()), 'texture_combo', True)
        combo(textures, 'Filtro anisotrópico', self.custom_aniso, list(ANISO_LABELS.values()), 'aniso_combo', True)
        hd_status_label = tk.Label(textures, textvariable=self.hd_status, bg=CARD,
                                   fg=ACCENT, font=(FONT, 9), justify='left')
        hd_status_label.pack(anchor='w', pady=(7, 4))
        self._auto_wrap(hd_status_label, textures)
        hd_actions = tk.Frame(textures, bg=CARD)
        hd_actions.pack(fill='x')
        self.hd_auto_button = flat_button(hd_actions, text='Preparar texturas deste preset', style='Ghost.TButton', command=self.prepare_graphics_textures)
        self.hd_auto_button.pack(side='left')
        self.hd_cancel_button = flat_button(hd_actions, text='Cancelar', style='Ghost.TButton', command=lambda: self.cancel.cancel(), state='disabled')
        self.hd_cancel_button.pack(side='left', padx=5)
        self.hd_progress = ttk.Progressbar(textures, mode='determinate', value=0)
        self.hd_progress.pack(fill='x', pady=(7, 0))
        note(textures, 'Baixa/Média usam originais. Alta prepara materiais revisados em 2x; Ultra em 4x. A preparação ocorre antes de jogar e reutiliza a mesma inferência de IA. A cobertura HD é parcial; os demais materiais mantêm os originais.')

        performance = section('DESEMPENHO', 1, 1)
        self.shader_preload_check = ttk.Checkbutton(performance, text='Preparar shaders antes de jogar', variable=self.shader_preload)
        self.shader_preload_check.pack(anchor='w', pady=4)
        combo(performance, 'Shaders novos', self.shader_mode, graphics.SHADER_MODES, 'shader_combo')
        self.dither_check = ttk.Checkbutton(performance, text='Dithering de apresentação', variable=self.custom_dither)
        self.dither_check.pack(anchor='w', pady=4)
        note(performance, 'O cache fica guardado entre aberturas. A preparação inclui estados revisados do dump e o cache aprendido. Shaders inéditos ou mudanças de driver podem exigir compilação. async usa segundo plano; blocking aguarda. O primeiro uso ainda pode causar pausas.')
        note(performance, 'Escala interna: 1x = 720p; 2x = 1440p; 3x = 4K. Escalas maiores aumentam a carga da GPU e exigem atualizar o port. Validação da campanha completa ainda está em andamento.')
        # MSAA follows guest state and is not offered as a misleading toggle.
        self.msaa_check = ttk.Checkbutton(performance, variable=self.custom_msaa)
        self.custom_grid = performance
        self.graphics_summary_label = tk.Label(body, textvariable=self.graphics_summary, bg=BG,
                                                fg=ACCENT, font=(FONT, 9), justify='left')
        self._auto_wrap(self.graphics_summary_label, body)
        self.graphics_summary_label.grid(row=2, column=0, columnspan=2, sticky='w', pady=5)
        def bind_scroll(widget):
            # Comboboxes and spinboxes retain native wheel selection; other
            # descendants scroll this page without global bindings.
            if not isinstance(widget, (ttk.Combobox, ttk.Spinbox)):
                for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                    widget.bind(event, scroll)
            for child in widget.winfo_children():
                bind_scroll(child)
        bind_scroll(body)
        self.graphics_canvas.bind('<MouseWheel>', scroll)
        self._build_texture_tools()

    def _build_texture_tools(self):
        parent = self.hd_tab
        tk.Label(parent, text='Ferramentas de texturas · avançado', bg=BG, fg=INK, font=(FONT, 22, 'bold')).pack(anchor='w', pady=10)
        tools_note = tk.Label(parent,
                 text='Inspeção e seleção manual para diagnóstico. O fluxo normal usa os presets na página Gráficos.',
                 bg=BG, fg=MUTED, justify='left')
        tools_note.pack(anchor='w')
        self._auto_wrap(tools_note, parent)
        row = tk.Frame(parent, bg=BG)
        row.pack(fill='x', pady=12)
        self.hd_select_button = flat_button(row, text='Selecionar pacote HD…', style='Ghost.TButton', command=self.select_hd_pack)
        self.hd_select_button.pack(side='left')
        self.hd_original_button = flat_button(row, text='Limpar seleção manual', style='Ghost.TButton', command=self.use_original_textures)
        self.hd_original_button.pack(side='left', padx=6)
        prepare_row = tk.Frame(parent, bg=BG)
        prepare_row.pack(fill='x', pady=5)
        self.hd_catalog_button = flat_button(prepare_row, text='Selecionar catálogo revisado…', style='Ghost.TButton', command=self.select_hd_catalog)
        self.hd_catalog_button.pack(side='left')
        self.hd_prepare_button = flat_button(prepare_row, text='Preparar catálogo com IA', style='Ghost.TButton', command=self.prepare_hd_pack)
        self.hd_prepare_button.pack(side='left', padx=6)
        catalog_label = tk.Label(parent, textvariable=self.hd_texture_catalog, bg=BG,
                                 fg=MUTED, justify='left')
        catalog_label.pack(anchor='w', pady=8)
        self._auto_wrap(catalog_label, parent)
        hd_tools_status = tk.Label(parent, textvariable=self.hd_status, bg=BG, fg=ACCENT,
                                   justify='left')
        hd_tools_status.pack(anchor='w')
        self._auto_wrap(hd_tools_status, parent)
        flat_button(parent, text='Voltar aos gráficos', command=lambda: (parent.withdraw(), self.tabs.select(self.graphics_tab))).pack(anchor='w', pady=12)

    def show_texture_tools(self):
        self.hd_tab.deiconify()
        self.hd_tab.lift()

    def prepare_graphics_textures(self):
        if self.busy:
            return
        data = self._graphics_data()
        if data['texture_quality'] not in ('high', 'ultra'):
            self.status.set('Baixa e Média usam texturas originais; selecione Alta ou Ultra para preparar HD.')
            return
        if not self._source_ready():
            self.status.set('Selecione a pasta do dump antes de preparar texturas.')
            return
        source = Path(self.source.get()).expanduser().resolve()
        work = Workspace(self.workspace.get(), PROJECT)
        lightweight = bool(self.lightweight.get())
        configured_pack = self.hd_texture_pack.get()
        self.hd_running = True
        self.hd_progress.configure(mode='indeterminate', value=0)
        self.hd_progress.start(15)
        def action():
            from .texture_pipeline import ensure_graphics_textures
            prepared = ensure_graphics_textures(source, data, PROJECT, work, cancel=self.cancel,
                                                emit=lambda event: self.queue.put(('hd-event', '', event)),
                                                allow_download=True)
            if lightweight:
                from .retention import trim_workspace
                try:
                    report = trim_workspace(PROJECT, work.root,
                                            keep_packs=[prepared.get('pack'), configured_pack])
                except Exception as exc:
                    report = {'state': 'skipped', 'warnings': [str(exc)],
                              'message': 'Modo leve não aplicado; as texturas foram preparadas.'}
                self.queue.put(('retention', '', report))
            return prepared
        self.start(action, 'Preparar texturas HD')
        self.tabs.select(self.graphics_tab)


    # --------------------------------------------------------------- game tab
    def _build_game_tab(self):
        self.game_canvas = tk.Canvas(self.game_tab, bg=BG, highlightthickness=0)
        scrollbar = ttk.Scrollbar(self.game_tab, orient='vertical', command=self.game_canvas.yview)
        self.game_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.game_canvas.pack(side='left', fill='both', expand=True)
        page = tk.Frame(self.game_canvas, bg=BG)
        window = self.game_canvas.create_window(0, 0, window=page, anchor='nw')
        page.bind('<Configure>', lambda _: self.game_canvas.configure(scrollregion=self.game_canvas.bbox('all')))
        self.game_canvas.bind('<Configure>', lambda event: self.game_canvas.itemconfigure(window, width=event.width))
        self.language_controls = LanguageControls(page, self.cfg['languages'])
        self.language_controls.pack(fill='x', pady=(0, 12))
        tk.Label(page, text='Jogo e arquivos', bg=BG, fg=INK,
                 font=(FONT, 22, 'bold')).pack(anchor='w')
        game_note = tk.Label(page,
                 text='O dump precisa conter default.xex. A pasta de trabalho e os '
                      'perfis ficam em .aster, separados dos arquivos originais.',
                 bg=BG, fg=MUTED, font=(FONT, 9), justify='left')
        game_note.pack(anchor='w', pady=(4, 10))
        self._auto_wrap(game_note, page)
        workspace_card = self._card(page, fill='x')
        left = tk.Frame(workspace_card, bg=CARD)
        left.pack(fill='x', padx=16, pady=13)
        self._caps(left, 'Diretório de trabalho').pack(anchor='w')
        work_row = tk.Frame(left, bg=CARD)
        work_row.pack(fill='x', pady=(6, 0))
        self.work_entry = ttk.Entry(work_row, textvariable=self.workspace)
        self.work_entry.pack(side='left', fill='x', expand=True)
        self.work_button = flat_button(work_row, text='Escolher…', style='Ghost.TButton',
                                      command=self.select_workspace)
        self.work_button.pack(side='left', padx=(8, 0))
        self.paths_label = tk.Label(left, text='', bg=CARD, fg=MUTED, font=(FONT, 8),
                                    justify='left')
        self._auto_wrap(self.paths_label, left)
        self.paths_label.pack(anchor='w', pady=(6, 0))
        config_row = tk.Frame(left, bg=CARD)
        config_row.pack(fill='x', pady=(9, 0))
        tk.Label(config_row, text='Build', bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side='left')
        self.build_combo = ttk.Combobox(config_row, textvariable=self.build_type, state='readonly',
                                        width=15, values=('Release', 'Debug', 'RelWithDebInfo'))
        self.build_combo.pack(side='left', padx=(8, 18))
        tk.Label(config_row, text='Tarefas paralelas', bg=CARD, fg=MUTED,
                 font=(FONT, 9)).pack(side='left')
        self.jobs_spin = ttk.Spinbox(config_row, from_=1, to=64, textvariable=self.jobs, width=5)
        self.jobs_spin.pack(side='left', padx=(8, 18))
        self.save_button = flat_button(config_row, text='Salvar preferências', style='Secondary.TButton',
                                      command=self.save_settings)
        self.save_button.pack(side='left')
        generate_note = tk.Label(left,
                 text='Gerar port valida a revisão do dump, gera C++ e compila localmente. '
                      'Requer CMake, Ninja e Clang/C++23 (Build Tools + Windows SDK no Windows).',
                 bg=CARD, fg=MUTED, font=(FONT, 8), justify='left')
        generate_note.pack(anchor='w', pady=(6, 0))
        self._auto_wrap(generate_note, left)
        actions = tk.Frame(page, bg=BG)
        actions.pack(fill='x', pady=(10, 0))
        self.compile_button = flat_button(actions, text='Gerar port nativo', style='Secondary.TButton',
                                         command=self.generate_native, state='disabled')
        self.compile_button.pack(side='left')
        self.doctor_button = flat_button(actions, text='Verificar ambiente', style='Secondary.TButton',
                                        command=self.doctor)
        self.doctor_button.pack(side='left', padx=(6, 0))
        self.clear_button = flat_button(actions, text='Limpar cache…', style='Ghost.TButton',
                                       command=self.clear_cache)
        self.clear_button.pack(side='left', padx=(6, 0))
        self.summary = tk.Text(page, height=4, bg=BG, fg=INK, relief='flat',
                               wrap='word', padx=12, pady=12, font=(FONT, 9),
                               highlightthickness=1, highlightbackground=LINE)
        self.summary.pack(fill='both', expand=True, pady=(10, 0))
        self.set_summary('Nenhuma entrada validada.\n\nSelecione a pasta que contém default.xex e os '
                         'assets extraídos do jogo. O inventário é local e não modifica o dump.\n\n'
                         'Para jogar, o host local e a referência FSI precisam existir; o launcher '
                         'executa --validar antes de abrir a sessão. O modo 30 fps usa o perfil '
                         'principal. Todos os modos compartilham o save deste usuário.')
        self.requirements = tk.Frame(page, bg=CARD_ALT, highlightthickness=1,
                                     highlightbackground='#3a4f57')
        self.requirements.pack(fill='x', pady=(10, 0))
        tk.Label(self.requirements, text='Para outro computador com o mesmo dump', bg=CARD_ALT,
                 fg=ACCENT, font=(FONT, 9, 'bold'), anchor='w').pack(fill='x', padx=12, pady=(8, 1))
        requirements_note = tk.Label(self.requirements,
                 text='1. Confirme o SHA-256 do default.xex.  2. Compile o host '
                      'local e o plugin xenos.  3. Gere/valide o probe FSI.  4. Selecione o dump aqui: '
                      'nada do jogo é escrito fora do perfil isolado.', bg=CARD_ALT, fg=MUTED,
                 font=(FONT, 8), anchor='w', justify='left')
        requirements_note.pack(fill='x', padx=12, pady=(0, 8))
        self._auto_wrap(requirements_note, self.requirements, margin=34)
        def scroll(event):
            if getattr(event, 'num', None) == 4:
                amount = -3
            elif getattr(event, 'num', None) == 5:
                amount = 3
            else:
                amount = -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
            self.game_canvas.yview_scroll(amount, 'units')
            return 'break'
        def bind_scroll(widget):
            if not isinstance(widget, (ttk.Combobox, ttk.Spinbox, ttk.Entry)):
                for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                    widget.bind(event, scroll)
            for child in widget.winfo_children():
                bind_scroll(child)
        bind_scroll(page)

    # -------------------------------------------------------------- diag tab
    def _build_diag_tab(self):
        top = tk.Frame(self.diag_tab, bg=BG)
        top.pack(fill='x')
        tk.Label(top, text='Diagnóstico', bg=BG, fg=INK,
                 font=(FONT, 22, 'bold')).pack(side='left')
        self.environment_status_label = tk.Label(top, textvariable=self.environment_status,
                                                 bg=BG, fg=MUTED, font=(FONT, 9))
        self.environment_status_label.pack(side='right', pady=(5, 0))
        env_card = self._card(self.diag_tab, fill='x', pady=(8, 0))
        self.environment = tk.Text(env_card, bg=BG, fg=INK, relief='flat', height=2, wrap='word',
                                   padx=10, pady=8, font=(MONO, 9), highlightthickness=0)
        self.environment.pack(fill='x', padx=10, pady=8)
        self.environment.insert('end', 'Execute “Verificar ambiente” para consultar ferramentas e versões locais.')
        self.environment.configure(state='disabled')
        task_card = self._card(self.diag_tab, fill='x', pady=(10, 0))
        self.task_tree = ttk.Treeview(task_card, columns=('state', 'duration'),
                                      show='tree headings', height=5)
        self.task_tree.heading('#0', text='Tarefa')
        self.task_tree.heading('state', text='Estado')
        self.task_tree.heading('duration', text='Duração')
        self.task_tree.column('#0', width=500)
        self.task_tree.column('state', width=130)
        self.task_tree.column('duration', width=100)
        self.task_tree.pack(fill='x', padx=10, pady=10)
        self.logs = tk.Text(self.diag_tab, bg=BG, fg=INK, insertbackground=INK, relief='flat',
                            wrap='word', font=(MONO, 8), height=8,
                            highlightthickness=1, highlightbackground=LINE)
        self.logs.pack(fill='both', expand=True, pady=(10, 0))
        self.logs.configure(state='disabled')
        actions = tk.Frame(self.diag_tab, bg=BG)
        actions.pack(fill='x', pady=(10, 0))
        self.export_button = flat_button(actions, text='Salvar diagnóstico e logs', style='Secondary.TButton',
                                        command=self.export_report)
        self.export_button.pack(side='left')
        flat_button(actions, text='Ferramentas de texturas…', style='Ghost.TButton', command=self.show_texture_tools).pack(side='left', padx=6)
        self.copy_button = flat_button(actions, text='Copiar logs', style='Ghost.TButton',
                                      command=self.copy_logs)
        self.copy_button.pack(side='left', padx=(6, 0))
        lightweight_row = tk.Frame(self.diag_tab, bg=BG)
        lightweight_row.pack(fill='x', pady=(8, 0))
        self.lightweight_check = ttk.Checkbutton(
            lightweight_row, text='Manter instalação leve',
            variable=self.lightweight, command=lambda: self.save_settings(quiet=True))
        self.lightweight_check.pack(anchor='w')
        # Texto em linha própria: dividir a linha com o checkbox cortava o texto.
        lightweight_note = tk.Label(lightweight_row,
                 text='Remove ferramentas e caches de textura após gerar/atualizar. '
                      'Saves, configurações, shaders, recibos e o pack HD são preservados.',
                 bg=BG, fg=MUTED, font=(FONT, 9), justify='left')
        lightweight_note.pack(anchor='w', pady=(4, 0))
        self._auto_wrap(lightweight_note, lightweight_row)
        report_label = tk.Label(self.diag_tab, textvariable=self.report_path, bg=BG,
                                fg=MUTED, font=(FONT, 8), justify='left')
        report_label.pack(anchor='w', pady=(7, 0))
        self._auto_wrap(report_label, self.diag_tab)

    # ---------------------------------------------------------- graphics sync
    def _set_graphics_vars(self, data):
        self._syncing = True
        try:
            self.graphics_preset.set(data['preset'])
            self.fps_target.set(data['fps_target'])
            self.unlimited_target.set(graphics.UNLIMITED_TARGET_LABELS[data['unlimited_target']])
            self.vsync.set(data['vsync'])
            self.shader_mode.set(data['shader_mode'])
            self.shader_preload.set(data['shader_preload'])
            self.upscaler.set(graphics.UPSCALER_LABELS[data['upscaler']])
            self.antialiasing.set(graphics.ANTIALIASING_LABELS[data['antialiasing']])
            self.output_resolution.set('Automática' if data['output_resolution'] == 'auto' else data['output_resolution'])
            self.fullscreen.set(data['fullscreen'])
            self.fsr_sharpness.set(data['fsr_sharpness'])
            self.custom_render_scale.set(data['render_scale'])
            self.custom_msaa.set(data['msaa_2x'])
            self.custom_aniso.set(ANISO_LABELS.get(data['anisotropic'], ANISO_LABELS[3]))
            self.custom_texture.set(graphics.TEXTURE_QUALITY_LABELS.get(
                data['texture_quality'], graphics.TEXTURE_QUALITY_LABELS['default']))
            self.custom_dither.set(data['present_dither'])
            if data['fps_target'] != 'unlimited':
                self._vsync_preference = bool(data['vsync'])
        finally:
            self._syncing = False

    def _graphics_data(self):
        target = self.fps_target.get()
        preset = self.graphics_preset.get()
        reverse_unlimited = {label: key for key, label in graphics.UNLIMITED_TARGET_LABELS.items()}
        common = dict(fps_target=target,
                      unlimited_target=reverse_unlimited.get(self.unlimited_target.get(), graphics.DEFAULT_UNLIMITED_TARGET),
                      vsync=self.vsync.get(), fullscreen=self.fullscreen.get(), fsr_sharpness=self.fsr_sharpness.get(),
                      shader_mode=self.shader_mode.get(),
                      shader_preload=self.shader_preload.get(),
                      output_resolution='auto' if self.output_resolution.get() == 'Automática' else self.output_resolution.get())
        if preset == 'custom':
            return graphics.from_options(
                'custom',
                upscaler={label: key for key, label in graphics.UPSCALER_LABELS.items()}.get(self.upscaler.get(), 'bilinear'),
                antialiasing={label: key for key, label in graphics.ANTIALIASING_LABELS.items()}.get(self.antialiasing.get(), 'fxaa'),
                render_scale=self.custom_render_scale.get(),
                msaa_2x=self.custom_msaa.get(),
                anisotropic=ANISO_BY_LABEL.get(self.custom_aniso.get(), 3),
                texture_quality=TEXTURE_BY_LABEL.get(self.custom_texture.get(), 'default'),
                present_dither=self.custom_dither.get(),
                **common)
        return graphics.from_options(preset, **common)

    def _refresh_graphics_ui(self):
        try:
            data = self._graphics_data()
            text = graphics.summary(data)
        except (PortError, tk.TclError) as exc:
            data, text = None, str(exc)
        self.graphics_summary.set(text)
        target = self.fps_target.get()
        preset = self.graphics_preset.get()
        reverse_unlimited = {label: key for key, label in graphics.UNLIMITED_TARGET_LABELS.items()}
        choice = (graphics.fps_choice(data) if data else
                  (reverse_unlimited.get(self.unlimited_target.get(), graphics.DEFAULT_UNLIMITED_TARGET)
                   if target == 'unlimited' else target))
        self.home_preset.set(graphics.PRESET_LABELS[preset])
        self.home_fps.set(graphics.fps_choice_label(choice))
        self.home_display.set('Tela cheia' if self.fullscreen.get() else 'Em janela')
        if data:
            suffix = ' · padrão' if choice == '30' else (' · sem VSync' if choice in ('120', '240') else ' · experimental')
            self.quick_target.set(graphics.fps_choice_label(choice) + suffix)
            self.quick_graphics.set(
                f"{graphics.PRESET_LABELS[preset]} · {graphics.internal_resolution(data['render_scale'])}")
            self.quick_profile.set('Usuário do sistema · save compartilhado')
        for name, button in self.preset_buttons.items():
            button.configure(style='PresetOn.TButton' if name == preset else 'Preset.TButton')
        if choice in ('120', '240'):
            self.target_buttons['unlimited'] = self.target_buttons[choice]
        for name, button in self.target_buttons.items():
            if name == 'unlimited':
                continue
            button.configure(style='PresetOn.TButton' if name == choice else 'Preset.TButton')
        self.warning_frame.pack_forget()
        if target == '60':
            self.warning_text.set('60 FPS EXPERIMENTAL · Seus saves são compartilhados entre os modos. '
                                  'A campanha completa ainda está em validação.')
            self.warning_frame.pack(side='top', fill='x', pady=(0, 10), before=self.quick_config)
        elif target == 'unlimited':
            self.warning_text.set(f'{choice} FPS · EXPERIMENTAL · Pacing desativado. Pode aumentar '
                                  'a carga da GPU, causar tearing ou alterar a velocidade do jogo. '
                                  'Seus saves continuam compartilhados.')
            self.warning_frame.pack(side='top', fill='x', pady=(0, 10), before=self.quick_config)
        note = graphics.TARGET_DESCRIPTIONS[target]
        if target == 'unlimited':
            risk = note.split('Pode acelerar', 1)
            risk = ('Pode acelerar' + risk[1]) if len(risk) > 1 else ''
            note = (f'Pacing desativado e relógio da engine em {choice} fps. {risk} '
                    'VSync fica desligado e o save pertence ao usuário.')
        self.target_note.configure(text=note, fg=WARN if target != '30' else MUTED)
        self._refresh_custom_state()
        self._refresh_engine_status()
        self._refresh_hd_status()

    def _refresh_custom_state(self):
        state = 'disabled' if self.busy else 'normal'
        for widget in (self.render_scale_spin, self.msaa_check, self.aniso_combo,
                       self.texture_combo, self.dither_check):
            widget.configure(state=state)
        self.msaa_check.configure(state='disabled')
        self.render_scale_spin.configure(state='disabled' if self.busy else 'readonly')
        if not self.busy:
            self.aniso_combo.configure(state='readonly')
            self.texture_combo.configure(state='readonly')
        if self.fps_target.get() == 'unlimited' or self.busy:
            self.vsync_check.configure(state='disabled')
        else:
            self.vsync_check.configure(state='normal')
        sharpenable = self.upscaler.get() in (graphics.UPSCALER_LABELS['fsr1'], graphics.UPSCALER_LABELS['cas'])
        self.sharpness_spin.configure(state='normal' if not self.busy and sharpenable else 'disabled')
        for button in self.sharpness_preset_buttons:
            button.configure(state=str(self.sharpness_spin['state']))
        if self.busy:
            self.shader_combo.configure(state='disabled')
        else:
            self.shader_combo.configure(state='readonly')

    def _on_custom_changed(self):
        if self._syncing or self.busy:
            return
        if self.graphics_preset.get() != 'custom':
            self._syncing = True
            try:
                self.graphics_preset.set('custom')
            finally:
                self._syncing = False
        self._refresh_graphics_ui()

    def _on_target_changed(self):
        if self._syncing:
            return
        target = self.fps_target.get()
        if target == 'unlimited':
            if self.vsync.get():
                self._syncing = True
                try:
                    self._vsync_preference = True
                    self.vsync.set(False)
                finally:
                    self._syncing = False
        else:
            if not self.vsync.get() and self._vsync_preference:
                self._syncing = True
                try:
                    self.vsync.set(True)
                finally:
                    self._syncing = False
        self._refresh_graphics_ui()

    def _on_vsync_changed(self):
        if self._syncing:
            return
        if self.fps_target.get() != 'unlimited':
            self._vsync_preference = bool(self.vsync.get())
        self._refresh_graphics_ui()

    def choose_preset(self, name):
        if self.busy:
            return
        try:
            data = graphics.apply_preset(name, self._graphics_data())
        except PortError as exc:
            self.status.set(str(exc))
            return
        self._set_graphics_vars(data)
        self._refresh_graphics_ui()
        self.status.set(f'Preset {graphics.PRESET_LABELS[name]} selecionado para a próxima sessão.')

    def choose_target(self, choice):
        """``30/60`` são alvos diretos; ``120/240`` usam o hook sem pacing."""
        if self.busy:
            return
        if choice in ('120', '240'):
            self.unlimited_target.set(graphics.UNLIMITED_TARGET_LABELS[choice])
            internal, shown = 'unlimited', choice
        elif choice == 'unlimited':
            reverse = {label: key for key, label in graphics.UNLIMITED_TARGET_LABELS.items()}
            shown = reverse.get(self.unlimited_target.get(), graphics.DEFAULT_UNLIMITED_TARGET)
            internal = 'unlimited'
        elif choice in ('30', '60'):
            internal, shown = choice, choice
        else:
            raise PortError('GRAPHICS_VALUE', 'Limite de quadros inválido.')
        old = self.fps_target.get()
        old_choice = (graphics.fps_choice(self._graphics_data())
                      if old == 'unlimited' else old)
        self.fps_target.set(internal)
        if internal == 'unlimited':
            self.vsync.set(False)
        self._refresh_graphics_ui()
        if old_choice != shown:
            self.status.set(f'Alvo alterado para {graphics.fps_choice_label(shown)}. '
                            'As opções só valem para a próxima sessão.')

    def restore_graphics(self):
        if self.busy:
            return
        self._set_graphics_vars(graphics.defaults())
        self._refresh_graphics_ui()
        self.status.set('Opções gráficas restauradas para o padrão de 30 fps.')

    # ------------------------------------------------------------- state/UI
    def _source_ready(self):
        try:
            folder = Path(self.source.get()).expanduser()
        except (OSError, ValueError):
            return False
        return bool(self.source.get()) and folder.is_dir() and (folder / 'default.xex').is_file()

    def _engine_paths(self, target=None):
        target = target or self.fps_target.get()
        try:
            installation = read_install(PROJECT)
        except PortError:
            installation = None
        if installation:
            return PROJECT / installation['binary'], PROJECT / '.aster/config/native-install.json'
        binary, report = MODE_FILES[target]
        return PROJECT / binary, PROJECT / report

    def _backend_update_needed(self):
        try:
            installation = read_install(PROJECT)
        except PortError:
            return False
        return bool(backend_update_reason(installation))

    def _engine_ready(self, target=None):
        if self._backend_update_needed():
            return False
        binary, report = self._engine_paths(target)
        return binary.is_file() and report.is_file()

    def _refresh_engine_status(self):
        target = self.fps_target.get()
        binary, report = self._engine_paths(target)
        if self._backend_update_needed():
            self.engine_status.set(backend_update_reason(read_install(PROJECT)))
        elif binary.is_file() and report.is_file():
            self.engine_status.set('Preparação local encontrada')
        elif binary.is_file():
            self.engine_status.set('Falta concluir a verificação do jogo')
        else:
            self.engine_status.set('Jogo ainda não preparado')
        self._refresh_play_state()

    def _refresh_play_state(self):
        if self.busy:
            return
        ready = self._source_ready() and self._engine_ready()
        self.hero.set_status('PRONTO PARA JOGAR · SAVE COMPARTILHADO DO USUÁRIO' if ready else
                             'SELECIONE SEU DUMP PARA COMEÇAR' if not self._source_ready() else
                             'PREPARE O JOGO UMA VEZ. REUTILIZE NAS PRÓXIMAS ABERTURAS.')
        # Painel de status da arte: disco e hash do dump reconhecido.
        result = self.last_result if isinstance(self.last_result, dict) else {}
        manifest = result.get('directory_manifest_sha256') or result.get('digest')
        if manifest:
            self.hero.set_info('disc', f'DISCO :: XEX {str(manifest)[:8].upper()}')
            self.hero.set_info('sha', f'SHA-256 :: {str(manifest)[:32]}…')
        label = ('JOGAR' if ready else
                 'ATUALIZAR PORT' if self._backend_update_needed() else 'GERAR PORT NATIVO')
        state = 'normal' if self._source_ready() else 'disabled'
        self.play_button.configure(state=state, text=label)
        self.compile_button.configure(state='normal' if self._source_ready() else 'disabled')

    def _fps_choice(self):
        """Valor numérico do seletor (30/60/120/240), não o modo interno."""
        internal = self.fps_target.get()
        if internal != 'unlimited':
            return internal
        reverse = {label: key for key, label in graphics.UNLIMITED_TARGET_LABELS.items()}
        return reverse.get(self.unlimited_target.get(), graphics.DEFAULT_UNLIMITED_TARGET)

    def _idle_status(self):
        if not self.source.get():
            return 'Selecione a pasta do jogo para começar.'
        if not self._source_ready():
            return 'A pasta selecionada precisa conter default.xex.'
        if not self._engine_ready():
            target = graphics.fps_choice_label(self._fps_choice())
            return f'Build ou referência FSI ausente para {target}; consulte Jogo e arquivos.'
        target = graphics.fps_choice_label(self._fps_choice())
        preset = graphics.PRESET_LABELS[self.graphics_preset.get()]
        return f'Pronto para abrir {target} com preset {preset}.'

    def _sync_session_actions(self):
        running = self.busy and self.experimental_process is not None
        for widget, visible in ((self.cancel_button, self.busy and not running),
                                (self.stop_experimental_button, running)):
            if visible and not widget.winfo_manager():
                widget.pack(side='left', padx=(0, 12), before=self.quick_save_button)
            elif not visible and widget.winfo_manager():
                widget.pack_forget()
        self.stop_experimental_button.configure(state='normal' if running else 'disabled')

    def _set_busy_controls(self, enabled):
        for widget in self.widgets:
            try:
                widget.configure(state='normal' if enabled else 'disabled')
            except tk.TclError:
                pass
        for button in list(self.preset_buttons.values()) + list(self.target_buttons.values()):
            button.configure(state='normal' if enabled else 'disabled')
        for widget in self._readonly_widgets:
            widget.configure(state='readonly' if enabled else 'disabled')
        self.compile_button.configure(state='normal' if enabled and self._source_ready() else 'disabled')
        self.cancel_button.configure(state='disabled' if enabled else 'normal')
        self.hd_cancel_button.configure(state='normal' if self.hd_running and not enabled else 'disabled')
        self.build_cancel_button.configure(state='normal' if not enabled and self.build_running else 'disabled')
        self.stop_experimental_button.configure(
            state='normal' if (not enabled and self.experimental_process is not None) else 'disabled')
        self._refresh_custom_state()

    # --------------------------------------------------------------- actions
    def select_hd_pack(self):
        if self.busy:
            return
        directory = filedialog.askdirectory(title='Pacote HD local preparado pelo Real-ESRGAN')
        if not directory:
            return
        self.hd_running = True
        self.hd_progress.configure(mode='indeterminate', value=0)
        self.hd_progress.start(15)
        def action():
            from .texture_pack import validate_texture_pack
            self.cancel.check()
            verified = validate_texture_pack(directory, cancel=self.cancel)
            self.cancel.check()
            return {'pack': str(verified), 'material_count': self._hd_count(verified), 'state': 'verified'}
        self.start(action, 'Selecionar pacote HD')
        self.hd_status.set('Conferindo integridade do pacote local…')

    @staticmethod
    def _hd_count(verified):
        if isinstance(verified, (str, Path)):
            manifest = Path(verified) / ('library.json' if (Path(verified) / 'library.json').exists() else 'pack.json')
            try:
                if manifest.is_file() and manifest.stat().st_size <= 4 * 1024 * 1024:
                    verified = json.loads(manifest.read_text(encoding='utf8'))
                elif (Path(verified) / 'texture.index').is_file():
                    return 1
            except (OSError, ValueError):
                return None
        if isinstance(verified, dict):
            for key in ('material_count', 'count'):
                count = verified.get(key)
                if type(count) is int and count >= 0:
                    return count
            for key in ('textures', 'materials', 'entries'):
                if isinstance(verified.get(key), list):
                    return len(verified[key])
        return None

    def _refresh_hd_status(self):
        if self.hd_running:
            return
        try:
            active = self._graphics_data()['texture_quality'] in ('high', 'ultra')
        except (PortError, tk.TclError):
            return
        self.hd_auto_button.configure(state='normal' if active and not self.busy else 'disabled')
        if not self.hd_texture_pack.get():
            scale = '4x' if self._graphics_data()['texture_quality'] == 'ultra' else '2x'
            self.hd_status.set(f'HD {scale} · preparação automática antes de jogar' if active else 'Texturas originais neste preset')
            return
        count = self.hd_material_count
        prepared = f'{count} materiais preparados' if count is not None else 'Pacote local selecionado'
        self.hd_status.set(prepared + (' · habilitado neste preset' if active else ' · ative Alta/Ultra para usar'))

    def use_original_textures(self):
        if self.busy:
            return
        self.hd_texture_pack.set('')
        self.hd_material_count = None
        self._refresh_hd_status()
        self.save_settings(quiet=True)

    def select_hd_catalog(self):
        if self.busy:
            return
        path = filedialog.askopenfilename(title='Catálogo local de materiais revisados',
                                          filetypes=[('Catálogo JSON', '*.json')])
        if path:
            self.hd_texture_catalog.set(path)
            self.save_settings(quiet=True)
            self.status.set('Catálogo selecionado · revisão e integridade serão conferidas antes da IA')

    def prepare_hd_pack(self):
        if self.busy:
            return
        if not self.hd_texture_catalog.get():
            self.select_hd_catalog()
        if not self.hd_texture_catalog.get():
            return
        if not messagebox.askyesno('Preparar materiais HD',
                'Preparar somente os materiais de cor opaca revisados deste catálogo?\n\n'
                'O Real-ESRGAN e seu modelo oficial serão baixados se necessário (cerca de 50 MB). '
                'A preparação usa a GPU fora da partida e reutiliza resultados já verificados. '
                'Isso não constitui um pacote HD completo do jogo.'):
            return
        catalog = Path(self.hd_texture_catalog.get())
        try:
            cfg = self.config()
            settings.save(cfg, PROJECT)
            work = Workspace(cfg['workspace'], PROJECT)
        except (PortError, OSError) as exc:
            self.status.set(str(exc))
            return
        self.hd_running = True
        self.hd_progress.configure(mode='indeterminate', value=0)
        self.hd_progress.start(15)
        def action():
            from .texture_pack import prepare_texture_pack, validate_texture_pack
            output = prepare_texture_pack(catalog, PROJECT, work, cancel=self.cancel,
                                          emit=lambda e: self.queue.put(('hd-event', '', e)),
                                          allow_download=True)
            return {'pack': str(output), 'material_count': self._hd_count(validate_texture_pack(output, cancel=self.cancel)),
                    'state': 'prepared', 'runtime_rendered': False}
        self.start(action, 'Preparar texturas HD')

    def _task_progress_event(self, event):
        if self.build_running:
            return
        if event.get('pid') or event.get('state') == 'completed':
            self.footer_progress.stop()
            self.footer_progress.configure(mode='determinate')
            self.task_progress.set(100)
            return
        completed, total = event.get('completed'), event.get('total')
        if isinstance(completed, (int, float)) and isinstance(total, (int, float)) and total > 0:
            self.footer_progress.stop()
            self.footer_progress.configure(mode='determinate')
            self.task_progress.set(max(0, min(100, completed / total * 100)))

    def _hd_event(self, event):
        self._task_progress_event(event)
        message = event.get('message') or event.get('task') or 'Preparando materiais HD…'
        self.status.set(message)
        self.hd_status.set(message)
        completed, total = event.get('completed'), event.get('total')
        if isinstance(completed, (int, float)) and isinstance(total, (int, float)) and total > 0:
            self.hd_progress.stop()
            self.hd_progress.configure(mode='determinate', value=max(0, min(100, completed / total * 100)))

    def refresh_paths(self):
        try:
            work = Workspace(self.workspace.get(), PROJECT)
            self.paths_label.configure(text=f'Saída: {work.path("output")}\n'
                                            f'Cache: {work.path("cache/v1")}')
        except PortError as exc:
            self.paths_label.configure(text=str(exc))

    def config(self):
        try:
            return settings.validate({'schema': 2, 'workspace': self.workspace.get(),
                                      'source': self.source.get(), 'build_type': self.build_type.get(),
                                      'jobs': self.jobs.get(), 'hd_texture_pack': self.hd_texture_pack.get(),
                                      'hd_texture_catalog': self.hd_texture_catalog.get(),
                                      'lightweight': bool(self.lightweight.get()),
                                      'graphics': self._graphics_data(),
                                      'controls': self.controls_panel.get_settings(),
                                      'languages': self.language_controls.get()}, PROJECT)
        except tk.TclError as exc:
            raise PortError('SETTINGS_VALUE', 'Número de tarefas inválido.') from exc

    def save_settings(self, quiet=False):
        try:
            p = settings.save(self.config(), PROJECT)
            if not quiet:
                self.log({'task': 'Salvar preferências', 'state': 'completed', 'path': str(p)})
                self.status.set('Preferências salvas localmente • o save do jogo não foi alterado')
            return True
        except (PortError, OSError) as exc:
            self.status.set(str(exc))
            if not quiet:
                messagebox.showerror('Configuração inválida', str(exc))
            return False

    def close(self):
        if self.closed:
            return
        self.save_settings(quiet=True)
        with self.experimental_lock:
            self.closed = True
        self._cancel_session_tick()
        self.footer_progress.stop()
        self.update_cancel.cancel()
        self.cancel.cancel()
        self.stop_experimental()
        self.progress.stop()
        try:
            self.root.after_cancel(self.after_id)
        except tk.TclError:
            pass
        self.cancel_animations()
        self.root.destroy()

    def stop_experimental(self):
        """Stop only the child started by this launcher; never search global PIDs."""
        self.cancel.cancel()
        with self.experimental_lock:
            process = self.experimental_process
        if process is None:
            return
        try:
            process.terminate()
        except ProcessLookupError:
            return

        def stop():
            try:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            except ProcessLookupError:
                pass

        threading.Thread(target=stop, daemon=False).start()
        self._cancel_session_tick()

    def _cancel_session_tick(self):
        if self._session_tick is not None:
            try:
                self.root.after_cancel(self._session_tick)
            except tk.TclError:
                pass
            self._session_tick = None
        self.session_started = None
        try:
            self.hero.set_session_seconds(None)
        except tk.TclError:
            pass

    def _confirm_target(self, target):
        if target == '30':
            return True
        if target == '60':
            title = '60 fps experimental'
            text = ('O modo 60 fps é experimental.\n\n'
                    'O passo de simulação foi medido em par com 30 fps, mas combate, física, '
                    'animações, áudio e campanha completa não estão certificados.\n\n'
                    'Usa o mesmo save deste usuário em todos os alvos de FPS.\n\n'
                    'Deseja abrir mesmo assim?')
        else:
            title = f'{self._fps_choice()} fps experimental'
            text = (f'Os alvos de {self._fps_choice()} fps removem a espera de pacing do motor.\n\n'
                    'Ele desliga o VSync, usa apresentação imediata e pode causar tearing, alto '
                    'consumo de GPU e velocidade de simulação incorreta.\n\n'
                    'O ganho real acima de 60 fps e a estabilidade da campanha ainda não foram validados. '
                    'Prefira 30 ou 60 fps para uso normal.\n\n'
                    'Usa o mesmo save deste usuário em todos os alvos de FPS.\n\n'
                    'Deseja abrir mesmo assim?')
        return messagebox.askyesno(title, text)

    def _tick_session(self):
        """Atualiza o temporizador da sessão enquanto o jogo está aberto."""
        if self.session_started is None or self.experimental_process is None:
            return
        try:
            elapsed = int(time.time() - self.session_started)
            self.hero.set_session_seconds(elapsed)
        except tk.TclError:
            return
        self._session_tick = self.root.after(1000, self._tick_session)

    def play_command(self, folder=None):
        folder = Path(folder or self.source.get()).expanduser().resolve()
        data = self._graphics_data()
        command = python_command(PROJECT / 'scripts/play_green_lantern.py') + [
                   '--shader-mode', data['shader_mode'],
                   '--vsync', 'on' if data['vsync'] else 'off',
                   '--fps-target', data['fps_target'],
                   '--output-resolution', data['output_resolution'],
                   '--graphics-preset', data['preset'], '--upscaler', data['upscaler'],
                   '--fullscreen', 'on' if data['fullscreen'] else 'off',
                   '--fsr-sharpness', str(data['fsr_sharpness']),
                   '--shader-preload', 'on' if data['shader_preload'] else 'off']
        if data['preset'] == 'custom':
            command += ['--antialiasing', data['antialiasing'],
                        '--render-scale', str(data['render_scale']),
                                                '--anisotropic', str(data['anisotropic']),
                        '--texture-quality', data['texture_quality'],
                        '--dither', 'on' if data['present_dither'] else 'off']
        if data['fps_target'] == 'unlimited':
            command += ['--present-mode', 'immediate',
                        '--unlimited-target', data['unlimited_target'],
                        '--aster_experimental_unlimited_fps=true']
        if self.hd_texture_pack.get() and data['texture_quality'] in ('high', 'ultra'):
            command += ['--hd-texture-pack', self.hd_texture_pack.get()]
        command += ['--controls-json', json.dumps(self.controls_panel.get_settings(),
                                                 ensure_ascii=False, separators=(',', ':')),
                    '--subtitle-language', self.language_controls.get()['subtitle_language'],
                    '--voice-language', self.language_controls.get()['voice_language']]
        command.append(str(folder))
        return command

    def play(self):
        if self.update_installing:
            return
        if self.busy or self.closed:
            return
        target = self.fps_target.get()
        if not self._source_ready():
            messagebox.showwarning('Pasta do jogo', 'Selecione uma pasta que contenha default.xex.')
            self.status.set('Selecione uma pasta válida com default.xex.')
            return
        if not self._engine_ready(target):
            self.generate_native()
            return
        if not self._confirm_target(target):
            self.status.set(f'{graphics.fps_choice_label(self._fps_choice())} cancelado • '
                            '30 fps continua sendo o padrão')
            return
        if not self.save_settings(quiet=True):
            return
        kind = TARGET_TITLES[target]
        # All Tk variable reads happen here, on the main thread. The worker
        # must only deal with plain values so Tcl is never touched off-thread.
        folder = Path(self.source.get()).expanduser()
        try:
            graphics_data = self._graphics_data()
        except (PortError, tk.TclError) as exc:
            self.status.set(str(exc))
            return
        command = self.play_command(folder)
        texture_work = Workspace(self.workspace.get(), PROJECT)
        installation = read_install(PROJECT)
        lightweight = bool(self.lightweight.get())
        configured_pack = self.hd_texture_pack.get()
        choice_label = graphics.fps_choice_label(self._fps_choice())
        def action():
            if installation and graphics_data['shader_preload']:
                from .shader_prepare import prepare_game_shaders
                prepare_game_shaders(folder, PROJECT / PROFILE_FILES[target], PROJECT,
                    texture_work, installation, cancel=self.cancel,
                    emit=lambda e: self.queue.put(('event', '', e)))
            from .texture_pipeline import ensure_graphics_textures
            prepared = ensure_graphics_textures(folder, graphics_data, PROJECT, texture_work,
                cancel=self.cancel, emit=lambda e: self.queue.put(('hd-event', '', e)), allow_download=True)
            self.queue.put(('hd-selection', '', prepared))
            # Rebuild only the HD argument from worker-owned plain values.
            if '--hd-texture-pack' in command:
                pos = command.index('--hd-texture-pack'); del command[pos:pos + 2]
            if prepared['pack']:
                command[-1:-1] = ['--hd-texture-pack', prepared['pack']]
            checked = subprocess.run(command + ['--dry-run'], capture_output=True, text=True,
                                     timeout=30, cwd=PROJECT, env=external_env())
            self.cancel.check()
            if checked.returncode:
                raise PortError('EXPERIMENTAL_VALIDATION', (checked.stderr or checked.stdout).strip()
                                or 'A validação da instalação falhou.')
            if lightweight:
                from .retention import trim_workspace
                try:
                    report = trim_workspace(PROJECT, texture_work.root,
                                            keep_packs=[prepared.get('pack'), configured_pack])
                except Exception as exc:
                    report = {'state': 'skipped', 'warnings': [str(exc)],
                              'message': 'Modo leve não aplicado; o jogo será aberto normalmente.'}
                self.queue.put(('retention', '', report))
            output = PROJECT / '.aster/reports' / f'launcher-play-{time.time_ns()}.log'
            output.parent.mkdir(parents=True, exist_ok=True)
            process = None
            try:
                with output.open('w') as console:
                    console.write(checked.stdout)
                    console.flush()
                    with self.experimental_lock:
                        self.cancel.check()
                        if self.closed:
                            raise PortError('CANCELLED', 'Launcher fechado antes de iniciar o jogo.')
                        process = subprocess.Popen(command, cwd=PROJECT, stdout=console,
                                                   stderr=subprocess.STDOUT, env=external_env())
                        self.experimental_process = process
                    self.queue.put(('event', '', {
                        'task': kind, 'state': 'running',
                        'message': f'{choice_label} aberto. '
                                   f'Preset {graphics.PRESET_LABELS[graphics_data["preset"]]}. '
                                   'Feche a janela do jogo ou use Encerrar sessão.',
                        'log': str(output), 'pid': process.pid}))
                    code = process.wait()
                self.cancel.check()
                stats = None
                if self.session_started is not None:
                    try:
                        stats = session_stats.finish(PROJECT, self.session_started, fps_target=target)
                    except (OSError, PortError) as exc:
                        self.queue.put(('event', '', {
                            'task': kind, 'state': 'running',
                            'message': f'Sessão encerrada, mas as horas jogadas não foram salvas: {exc}'}))
                if code:
                    raise PortError('EXPERIMENTAL_EXIT', f'A sessão terminou com código {code}. Consulte {output}')
                return {'ready': False, 'experimental': target != '30', 'fps_target': target,
                        'graphics_preset': graphics_data['preset'],
                        'graphics': graphics_data, 'exit_code': code, 'log': str(output),
                        'session_stats': stats}
            finally:
                with self.experimental_lock:
                    if self.experimental_process is process:
                        self.experimental_process = None
                try:
                    self.session_started = None
                    self.hero.set_session_seconds(None)
                except Exception:
                    pass
        self.session_started = time.time()
        self.hero.set_mission('dump', 'CARREGADO', 'on')
        self.hero.set_mission('port', 'ATIVO', 'on')
        self.start(action, kind)
        self.stop_experimental_button.configure(state='normal')

    def play_experimental(self):
        self.play()

    def play_experimental_60fps(self):
        self.choose_target('60')
        self.play()

    # -------------------------------------------------------------- utilities
    def set_summary(self, text):
        self.summary.configure(state='normal')
        self.summary.delete('1.0', 'end')
        self.summary.insert('end', text)
        self.summary.configure(state='disabled')

    def log(self, event):
        self.events.append(event)
        self.events = self.events[-1000:]
        self.logs.configure(state='normal')
        self.logs.insert('end', json.dumps(event, ensure_ascii=False) + '\n')
        if int(self.logs.index('end-1c').split('.')[0]) > 1500:
            self.logs.delete('1.0', '500.0')
        self.logs.see('end')
        self.logs.configure(state='disabled')
        if event.get('task') and event.get('state'):
            name = event['task']
            values = (event['state'], f"{event['seconds']:.3f}s" if 'seconds' in event else '—')
            if self.task_tree.exists(name):
                self.task_tree.item(name, values=values)
            else:
                self.task_tree.insert('', 'end', iid=name, text=name, values=values)

    def select(self):
        p = filedialog.askopenfilename(title='Selecionar ISO ou XEX',
                                      filetypes=[('Dumps Xbox 360', '*.iso *.ISO *.xex *.XEX'),
                                                 ('Todos', '*')])
        if p:
            self.source.set(p)
            self.save_settings(quiet=True)
            self.inspect()

    def select_folder(self):
        p = filedialog.askdirectory(title='Pasta com default.xex e assets do jogo', mustexist=True)
        if p:
            self.source.set(p)
            self.save_settings(quiet=True)
            self.inspect()

    def select_workspace(self):
        p = filedialog.askdirectory(title='Selecionar diretório de trabalho dentro do projeto',
                                    initialdir=str(PROJECT), mustexist=True)
        if p:
            self.workspace.set(p)

    def open_profile(self):
        path = PROJECT / PROFILE_FILES[self.fps_target.get()] / 'user'
        path.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == 'win32':
                import os
                os.startfile(path)
            else:
                subprocess.Popen(['xdg-open', str(path)], env=external_env())
        except OSError as exc:
            self.status.set(f'Não foi possível abrir o perfil: {exc}')

    def export_save(self):
        default = save_manager.default_export_name()
        path = filedialog.asksaveasfilename(
            title='Exportar save do Green Lantern', defaultextension='.zip',
            initialfile=default, filetypes=[('Pacote de save', '*.zip')])
        if not path:
            return
        try:
            result = save_manager.export_save(PROJECT, path)
        except (PortError, OSError) as exc:
            messagebox.showerror('Exportar save', str(exc))
            self.status.set(f'Exportar save: {exc}')
            return
        self.status.set(f'Save exportado · {result["files"]} arquivos · {result["path"]}')

    def import_save(self):
        path = filedialog.askopenfilename(
            title='Importar save do Green Lantern',
            filetypes=[('Pacote de save', '*.zip'), ('Todos os arquivos', '*.*')])
        if not path:
            return
        if not messagebox.askyesno(
                'Importar save',
                'O save atual deste usuário será preservado em uma pasta de backup '
                'e substituído pelo conteúdo do pacote.\n\nContinuar?'):
            return
        try:
            result = save_manager.import_save(PROJECT, path)
        except (PortError, OSError) as exc:
            messagebox.showerror('Importar save', str(exc))
            self.status.set(f'Importar save: {exc}')
            return
        backup = f' · backup em {result["backup"]}' if result.get('backup') else ''
        self.status.set(f'Save importado · {result["files"]} arquivos{backup}')

    def start(self, action, kind):
        if self.update_installing:
            return False
        if self.busy:
            return False
        self.busy = True
        self.build_running = kind == 'Gerar port'
        if self.build_running:
            self.stage_states = {key: 'pending' for key, *_ in BUILD_STAGES}
            self.active_stage = None
            self.build_reused = False
            self.build_heading.set('Preparando sua versão para PC')
            self.build_detail.set('Conferindo o dump e o ambiente local…')
            self.build_measure.set('Aguardando a primeira etapa')
            self.build_elapsed.set('00:00')
            self._paint_build_steps()
        self.cancel = Cancellation()
        self._set_busy_controls(False)
        self.progress.configure(mode='indeterminate')
        self.progress.start(15)
        self.footer_progress.configure(mode='indeterminate')
        self.footer_progress.start(18)
        self.task_started = time.monotonic()
        self.status.set('Tarefa em andamento…')
        self.log({'task': kind, 'state': 'running'})

        def worker():
            try:
                result = action()
                self.queue.put(('done', kind, result))
            except PortError as exc:
                self.queue.put(('error', kind, exc.as_dict()))
            except Exception as exc:
                self.queue.put(('error', kind, {'code': 'UNEXPECTED', 'message': str(exc)}))

        threading.Thread(target=worker, daemon=True).start()
        return True

    def inspect(self):
        value = self.source.get()
        self.start(lambda: inspect_source(value, self.cancel), 'Inspecionar')

    def prepare(self):
        try:
            cfg = self.config()
            settings.save(cfg, PROJECT)
        except (PortError, OSError) as exc:
            self.status.set(str(exc))
            self.log({'task': 'Preparar', 'error': str(exc)})
            return
        self.start(lambda: prepare(cfg['source'], Workspace(cfg['workspace'], PROJECT), GreenLantern(),
                                   self.cancel, emit=lambda e: self.queue.put(('event', '', e)),
                                   config={'build_type': cfg['build_type'], 'jobs': cfg['jobs']}),
                   'Preparar')

    def generate_native(self):
        if self.busy or self.closed or self.update_installing:
            return
        try:
            cfg = self.config()
        except PortError as exc:
            self.status.set(str(exc))
            return
        if not self._source_ready():
            messagebox.showwarning('Dump extraído', 'Selecione a pasta com default.xex e os assets.')
            return
        consent = messagebox.askyesno('Gerar port local',
            'O XEX será verificado e recompilado neste PC. Os arquivos originais não serão alterados.\n\n'
            'Se faltarem fontes do SDK ReXGlue 0.10.0 e dependências, baixá-las nas revisões fixadas? '
            'A primeira geração compila o SDK gráfico completo no Linux e no Windows e pode demorar.\n\n'
            'Preparar também as dependências ausentes pelo gerenciador oficial do sistema? '
            'A instalação de ferramentas e bibliotecas pode pedir autorização de administrador '
            'e ocupar vários GB na primeira geração. O launcher verificará os requisitos novamente ao concluir.\n\n'
            'Ao terminar, o modo leve remove ferramentas e caches temporários. O build, o pack HD, '
            'os saves, as configurações, os shaders e os recibos de validação são preservados.')
        if not consent:
            return
        source, jobs = cfg['source'], cfg['jobs']
        lightweight = cfg['lightweight']
        configured_pack = cfg['hd_texture_pack']
        graphics_data = self._graphics_data()
        texture_work = Workspace(cfg['workspace'], PROJECT)
        def generate():
            result = build_native(source, Workspace(PROJECT / '.aster', PROJECT), self.cancel,
                                  emit=lambda e: self.queue.put(('event', '', e)), jobs=jobs, allow_download=True,
                                  install_dependencies=True)
            from .texture_pipeline import ensure_graphics_textures
            textures = ensure_graphics_textures(source, graphics_data, PROJECT, texture_work,
                cancel=self.cancel, emit=lambda e: self.queue.put(('hd-event', '', e)), allow_download=True)
            self.queue.put(('hd-selection', '', textures))
            if lightweight:
                from .retention import trim_workspace
                try:
                    report = trim_workspace(PROJECT, texture_work.root,
                                            keep_packs=[textures.get('pack'), configured_pack])
                except Exception as exc:
                    report = {'state': 'skipped', 'warnings': [str(exc)],
                              'message': 'Modo leve não aplicado; o port foi gerado normalmente.'}
                self.queue.put(('retention', '', report))
            return result
        self.start(generate, 'Gerar port')
        self.tabs.select(self.build_tab)

    def doctor(self):
        self.start(lambda: diagnostics(self.cancel), 'Diagnóstico')

    def clear_cache(self):
        if messagebox.askyesno('Limpar cache', 'Apagar somente cache/v1 dentro do diretório de trabalho?\n'
                               'As origens, os relatórios e as saídas serão preservados.'):
            try:
                Workspace(self.workspace.get(), PROJECT).clear_cache(confirmed=True)
                self.log({'task': 'Limpar cache', 'state': 'completed'})
            except (PortError, OSError) as exc:
                messagebox.showerror('Falha', str(exc))

    def export_report(self):
        try:
            work = Workspace(self.workspace.get(), PROJECT)
            p = work.write_json(f'reports/launcher-{time.time_ns()}.json',
                                {'schema': 2, 'ready': False, 'source': self.source.get(),
                                 'graphics': self._graphics_data(), 'last_result': self.last_result,
                                 'environment': self.last_environment, 'events': self.events})
            self.report_path.set(str(p))
            self.status.set('Diagnóstico salvo localmente')
        except (PortError, OSError) as exc:
            self.status.set(str(exc))

    def copy_logs(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.logs.get('1.0', 'end'))
        self.status.set('Logs copiados para a área de transferência')

    def show_source(self, value):
        info = value.get('source', value)
        title = info.get('title_id')
        identity = ('Title ID corresponde ao módulo Green Lantern; revisão ainda não confirmada.'
                    if title == GreenLantern.title_id else
                    'Title ID de outro jogo.' if title else 'Jogo ainda não identificado por Title ID.')
        lines = [f"Formato: {info.get('format', 'desconhecido')}  |  Title ID: {title or 'não disponível'}",
                 identity, f"Executável/entrada: {info.get('path', '')}"]
        if info.get('format') == 'xex2':
            lines += [f"Acesso ao código: {info.get('code_access', 'não determinado')}",
                      f"Criptografia: {info.get('encryption')} | Compressão: {info.get('compression')}"]
        if info.get('game_directory'):
            lines += [f"Pasta: {info['game_directory']}",
                      f"Inventário: {info['file_count']} arquivos / {info['total_bytes']:,} bytes",
                      f"Outros arquivos (possíveis assets): {info['asset_file_count']}. Completude não verificada.",
                      '', 'Arquivos (amostra):']
            lines += [f"  {r['path']}  ({r['size']:,} bytes)" for r in info['inventory'][:12]]
        else:
            lines += ['XEX isolado não garante assets; selecione a pasta extraída para inventariá-los.']
        if value.get('sha256'):
            lines += ['', f"SHA-256: {value['sha256']}",
                      f"Dependências ausentes: {', '.join(value['missing_dependencies']) or 'nenhuma das sondadas'}",
                      f"Preparação salva. Bloqueio: {value.get('blocker', 'NO_NATIVE_BACKEND')}."]
        if value.get('analysis'):
            analysis = value['analysis']
            lines += ['', 'PE decodificado e validado para este hash de origem.',
                      f"Imports identificados: {analysis['imports']['unique_apis']} APIs."]
            if analysis.get('native_leaf_probe'):
                lines += ['Experimento nativo de uma função: 10.000 casos aprovados. Não é execução do jogo.']
            lines += ['Runtime e backend integral do jogo ainda pendentes.']
        self.set_summary('\n'.join(lines))
        self.source_status.set(f"Jogo / {'Title ID reconhecido' if title == GreenLantern.title_id else 'identidade não confirmada'}")
        self.tabs.select(self.game_tab)

    def poll(self):
        while True:
            try:
                state, kind, value = self.queue.get_nowait()
            except queue.Empty:
                break
            if state.startswith('update-'):
                self._update_event(state, value)
                continue
            if state == 'hd-selection':
                self.hd_texture_pack.set(value.get('pack') or '')
                self.hd_material_count = value.get('material_count', 0)
                self._refresh_hd_status()
                self.save_settings(quiet=True)
                continue
            if state == 'hd-event':
                self.log(value)
                self._hd_event(value)
                continue
            if state == 'retention':
                self.log(value)
                for warning in value.get('warnings', []):
                    self.log({'task': 'Modo leve', 'warning': warning})
                if value.get('message'):
                    self.status.set(value['message'])
                continue
            if state == 'event':
                self.log(value)
                self._build_event(value)
                self._task_progress_event(value)
                self.status.set(value.get('message') or value.get('task') or self.build_heading.get())
                continue
            self.busy = False
            if kind in ('Preparar texturas HD', 'Selecionar pacote HD'):
                self.hd_running = False
                self.hd_progress.stop()
                self.hd_progress.configure(mode='determinate', value=100 if state == 'done' else 0)
            self.progress.stop()
            self.footer_progress.stop()
            self.footer_progress.configure(mode='determinate')
            self.task_progress.set(100 if state == 'done' else 0)
            if kind == 'Gerar port':
                self.build_running = False
                if state == 'error':
                    cancelled = value.get('code') == 'CANCELLED'
                    if self.active_stage:
                        self.stage_states[self.active_stage] = 'cancelled' if cancelled else 'failed'
                    self.build_heading.set('Geração cancelada' if cancelled else 'Não foi possível concluir')
                    self.build_detail.set(value['message'])
                    self.build_measure.set('Você pode retomar a geração. Os arquivos já compilados foram mantidos.')
                    self.progress.configure(mode='determinate')
                else:
                    self.stage_states = {key: 'completed' for key, *_ in BUILD_STAGES}
                    self.build_heading.set('Seu port está pronto')
                    self.build_detail.set('Volte ao Início e clique em Jogar agora para testar a inicialização.')
                    self.build_measure.set('Arquivos prontos reutilizados · nenhuma recompilação' if self.build_reused else 'Geração concluída · arquivos verificados')
                    self.progress.configure(mode='determinate', value=100)
                self._paint_build_steps()
            else:
                self.progress.configure(mode='determinate', value=0)
            self._set_busy_controls(True)
            self._refresh_engine_status()
            self.last_result = value
            self.log({'task': kind,
                      'state': ('cancelled' if value.get('code') == 'CANCELLED' else 'failed')
                      if state == 'error' else 'blocked' if value.get('state') == 'blocked' else 'completed',
                      'seconds': time.monotonic() - self.task_started,
                      **({'error': value} if state == 'error' else {})})
            if state == 'error':
                if kind in ('Preparar texturas HD', 'Selecionar pacote HD'):
                    self._refresh_hd_status()
                if kind.startswith('Jogar'):
                    self._refresh_session_stats()
                self.status.set(f"{value['code']} • {value['message']}")
                self.set_summary(json.dumps(value, indent=2, ensure_ascii=False))
                if kind == 'Inspecionar':
                    self.source_status.set('Jogo / entrada inválida ou não suportada')
            elif kind in ('Preparar texturas HD', 'Selecionar pacote HD'):
                self.hd_texture_pack.set(value['pack'] or '')
                self.hd_material_count = value.get('material_count')
                self._refresh_hd_status()
                self.save_settings(quiet=True)
                self.status.set('Materiais HD preparados e selecionados · uso habilitado em Alta/Ultra'
                                if kind == 'Preparar texturas HD' else
                                'Pacote HD verificado e selecionado · uso habilitado em Alta/Ultra')
            elif kind == 'Diagnóstico':
                self.last_environment = value
                missing = [n for n in GreenLantern().dependencies()
                           if not value['tools'].get(n, {}).get('available')]
                self.environment_status.set(
                    f"Ambiente / {'faltam: ' + ', '.join(missing) if missing else 'ferramentas básicas disponíveis'}")
                self.environment.configure(state='normal')
                self.environment.delete('1.0', 'end')
                self.environment.insert('end', '\n'.join(
                    f"{name}: {tool.get('version') or ('não encontrado' if not tool['available'] else 'versão não confirmada')}"
                    for name, tool in value['tools'].items()))
                ghidra = value.get('ghidra', {})
                self.environment.insert('end', f"\nGhidra local: {ghidra.get('version') or 'não encontrado'}\n"
                                               'REA MCP: acesso não consultado pelo launcher independente')
                self.environment.configure(state='disabled')
                self.status.set('Diagnóstico concluído • port nativo em validação')
            elif kind == 'Gerar port':
                self.status.set('Port gerado localmente • pronto para testar a inicialização')
                self.set_summary(value.get('message', '') + '\n' + str(value.get('binary', '')))
                self._refresh_engine_status()
                self.tabs.select(self.build_tab)
            elif kind.startswith('Jogar'):
                target = value.get('fps_target', self.fps_target.get())
                self._refresh_session_stats()
                duration = session_stats.format_total(
                    (value.get('session_stats') or {}).get('last_duration_seconds', 0))
                if target == '60':
                    self.status.set(f'Sessão 60 fps encerrada ({duration}) • validação humana pendente')
                elif target == 'unlimited':
                    self.status.set(f'Sessão de alto FPS encerrada ({duration}) • modo experimental')
                else:
                    self.status.set(f'Sessão 30 fps encerrada ({duration}) • campanha completa ainda não validada')
                self.report_path.set(value['log'])
            else:
                self.show_source(value)
                self.status.set('Inspeção concluída • port nativo em validação' if kind == 'Inspecionar'
                                else f"Relatório salvo • compilação bloqueada: {value.get('blocker', 'NO_NATIVE_BACKEND')}")
                if kind == 'Preparar':
                    self.tabs.select(self.game_tab)
        if self._poll_update_helper():
            return
        self.update_install_button.configure(state='normal' if self.update_release and not self.busy and not self.update_running else 'disabled')
        self._refresh_play_state()
        if self.update_installing:
            self.play_button.configure(state='disabled')
        self._sync_session_actions()
        if self.build_running:
            elapsed = int(time.monotonic() - self.task_started)
            self.build_elapsed.set(f'{elapsed//60:02}:{elapsed%60:02}')
        self.after_id = self.root.after(50, self.poll)


def main():
    from .launcher_fonts import load_fonts
    load_fonts()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise PortError('DISPLAY_UNAVAILABLE', 'Não foi possível abrir o display gráfico.',
                        reason=str(exc)) from exc
    app = Launcher(root)
    launcher_update.signal_started()
    def query_updates():
        if not app.closed:
            app.check_updates()
            root.after(30 * 60 * 1000, query_updates)
    root.after(1800, query_updates)
    def maintain_launcher_files():
        launcher_update.cleanup_downloads()
        target = launcher_update.installed_executable()
        if target:
            launcher_update.prune_previous(target)
    root.after(30000, lambda: threading.Thread(target=maintain_launcher_files, daemon=True).start())
    root.mainloop()
