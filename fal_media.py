import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

COLA = "https://queue.fal.run/"
SALDO = "https://api.fal.ai/v1/account/billing?expand=credits"

IMAGEN_TEXTO = "fal-ai/nano-banana-pro"
IMAGEN_EDICION = "fal-ai/nano-banana-pro/edit"
PRECIO_IMAGEN = 0.15

VIDEO = {
    "kling": {
        "id": "fal-ai/kling-video/v3/pro/image-to-video",
        "inicio": "start_image_url",
        "precio_segundo": 0.112,
        "duraciones": [str(n) for n in range(3, 16)],
    },
    "seedance": {
        "id": "bytedance/seedance-2.0/image-to-video",
        "inicio": "image_url",
        "precio_segundo": 0.3024,
        "duraciones": [str(n) for n in range(4, 16)],
    },
}


def clave():
    k = os.environ.get("FAL_KEY", "").strip()
    if k:
        return k
    ruta = Path.home() / ".config" / "pcreative-studio" / "keys.json"
    try:
        return (json.loads(ruta.read_text(encoding="utf-8")).get("fal") or "").strip()
    except (OSError, ValueError):
        return ""


def data_uri(ruta):
    tipo = mimetypes.guess_type(str(ruta))[0] or "image/png"
    return f"data:{tipo};base64," + base64.b64encode(Path(ruta).read_bytes()).decode()


HOSTS_FAL = ("fal.run", "fal.ai")


def es_de_fal(url):
    partes = urllib.parse.urlsplit(url)
    host = (partes.hostname or "").lower()
    if partes.scheme != "https" or not host:
        return False
    return any(host == h or host.endswith("." + h) for h in HOSTS_FAL)


