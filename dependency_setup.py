"""dependency_setup.py — Detección e instalación automática de las
herramientas externas que Pcreative Studio invoca como subprocesos.

Pcreative Studio bundlea Python + PyQt6 (vía PyInstaller en Win/Mac, o el system
python en Linux), pero en runtime necesita binarios externos que NO van en
el bundle: Node.js, git, GitHub CLI y los CLIs de los agentes de IA
(Claude / Codex / Gemini / OpenCode) más netlify-cli para deploys.

Este módulo:
  - Define el catálogo de herramientas (`TOOLS`) con su id de instalación
    por package manager y OS.
  - Detecta cuáles faltan (`detect_missing`).
  - Genera los comandos de instalación correctos para el OS actual
    (`install_plan`), respetando el orden (Node antes que los paquetes npm).

La UI vive en `dependency_wizard.py` (DependencyWizard dialog), que ejecuta
el plan con QProcess y muestra progreso. Mantener la lógica aquí pura
(sin Qt) facilita testearla y reutilizarla desde el MCP server o un CLI.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import platform_compat as pc


@dataclass(frozen=True)
class Tool:
    key: str                      # id interno
    name: str                     # nombre legible
    binary: str                   # binario a buscar en PATH
    description: str              # para qué sirve (UI)
    required: bool = False        # True → la app no funciona sin esto
    # Categoría para agrupar en la UI: "core" (Node/git, imprescindible),
    # "ai" (CLIs de agentes), "stack" (runtimes de stacks concretos),
    # "operator" (Hermes — opcional, orquestación autónoma).
    category: str = "core"
    # Instalador genérico Unix (Linux/macOS) vía shell — para herramientas que
    # no están en gestor de paquetes ni npm (p.ej. el `curl … | bash` de Hermes).
    # Se ejecuta como `bash -c "<unix_install>"`. En Windows se ignora (warning).
    unix_install: str | None = None
    winget: str | None = None     # winget package id (Windows)
    brew: str | None = None       # homebrew formula (macOS)
    # Paquetes de sistema por gestor Linux (paru/pacman usan el mismo id):
    pacman: str | None = None
    apt: str | None = None
    dnf: str | None = None
    # Si se instala vía npm global (cross-platform, requiere Node):
    npm: str | None = None
    # Fallback en Windows SIN winget (Win10 antiguo, ediciones sin App
    # Installer): descarga directa del instalador oficial.
    win_url: str | None = None        # URL del .msi / .exe
    win_kind: str | None = None       # "msi" o "exe"
    win_args: str = ""                # flags de instalación silenciosa
    # Script de instalación NATIVO en PowerShell (no necesita npm/Node).
    # Lo usan Claude Code y Codex — más robusto que npm.
    win_ps_install: str | None = None
    win_ps_env: tuple = ()
    win_user: bool = False
    win_signer: str | None = None
    win_sha256: str | None = None


# Catálogo. El orden importa: Node primero (los npm dependen de él).
TOOLS: list[Tool] = [
    Tool("node", "Node.js", "node",
         "Runtime para scaffold de stacks JS y el terminal embebido.",
         required=True,
         winget="OpenJS.NodeJS.LTS", brew="node",
         pacman="nodejs npm", apt="nodejs npm", dnf="nodejs npm",
         win_url="https://nodejs.org/dist/v22.11.0/node-v22.11.0-x64.msi",
         win_kind="msi", win_args="/quiet /norestart",
         win_signer="OpenJS Foundation",
         win_sha256="9EEA480BD30C98AE11A97CB89A9278235CBBBD03C171EE5E5198BD86B7965B4B"),
    Tool("git", "Git", "git",
         "Control de versiones — clonar, commit, push.",
         required=True,
         winget="Git.Git", brew="git",
         pacman="git", apt="git", dnf="git",
         win_url="https://github.com/git-for-windows/git/releases/download/"
                 "v2.47.1.windows.1/Git-2.47.1-64-bit.exe",
         win_kind="exe", win_args="/VERYSILENT /NORESTART /NOCANCEL /SP- /SUPPRESSMSGBOXES",
         win_signer="Johannes Schindelin",
         win_sha256="25527923DEBC06515B3016F2D6BCA0820656E8281A23BE2F43BFB658BD5DDA70"),
    Tool("gh", "GitHub CLI", "gh",
         "Crear repos, releases y PRs desde la app.",
         required=False, category="core",
         winget="GitHub.cli", brew="gh",
         pacman="github-cli", apt="gh", dnf="gh",
         win_url="https://github.com/cli/cli/releases/download/"
                 "v2.63.2/gh_2.63.2_windows_amd64.msi",
         win_kind="msi", win_args="/quiet /norestart",
         win_signer="GitHub, Inc.",
         win_sha256="07E36A35E3239281048011791050369BACB918B0FA24302F47DDABCEB58B9E2A"),
    # ── Agentes de IA (npm / script oficial) ────────────────────────────
    Tool("claude", "Claude Code", "claude",
         "Agente IA de Anthropic (recomendado).",
         required=False, category="ai",
         winget="Anthropic.ClaudeCode",
         npm="@anthropic-ai/claude-code",
         # Instalador nativo oficial (no necesita Node). Requiere git.
         win_ps_install="irm https://claude.ai/install.ps1 | iex"),
    Tool("codex", "Codex CLI", "codex",
         "Agente IA de OpenAI.",
         required=False, category="ai",
         npm="@openai/codex",
         win_ps_install='irm https://chatgpt.com/codex/install.ps1 | iex',
         win_ps_env=(("CODEX_NON_INTERACTIVE", "1"),)),
    Tool("gemini", "Gemini CLI", "gemini",
         "Agente IA de Google.",
         required=False, category="ai",
         npm="@google/gemini-cli"),
    Tool("opencode", "OpenCode", "opencode",
         "Agente IA open source.",
         required=False, category="ai",
         npm="opencode-ai"),
    Tool("netlify", "Netlify CLI", "netlify",
         "Deploy de demos públicas (botón 🚀 Demo).",
         required=False, category="ai",
         npm="netlify-cli"),
    # ── Runtimes de stacks concretos (winget IDs verificados) ───────────
    # Solo se instalan si el usuario va a usar un stack que los necesita.
    Tool("python", "Python 3.12", "python",
         "Stacks FastAPI y Django.",
         required=False, category="stack",
         winget="Python.Python.3.12", brew="python@3.12",
         pacman="python", apt="python3 python3-venv python3-pip", dnf="python3",
         win_url="https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe",
         win_kind="exe", win_args="/quiet InstallAllUsers=1 PrependPath=1 Include_pip=1",
         win_signer="Python Software Foundation",
         win_sha256="1206721601A62C925D4E4A0DCFC371E88F2DDBE8C0C07962EBB2BE9B5BDE4570"),
    Tool("java", "Java (OpenJDK 21)", "java",
         "Stacks Spring Boot, Ktor y Kotlin Compose.",
         required=False, category="stack",
         winget="Microsoft.OpenJDK.21", brew="openjdk",
         pacman="jdk-openjdk", apt="default-jdk", dnf="java-latest-openjdk"),
    Tool("rust", "Rust", "cargo",
         "Stacks Tauri y Axum.",
         required=False, category="stack",
         winget="Rustlang.Rustup", brew="rustup", pacman="rustup", win_user=True),
    Tool("go", "Go", "go",
         "Stack Fiber (Go).",
         required=False, category="stack",
         winget="GoLang.Go", brew="go", pacman="go", apt="golang-go", dnf="golang"),
    Tool("bun", "Bun", "bun",
         "Stacks Hono (Bun) y Elysia.",
         required=False, category="stack",
         winget="Oven-sh.Bun", brew="bun", pacman="bun-bin", win_user=True),
    Tool("deno", "Deno", "deno",
         "Stack Fresh (Deno).",
         required=False, category="stack",
         winget="DenoLand.Deno", brew="deno", pacman="deno", win_user=True),
    Tool("ruby", "Ruby", "ruby",
         "Stack Rails.",
         required=False, category="stack",
         winget="RubyInstallerTeam.Ruby.3.3", brew="ruby", pacman="ruby", apt="ruby-full"),
    Tool("hugo", "Hugo Extended", "hugo",
         "Stack Hugo (sitios estáticos).",
         required=False, category="stack",
         winget="Hugo.Hugo.Extended", brew="hugo", pacman="hugo", apt="hugo", dnf="hugo",
         win_user=True),
    # PHP: winget `PHP.PHP.8.4` (build oficial portable + PATH). En Windows va
    # en el bloque winget elevado. Composer NO está en winget → instalador
    # oficial Composer-Setup.exe (necesita PHP en PATH; por eso PHP, que es
    # winget/elevado, se instala antes que Composer, que es win_url/_steps).
    Tool("php", "PHP", "php",
         "Stacks Laravel y WordPress (block theme / plugin).",
         required=False, category="stack",
         winget="PHP.PHP.8.4",
         brew="php", pacman="php", apt="php-cli", dnf="php-cli"),
    Tool("composer", "Composer", "composer",
         "Gestor de paquetes PHP (Laravel). Requiere PHP.",
         required=False, category="stack",
         brew="composer", pacman="composer", apt="composer", dnf="composer",
         win_url="https://getcomposer.org/Composer-Setup.exe",
         win_kind="exe", win_args="/VERYSILENT /SUPPRESSMSGBOXES /NORESTART",
         win_signer="Open Source Developer, John Stevenson"),
    # ── Operator (OPCIONAL) ─────────────────────────────────────────────
    # Hermes Agent: cerebro orquestador del "Operator" (misiones autónomas).
    # Pcreative Studio funciona perfectamente SIN esto; solo se instala si el user
    # quiere el modo Operator. Instalador oficial Unix (curl|bash). En Windows
    # requiere WSL (el wizard avisará).
    Tool("hermes", "Hermes Agent (Operator)", "hermes",
         "OPCIONAL — orquestación autónoma de misiones (Operator). No requerido. "
         "Solo Linux/macOS: en Windows el binario va por WSL y la app no lo "
         "detectaría, así que el Operator no está disponible en Windows nativo.",
         required=False, category="operator",
         unix_install="curl -fsSL https://raw.githubusercontent.com/NousResearch/"
                      "hermes-agent/main/scripts/install.sh | bash"),
]


TOOLS_BY_KEY: dict[str, Tool] = {t.key: t for t in TOOLS}


# Qué runtime extra necesita cada stack (los que NO son Node puro). Los
# stacks JS/TS no aparecen → les basta `node` (core). flutter/elixir quedan
# fuera: su SDK no se instala bien por gestor → el scaffold ya avisa.
STACK_REQUIRES: dict[str, list[str]] = {
    "laravel-inertia":  ["php", "composer"],
    "wordpress-block":  ["php", "composer"],
    "wordpress-plugin": ["php", "composer"],
    "spring-boot":      ["java"],
    "ktor-server":      ["java"],
    "kotlin-compose":   ["java"],
    "tauri-react":      ["rust"],
    "rust-axum":        ["rust"],
    "go-fiber":         ["go"],
    "hono-bun":         ["bun"],
    "bun-elysia":       ["bun"],
    "deno-fresh":       ["deno"],
    "fastapi":          ["python"],
    "django-tailwind":  ["python"],
    "rails-tailwind":   ["ruby"],
    "hugo":             ["hugo"],
}


def is_installed(tool: Tool) -> bool:
    return shutil.which(tool.binary) is not None


def tools_for_stack(stack_key: str) -> list[Tool]:
    """Runtimes extra que necesita un stack (además de node/git)."""
    return [TOOLS_BY_KEY[k] for k in STACK_REQUIRES.get(stack_key, []) if k in TOOLS_BY_KEY]


def missing_tools_for_stack(stack_key: str) -> list[Tool]:
    """Runtimes del stack que faltan en PATH."""
    return [t for t in tools_for_stack(stack_key) if not is_installed(t)]


def detect_missing(only_required: bool = False) -> list[Tool]:
    """Devuelve las herramientas que faltan en PATH."""
    out = []
    for t in TOOLS:
        if only_required and not t.required:
            continue
        if not is_installed(t):
            out.append(t)
    return out


def detect_present() -> list[Tool]:
    return [t for t in TOOLS if is_installed(t)]


def macos_brew_path() -> str | None:
    """Ruta absoluta de `brew` en macOS, incluso si no está en el PATH del
    proceso (las apps GUI lanzadas desde Finder no heredan el PATH del shell).
    Busca en PATH y en las ubicaciones estándar de Homebrew."""
    found = shutil.which("brew")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if os.path.exists(cand):
            return cand
    return None


# Comando oficial de instalación de Homebrew, no interactivo (no pide
# confirmar; sí pedirá la contraseña sudo en la terminal una vez).
HOMEBREW_BOOTSTRAP = (
    'NONINTERACTIVE=1 /bin/bash -c '
    '"$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
)


def native_package_manager() -> tuple[str, list[str]] | None:
    """Devuelve (nombre, argv_base_install) del gestor nativo del OS, o
    None si no se encuentra ninguno.

    - Windows: winget
    - macOS: brew
    - Linux: paru → yay → pacman (con sudo) → apt → dnf
    """
    if pc.IS_WINDOWS:
        if shutil.which("winget"):
            # --disable-interactivity: winget no hace preguntas interactivas
            # propias (recomendado para automatización). UAC del instalador
            # puede seguir apareciendo si el paquete pide elevación.
            return "winget", ["winget", "install", "--silent", "--exact",
                              "--source", "winget",
                              "--disable-interactivity",
                              "--accept-source-agreements",
                              "--accept-package-agreements", "--id"]
        return None
    if pc.IS_MACOS:
        brew = macos_brew_path()
        if brew:
            return "brew", [brew, "install"]
        return None
    # Linux
    if shutil.which("paru"):
        return "paru", ["paru", "-S", "--noconfirm", "--needed"]
    if shutil.which("yay"):
        return "yay", ["yay", "-S", "--noconfirm", "--needed"]
    if shutil.which("pacman"):
        return "pacman", ["sudo", "pacman", "-S", "--noconfirm", "--needed"]
    if shutil.which("apt"):
        return "apt", ["sudo", "apt", "install", "-y"]
    if shutil.which("dnf"):
        return "dnf", ["sudo", "dnf", "install", "-y"]
    return None


def _native_pkg_id(tool: Tool, pm_name: str) -> str | None:
    """El identificador del paquete para el gestor nativo dado."""
    return {
        "winget": tool.winget,
        "brew": tool.brew,
        "paru": tool.pacman,
        "yay": tool.pacman,
        "pacman": tool.pacman,
        "apt": tool.apt,
        "dnf": tool.dnf,
    }.get(pm_name)


@dataclass
class InstallStep:
    label: str            # texto para la UI ("Instalando Node.js…")
    argv: list[str]       # comando a ejecutar
    tool_key: str         # qué tool cubre
    # True → debe correr en una TERMINAL (gestor de sistema que pide
    # contraseña sudo por TTY: paru/pacman/apt/dnf). QProcess silencioso
    # no puede teclear el password.
    needs_terminal: bool = False
    # Variables de entorno extra (p.ej. NPM_CONFIG_PREFIX para npm sin sudo).
    env: dict | None = None
    # True → debe correr ELEVADO (Windows winget). El wizard junta todos los
    # pasos elevados en UNA sesión `Start-Process -Verb RunAs` → un solo UAC,
    # en vez de uno por paquete.
    elevated: bool = False
    kind: str = "cmd"
    target: str = ""


def install_plan(tools: list[Tool]) -> tuple[list[InstallStep], list[str]]:
    """Construye el plan de instalación ordenado para el OS actual.

    Devuelve (steps, warnings). `warnings` lista herramientas que no se
    pueden instalar automáticamente (sin método para este OS/PM).

    Reglas:
      - Node siempre primero (los paquetes npm lo necesitan).
      - Si una tool tiene id nativo (winget/brew/pacman/…) se usa el gestor
        nativo. Si solo tiene `npm`, se usa `npm install -g` (tras Node).
      - Si no hay ni nativo ni npm para este OS → warning.
    """
    steps: list[InstallStep] = []
    warnings: list[str] = []

    # macOS sin Homebrew: hay que instalarlo PRIMERO (lo necesitan casi todas
    # las tools nativas). Lo hacemos en una terminal porque pide contraseña
    # sudo; luego el usuario re-detecta y se instala el resto contra brew.
    if pc.IS_MACOS and macos_brew_path() is None:
        return ([InstallStep(
            "Instalando Homebrew (gestor de paquetes de macOS)…",
            ["/bin/bash", "-c", HOMEBREW_BOOTSTRAP],
            "homebrew", needs_terminal=True)],
            ["Homebrew no está instalado. Lo instalo primero en una terminal "
             "(teclea tu contraseña ahí). Cuando termine, pulsa 🔄 Re-detectar "
             "y se instalará el resto."])

    pm = native_package_manager()
    pm_name = pm[0] if pm else None
    pm_base = pm[1] if pm else None

    # Ordena: Node primero, luego git, luego el resto.
    order = {"node": 0, "git": 1}
    tools_sorted = sorted(tools, key=lambda t: order.get(t.key, 9))


    # Gestores Linux que piden contraseña sudo por TTY → deben correr en
    # una terminal, no en QProcess silencioso (si no: "a terminal is required
    # to read the password"). winget (Win) y brew (Mac) NO necesitan sudo.
    _needs_term_pms = {"paru", "yay", "pacman", "apt", "dnf"}
    # npm global sin sudo en Unix: instalar en un prefix de usuario (~/.local)
    # para evitar EACCES en /usr/lib/node_modules. ~/.local/bin ya va al PATH.
    _npm_env = {"NPM_CONFIG_PREFIX": os.path.join(os.path.expanduser("~"), ".local")}

    for t in tools_sorted:
        native_id = _native_pkg_id(t, pm_name or "") if pm_name else None
        if pc.IS_WINDOWS:
            step = _windows_step(t, native_id)
            if step and step.kind == "direct" and not t.win_signer:
                warnings.append(
                    f"{t.name}: no se puede comprobar quién firma su instalador, así que "
                    "no se instala automáticamente. Descárgalo de su web oficial."
                )
            elif step:
                steps.append(step)
            elif t.unix_install:
                warnings.append(
                    f"{t.name}: en Windows requiere WSL (el instalador es Unix). "
                    "Instálalo desde una terminal WSL."
                )
            else:
                warnings.append(
                    f"{t.name}: sin método de instalación automática para "
                    f"{pc.platform_label()}. Instálalo manualmente."
                )
            continue
        if native_id:
            # Gestor nativo. winget usa --id; el resto pasa el id (o varios) suelto.
            if pm_name == "winget":
                argv = pm_base + [native_id]
            else:
                # pacman/apt pueden recibir varios paquetes ("nodejs npm")
                argv = pm_base + native_id.split()
            steps.append(InstallStep(
                f"Instalando {t.name} ({pm_name})…", argv, t.key,
                needs_terminal=(pm_name in _needs_term_pms)))
        elif t.npm:
            steps.append(InstallStep(f"Instalando {t.name} (npm)…",
                                     ["npm", "install", "-g", t.npm], t.key,
                                     env=_npm_env))
        elif t.unix_install:
            # Instalador genérico Unix (curl|bash de Hermes). Sin sudo
            # (instala per-user). Corre por QProcess con el log en vivo.
            steps.append(InstallStep(
                f"Instalando {t.name} (instalador oficial)…",
                ["bash", "-lc", t.unix_install], t.key))
        else:
            warnings.append(
                f"{t.name}: sin método de instalación automática para "
                f"{pc.platform_label()}. Instálalo manualmente."
            )

    if not pm_name and not pc.IS_WINDOWS:
        warnings.insert(
            0,
            f"No se detectó gestor de paquetes nativo en {pc.platform_label()}. "
            "Las tools nativas (Node, git, gh) tendrás que instalarlas a mano."
        )
    elif not pm_name and pc.IS_WINDOWS:
        warnings.insert(
            0,
            "winget no está disponible: se usan los instaladores oficiales "
            "descargados directamente."
        )

    return steps, warnings


def summary() -> dict:
    """Snapshot del estado para UI / MCP / diagnóstico."""
    present = detect_present()
    missing = detect_missing()
    return {
        "platform": pc.platform_label(),
        "package_manager": (native_package_manager() or ("none", []))[0],
        "present": [t.key for t in present],
        "missing": [t.key for t in missing],
        "missing_required": [t.key for t in missing if t.required],
    }


WIN_USER_SCRIPT = "deps_install_user.ps1"
WIN_MACHINE_SCRIPT = "deps_install_machine.ps1"
WIN_RESULT_FILE = "deps_install_result.json"
WIN_MACHINE_RESULT_FILE = "deps_install_machine.json"
WIN_LEGACY_FILES = ("winget_batch.ps1",)
MAX_RESULT_BYTES = 1024 * 1024


def _windows_npm_prefix_display() -> str:
    prefix = pc.windows_npm_prefix()
    return str(prefix) if prefix else "%APPDATA%\\npm"


def _windows_step(tool: Tool, winget_id: str | None) -> InstallStep | None:
    if tool.win_ps_install:
        return InstallStep(
            f"Instalando {tool.name} (instalador oficial)…",
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
             "Bypass", "-Command", tool.win_ps_install],
            tool.key, kind="ps_install", target=tool.win_ps_install)
    if winget_id:
        return InstallStep(
            f"Instalando {tool.name} (winget)…",
            ["winget", "install", "--exact", "--id", winget_id, "--source", "winget",
             "--silent", "--accept-source-agreements", "--accept-package-agreements",
             "--disable-interactivity"],
            tool.key, elevated=not tool.win_user, kind="winget", target=winget_id)
    if tool.win_url:
        return InstallStep(
            f"Descargando e instalando {tool.name} (instalador oficial)…",
            [tool.win_url, tool.win_args], tool.key, elevated=True,
            kind="direct", target=tool.win_url)
    if tool.npm:
        return InstallStep(
            f"Instalando {tool.name} (npm)…",
            ["npm.cmd", "install", "-g", "--prefix", _windows_npm_prefix_display(),
             tool.npm],
            tool.key, kind="npm", target=tool.npm)
    return None


_PS_QUOTES = "'\u2018\u2019\u201a\u201b"


def _psq(value) -> str:
    text = str(value)
    for quote in _PS_QUOTES:
        text = text.replace(quote, quote * 2)
    return "'" + text + "'"


def _ps_encoded(script: str) -> str:
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


_PS_PRELUDE = r"""$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}
$Results = New-Object System.Collections.ArrayList

