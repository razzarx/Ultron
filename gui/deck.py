# Ported from Mark 58 by FatihMakes (CC BY-NC 4.0) and changed for Ultron; see NOTICE.md.
"""gui/deck.py — where everything stands in the window: the panels round Ultron's
face, the dock along the bottom, and what keeps them up to date.

A mixin: ui.MainWindow owns the signals and the behaviour, this owns the layout."""
from __future__ import annotations

import time
from pathlib import Path

import psutil
from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
)

from gui.filedrop import FileDropZone
from gui.look import LOOK, AppearanceOverlay, Dock, DockButton, HudRoot, connector
from gui.style import btn_css, px_font, scroll_css
from gui.theme import APP_VERSION, C, DEFAULT_UI_COLOR, _OS, _read_full_config
from gui.widgets import (
    CommandFrame, DataRow, FrameDecor, HeaderBar, HoloPanel, IconButton, LogWidget, PanelText,
    RingGauge, RoutineRow, Sparkline, StateChip, TaskRow,
)


class DeckLayout:
    def _build_header(self) -> QWidget:
        w = HeaderBar()
        w.setFixedHeight(58)
        self._header = w
        lay = QHBoxLayout(w)
        lay.setContentsMargins(14, 6, 14, 8)
        lay.setSpacing(10)

        name_col = QVBoxLayout()
        name_col.setSpacing(0)
        display = self._assistant_name.upper()
        self._title_lbl = QLabel(display)
        self._title_lbl.setFont(px_font(19, QFont.Weight.Light, spacing=3.5))
        self._title_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        name_col.addWidget(self._title_lbl)
        self._sub_lbl = QLabel(f"{APP_VERSION}  ·  AUTONOMOUS AI SYSTEM")
        self._sub_lbl.setFont(px_font(9, QFont.Weight.DemiBold, spacing=2.2))
        self._sub_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        name_col.addWidget(self._sub_lbl)
        # Equal shares on both sides keep the state in the middle.
        lay.addLayout(name_col, 1)

        self._state_chip = StateChip()
        self._state_chip.setFixedSize(220, 34)
        lay.addWidget(self._state_chip)

        clock_col = QVBoxLayout()
        clock_col.setSpacing(0)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(px_font(22, QFont.Weight.Light, mono=True, spacing=1))
        self._clock_lbl.setStyleSheet(f"color: {C.WHITE}; background: transparent;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        clock_col.addWidget(self._clock_lbl)
        self._date_lbl = QLabel("")
        self._date_lbl.setFont(px_font(9, QFont.Weight.DemiBold, spacing=1.6))
        self._date_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        clock_col.addWidget(self._date_lbl)
        lay.addLayout(clock_col, 1)
        return w

    def _tick_clock(self):
        self._clock_lbl.setText(time.strftime("%H:%M:%S"))
        self._date_lbl.setText(time.strftime("%a %d %b %Y"))

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        w.setFixedWidth(200)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        sysp = HoloPanel("SYSTEMS", "LIVE")
        self._sys_panel = sysp
        sysp.set_side("left", 1)
        grid_w = QWidget()
        grid_w.setStyleSheet("background: transparent;")
        grid = QGridLayout(grid_w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(2)
        self._g_cpu = RingGauge("CPU")
        self._g_mem = RingGauge("MEMORY")
        self._g_gpu = RingGauge("GPU")
        self._g_disk = RingGauge("DISK")
        for i, g in enumerate((self._g_cpu, self._g_mem, self._g_gpu, self._g_disk)):
            grid.addWidget(g, i // 2, i % 2)
        sysp.body.addWidget(grid_w)
        lay.addWidget(sysp)

        self._net_panel = HoloPanel("NETWORK", "--")
        self._net_panel.set_side("left", 3)
        self._net_spark = Sparkline(samples=60, floor=0.25)
        self._net_panel.body.addWidget(self._net_spark)
        lay.addWidget(self._net_panel)

        stp = HoloPanel("STATUS", "")
        self._status_panel = stp
        stp.set_side("left", 4)
        os_name = {"Windows": "WINDOWS", "Darwin": "MACOS", "Linux": "LINUX"}.get(_OS, _OS.upper())
        self._row_uptime = DataRow("UPTIME", "--:--", "GREEN")
        self._row_temp = DataRow("CPU TEMP", "--")
        self._row_proc = DataRow("PROCESSES", "--")
        self._row_net = DataRow("NETWORK", "--")
        self._row_os = DataRow("PLATFORM", os_name)
        self._row_engine = DataRow("ENGINE", "--", "PRI")
        self._row_voice = DataRow("VOICE", "--")
        for row in (self._row_uptime, self._row_temp, self._row_proc, self._row_net, self._row_os,
                    self._row_engine, self._row_voice):
            stp.body.addWidget(row)
        lay.addWidget(stp)

        # Background tasks (core/tasks). Read from the engine every two seconds —
        # an in-memory list, no disk — and hidden rows cost nothing to paint.
        self._tasks_panel = HoloPanel("TASKS", "")
        self._tasks_panel.set_side("left", 2)
        rows_box = QWidget()
        rows_box.setStyleSheet("background: transparent;")
        rows_lay = QVBoxLayout(rows_box)
        rows_lay.setContentsMargins(0, 0, 4, 0)
        rows_lay.setSpacing(6)
        self._task_rows = []
        for _ in range(6):
            row = TaskRow()
            row.clicked.connect(self._open_task)
            row.hide()
            rows_lay.addWidget(row)
            self._task_rows.append(row)
        self._tasks_empty = QLabel("No background tasks yet.")
        self._tasks_empty.setFont(px_font(10))
        self._tasks_empty.setWordWrap(True)
        self._tasks_empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        rows_lay.addWidget(self._tasks_empty)
        rows_lay.addStretch()
        # Scrolls rather than grows: the column must fit an 580-pixel-high
        # window, and a task list that pushes the gauges into each other is
        # worse than one that scrolls.
        scroll = QScrollArea()
        scroll.setWidget(rows_box)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }" + scroll_css())
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setMinimumHeight(24)

        # Routines (core/routines) share the panel, switched from its header: the
        # column has no room for another panel, and both lists answer the same
        # question — what is the assistant doing without being asked.
        r_box = QWidget()
        r_box.setStyleSheet("background: transparent;")
        r_lay = QVBoxLayout(r_box)
        r_lay.setContentsMargins(0, 0, 4, 0)
        r_lay.setSpacing(6)
        self._routine_rows = []
        for _ in range(12):
            row = RoutineRow()
            row.clicked.connect(self._open_routine)
            row.toggled.connect(self._toggle_routine)
            row.hide()
            r_lay.addWidget(row)
            self._routine_rows.append(row)
        self._routines_empty = QLabel("No routines yet. Ask for one by voice — "
                                      "\"every weekday at 08:30, tell me the weather\".")
        self._routines_empty.setFont(px_font(10))
        self._routines_empty.setWordWrap(True)
        self._routines_empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        r_lay.addWidget(self._routines_empty)
        r_lay.addStretch()
        r_scroll = QScrollArea()
        r_scroll.setWidget(r_box)
        r_scroll.setWidgetResizable(True)
        r_scroll.setFrameShape(QFrame.Shape.NoFrame)
        r_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        r_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }" + scroll_css())
        r_scroll.viewport().setStyleSheet("background: transparent;")
        r_scroll.setMinimumHeight(24)

        self._tasks_stack = QStackedWidget()
        self._tasks_stack.setStyleSheet("background: transparent;")
        self._tasks_stack.addWidget(scroll)
        self._tasks_stack.addWidget(r_scroll)
        self._tasks_panel.body.addWidget(self._tasks_stack)

        self._panel_switch = QPushButton("ROUTINES")
        self._panel_switch.setFixedSize(76, 20)
        self._panel_switch.setFont(px_font(9, QFont.Weight.DemiBold))
        self._panel_switch.setCursor(Qt.CursorShape.PointingHandCursor)
        self._panel_switch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._panel_switch.setStyleSheet(btn_css("dim", align="center"))
        self._panel_switch.clicked.connect(self._flip_tasks_panel)
        self._tasks_panel.add_header_widget(self._panel_switch)
        lay.insertWidget(1, self._tasks_panel, stretch=1)      # under SYSTEMS
        self._tasks_tmr = QTimer(self)
        self._tasks_tmr.timeout.connect(self._refresh_tasks)
        self._tasks_tmr.start(2000)
        self._refresh_identity_rows()
        return w

    def _build_right_panel(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        w.setFixedWidth(300)
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        comm = HoloPanel("COMMUNICATIONS", "LOG")
        comm.set_side("right", 5)
        self._comm_panel = comm
        self._log = LogWidget()
        comm.body.addWidget(self._log)
        lay.addWidget(comm, stretch=1)

        cmd = HoloPanel("COMMAND", "INPUT")
        cmd.set_side("right", 6)
        self._cmd_panel = cmd
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        cmd.body.addWidget(self._drop_zone)

        self._file_hint = QLabel("No file loaded")
        self._file_hint.setFont(px_font(10))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._file_hint.setWordWrap(True)
        cmd.body.addWidget(self._file_hint)

        cmd.body.addWidget(self._build_input_row())

        row = QHBoxLayout()
        row.setSpacing(8)
        self._mute_btn = IconButton("mic", 38, "MIC ACTIVE", "GREEN")
        self._mute_btn.setToolTip("Mute or unmute the microphone  [F4]")
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        row.addWidget(self._mute_btn, 1)
        self._interrupt_btn = IconButton("stop", 38, "INTERRUPT", "MUTED_C")
        self._interrupt_btn.setToolTip("Stop the assistant mid-sentence  [ESC]")
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        row.addWidget(self._interrupt_btn, 1)
        cmd.body.addLayout(row)
        lay.addWidget(cmd)
        return w

    def _build_input_row(self) -> QWidget:
        box = CommandFrame()
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 0, 4, 0)
        row.setSpacing(6)
        prompt = QLabel("›")
        prompt.setFont(px_font(20, QFont.Weight.Light))
        prompt.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        row.addWidget(prompt)

        self._input = QLineEdit()
        self._input.setPlaceholderText("Command Ultron or ask anything…")
        self._input.setFont(px_font(13))
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background: transparent; color: {C.WHITE};
                border: none; padding: 0;
                selection-background-color: {C.PRI_GHO};
            }}
        """)
        self._input.returnPressed.connect(self._send)
        row.addWidget(self._input, stretch=1)

        send = IconButton("send", 32)
        send.setToolTip("Send  [Enter]")
        send.clicked.connect(self._send)
        row.addWidget(send)
        return box

    def _build_content_panel(self) -> QWidget:
        """
        Panel below the HUD — shows search results, news, briefings, reviews.
        Hidden by default; appears when show_content() is called.
        """
        w = HoloPanel("BRIEFING", "")
        w.setObjectName("ContentPanel")
        w.hide()
        # The panel paints its own title and time; these stand in for the
        # labels that used to hold them, so everything that sets them still does.
        self._content_title_lbl = PanelText(w, "title")
        self._content_ts_lbl = PanelText(w, "code")

        dismiss = IconButton("close", 22)
        dismiss.setToolTip("Dismiss")
        dismiss.clicked.connect(w.hide)
        w.add_header_widget(dismiss)

        self._content_display = QTextEdit()
        self._content_display.setReadOnly(True)
        self._content_display.setFont(px_font(13))
        self._content_display.setMinimumHeight(60)
        self._content_display.setFrameShape(QFrame.Shape.NoFrame)
        self._content_display.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._content_display.setStyleSheet(f"""
            QTextEdit {{
                background: transparent;
                color: {C.TEXT};
                border: none;
                selection-background-color: {C.PRI_GHO};
            }}
        """ + scroll_css())
        w.body.addWidget(self._content_display)
        return w

    def _build_footer(self) -> QWidget:
        """The dock: status on the left, the round buttons in the middle,
        the shortcuts on the right. The two drawers are split by how often a
        thing is touched: the ones you set once behind SETUP, the everyday
        switches behind CONTROLS."""
        dock = Dock()
        self._dock = dock
        self._drawer_btn = dock.add_button(DockButton("gear", "SETUP"))
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setToolTip("Setup — things you set once")
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        self._ctrl_btn = dock.add_button(DockButton("sliders", "CONTROLS"))
        self._ctrl_btn.setCheckable(True)
        self._ctrl_btn.setToolTip("Controls — the everyday switches")
        self._ctrl_btn.clicked.connect(self._toggle_controls)
        b = dock.add_button(DockButton("look", "LOOK"))
        b.setToolTip("Appearance — colour, centre, panels, motion")
        b.clicked.connect(self._open_appearance)
        b = dock.add_button(DockButton("mic", "VOICE"))
        b.setToolTip("Voice — choose Ultron's voice and speed")
        b.clicked.connect(self._open_customize)
        b = dock.add_button(DockButton("plug", "PLUGINS"))
        b.setToolTip("Plugins")
        b.clicked.connect(self._open_plugin_manager)
        b = dock.add_button(DockButton("chip", "MEMORY"))
        b.setToolTip("What the assistant remembers")
        b.clicked.connect(self._open_memory_panel)
        self._fs_btn = dock.add_button(DockButton("expand", "WINDOW" if _OS == "Darwin" else "SCREEN"))
        self._fs_btn.setToolTip("Large window  [F11]" if _OS == "Darwin" else "Fullscreen  [F11]")
        self._fs_btn.clicked.connect(self._toggle_fullscreen)
        dock.finish()
        self._status_strip = dock
        quit_key = "CMD+Q" if _OS == "Darwin" else "CTRL+Q"
        dock.set_right(f"F4 MUTE  ·  ESC STOP  ·  {quit_key} QUIT")
        self._refresh_status_strip()
        return dock

    def _build_quick_drawer(self) -> QWidget:
        """Floating panel under the gear: the things you set once."""
        self._BTN_PRI, self._BTN_DIM = btn_css("primary"), btn_css("dim")
        w = HoloPanel("SETUP", "", parent=self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.hide()
        lay = w.body
        lay.setSpacing(5)

        def _btn(text, slot, style=None):
            b = QPushButton(text)
            b.setFixedHeight(30)
            b.setFont(px_font(11, QFont.Weight.DemiBold, spacing=1.2))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(style or self._BTN_DIM)
            b.clicked.connect(slot)
            lay.addWidget(b)
            return b

        # "&&" is a single & in a Qt button label.
        _btn("🤖  AI PROVIDER && MODEL", self._open_ai_setup, self._BTN_PRI)
        _btn("🎙  VOICE && SPEECH SETTINGS", self._open_customize, self._BTN_PRI)
        _btn("◉  REMOTE CONTROL", self._open_remote, self._BTN_PRI)
        _btn("✈  TELEGRAM REMOTE BOT", self._open_telegram_setup, self._BTN_PRI)
        _btn("⊞  CREATE DESKTOP SHORTCUT", self._create_desktop_shortcut)
        self._autostart_btn = _btn("◉  AUTO-START: OFF", self._toggle_autostart)
        _btn("🎨  NAME && THEME CUSTOMIZE", self._open_customize)
        _btn("🎧  AUDIO DEVICES", self._open_audio_devices)
        _btn("🧠  MEMORY", self._open_memory_panel)
        _btn("🗂  MEMORY IN NOTION", self._open_notion_setup)
        _btn("🧩  PLUGINS", self._open_plugin_manager)
        _btn("⚙  PLUGIN SETTINGS", self._open_plugin_settings)

        w.adjustSize()
        return w

    def _build_controls_drawer(self) -> QWidget:
        """The switches that get flicked every day, in their own panel."""
        w = HoloPanel("CONTROLS", "", parent=self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.hide()
        lay = w.body
        lay.setSpacing(5)

        def _row(button, style=None):
            button.setFixedHeight(30)
            button.setFont(px_font(11, QFont.Weight.DemiBold, spacing=1.2))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if style:
                button.setStyleSheet(style)
            lay.addWidget(button)
            return button

        fs_btn = _row(QPushButton("⛶  LARGE WINDOW  [F11]" if _OS == "Darwin"
                                  else "⛶  FULLSCREEN  [F11]"), self._BTN_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)

        self._brief_btn = _row(QPushButton())
        self._brief_btn.clicked.connect(self._toggle_brief)

        self._wake_btn = _row(QPushButton())
        self._wake_btn.clicked.connect(self._toggle_wake_word)
        self._wake_sleep_btn = _row(QPushButton())
        self._wake_sleep_btn.clicked.connect(self._tap_wake_manual)
        # Neutral until the real state lands from the background warm-up.
        self._wake_btn.setText("🎙  WAKE WORD")
        self._wake_btn.setStyleSheet(self._BTN_DIM)
        self._wake_sleep_btn.hide()

        self._ptt_btn = _row(QPushButton())
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._refresh_talk_btns()

        self._hud_btn = _row(QPushButton())
        self._hud_btn.clicked.connect(self._toggle_hud_style)
        self._refresh_hud_btn()

        w.adjustSize()
        return w

    def _place_drawer(self, drawer, left: int):
        _W = 290
        drawer.setFixedWidth(_W)
        drawer.adjustSize()
        cw = self.centralWidget()
        h = drawer.sizeHint().height()
        top_min = self._header.height() + 2 if hasattr(self, "_header") else 60
        if hasattr(self, "_dock"):
            bottom = self._dock.mapTo(cw, QPoint(0, 0)).y() + 6
            top = max(top_min, bottom - h)
        else:
            top = top_min
        left = max(12, min(left, cw.width() - _W - 12))
        drawer.setGeometry(left, top, _W, h)

    def _position_quick_drawer(self):
        if hasattr(self, "_quick_drawer"):
            left = 12
            try:
                left = self._drawer_btn.mapTo(self.centralWidget(), QPoint(0, 0)).x() - 8
            except Exception:
                pass
            self._place_drawer(self._quick_drawer, left)

    def _position_ctrl_drawer(self):
        # Under its own header button rather than under the other one's.
        if hasattr(self, "_ctrl_drawer"):
            left = 12
            try:
                left = max(12, self._ctrl_btn.mapTo(self.centralWidget(),
                                                    QPoint(0, 0)).x() - 8)
            except Exception:
                pass
            self._place_drawer(self._ctrl_drawer, left)

    def _reveal_below_hud(self, panel: QWidget, want: int) -> None:
        """Show a panel under the HUD at a usable height.

        Checked every time, not only the first: showing the quiz gives the
        content panel a height of 0 while leaving it "visible", so the next
        search result, review or finished task landed in a panel nobody could
        see."""
        panel.show()
        split = self._center_split
        idx = split.indexOf(panel)
        sizes = split.sizes()
        if idx < 0 or sizes[idx] >= 60:
            return
        total = sum(sizes) or split.height()
        new = [0] * len(sizes)
        new[0] = max(total - want, 120)
        new[idx] = want
        split.setSizes(new)

    def _fit_side_columns(self) -> None:
        """Side columns grow with the window, within limits, so the centre keeps
        the space a larger window was opened for."""
        W = self.width()
        if hasattr(self, "_left_panel"):
            self._left_panel.setFixedWidth(max(190, min(250, int(W * 0.19))))
        if hasattr(self, "_right_panel"):
            self._right_panel.setFixedWidth(max(290, min(400, int(W * 0.27))))
        # The network graph is the first thing to give up its space: below this
        # height the gauges and the task list need it more, and the rate itself
        # is still in STATUS.
        if hasattr(self, "_net_panel"):
            self._net_panel.setVisible(self.height() >= 820 and LOOK.module_on("network"))
        if hasattr(self, "_status_panel"):
            self._status_panel.setVisible(self.height() >= 900 and LOOK.module_on("status"))
        if hasattr(self, "_sys_panel"):
            self._sys_panel.setVisible(LOOK.module_on("systems"))
        if hasattr(self, "_tasks_panel"):
            self._tasks_panel.setVisible(LOOK.module_on("tasks"))
        if hasattr(self, "_left_panel"):
            self._left_panel.setVisible(any(
                LOOK.module_on(k) for k in ("systems", "network", "status", "tasks")))
        QTimer.singleShot(0, self._update_connectors)

    def _refresh_identity_rows(self) -> None:
        """The AI model and the voice, read from config: on start and when they change."""
        from memory.config_manager import get_ai_model, get_ai_provider, get_voice
        provider = get_ai_provider() or "gemini"
        live = provider == "gemini" and "live" in (get_ai_model() or "").lower()
        self._engine_label = "GEMINI LIVE" if live else provider.upper()
        self._row_engine.set_value(self._engine_label, "PRI")
        self._row_voice.set_value(str(get_voice() or "--").upper())
        self._refresh_status_strip()

    def _refresh_status_strip(self) -> None:
        if not hasattr(self, "_status_strip"):
            return
        mic = ("MIC · MUTED", "MUTED_C") if self._muted else ("MIC · LIVE", "GREEN")
        self._status_strip.set_items([
            (f"ENGINE · {getattr(self, '_engine_label', 'GEMINI LIVE')}", "GREEN"),
            mic,
        ])

    def _style_mute_btn(self):
        if self._muted:
            self._mute_btn.set_look("mic_off", "MIC MUTED", "MUTED_C")
        else:
            self._mute_btn.set_look("mic", "MIC ACTIVE", "GREEN")
        self._refresh_status_strip()

    def _show_metrics(self, snap: dict) -> None:

        cpu, mem = snap["cpu"], snap["mem"]
        self._g_cpu.set_value(cpu, f"{cpu:.0f}%")
        self._g_mem.set_value(mem, f"{mem:.0f}%")

        gpu = snap["gpu"]
        if gpu >= 0:
            self._g_gpu.set_value(gpu, f"{gpu:.0f}%")
        else:
            self._g_gpu.set_value(0, "N/A")

        tmp = snap["tmp"]
        self._row_temp.set_value(f"{tmp:.0f} °C" if tmp >= 0 else "N/A")

        # The disk the user's files are on; amber from 85 %, where a full disk
        # starts to slow the computer down.
        try:
            used = psutil.disk_usage(str(Path.home())).percent
            self._g_disk.set_value(used, f"{used:.0f}%")
        except Exception:
            self._g_disk.set_value(0, "N/A")

        # NET in MB/s: the graph scales itself, the panel header carries the figure
        net = snap["net"]
        self._net_spark.push(net)
        rate = f"{net * 1024:.0f} KB/s" if net < 1.0 else f"{net:.1f} MB/s"
        self._net_panel.set_code(rate)
        self._row_net.set_value(rate)
        try:
            elapsed = time.time() - psutil.boot_time()
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            self._row_uptime.set_value(f"{h:02d}:{m:02d}", "GREEN")
        except Exception:
            self._row_uptime.set_value("--:--", "GREEN")

        try:
            self._row_proc.set_value(str(len(psutil.pids())))
        except Exception:
            self._row_proc.set_value("--")
        self._update_connectors()

    def _flip_tasks_panel(self) -> None:
        to_routines = self._tasks_stack.currentIndex() == 0
        self._tasks_stack.setCurrentIndex(1 if to_routines else 0)
        self._tasks_panel.set_title("ROUTINES" if to_routines else "TASKS")
        self._panel_switch.setText("TASKS" if to_routines else "ROUTINES")
        self._refresh_tasks()

    def _refresh_tasks(self) -> None:
        if getattr(self, "_tasks_stack", None) is not None and self._tasks_stack.currentIndex() == 1:
            self._refresh_routines()
            return
        try:
            from core.tasks import desktop
            eng = desktop.engine()
            tasks = eng.list(12) if eng else []
        except Exception:
            tasks = []
        active = [t for t in tasks if t["status"] in ("running", "waiting_quota", "queued", "scheduled")]
        shown = (active + [t for t in tasks if t not in active])[:len(self._task_rows)]
        for i, row in enumerate(self._task_rows):
            task = shown[i] if i < len(shown) else None
            row.set_task(task)
            row.setVisible(task is not None)
        self._tasks_empty.setVisible(not shown)
        self._tasks_panel.set_title(f"TASKS · {len(active)}" if active else "TASKS")

    def _open_task(self, tid: str) -> None:
        try:
            from core.tasks import desktop
            eng = desktop.engine()
            t = eng.get(tid) if eng else None
        except Exception:
            t = None
        if not t:
            return
        if t["status"] == "done":
            body = f"{t['title']}\n\n{(t.get('result') or '').strip()}"
            if t.get("report"):
                body += f"\n\n— Full report: {t['report']}"
        else:
            head = (f"{t['title']}\n\n{t['status']} · {t['used']['seconds'] / 60:.1f}/"
                    f"{t['budget']['minutes']} min · {t['used']['rounds']} rounds")
            if t.get("error"):
                head += f"\n{t['error']}"
            lines = [f"· {e['text']}" for e in (t.get("events") or [])[-14:]
                     if e.get("kind") in ("progress", "tool", "note", "state", "finding")]
            body = head + "\n\n" + "\n".join(lines)
        self._show_content("BACKGROUND TASK", body[:4000])

    def _refresh_routines(self) -> None:
        try:
            from core.routines import desktop
            eng = desktop.engine()
            items = eng.list() if eng else []
        except Exception:
            eng, items = None, []

        def when(r: dict) -> str:
            try:
                text = eng.describe(r)
            except Exception:
                text = ""
            if r["trigger"]["type"] == "time" and r.get("next_ts") and r.get("enabled"):
                text = f"next {time.strftime('%a %H:%M', time.localtime(r['next_ts']))} · {text}"
            return text

        def order(r: dict):
            timed = r["trigger"]["type"] == "time"
            return (not r.get("enabled"), timed, float(r.get("next_ts") or 0) if timed else 0.0)

        items.sort(key=order)
        for i, row in enumerate(self._routine_rows):
            r = dict(items[i], _when=when(items[i])) if i < len(items) else None
            row.set_routine(r)
            row.setVisible(r is not None)
        self._routines_empty.setVisible(not items)

    def _toggle_routine(self, rid: str, enabled: bool) -> None:
        try:
            from core.routines import desktop
            eng = desktop.engine()
            if eng is None:
                return
            r = eng.update(rid, enabled=bool(enabled))
            if r.get("builtin") == "briefing":
                # The MORNING BRIEF switch in the drawer tells the same story.
                desktop.mirror_brief_switch(r["enabled"])
                self._update_brief_btn(r["enabled"])
        except Exception as e:
            self._log.append_log(f"SYS: Routine not changed — {e}")
        self._refresh_routines()

    def _open_routine(self, rid: str) -> None:
        try:
            from core.routines import desktop
            eng = desktop.engine()
            r = eng.get(rid) if eng else None
        except Exception:
            eng, r = None, None
        if not r:
            return
        stamp = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))  # noqa: E731
        lines = [r["name"], "", f"When: {eng.describe(r)}"]
        if r["trigger"]["type"] == "time" and r.get("next_ts") and r.get("enabled"):
            lines.append(f"Next: {stamp(r['next_ts'])}")
        what = {"say": "Says", "prompt": "Carries out", "task": "Background task"}.get(r["kind"])
        if what and r.get("text"):
            lines.append(f"{what}: {r['text']}")
        for key, value in (r.get("options") or {}).items():
            if isinstance(value, list):
                lines.append(f"{key}:")
                lines += [f"  · {v}" for v in value]
            elif value not in ("", None):
                lines.append(f"{key}: {value}")
        state = "on" if r.get("enabled") else "off"
        lines.append(f"State: {state}{' · held back in quiet hours' if r.get('quiet') else ''}"
                     f" · ran {int(r.get('runs') or 0)} times")
        if r.get("last_run"):
            lines.append(f"Last: {stamp(r['last_run'])} — {r.get('last_result') or ''}")
        lines += ["", "Change it by voice — \"move the briefing to 08:30\", "
                      "\"turn the check-in off\", \"remind me every Friday at 17:00\"."]
        self._show_content("ROUTINE", "\n".join(lines)[:4000])

    def _modules(self):
        """(look key, panel, side) for every panel that stands round the core."""
        out = []
        for key, name in (("systems", "_sys_panel"), ("network", "_net_panel"), ("status", "_status_panel"),
                          ("tasks", "_tasks_panel")):
            if hasattr(self, name):
                out.append((key, getattr(self, name), "left"))
        for name in ("_comm_panel", "_cmd_panel"):
            if hasattr(self, name):
                out.append(("", getattr(self, name), "right"))
        return out

    def _update_connectors(self) -> None:
        try:
            root = self.centralWidget()
            if not isinstance(root, HudRoot):
                return
            hud = self.hud
            showing = (LOOK.hud and hud.isVisible()
                       and self._hud_cam_stack.currentWidget() is hud)
            if not showing:
                root.set_geometry_hints([], None)
                hud.set_connectors([])
                return
            gx, gy, r = hud.core_geometry()
            off = hud.mapTo(root, QPoint(0, 0))
            cx, cy = gx + off.x(), gy + off.y()
            R = r * 1.05
            lines = []
            for _key, panel, side in self._modules():
                if not panel.isVisible() or panel.height() < 40:
                    continue
                n = panel.node_point()
                q = panel.mapTo(root, QPoint(int(n.x()), int(n.y())))
                lines.append(connector(QPointF(q), -1 if side == "left" else 1, cx, cy, R))
            root.set_geometry_hints(lines, (cx, cy, r))
            hud.set_connectors([[QPointF(pt.x() - off.x(), pt.y() - off.y()) for pt in l]
                                for l in lines])
        except Exception as e:
            print(f"[HUD] lines to the core not drawn: {e}")

    def _start_boot(self) -> None:
        try:
            i = 0
            for _key, panel, _side in self._modules():
                if panel.isVisible():
                    panel.start_reveal(180 + i * 120)
                    i += 1
        except Exception as e:
            print(f"[HUD] start-up build skipped: {e}")

    def _on_look_changed(self, key: str) -> None:
        self._fit_side_columns()
        root = self.centralWidget()
        root.update()
        for w in root.findChildren(QWidget):
            w.update()
        QTimer.singleShot(0, self._update_connectors)

    def _open_appearance(self) -> None:
        if self._appearance_overlay is not None:
            try:
                self._appearance_overlay.hide()
                self._appearance_overlay.deleteLater()
            except RuntimeError:
                pass
        self._close_setup()
        self._close_controls()
        cfg = _read_full_config()
        ov = AppearanceOverlay(self.hud.hud_style, cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
                               parent=self.centralWidget())
        ov.centre_picked.connect(self._set_hud_style)
        ov.accent_picked.connect(self._set_accent)
        ov.custom_colour.connect(self._open_customize)
        ov.closed.connect(lambda o=ov: self._appearance_closed(o))
        FrameDecor(ov)
        self._appearance_overlay = ov
        self._centre_overlay(ov)

    def _appearance_closed(self, ov) -> None:
        self._appearance_overlay = None
        try:
            again = bool(ov.property("reopen"))
        except RuntimeError:
            again = False
        if again:
            QTimer.singleShot(0, self._open_appearance)

    def _set_hud_style(self, style: str) -> None:
        from memory.config_manager import save_hud_style
        save_hud_style(style)
        self.hud.hud_style = style
        self.hud.update()
        self._refresh_hud_btn()
        QTimer.singleShot(0, self._update_connectors)

    def _set_accent(self, hx: str) -> None:
        self._preview_ui_color(hx)
        try:
            from memory.config_manager import _patch_config
            _patch_config(ui_color=hx.strip().lower())
        except Exception as e:
            self._log.append_log(f"ERR: Colour not saved — {e}")
        self._on_look_changed("accent")
