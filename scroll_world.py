from __future__ import annotations

from pathlib import Path

import npx_versiones

REPO = "oso95/scroll-world"
REF = "71cc36d3bb150248ae36a2c552f9cbf88802a79c"
SKILL = "scroll-world"
SCRIPT = Path(__file__).resolve().parent / "fal_media.py"
DESTINO_SCRIPT = ".pcreative-studio/fal_media.py"

CATEGORIAS_WEB = {
    "Web · Frontend",
    "Web · Full-stack",
    "Web · Static",
    "Sitios y Landing",
    "E-commerce",
    "CMS · WordPress",
    "Docs · Static",
    "Temas · pcreative Commerce",
    "Sin definir",
}

_SEÑALES_WEB = (
    "package.json", "index.html", "theme.json", "style.css",
    "astro.config.mjs", "astro.config.ts", "next.config.js", "next.config.mjs", "next.config.ts",
    "vite.config.ts", "vite.config.js", "nuxt.config.ts", "svelte.config.js",
)
_SEÑALES_NO_WEB = ("pubspec.yaml", "Cargo.toml", "manifest.json")


def aplica(template_type: str | None = None, stack_category: str | None = None) -> tuple[bool, str]:
    if template_type and template_type.startswith("Videojuego"):
        return False, "es un videojuego, no una página con scroll"
    categoria = (stack_category or "Sin definir").strip()
    if categoria not in CATEGORIAS_WEB:
        return False, f"«{categoria}» no es una web"
    return True, "es una web"


def detectar_en_disco(root: Path) -> tuple[bool, str]:
    def hay(nombre: str) -> bool:
        try:
            return (root / nombre).exists() or any(root.glob(f"*/{nombre}"))
        except OSError:
            return False

    if any(hay(n) for n in _SEÑALES_NO_WEB) and not hay("index.html"):
        return False, "parece una app nativa o una extensión, no una web"
    if any(hay(n) for n in _SEÑALES_WEB):
        return True, "es una web"
    return False, "no encuentro señales de web en el proyecto"


def orden_instalar(agente_cli: str) -> str:
    return f"{npx_versiones.SKILLS_ADD} '{REPO}#{REF}' -s {SKILL} -a {agente_cli} -y"


def bloque_shell(agente_cli: str | None) -> list[str]:
    if not agente_cli:
        return ['echo "→ Saltando scroll-world: el CLI de skills no conoce este agente."']
    return [
        "",
        'echo "──── scroll-world (landings con vuelo de cámara por scroll) ────"',
        "mkdir -p .pcreative-studio",
        f'cp "{SCRIPT}" {DESTINO_SCRIPT} 2>/dev/null || echo "(no se pudo copiar fal_media.py)"',
        f'{orden_instalar(agente_cli)} || echo "(scroll-world no se pudo instalar — el proyecto sigue sin ella)"',
    ]


def bloque_contexto() -> str:
    return "\n".join([
        "## scroll-world — landing con vuelo de cámara por scroll (con fal.ai)",
        "",
        "Tienes instalada la skill `scroll-world` en `.claude/skills/`. Sirve para hacer la",
        "página en la que, al hacer scroll, una cámara pregrabada vuela de una escena a la",
        "siguiente sin cortes (la técnica de las páginas de producto de Apple). **Úsala solo",
        "cuando el usuario pida una landing inmersiva, un recorrido por escenas o mejorar el",
        "scroll de una portada.** No la saques por tu cuenta en páginas normales.",
        "",
        "**Servicio: fal.ai, NO Higgsfield, Monid ni Codex.** La skill está escrita para",
        "Higgsfield y Monid; en este equipo no hay cuentas ahí. Sigue el procedimiento de la",
        "skill entero (entrevista, regla de los empalmes, codificación, motor de scrub), pero",
        f"cada generación la haces con `python3 {DESTINO_SCRIPT}`:",
        "",
        "| La skill dice | Aquí usas |",
        "|---|---|",
        f"| `higgsfield generate create gpt_image_2 …` (escena fija) | `python3 {DESTINO_SCRIPT} imagen --prompt \"…\" --out still_x.png [--ref marca.png] --aspecto 3:2` |",
        f"| clip de inmersión `--start-image` | `python3 {DESTINO_SCRIPT} video --prompt \"…\" --inicio still_x.png --out dive_x.mp4 --duracion 8` |",
        f"| conector `--start-image A --end-image B` | `python3 {DESTINO_SCRIPT} video --prompt \"…\" --inicio last_a.png --fin first_b.png --out conn_1.mp4 --duracion 5` |",
        f"| Monid / saldo de créditos | `python3 {DESTINO_SCRIPT} presupuesto --escenas N [--movil]` y `… saldo` |",
        "",
        "- Modelo de vídeo por defecto: **Kling 3.0 Pro** (`--modelo kling`, 0,112 $/s sin audio).",
        "  `--modelo seedance` usa Seedance 2.0 (más caro, ~0,30 $/s). Los dos aceptan imagen",
        "  inicial y final, que es lo que hace que cada empalme sea idéntico fotograma a fotograma.",
        "- La regla de los empalmes de la skill NO cambia: los fotogramas frontera se sacan de",
        "  los vídeos ya renderizados con `ffmpeg`, nunca de las imágenes fijas.",
        "- **Antes de generar nada, enseña el presupuesto** (`presupuesto`) y espera un sí",
        "  explícito del usuario. Cada clip cuesta dinero real.",
        "- Si falta la clave, el script lo dice: el usuario la añade en Pcreative Studio →",
        "  Credenciales → fal.ai (llega al proyecto como `FAL_KEY`).",
        "- Lanza las generaciones en segundo plano y en paralelo, como hace la skill; cada",
        "  llamada espera en la cola de fal y descarga el resultado al terminar.",
    ])