function Save-Results([bool]$Done) {
    $data = [ordered]@{ run = $RunId; done = $Done; steps = @($Results) }
    $json = $data | ConvertTo-Json -Depth 5
    $tmp = $ResultPath + '.' + [guid]::NewGuid().ToString('N') + '.tmp'
    $tries = 5
    if ($Done) { $tries = 25 }
    for ($i = 0; $i -lt $tries; $i++) {
        try {
            [IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
            Move-Item -LiteralPath $tmp -Destination $ResultPath -Force -ErrorAction Stop
            return
        } catch {
            Start-Sleep -Milliseconds 200
        }
    }
    Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
}

function Add-Result([string]$Key, [string]$Kind, [int64]$Code, [string]$Detail) {
    [void]$Results.Add([ordered]@{ key = $Key; kind = $Kind; code = $Code; detail = $Detail })
    Save-Results $false
    if ($Code -eq 0) {
        Write-Host '   Correcto' -ForegroundColor Green
    } else {
        Write-Host ('   Código de salida: {0} {1}' -f $Code, $Detail) -ForegroundColor Yellow
    }
}

function Write-Title([string]$Text) {
    Write-Host ''
    Write-Host ('== ' + $Text + ' ==') -ForegroundColor Cyan
}

function Get-PackagedWinget {
    $root = Join-Path $env:ProgramFiles 'WindowsApps'
    Get-ChildItem -Path $root -Filter 'Microsoft.DesktopAppInstaller_*__8wekyb3d8bbwe' -Directory -ErrorAction SilentlyContinue |
        Sort-Object { $v = $null; [void][version]::TryParse(($_.Name -split '_')[1], [ref]$v); $v } -Descending |
        ForEach-Object { Join-Path $_.FullName 'winget.exe' } |
        Where-Object { Test-Path -LiteralPath $_ } |
        Select-Object -First 1
}

function Get-UserWinget {
    $cmd = Get-Command winget.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    if ($env:LOCALAPPDATA) {
        $alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\winget.exe'
        if (Test-Path -LiteralPath $alias) { return $alias }
    }
    return $null
}

function Invoke-Winget([string]$Key, [string]$Name, [string]$Id) {
    Write-Title ($Name + ' (winget)')
    $winget = Get-WingetPath
    if (-not $winget) {
        Add-Result $Key 'winget' -1 'winget-missing'
        return
    }
    $base = @('install', '--exact', '--id', $Id, '--source', 'winget', '--silent',
              '--accept-source-agreements', '--accept-package-agreements')
    & $winget @base --disable-interactivity
    $code = $LASTEXITCODE
    if ($code -eq -1978335230) {
        Write-Host '   Reintento sin --disable-interactivity' -ForegroundColor Yellow
        & $winget @base
        $code = $LASTEXITCODE
    }
    Add-Result $Key 'winget' $code ''
    Update-SessionPath
}
"""


_PS_MACHINE_FUNCS = r"""
function Get-WingetPath {
    $exe = Get-PackagedWinget
    if ($exe) { return $exe }
    return Get-UserWinget
}

function Update-SessionPath {
    $parts = @()
    $parts += ([Environment]::GetEnvironmentVariable('Path', 'Machine') -split ';')
    $parts += ([Environment]::GetEnvironmentVariable('Path', 'User') -split ';')
    $env:PATH = (@($parts | Where-Object { $_ }) | Select-Object -Unique) -join ';'
}

function New-AdminFolder {
    $dir = Join-Path $env:SystemRoot ('Temp\pcs_' + [guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $dir) { throw 'exists' }
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in 'S-1-5-32-544', 'S-1-5-18') {
        $who = New-Object System.Security.Principal.SecurityIdentifier($sid)
        $acl.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($who, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')))
    }
    [void][IO.Directory]::CreateDirectory($dir, $acl)
    return $dir
}

function Invoke-Direct([string]$Key, [string]$Name, [string]$Url, [string]$Ext, [string]$InstallArgs, [string]$Signer, [string]$Sha256) {
    Write-Title ($Name + ' (instalador oficial)')
    $dir = $null
    $fs = $null
    try {
        try {
            $dir = New-AdminFolder
            $leaf = [IO.Path]::GetFileName(([uri]$Url).AbsolutePath)
            if (-not $leaf) { $leaf = 'setup.' + $Ext }
            $file = Join-Path $dir $leaf
            Invoke-WebRequest -Uri $Url -OutFile $file -UseBasicParsing -ErrorAction Stop
        } catch {
            Add-Result $Key 'direct' -1 ('download: ' + $_.Exception.Message)
            return
        }
        $fs = [IO.File]::Open($file, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
        if ($Sha256) {
            $sha = [Security.Cryptography.SHA256]::Create()
            $got = [BitConverter]::ToString($sha.ComputeHash($fs)).Replace('-', '')
            $sha.Dispose()
            if ($got -ne $Sha256) {
                Add-Result $Key 'direct' -1 ('sha256: ' + $got)
                return
            }
        }
        $sig = Get-AuthenticodeSignature -LiteralPath $file -ErrorAction Stop
        if ([string]$sig.Status -ne 'Valid') {
            Add-Result $Key 'direct' -1 ('signature: ' + [string]$sig.Status)
            return
        }
        $who = $sig.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
        if ($who -cne $Signer) {
            Add-Result $Key 'direct' -1 ('signer: ' + $who)
            return
        }
        if ($Ext -eq 'msi') {
            $msiexec = Join-Path $env:SystemRoot 'System32\msiexec.exe'
            $proc = Start-Process -FilePath $msiexec -ArgumentList ('/i "' + $file + '" ' + $InstallArgs) -PassThru -ErrorAction Stop
        } else {
            $proc = Start-Process -FilePath $file -ArgumentList $InstallArgs -PassThru -ErrorAction Stop
        }
        $null = $proc.Handle
        $proc.WaitForExit()
        if ($null -eq $proc.ExitCode) {
            Add-Result $Key 'direct' -1 'no-exit-code'
        } else {
            Add-Result $Key 'direct' $proc.ExitCode ''
        }
    } catch {
        Add-Result $Key 'direct' -1 ('start: ' + $_.Exception.Message)
    } finally {
        if ($fs) { $fs.Dispose() }
        if ($dir) { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue }
    }
    Update-SessionPath
}
"""


_PS_USER_FUNCS = r"""
function Get-WingetPath {
    $exe = Get-UserWinget
    if ($exe) { return $exe }
    return Get-PackagedWinget
}
function Update-SessionPath {
    $parts = @()
    $parts += ([Environment]::GetEnvironmentVariable('Path', 'Machine') -split ';')
    if ($env:APPDATA) { $parts += (Join-Path $env:APPDATA 'npm') }
    if ($env:LOCALAPPDATA) {
        $parts += (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links')
        $parts += (Join-Path $env:LOCALAPPDATA 'Programs\OpenAI\Codex\bin')
    }
    if ($env:USERPROFILE) { $parts += (Join-Path $env:USERPROFILE '.local\bin') }
    $parts += ([Environment]::GetEnvironmentVariable('Path', 'User') -split ';')
    $parts += ($env:PATH -split ';')
    $env:PATH = (@($parts | Where-Object { $_ }) | Select-Object -Unique) -join ';'
}

function Invoke-Npm([string]$Key, [string]$Name, [string]$Package) {
    Write-Title ($Name + ' (npm)')
    $npm = $null
    foreach ($cand in $NpmCandidates) {
        if ($cand -and (Test-Path -LiteralPath $cand)) { $npm = $cand; break }
    }
    if (-not $npm) {
        $cmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
        if ($cmd) { $npm = $cmd.Source }
    }
    if (-not $npm) {
        Add-Result $Key 'npm' -1 'npm-missing'
        return
    }
    New-Item -ItemType Directory -Force -Path $NpmPrefix | Out-Null
    Write-Host ('   ' + $npm + ' install -g --prefix "' + $NpmPrefix + '" ' + $Package)
    $out = @()
    & $npm install -g --prefix $NpmPrefix $Package 2>&1 | Tee-Object -Variable out | ForEach-Object { Write-Host ('   ' + $_) }
    $code = $LASTEXITCODE
    $detail = ''
    if ($code -ne 0) {
        $last = @($out | ForEach-Object { [string]$_ } | Where-Object { $_ -match 'ERR|error' }) | Select-Object -Last 1
        if ($last) { $detail = $last.Trim() }
    }
    Add-Result $Key 'npm' $code $detail
}

function Invoke-PsInstaller([string]$Key, [string]$Name, [string]$Encoded, [string]$ErrFile, [hashtable]$Vars) {
    Write-Title ($Name + ' (instalador oficial)')
    foreach ($k in $Vars.Keys) { Set-Item -Path ('Env:' + $k) -Value $Vars[$k] }
    Remove-Item -LiteralPath $ErrFile -ErrorAction SilentlyContinue
    & (Join-Path $PSHOME 'powershell.exe') -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $Encoded
    $code = $LASTEXITCODE
    $detail = ''
    if (Test-Path -LiteralPath $ErrFile) {
        $detail = ((Get-Content -LiteralPath $ErrFile -Raw -Encoding UTF8) -replace '\s+', ' ').Trim()
        Remove-Item -LiteralPath $ErrFile -ErrorAction SilentlyContinue
    }
    Add-Result $Key 'ps_install' $code $detail
    Update-SessionPath
}

function Invoke-MachineSteps([string]$Stub, [string]$MachineResult, [string]$MachineRun, $Expected) {
    Write-Title 'Pasos de administrador (aprueba el aviso de Windows)'
    Remove-Item -LiteralPath $MachineResult -ErrorAction SilentlyContinue
    try {
        $proc = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -PassThru -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $Stub) -ErrorAction Stop
        $proc.WaitForExit()
    } catch {
        foreach ($e in $Expected) { Add-Result $e.key $e.kind -1 'uac-denied' }
        return
    }
    $data = $null
    for ($i = 0; $i -lt 10 -and $null -eq $data; $i++) {
        try {
            $data = Get-Content -LiteralPath $MachineResult -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json
        } catch {
            Start-Sleep -Milliseconds 200
        }
    }
    $done = @{}
    $reason = 'machine-incomplete'
    if ($data -and $data.run -eq $MachineRun) {
        if ($data.error) { $reason = [string]$data.error }
        foreach ($r in @($data.steps)) {
            $done[[string]$r.key] = $true
            [void]$Results.Add([ordered]@{ key = [string]$r.key; kind = [string]$r.kind; code = [int64]$r.code; detail = [string]$r.detail })
        }
    }
    foreach ($e in $Expected) {
        if (-not $done.ContainsKey($e.key)) { [void]$Results.Add([ordered]@{ key = $e.key; kind = $e.kind; code = [int64]-1; detail = $reason }) }
    }
    Save-Results $false
    Update-SessionPath
}
"""


def _ps_installer_command(tool: Tool, err_file: str) -> str:
    return (
        "$ErrorActionPreference = 'Stop'\n"
        "$ProgressPreference = 'SilentlyContinue'\n"
        "try { [Net.ServicePointManager]::SecurityProtocol = "
        "[Net.ServicePointManager]::SecurityProtocol -bor "
        "[Net.SecurityProtocolType]::Tls12 } catch {}\n"
        "try {\n"
        f"    {tool.win_ps_install}\n"
        "    exit 0\n"
        "} catch {\n"
        "    Write-Host $_ -ForegroundColor Red\n"
        f"    Set-Content -LiteralPath {_psq(err_file)} -Value $_.Exception.Message -Encoding UTF8\n"
        "    exit 1\n"
        "}\n"
    )


def _ps_machine_stub(workdir, machine_run: str, sha256_hex: str) -> str:
    fail = json.dumps({"run": machine_run, "done": True, "error": "integrity", "steps": []},
                      separators=(",", ":"))
    return (
        f"$d={_psq(str(workdir) + chr(92))}\n"
        f"try{{$b=[IO.File]::ReadAllBytes($d+'{WIN_MACHINE_SCRIPT}')\n"
        "if([BitConverter]::ToString([Security.Cryptography.SHA256]::Create()"
        f".ComputeHash($b)).Replace('-','')-ne'{sha256_hex}'){{throw}}\n"
        "$s=[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b).TrimStart([char]0xFEFF))"
        f"}}catch{{[IO.File]::WriteAllText($d+'{WIN_MACHINE_RESULT_FILE}',{_psq(fail)});exit 1}}\n"
        "&$s\n"
    )


def _ps_header(result_path, run_id: str) -> list[str]:
    return [f"$ResultPath = {_psq(result_path)}", f"$RunId = {_psq(run_id)}", _PS_PRELUDE]


def _ps_winget_or_direct(step: InstallStep, tool: Tool) -> str:
    if step.kind == "winget":
        return f"    Invoke-Winget {_psq(tool.key)} {_psq(tool.name)} {_psq(step.target)}"
    return (f"    Invoke-Direct {_psq(tool.key)} {_psq(tool.name)} {_psq(tool.win_url)} "
            f"{_psq(tool.win_kind or 'exe')} {_psq(tool.win_args)} {_psq(tool.win_signer or '')} "
            f"{_psq(tool.win_sha256 or '')}")


def _ps_bytes(lines: list[str]) -> bytes:
    text = "\n".join(lines).replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
    return b"\xef\xbb\xbf" + text.encode("utf-8")


def windows_install_scripts(steps: list[InstallStep], workdir, run_id: str) -> dict[str, bytes]:
    workdir = Path(workdir)
    machine = [s for s in steps if s.elevated]
    user = [s for s in steps if not s.elevated]
    machine_run = run_id + "-m"
    scripts: dict[str, bytes] = {}
    stub = ""

    if machine:
        lines = _ps_header(workdir / WIN_MACHINE_RESULT_FILE, machine_run)
        lines.append(_PS_MACHINE_FUNCS)
        lines.append("try {")
        lines.append("    Save-Results $false")
        lines += [_ps_winget_or_direct(s, TOOLS_BY_KEY[s.tool_key]) for s in machine]
        lines += [
            "} finally {",
            "    Save-Results $true",
            "}",
            "Write-Host ''",
            "Write-Host 'Pasos de administrador terminados. Esta ventana se cierra sola.' -ForegroundColor Green",
            "Start-Sleep -Seconds 3",
        ]
        data = _ps_bytes(lines)
        scripts[WIN_MACHINE_SCRIPT] = data
        stub = _ps_encoded(_ps_machine_stub(
            workdir, machine_run, hashlib.sha256(data).hexdigest().upper()))

    npm_candidates = []
    found = shutil.which("npm.cmd")
    if found:
        npm_candidates.append(_psq(found))
    npm_candidates.append("(Join-Path $env:ProgramFiles 'nodejs\\npm.cmd')")

    lines = _ps_header(workdir / WIN_RESULT_FILE, run_id)
    lines.append(_PS_USER_FUNCS)
    lines += [
        "$NpmPrefix = Join-Path $env:APPDATA 'npm'",
        "$NpmCandidates = @(" + ", ".join(npm_candidates) + ")",
        "try {",
        "    Save-Results $false",
        "    Update-SessionPath",
    ]
    if machine:
        expected = ", ".join(
            f"@{{ key = {_psq(s.tool_key)}; kind = {_psq(s.kind)} }}" for s in machine)
        lines.append(
            f"    Invoke-MachineSteps {_psq(stub)} "
            f"{_psq(workdir / WIN_MACHINE_RESULT_FILE)} {_psq(machine_run)} @({expected})")
    for s in user:
        tool = TOOLS_BY_KEY[s.tool_key]
        if s.kind == "winget":
            lines.append(_ps_winget_or_direct(s, tool))
        elif s.kind == "npm":
            lines.append(f"    Invoke-Npm {_psq(tool.key)} {_psq(tool.name)} {_psq(s.target)}")
        elif s.kind == "ps_install":
            err_file = str(workdir / f"deps_install_{tool.key}.err")
            env_vars = "@{" + "; ".join(f"{k} = {_psq(v)}" for k, v in tool.win_ps_env) + "}"
            lines.append(
                f"    Invoke-PsInstaller {_psq(tool.key)} {_psq(tool.name)} "
                f"{_psq(_ps_encoded(_ps_installer_command(tool, err_file)))} "
                f"{_psq(err_file)} {env_vars}")
    lines += [
        "} finally {",
        "    Save-Results $true",
        "}",
        "Write-Host ''",
        "Write-Host 'Instalación terminada. Pcreative Studio ya muestra el resultado de cada dependencia.' -ForegroundColor Green",
        "Write-Host 'Pulsa Enter para cerrar esta ventana.'",
        "try { [void](Read-Host) } catch {}",
    ]
    scripts[WIN_USER_SCRIPT] = _ps_bytes(lines)
    return scripts


def read_install_results(path) -> dict | None:
    try:
        if os.path.getsize(path) > MAX_RESULT_BYTES:
            return None
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None
    data["steps"] = [e for e in data["steps"] if isinstance(e, dict)]
    return data


_WINGET_ALREADY = {0x8A150061, 0x8A15002B, 0x8A15010D, 0x8A15010E}
_REBOOT = {0x8A150109, 0x8A15010B, 3010, 1641}
_EXIT_TEXT = {
    0x8A150002: "winget no acepta los argumentos; actualiza «Instalador de aplicación» desde Microsoft Store",
    0x8A150014: "winget no encuentra el paquete; ejecuta «winget source update» y vuelve a probar",
    0x8A15003A: "bloqueado por una directiva de la organización",
    0x8A15010F: "bloqueado por una directiva de la organización; habla con tu administrador",
    0x8A150109: "instalado, pero hay que reiniciar Windows para terminar",
    0x8A15010B: "instalado; Windows se reiniciará para terminar",
    0x8A150010: "no hay un instalador compatible con este equipo",
    0x8A150011: "el instalador descargado no coincide con su firma; vuelve a probar más tarde",
    0x8A150019: "hace falta permiso de administrador",
    0x8A150056: "el instalador no admite ejecutarse como administrador",
    0x8A150101: "la aplicación está abierta; ciérrala y vuelve a probar",
    0x8A150102: "hay otra instalación en curso; espera y vuelve a probar",
    0x8A150103: "hay ficheros en uso; cierra la aplicación y vuelve a probar",
    0x8A150104: "falta una dependencia del paquete en el sistema",
    0x8A150105: "no queda espacio en el disco",
    0x8A150106: "no hay memoria suficiente; cierra otras aplicaciones",
    0x8A150107: "sin conexión a internet",
    0x8A15010A: "hay que reiniciar Windows antes de instalar",
    0x8A15010C: "instalación cancelada",
    0x8A150049: "falló el instalador MSI",
    1602: "instalación cancelada",
    1603: "error grave del instalador",
    1618: "hay otra instalación en curso; espera y vuelve a probar",
    1625: "una directiva del sistema impide la instalación",
    3010: "instalado, pero hay que reiniciar Windows para terminar",
    1641: "instalado; Windows se reiniciará para terminar",
}
_DETAIL_TEXT = {
    "winget-missing": "winget no está disponible en la sesión de administrador",
    "npm-missing": "no se encontró npm; instala Node.js primero",
    "uac-denied": "no se concedió el permiso de administrador",
    "machine-incomplete": "la ventana de administrador se cerró antes de terminar este paso",
    "no-exit-code": "el instalador no devolvió código de salida",
    "integrity": "el script de administrador cambió antes de ejecutarse y no se ejecutó",
}
NO_RESULT_TEXT = "no llegó el resultado de este paso"


def describe_result(entry: dict, installed: bool, tool: Tool | None = None) -> tuple[str, str]:
    try:
        code = int(entry.get("code", -1))
    except (TypeError, ValueError):
        code = -1
    detail = str(entry.get("detail") or "").strip()
    kind = str(entry.get("kind") or "")
    ucode = code & 0xFFFFFFFF
    if installed and detail == "no-exit-code":
        return "ok", "instalado"
    if code == 0:
        if installed:
            return "ok", "instalado"
        return "no_detectado", ("el instalador terminó sin errores, pero el programa no aparece "
                                "en el PATH; reinicia Pcreative Studio")
    if kind == "winget" and ucode in _WINGET_ALREADY:
        return "ya", "ya estaba instalado"
    if ucode in _REBOOT:
        return "reinicio", _EXIT_TEXT.get(ucode, "hay que reiniciar Windows para terminar")
    if detail in _DETAIL_TEXT:
        reason = _DETAIL_TEXT[detail]
    elif detail.startswith("download: "):
        reason = "no se pudo descargar el instalador: " + detail[len("download: "):]
    elif detail.startswith("signature: "):
        reason = ("la firma digital del instalador no es válida ("
                  + detail[len("signature: "):] + "); no se ejecutó")
    elif detail.startswith("sha256: "):
        reason = ("el instalador descargado no coincide con la huella SHA-256 esperada; "
                  "no se ejecutó")
    elif detail.startswith("signer: "):
        expected = tool.win_signer if tool and tool.win_signer else "el esperado"
        reason = (f"el instalador lo firma «{detail[len('signer: '):]}» y no «{expected}»; "
                  "no se ejecutó")
    elif detail.startswith("start: "):
        reason = "no se pudo abrir el instalador: " + detail[len("start: "):]
    elif ucode in _EXIT_TEXT:
        reason = _EXIT_TEXT[ucode]
    elif kind == "npm" and "EPERM" in detail:
        reason = "npm no tiene permiso para escribir en la carpeta global: " + detail
    elif detail:
        reason = detail
    elif kind == "winget" or code < 0 or code > 0xFFFF:
        reason = f"código 0x{ucode:08X}"
    else:
        reason = f"código {code}"
    if installed:
        return "ok", "instalado (el instalador avisó: " + reason + ")"
    return "fallo", reason


def describe_results(entries: list) -> list[tuple[Tool, str, str]]:
    out = []
    for entry in entries:
        tool = TOOLS_BY_KEY.get(str(entry.get("key")))
        if tool is not None:
            out.append((tool, *describe_result(entry, is_installed(tool), tool)))
    return out
