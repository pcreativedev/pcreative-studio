from __future__ import annotations

import npx_versiones

REPO = "GoogleChrome/modern-web-guidance"
REF = "64a6d708f5a43f2cd3fde5d4d7db3905ba1bdf65"
VERSION = "1.0.1"
SKILL = "modern-web-guidance"
CLI = f"npx --yes modern-web-guidance@{VERSION}"


def orden_instalar(agente_cli: str) -> str:
    return f"{npx_versiones.SKILLS_ADD} '{REPO}#{REF}' -s {SKILL} -a {agente_cli} -y"


def bloque_shell(agente_cli: str | None) -> list[str]:
    if not agente_cli:
        return ['echo "→ Saltando Modern Web Guidance: el CLI de skills no conoce este agente."']
    return [
        "",
        'echo "──── Modern Web Guidance (guía de la plataforma web de Chrome) ────"',
        f'{orden_instalar(agente_cli)} || echo "(Modern Web Guidance no se pudo instalar — el proyecto sigue sin ella)"',
    ]


def bloque_contexto() -> str:
    return "\n".join([
        "## Modern Web Guidance — la forma moderna de hacerlo en la web",
        "",
        "Tienes instalada la skill `modern-web-guidance` (de Google Chrome) en la carpeta de",
        "skills de tu agente. Es un buscador de buenas prácticas actuales de la plataforma web:",
        "qué función nativa de HTML, CSS o JavaScript resuelve hoy cada caso, con qué soporte",
        "en navegadores y qué alternativa usar si falta.",
        "",
        "- **Antes de escribir HTML, CSS o JavaScript de interfaz** (diálogos, popovers,",
        "  formularios, animaciones, transiciones entre vistas, layout, carga de imágenes…),",
        f"  busca la guía: `{CLI} search \"<lo que vas a hacer>\"` y después",
        f"  `{CLI} retrieve <id>` con el id que te devuelva. Sigue lo que diga antes que",
        "  una librería o un truco de hace años.",
        f"- **Para revisar código viejo**, lanza `{CLI} legacy-scan <carpeta>` y cambia los",
        "  patrones antiguos que señale cuando toques esos ficheros.",
        "- Si el proyecto no tiene interfaz web, no la necesitas: no la saques por tu cuenta.",
    ])
