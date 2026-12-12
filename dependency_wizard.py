"""dependency_wizard.py — Diálogo de setup de dependencias.

Muestra qué herramientas están instaladas y cuáles faltan, deja al usuario
elegir cuáles instalar, y ejecuta el plan con QProcess mostrando el log en
vivo. Cross-platform: usa winget (Win) / brew (Mac) / paru·pacman·apt·dnf
(Linux) para tools nativas y `npm install -g` para los CLIs de IA.

Se abre automáticamente en el primer arranque si faltan tools requeridas
(ver `maybe_run_first_run_setup`), y manualmente desde Settings.
"""
from __future__ import annotations

import html
import shlex
import uuid

from PyQt6.QtCore import Qt, QProcess, QProcessEnvironment, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox, QPushButton,
    QPlainTextEdit, QScrollArea, QWidget, QFrame, QMessageBox,
)

import dependency_setup as ds
import platform_compat as pc


class DependencyWizard(QDialog):
    """Detecta + instala las herramientas externas de Pcreative Studio."""

    def __init__(self, parent=None, only_missing: bool = True):
        super().__init__(parent)
        self.setWindowTitle("Pcreative Studio — Setup de dependencias")
        self.setMinimumSize(640, 560)

        self._checks: dict[str, QCheckBox] = {}
        self._steps: list[ds.InstallStep] = []
        self._step_idx = 0
        self._proc: QProcess | None = None
        self._term_steps: list[ds.InstallStep] = []
        self._last_results: dict[str, tuple[str, str]] = {}
        self._win_proc = None
        self._win_run = ""
        self._win_seen = 0
        self._win_planned: list[str] = []
        self._win_grace = 0
        self._win_timer = QTimer(self)
        self._win_timer.setInterval(1000)
        self._win_timer.timeout.connect(self._poll_windows_results)
        self._busy = False
        self._term_status = None
        self._term_timer = QTimer(self)
        self._term_timer.setInterval(1000)
        self._term_timer.timeout.connect(self._poll_terminal_status)
        self._load_windows_results()

        root = QVBoxLayout(self)

        # Cabecera
        title = QLabel("🔧 Dependencias de Pcreative Studio")
        f = QFont(); f.setPointSize(15); f.setBold(True)
        title.setFont(f)
        root.addWidget(title)

        pm = ds.native_package_manager()
        pm_label = pm[0] if pm else "ninguno detectado"
        sub = QLabel(
            f"Plataforma: <b>{pc.platform_label()}</b> · "
            f"Gestor de paquetes: <b>{pm_label}</b><br>"
            "Marca lo que quieras instalar y pulsa <b>Instalar seleccionadas</b>. "
            "Node.js y git son necesarios para que la app funcione."
        )
        sub.setTextFormat(Qt.TextFormat.RichText)
        sub.setWordWrap(True)
        root.addWidget(sub)

        # Lista de herramientas con estado + checkbox
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._build_tool_list()
        root.addWidget(self._scroll, 1)

        # Log de instalación
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumHeight(160)
        self._log.setStyleSheet(
            "font-family: monospace; font-size: 11px; "
            "background: #1a1a1a; color: #ccc;"
        )
        self._log.setPlaceholderText("El progreso de la instalación aparecerá aquí…")
        root.addWidget(self._log)

        # Botones
        btns = QHBoxLayout()
        self._btn_refresh = QPushButton("🔄 Re-detectar")
        self._btn_refresh.clicked.connect(self._refresh)
        btns.addWidget(self._btn_refresh)
        btns.addStretch()
        self._btn_close = QPushButton("Cerrar")
        self._btn_close.clicked.connect(self.reject)
        btns.addWidget(self._btn_close)
        self._btn_install = QPushButton("⬇️ Instalar seleccionadas")
        self._btn_install.setDefault(True)
        self._btn_install.clicked.connect(self._start_install)
        btns.addWidget(self._btn_install)
        root.addLayout(btns)

        self._update_install_enabled()

    # ── Helpers ─────────────────────────────────────────────────────────
    def _build_tool_list(self):
        inner = QWidget()
        self._list_lay = QVBoxLayout(inner)
        self._list_lay.setSpacing(4)
        self._checks = {}

        # Agrupar por categoría: Core (imprescindible) · IA (agentes) ·
        # Stacks (runtimes que solo necesitas si usas ese stack). Las stack
        # tools van DESmarcadas por defecto (se instalan a demanda).
        cat_titles = {
            "core":  "🔧 Imprescindibles (Node, git)",
            "ai":    "🤖 Agentes de IA",
            "stack": "📦 Runtimes de stacks (instala solo el que vayas a usar)",
            "operator": "🚀 Operator (opcional — Hermes para misiones autónomas)",
        }
        for cat in ("core", "ai", "stack", "operator"):
            tools = [t for t in ds.TOOLS if t.category == cat]
            if not tools:
                continue
            header = QLabel(cat_titles.get(cat, cat))
            header.setStyleSheet("font-weight:bold; color:#7aa2f7; margin-top:8px;")
            self._list_lay.addWidget(header)

            for tool in tools:
                installed = ds.is_installed(tool)
                row = QFrame()
                row_lay = QHBoxLayout(row)
                row_lay.setContentsMargins(16, 2, 6, 2)

                cb = QCheckBox()
                # Marcar lo que falta, SALVO runtimes de stack y el Operator
                # (Hermes) — esos son opcionales / a demanda.
                cb.setChecked(not installed and cat not in ("stack", "operator"))
                cb.setEnabled(not installed)
                cb.toggled.connect(lambda _checked: self._update_install_enabled())
                self._checks[tool.key] = cb
                row_lay.addWidget(cb)

                status = "✅" if installed else "⬇️"
                req = " <span style='color:#e06c75'>(requerido)</span>" if tool.required else ""
                txt = QLabel(
                    f"{status} <b>{tool.name}</b>{req}<br>"
                    f"<small style='color:#888'>{tool.description}</small>"
                    f"{self._last_result_html(tool, installed)}"
                )
                txt.setTextFormat(Qt.TextFormat.RichText)
                txt.setWordWrap(True)
                row_lay.addWidget(txt, 1)
                self._list_lay.addWidget(row)

        self._list_lay.addStretch()
        self._scroll.setWidget(inner)

    def _last_result_html(self, tool: ds.Tool, installed: bool) -> str:
        last = self._last_results.get(tool.key)
        if not last or (installed and last[0] in ("ok", "ya")):
            return ""
        status, text = last
        color = {"fallo": "#e06c75", "no_detectado": "#e5c07b", "sin_resultado": "#e5c07b",
                 "reinicio": "#e5c07b"}.get(status, "#98c379")
        label = "Último intento: falló" if status == "fallo" else "Último intento"
        return f"<br><small style='color:{color}'>{label}: {html.escape(text)}</small>"

    def _selected_tools(self) -> list[ds.Tool]:
        return [t for t in ds.TOOLS
                if self._checks[t.key].isChecked() and self._checks[t.key].isEnabled()]

    def _update_install_enabled(self):
        self._btn_install.setEnabled(not self._busy and bool(self._selected_tools()))

    def _refresh(self):
        pc.refresh_process_path()
        self._load_windows_results()
        self._build_tool_list()
        self._update_install_enabled()

    def _log_line(self, text: str):
        self._log.appendPlainText(text)
        self._log.verticalScrollBar().setValue(
            self._log.verticalScrollBar().maximum()
        )

    def _set_busy(self, busy: bool):
        self._busy = busy
        self._scroll.setEnabled(not busy)
        self._btn_refresh.setEnabled(not busy)
        self._update_install_enabled()

    def _confirm_close(self) -> bool:
        if pc.IS_WINDOWS:
            detail = ("La ventana de PowerShell seguirá instalando por su cuenta. "
                      "Cuando vuelvas a abrir este asistente verás el resultado de cada paso.")
        else:
            detail = ("Se detendrá el paso que está en marcha. Lo que se esté instalando "
                      "en la terminal seguirá allí.")
        answer = QMessageBox.question(
            self, "Setup",
            "La instalación todavía no ha terminado.\n\n" + detail + "\n\n¿Cerrar igualmente?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _abandon_install(self):
        self._win_timer.stop()
        self._term_timer.stop()
        self._term_status = None
        self._win_proc = None
        proc, self._proc = self._proc, None
        if proc is not None and proc.state() != QProcess.ProcessState.NotRunning:
            proc.finished.disconnect()
            proc.errorOccurred.disconnect()
            proc.kill()
            proc.waitForFinished(3000)
        self._busy = False

    def reject(self):
        if self._busy:
            if not self._confirm_close():
                self._log_line("La instalación sigue en marcha; el asistente se puede cerrar "
                               "cuando termine.")
                return
            self._abandon_install()
        super().reject()

    def _summary_line(self, statuses) -> str:
        statuses = list(statuses)
        good = sum(st in ("ok", "ya") for st in statuses)
        reboot = statuses.count("reinicio")
        bad = len(statuses) - good - reboot
        parts = [f"{good} correcta(s)"]
        if reboot:
            parts.append(f"{reboot} pide(n) reiniciar")
        parts.append(f"{bad} con problemas")
        return ", ".join(parts) + "."

    # ── Instalación secuencial ──────────────────────────────────────────
    def _start_install(self):
        if self._busy:
            return
        tools = self._selected_tools()
        if not tools:
            return
        steps, warnings = ds.install_plan(tools)
        for w in warnings:
            self._log_line(f"Aviso: {w}")
        if not steps:
            QMessageBox.information(
                self, "Setup",
                "No hay nada que instalar automáticamente en esta plataforma.\n"
                "Revisa los avisos del log."
            )
            return

        self._set_busy(True)

        if pc.IS_WINDOWS:
            self._start_windows_install(steps)
            return

        for s in steps:
            self._last_results.pop(s.tool_key, None)
        self._term_steps = [s for s in steps if s.needs_terminal]
        self._steps = [s for s in steps if not s.needs_terminal]
        self._step_idx = 0
        self._log_line(f"Plan: {len(steps)} paso(s) "
                       f"({len(self._steps)} directos, {len(self._term_steps)} "
                       f"en terminal). Empezando…\n")
        self._run_next_step()

    def _windows_result_path(self):
        return pc.app_config_dir() / ds.WIN_RESULT_FILE

    def _load_windows_results(self):
        data = ds.read_install_results(self._windows_result_path())
        if not data:
            return
        for tool, status, text in ds.describe_results(data["steps"]):
            self._last_results[tool.key] = (status, text)

    def _start_windows_install(self, steps):
        workdir = pc.app_config_dir()
        self._win_run = uuid.uuid4().hex
        self._win_seen = 0
        self._win_grace = 0
        self._win_planned = [s.tool_key for s in steps]
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            for name in (ds.WIN_RESULT_FILE, ds.WIN_MACHINE_RESULT_FILE,
                         ds.WIN_USER_SCRIPT, ds.WIN_MACHINE_SCRIPT, *ds.WIN_LEGACY_FILES):
                (workdir / name).unlink(missing_ok=True)
            for name, data in ds.windows_install_scripts(steps, workdir, self._win_run).items():
                (workdir / name).write_bytes(data)
        except OSError as e:
            self._log_line(f"No se pudo preparar la instalación: {e}\n")
            self._set_busy(False)
            return

        elevated = [s for s in steps if s.elevated]
        user = [s for s in steps if not s.elevated]
        self._log_line(f"Plan: {len(steps)} paso(s): {len(elevated)} como administrador "
                       f"y {len(user)} en tu usuario.")
        for s in elevated:
            self._log_line(f"   [admin] {s.label}")
        for s in user:
            self._log_line(f"   [usuario] {s.label}")
        if elevated:
            self._log_line("Windows pedirá permiso de administrador una vez.")
        self._log_line("La instalación sigue en una ventana aparte; aquí verás el "
                       "resultado de cada paso.\n")
        argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-File", str(workdir / ds.WIN_USER_SCRIPT)]
        try:
            self._win_proc = pc.launch_in_new_console(argv)
        except OSError as e:
            self._log_line(f"No se pudo abrir PowerShell: {e}\n")
            self._set_busy(False)
            return
        self._win_timer.start()

    def _poll_windows_results(self):
        data = ds.read_install_results(self._windows_result_path())
        if data and data.get("run") == self._win_run:
            entries = data["steps"]
            for entry in entries[self._win_seen:]:
                tool = ds.TOOLS_BY_KEY.get(str(entry.get("key")))
                name = tool.name if tool else str(entry.get("key"))
                self._log_line(f"   Paso terminado: {name}")
            self._win_seen = len(entries)
            if data.get("done"):
                self._finish_windows_install()
                return
        if self._win_proc is not None and self._win_proc.poll() is not None:
            self._win_grace += 1
            if self._win_grace >= 3:
                self._log_line("La ventana de instalación se cerró antes de terminar.")
                self._finish_windows_install()

    def _finish_windows_install(self):
        self._win_timer.stop()
        self._win_proc = None
        pc.refresh_process_path()
        data = ds.read_install_results(self._windows_result_path())
        entries = data["steps"] if data and data.get("run") == self._win_run else []
        rows = ds.describe_results(entries)
        reported = {tool.key for tool, _status, _text in rows}
        rows += [(ds.TOOLS_BY_KEY[k], "sin_resultado", ds.NO_RESULT_TEXT)
                 for k in dict.fromkeys(self._win_planned) if k not in reported]
        self._log_line("\nResultado:")
        for tool, status, text in rows:
            self._last_results[tool.key] = (status, text)
            label = {"ok": "OK", "ya": "OK", "fallo": "FALLO",
                     "reinicio": "REINICIAR"}.get(status, "AVISO")
            self._log_line(f"   {label}  {tool.name}: {text}")
        self._log_line("\n" + self._summary_line(status for _tool, status, _text in rows))
        self._build_tool_list()
        self._set_busy(False)

    def _run_next_step(self):
        if self._step_idx >= len(self._steps):
            self._launch_terminal_steps()
            return

        step = self._steps[self._step_idx]
        self._log_line(f"── {step.label}")
        self._log_line(f"   $ {' '.join(step.argv)}")

        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        # Env extra (p.ej. NPM_CONFIG_PREFIX=~/.local para npm sin sudo).
        if step.env:
            qenv = QProcessEnvironment.systemEnvironment()
            for k, v in step.env.items():
                qenv.insert(k, str(v))
            self._proc.setProcessEnvironment(qenv)
        self._proc.readyReadStandardOutput.connect(self._on_proc_output)
        self._proc.finished.connect(self._on_step_finished)
        self._proc.errorOccurred.connect(self._on_proc_error)

        program = step.argv[0]
        args = step.argv[1:]
        self._proc.start(program, args)

    def _launch_terminal_steps(self):
        """Lanza los pasos que requieren sudo en UNA terminal (la contraseña
        se teclea ahí). Combina todos los comandos con && para pedirla 1 vez."""
        if not self._term_steps:
            self._finish_install()
            return
        cmds = " && ".join(" ".join(shlex.quote(a) for a in s.argv)
                           for s in self._term_steps)
        # Banner final SIEMPRE (con `;`, aunque algún paso falle): Konsole
        # usa --hold y deja la sesión muerta sin prompt, así que sin este
        # aviso el usuario cree que se quedó colgada. Le decimos que terminó.
        banner = (
            "echo '' ; "
            "echo '════════════════════════════════════════════════' ; "
            "echo '  Instalación terminada.' ; "
            "echo '  Cierra esta ventana y pulsa Re-detectar en Pcreative Studio.' ; "
            "echo '════════════════════════════════════════════════'"
        )
        workdir = pc.app_config_dir()
        status = workdir / f"deps_term_{uuid.uuid4().hex}.status"
        partial = status.with_name(status.name + ".tmp")
        cmds_with_banner = (f"{cmds} ; printf '%s\\n' \"$?\" > {shlex.quote(str(partial))} && "
                            f"mv -f {shlex.quote(str(partial))} {shlex.quote(str(status))} ; "
                            f"{banner}")
        self._log_line("\n── Pasos con permisos de administrador (sudo):")
        self._log_line(f"   {cmds}")
        try:
            workdir.mkdir(parents=True, exist_ok=True)
            opened = pc.open_in_terminal(str(workdir), command=cmds_with_banner, hold=True)
        except Exception as e:
            opened = None
            self._log_line(f"   No se pudo abrir la terminal: {e}")
        if opened is None:
            self._log_line(f"   Ejecuta a mano:\n   {cmds}\n")
            for s in self._term_steps:
                self._last_results[s.tool_key] = ("sin_resultado",
                                                  "no se pudo abrir una terminal; hazlo a mano")
            self._finish_install()
            return
        self._term_status = status
        self._term_timer.start()
        self._log_line("   Abrí una terminal: teclea tu contraseña ahí. Espero a que termine "
                       "para dar el resultado.")
        self._log_line("   Si cierras la terminal antes de que acabe, pulsa Cerrar.\n")
        QMessageBox.information(
            self, "Setup",
            "Los paquetes que necesitan permisos de administrador se están "
            "instalando en una terminal aparte.\n\nTeclea tu contraseña sudo ahí. "
            "Este asistente mostrará el resultado cuando termine.",
        )

    def _poll_terminal_status(self):
        status = self._term_status
        if status is None or not status.exists():
            return
        self._term_timer.stop()
        self._term_status = None
        try:
            code = int(status.read_text().strip() or "-1")
        except (OSError, ValueError):
            code = -1
        status.unlink(missing_ok=True)
        pc.refresh_process_path()
        self._log_line(f"La terminal terminó (código {code}).")
        for s in self._term_steps:
            tool = ds.TOOLS_BY_KEY.get(s.tool_key)
            if tool is None:
                found = s.tool_key == "homebrew" and ds.macos_brew_path() is not None
            else:
                found = ds.is_installed(tool)
            if found:
                self._last_results[s.tool_key] = ("ok", "instalado")
            else:
                self._last_results[s.tool_key] = (
                    "fallo", f"no aparece tras la terminal (código {code})")
        self._finish_install()

    def _finish_install(self):
        pc.refresh_process_path()
        done = [s for s in self._steps + self._term_steps if s.tool_key in self._last_results]
        if done:
            self._log_line("\n" + self._summary_line(
                self._last_results[s.tool_key][0] for s in done))
        self._build_tool_list()
        self._set_busy(False)

    def _on_proc_output(self):
        if not self._proc:
            return
        data = bytes(self._proc.readAllStandardOutput()).decode(errors="replace")
        for line in data.splitlines():
            if line.strip():
                self._log_line(f"   {line}")

    def _on_step_finished(self, code: int, _status):
        step = self._steps[self._step_idx]
        name = step.label.replace('Instalando ', '').rstrip('…')
        pc.refresh_process_path()
        tool = ds.TOOLS_BY_KEY.get(step.tool_key)
        if code == 0 or (tool is not None and ds.is_installed(tool)):
            self._log_line(f"   OK  {name}\n")
            self._last_results[step.tool_key] = ("ok", "instalado")
        else:
            self._log_line(f"   FALLO  {name} (código {code}); continúo con el resto\n")
            self._last_results[step.tool_key] = ("fallo", f"el instalador devolvió el código {code}")
        self._step_idx += 1
        self._run_next_step()

    def _on_proc_error(self, err):
        self._log_line("   No se pudo ejecutar el comando "
                       "(¿gestor de paquetes no instalado?)\n")
        if err == QProcess.ProcessError.FailedToStart:
            step = self._steps[self._step_idx]
            self._last_results[step.tool_key] = ("fallo", "no se pudo ejecutar el instalador")
            self._step_idx += 1
            self._run_next_step()


def maybe_run_first_run_setup(parent=None) -> bool:
    """Si faltan herramientas REQUERIDAS (Node/git), abre el wizard de
    forma modal antes de entrar a la app. Devuelve True si lo mostró.

    Se llama desde `main()`. No persiste flags: si todo lo requerido está,
    no molesta; si falta, conviene resolverlo siempre.
    """
    missing_required = ds.detect_missing(only_required=True)
    if not missing_required:
        return False
    dlg = DependencyWizard(parent)
    dlg.exec()
    return True