class _SoloFal(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not es_de_fal(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirección fuera de fal.ai bloqueada", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_ABRIR = urllib.request.build_opener(_SoloFal)


def peticion(url, datos=None, timeout=600):
    if not es_de_fal(url):
        sys.exit(f"ERROR: la URL no es de fal.ai ({url[:200]}); no se envía la clave a otro servidor.")
    k = clave()
    if not k:
        sys.exit("Falta la clave de fal.ai: añádela en Pcreative Studio → Credenciales → fal.ai (o exporta FAL_KEY).")
    cuerpo = json.dumps(datos).encode() if datos is not None else None
    req = urllib.request.Request(
        url,
        data=cuerpo,
        headers={"Content-Type": "application/json", "Authorization": "Key " + k},
        method="POST" if datos is not None else "GET",
    )
    try:
        with _ABRIR.open(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detalle": (e.read() or b"").decode(errors="replace")[:1500]}
    except urllib.error.URLError as e:
        return {"error": "red", "detalle": str(e.reason)}


def ejecutar(modelo, datos):
    r = peticion(COLA + modelo, datos)
    if "request_id" not in r:
        sys.exit("ERROR " + json.dumps(r, ensure_ascii=False)[:1500])
    while True:
        e = peticion(r["status_url"])
        estado = e.get("status")
        if estado == "COMPLETED":
            break
        if "error" in e or estado not in ("IN_QUEUE", "IN_PROGRESS"):
            sys.exit("ERROR " + json.dumps(e, ensure_ascii=False)[:1500])
        time.sleep(4)
    return peticion(r["response_url"])


def bajar(url, destino):
    Path(destino).parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(url, destino)
    print("ok", destino)


def cmd_imagen(a):
    datos = {
        "prompt": a.prompt,
        "num_images": 1,
        "aspect_ratio": a.aspecto,
        "resolution": a.resolucion,
        "output_format": "png",
    }
    modelo = IMAGEN_TEXTO
    if a.ref:
        datos["image_urls"] = [data_uri(r) for r in a.ref]
        modelo = IMAGEN_EDICION
    res = ejecutar(modelo, datos)
    imgs = res.get("images") or []
    if not imgs:
        sys.exit("ERROR " + json.dumps(res, ensure_ascii=False)[:1500])
    bajar(imgs[0]["url"], a.out)


def cmd_video(a):
    m = VIDEO[a.modelo]
    if a.duracion not in m["duraciones"]:
        sys.exit(f"{a.modelo} acepta duraciones de {m['duraciones'][0]} a {m['duraciones'][-1]} s")
    datos = {"prompt": a.prompt, m["inicio"]: data_uri(a.inicio), "duration": a.duracion, "generate_audio": False}
    if a.fin:
        datos["end_image_url"] = data_uri(a.fin)
    if a.modelo == "seedance":
        datos["resolution"] = a.resolucion
        datos["aspect_ratio"] = a.aspecto
    else:
        datos["negative_prompt"] = "cut, scene change, text, watermark, blur, distortion"
    res = ejecutar(m["id"], datos)
    video = (res.get("video") or {}).get("url")
    if not video:
        sys.exit("ERROR " + json.dumps(res, ensure_ascii=False)[:1500])
    bajar(video, a.out)


def cmd_presupuesto(a):
    m = VIDEO[a.modelo]
    cadenas = 2 if a.movil else 1
    escenas = a.escenas * cadenas
    conectores = max(0, a.escenas - 1) * cadenas
    segundos = escenas * a.inmersion + conectores * a.conector
    imagenes = escenas * PRECIO_IMAGEN
    video = segundos * m["precio_segundo"]
    print(f"Modelo de vídeo: {a.modelo} ({m['id']}), {m['precio_segundo']} $/s sin audio")
    print(f"Escenas: {a.escenas}{' + versión móvil' if a.movil else ''}")
    print(f"Imágenes: {escenas} × {PRECIO_IMAGEN} $ = {imagenes:.2f} $")
    print(f"Clips: {escenas} de inmersión ({a.inmersion} s) + {conectores} conectores ({a.conector} s) = {segundos} s → {video:.2f} $")
    print(f"TOTAL ESTIMADO: {imagenes + video:.2f} $  (sin contar repeticiones)")


def cmd_saldo(_a):
    r = peticion(SALDO, timeout=30)
    if "error" in r:
        print("No se puede leer el saldo con esta clave (hace falta una clave de administración):", r.get("detalle", "")[:200])
        return
    print(json.dumps(r.get("credits", r), ensure_ascii=False, indent=1)[:800])


def main():
    ap = argparse.ArgumentParser(prog="fal_media", description="Imágenes y vídeo con fal.ai para scroll-world")
    sub = ap.add_subparsers(dest="orden", required=True)

    i = sub.add_parser("imagen", help="una escena fija (Nano Banana Pro)")
    i.add_argument("--prompt", required=True)
    i.add_argument("--out", required=True)
    i.add_argument("--ref", action="append", default=[], help="imagen de referencia (se puede repetir)")
    i.add_argument("--aspecto", default="3:2")
    i.add_argument("--resolucion", default="2K")
    i.set_defaults(f=cmd_imagen)

    v = sub.add_parser("video", help="un clip desde una imagen inicial y, si se da, una final")
    v.add_argument("--prompt", required=True)
    v.add_argument("--inicio", required=True)
    v.add_argument("--fin")
    v.add_argument("--out", required=True)
    v.add_argument("--modelo", choices=sorted(VIDEO), default="kling")
    v.add_argument("--duracion", default="5")
    v.add_argument("--aspecto", default="16:9")
    v.add_argument("--resolucion", default="720p")
    v.set_defaults(f=cmd_video)

    p = sub.add_parser("presupuesto", help="coste estimado antes de generar")
    p.add_argument("--escenas", type=int, required=True)
    p.add_argument("--modelo", choices=sorted(VIDEO), default="kling")
    p.add_argument("--inmersion", type=int, default=8)
    p.add_argument("--conector", type=int, default=5)
    p.add_argument("--movil", action="store_true")
    p.set_defaults(f=cmd_presupuesto)

    s = sub.add_parser("saldo", help="crédito que queda en fal")
    s.set_defaults(f=cmd_saldo)

    a = ap.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
