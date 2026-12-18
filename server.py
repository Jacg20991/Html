import json
import mimetypes
import os
import time
import uuid
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlparse
from urllib.request import Request, urlopen

# Importación del cliente oficial de Supabase
from supabase import create_client, Client

ROOT = Path(__file__).resolve().parent

ALLOWED_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
ALLOWED_VIDEO_EXTENSIONS = {".mp4", ".webm", ".ogg", ".mov", ".avi"}
MAX_PUBLISHER_LENGTH = 60
UPLOAD_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".mov": "video/quicktime",
    ".ogg": "video/ogg",
    ".avi": "video/x-msvideo",
}
OWNER_DELETE_KEY = os.getenv("OWNER_DELETE_KEY", "INDIE_CREATE_OWNER_2026")
GAME_COVER_CACHE = {}

# ==============================================================================
# CONFIGURACIÓN DE SUPABASE
# ==============================================================================
SUPABASE_URL = os.getenv("SUPABASE_URL", "https://clsnkvvwcjoyxwzodoxr.supabase.co")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "sb_publishable_tlunp4Iouiftr97Xw-ZKxQ_tfY-JC7q")

# Inicialización del cliente de Supabase
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
# ==============================================================================

DEFAULT_SETTINGS = {
    "deleteEnabled": True,
    "hero": {
        "eyebrow": "Lo ma duro pa",
        "description": "Wow Minecraft y el Dont!!!",
    },
}


def is_authorized_delete(key_value: str) -> bool:
    return (key_value or "") == OWNER_DELETE_KEY


def load_settings():
    try:
        response = supabase.table("settings").select("*").eq("id", "global").execute()
        if response.data:
            data = response.data[0].get("config", {})
            merged = dict(DEFAULT_SETTINGS)
            if isinstance(data, dict):
                if "deleteEnabled" in data:
                    merged["deleteEnabled"] = bool(data["deleteEnabled"])
            merged["hero"] = {
                **DEFAULT_SETTINGS["hero"],
                **{
                    key: value
                    for key, value in (
                        data.get("hero", {}).items()
                        if isinstance(data.get("hero"), dict)
                        else []
                    )
                    if key in DEFAULT_SETTINGS["hero"] and isinstance(value, str)
                },
            }
            return merged
        else:
            save_settings(DEFAULT_SETTINGS)
            return dict(DEFAULT_SETTINGS)
    except Exception as e:
        print("Error al cargar settings desde Supabase:", e)
        raise RuntimeError("No se pudo cargar la configuración desde Supabase") from e


def save_settings(payload):
    settings = dict(DEFAULT_SETTINGS)
    if isinstance(payload, dict):
        if "deleteEnabled" in payload:
            settings["deleteEnabled"] = bool(payload["deleteEnabled"])
    hero_payload = payload.get("hero") if isinstance(payload, dict) else None
    hero = dict(DEFAULT_SETTINGS["hero"])
    if isinstance(hero_payload, dict):
        for key in hero:
            value = hero_payload.get(key)
            if isinstance(value, str):
                hero[key] = value[:100 if key == "eyebrow" else 500]
    settings["hero"] = hero
    settings["deleteEnabled"] = bool(settings.get("deleteEnabled", True))
    try:
        supabase.table("settings").upsert({"id": "global", "config": settings}).execute()
    except Exception as e:
        print("Error al guardar settings en Supabase:", e)
        raise RuntimeError("No se pudo guardar la configuración en Supabase") from e
    return settings


def parse_multipart_form(raw_body: bytes, content_type: str):
    if "multipart/form-data" not in content_type.lower():
        return {}

    parts = content_type.split(";")
    boundary = None
    for part in parts[1:]:
        key, _, value = part.partition("=")
        if key.strip().lower() == "boundary":
            boundary = value.strip().strip('"')
            break

    if not boundary:
        return {}

    boundary_bytes = ("--" + boundary).encode("utf-8")
    form_data = {}
    files = {}

    chunks = raw_body.split(boundary_bytes)
    for chunk in chunks:
        if not chunk or chunk in (b"--\r\n", b"--\n", b"--"):
            continue

        block = chunk.strip(b"\r\n")
        if not block:
            continue

        if b"\r\n\r\n" in block:
            header_bytes, body = block.split(b"\r\n\r\n", 1)
        elif b"\n\n" in block:
            header_bytes, body = block.split(b"\n\n", 1)
        else:
            continue

        header_text = header_bytes.decode("utf-8", errors="replace")
        headers = {}
        for line in header_text.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                headers[key.strip().lower()] = value.strip()

        content_disposition = headers.get("content-disposition", "")
        name = ""
        filename = ""
        for item in content_disposition.split(";"):
            item = item.strip()
            if item.lower().startswith("name="):
                name = item.split("=", 1)[1].strip('"')
            elif item.lower().startswith("filename="):
                filename = item.split("=", 1)[1].strip('"')

        if not name:
            continue

        value = body
        if body.endswith(b"\r\n"):
            value = body[:-2]
        elif body.endswith(b"\n"):
            value = body[:-1]

        if filename:
            files[name] = {
                "filename": filename,
                "content": value,
            }
        else:
            form_data[name] = value.decode("utf-8", errors="replace")

    result = dict(form_data)
    for name, meta in files.items():
        result[name] = meta["content"]
        result[f"{name}_filename"] = meta["filename"]
    return result


def upload_to_supabase_storage(file_bytes: bytes, filename: str, content_type: str) -> str:
    """Sube un archivo al bucket 'Media' de Supabase Storage y retorna su URL pública."""
    ext = Path(filename).suffix.lower()
    unique_filename = f"{uuid.uuid4().hex}{ext}"
    path_in_bucket = f"uploads/{unique_filename}"
    
    # Subida del archivo binario al bucket 'Media'
    supabase.storage.from_("Media").upload(
        path=path_in_bucket,
        file=file_bytes,
        file_options={"content-type": content_type}
    )
    
    # Retornar la URL pública directa desde 'Media'
    public_url = supabase.storage.from_("Media").get_public_url(path_in_bucket)
    return public_url


def get_publication_error_message(error: Exception, operation: str) -> str:
    error_text = " ".join(
        [
            str(error),
            str(getattr(error, "message", "") or ""),
            str(getattr(error, "details", "") or ""),
        ]
    ).lower()
    error_code = str(getattr(error, "code", "") or "").lower()

    if "publisher" in error_text and (
        "column" in error_text
        or "schema cache" in error_text
        or error_code in {"pgrst204", "42703"}
    ):
        return (
            "Falta la columna publisher en la tabla publicaciones de Supabase. "
            "Ejecuta: ALTER TABLE publicaciones ADD COLUMN IF NOT EXISTS "
            "publisher text;"
        )

    if (
        "row-level security" in error_text
        or "permission denied" in error_text
        or error_code == "42501"
    ):
        if operation.startswith("subir"):
            return (
                "Supabase Storage bloqueó la carga por sus políticas de acceso "
                "(RLS). Revisa la política INSERT del bucket Media."
            )
        return (
            "Supabase bloqueó la operación por sus políticas de acceso (RLS). "
            "Revisa las políticas de la tabla publicaciones."
        )

    if "bucket" in error_text or "storage" in error_text:
        return (
            f"No se pudo {operation} en Supabase Storage. "
            "Comprueba que exista el bucket Media y que permita subir archivos."
        )

    return (
        f"Supabase no pudo {operation}. Revisa los registros del servidor "
        "para ver el error detallado."
    )


def load_publications():
    try:
        response = supabase.table("publicaciones").select("*").order("createdAt", desc=True).execute()
        return response.data or []
    except Exception as e:
        print("Error al cargar publicaciones:", e)
        return []


def save_publication(payload):
    publication = dict(payload or {})
    publication_id = publication.get("id") or f"pub-{uuid.uuid4().hex}"
    publication["id"] = publication_id
    
    timestamp = publication.get("createdAt") or int(time.time() * 1000)
    publication["createdAt"] = timestamp
    publication["likes"] = int(publication.get("likes", 0) or 0)
    publication["dislikes"] = int(publication.get("dislikes", 0) or 0)
    
    if "votes" not in publication or not isinstance(publication["votes"], dict):
        publication["votes"] = {}

    try:
        supabase.table("publicaciones").upsert(publication).execute()
    except Exception as e:
        print("Error al guardar publicación:", e)
        raise RuntimeError("No se pudo guardar la publicación en Supabase") from e

    return publication_id


def vote_publication(publication_id, reaction, user_id=None):
    try:
        response = supabase.table("publicaciones").select("*").eq("id", publication_id).execute()
        if not response.data:
            return None
        publication = response.data[0]
    except Exception as e:
        print("Error buscando publicación para votar:", e)
        return None

    reaction = (reaction or "").strip().lower()
    if reaction not in {"like", "dislike"}:
        return None

    user_key = str(user_id or "anonymous").strip() or "anonymous"

    publication["likes"] = int(publication.get("likes", 0) or 0)
    publication["dislikes"] = int(publication.get("dislikes", 0) or 0)
    votes = publication.get("votes") or {}

    current_vote = votes.get(user_key)
    if current_vote == reaction:
        if current_vote == "like":
            publication["likes"] = max(0, publication["likes"] - 1)
        elif current_vote == "dislike":
            publication["dislikes"] = max(0, publication["dislikes"] - 1)
        votes.pop(user_key, None)
        publication["votes"] = votes
        save_publication(publication)
        return publication

    if current_vote == "like":
        publication["likes"] -= 1
    elif current_vote == "dislike":
        publication["dislikes"] -= 1

    if reaction == "like":
        publication["likes"] += 1
    else:
        publication["dislikes"] += 1

    votes[user_key] = reaction
    publication["votes"] = votes
    save_publication(publication)
    return publication


def extract_storage_path(file_url: str) -> str:
    """Extrae la ruta relativa dentro del bucket Media a partir de la URL pública."""
    if not file_url:
        return None
    # Maneja la URL pública del bucket Media independientemente de mayúsculas/minúsculas
    parts = file_url.split("/storage/v1/object/public/")
    if len(parts) > 1:
        sub_path = parts[1]
        if sub_path.lower().startswith("media/"):
            return sub_path[6:]  # Remueve 'Media/' o 'media/'
    return None


def delete_publication(publication_id):
    try:
        # 1. Consultar la publicación para obtener las URLs de sus archivos
        response = supabase.table("publicaciones").select("*").eq("id", publication_id).execute()
        if response.data:
            pub = response.data[0]
            files_to_remove = []

            if pub.get("image"):
                img_path = extract_storage_path(pub["image"])
                if img_path:
                    files_to_remove.append(img_path)

            if pub.get("video"):
                vid_path = extract_storage_path(pub["video"])
                if vid_path:
                    files_to_remove.append(vid_path)

            # 2. Eliminar archivos físicos del bucket 'Media'
            if files_to_remove:
                try:
                    supabase.storage.from_("Media").remove(files_to_remove)
                    print(f"Archivos eliminados del bucket Media: {files_to_remove}")
                except Exception as storage_err:
                    print(f"Error al eliminar archivos de Storage: {storage_err}")

        # 3. Eliminar la fila en la tabla de base de datos
        supabase.table("publicaciones").delete().eq("id", publication_id).execute()
        return True
    except Exception as e:
        print("Error eliminando publicación:", e)
        return False


def find_game_cover(game_name: str):
    normalized_name = (game_name or "").strip()
    if not normalized_name or len(normalized_name) > 100:
        return None

    cache_key = normalized_name.casefold()
    cached = GAME_COVER_CACHE.get(cache_key)
    if cached and time.time() < cached["expires"]:
        return cached["value"]

    try:
        url = (
            "https://store.steampowered.com/api/storesearch/"
            f"?term={quote_plus(normalized_name)}&l=english&cc=us"
        )
        request = Request(url, headers={"User-Agent": "IndieCreate/1.0"})
        with urlopen(request, timeout=8) as response:
            payload = json.loads(response.read().decode("utf-8"))

        items = payload.get("items", []) if isinstance(payload, dict) else []
        exact = next(
            (
                item for item in items
                if str(item.get("name", "")).casefold() == cache_key
            ),
            None,
        )
        item = exact or (items[0] if items and items[0].get("type") == "app" else None)
        app_id = item.get("id") if item else None
        value = (
            {
                "coverUrl": (
                    "https://shared.fastly.steamstatic.com/store_item_assets/"
                    f"steam/apps/{app_id}/header.jpg"
                ),
                "gameUrl": f"https://store.steampowered.com/app/{app_id}/",
            }
            if app_id
            else None
        )
        GAME_COVER_CACHE[cache_key] = {
            "expires": time.time() + 3600,
            "value": value,
        }
        return value
    except Exception as e:
        print("Error buscando portada del juego:", e)
        return None


class PublicationHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path == "/api/game-cover":
            query = parse_qs(parsed.query)
            game_name = (query.get("name") or [""])[0].strip()
            if not game_name or len(game_name) > 100:
                self.send_json({"coverUrl": None, "gameUrl": None})
                return
            self.send_json(find_game_cover(game_name) or {
                "coverUrl": None,
                "gameUrl": None,
            })
            return

        if parsed.path == "/api/publicaciones":
            self.send_json(load_publications())
            return

        if parsed.path == "/api/config":
            try:
                self.send_json(load_settings())
            except Exception as e:
                print("Error al responder /api/config:", e)
                self.send_error(503, "Configuración temporalmente no disponible")
            return

        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/config":
            key_value = self.headers.get("X-Admin-Key", "") or dict(parse_qs(parsed.query)).get("key", [""])[0]
            if not is_authorized_delete(key_value):
                self.send_error(403, "No autorizado")
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length)
            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                payload = {}
            try:
                settings = save_settings(payload)
            except Exception as e:
                print("Error al guardar /api/config:", e)
                self.send_error(503, "No se pudo guardar la configuración")
                return
            self.send_json(settings, status=200)
            return

        if parsed.path != "/api/publicaciones":
            self.send_error(404, "Ruta no encontrada")
            return

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type.lower():
            self.send_error(400, "Se espera multipart/form-data")
            return

        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        form = parse_multipart_form(body, content_type)

        publisher = (form.get("publisher") or "").strip()
        title = (form.get("title") or "").strip()
        description = (form.get("description") or "").strip()
        image_url = (form.get("imageUrl") or "").strip()
        video_url = (form.get("videoUrl") or "").strip()
        image_file_data = form.get("image")
        video_file_data = form.get("video")

        has_image_content = bool(image_url) or (isinstance(image_file_data, (bytes, bytearray)) and bool(image_file_data))
        has_description_content = bool(description)
        has_video_content = bool(video_url) or (isinstance(video_file_data, (bytes, bytearray)) and bool(video_file_data))

        if len(publisher) > MAX_PUBLISHER_LENGTH:
            self.send_error(
                400,
                f"El nombre del publicador no puede superar {MAX_PUBLISHER_LENGTH} caracteres",
            )
            return

        if not title:
            self.send_error(400, "El título es obligatorio")
            return

        if not (has_description_content or has_image_content or has_video_content):
            self.send_error(400, "La publicación debe incluir una descripción, una imagen o un video")
            return

        image_value = image_url
        if isinstance(image_file_data, (bytes, bytearray)) and image_file_data:
            filename = form.get("image_filename") or "image.png"
            extension = Path(filename).suffix.lower()
            if extension not in ALLOWED_IMAGE_EXTENSIONS:
                self.send_error(400, "El archivo debe ser una imagen válida: PNG, JPG, JPEG, WEBP o GIF")
                return

            c_type = UPLOAD_CONTENT_TYPES.get(
                extension,
                mimetypes.guess_type(filename)[0] or "application/octet-stream",
            )
            try:
                image_value = upload_to_supabase_storage(
                    image_file_data,
                    filename,
                    c_type,
                )
            except Exception as e:
                print("Error al subir imagen a Supabase Storage:", e)
                self.send_json(
                    {"error": get_publication_error_message(e, "subir la imagen")},
                    status=503,
                )
                return

        video_value = video_url
        if isinstance(video_file_data, (bytes, bytearray)) and video_file_data:
            filename = form.get("video_filename") or "video.mp4"
            extension = Path(filename).suffix.lower()
            if extension not in ALLOWED_VIDEO_EXTENSIONS:
                self.send_error(400, "El archivo debe ser un video válido: MP4, WEBM, OGG, MOV o AVI")
                return

            c_type = UPLOAD_CONTENT_TYPES.get(
                extension,
                mimetypes.guess_type(filename)[0] or "application/octet-stream",
            )
            try:
                video_value = upload_to_supabase_storage(
                    video_file_data,
                    filename,
                    c_type,
                )
            except Exception as e:
                print("Error al subir video a Supabase Storage:", e)
                self.send_json(
                    {"error": get_publication_error_message(e, "subir el video")},
                    status=503,
                )
                return

        publication_id = f"pub-{uuid.uuid4().hex}"
        publication = {
            "id": publication_id,
            "publisher": publisher,
            "title": title,
            "description": description,
            "image": image_value or None,
            "video": video_value or None,
            "createdAt": int(time.time() * 1000),
            "likes": 0,
            "dislikes": 0,
            "votes": {}
        }
        try:
            save_publication(publication)
        except RuntimeError as e:
            cause = e.__cause__ or e
            print("Error al persistir la nueva publicación:", cause)
            self.send_json(
                {"error": get_publication_error_message(cause, "guardar la publicación")},
                status=503,
            )
            return
        self.send_json(publication, status=201)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/publicaciones/"):
            publication_id = parsed.path.rsplit("/", 1)[-1]
            key_value = self.headers.get("X-Delete-Key", "") or dict(parse_qs(parsed.query)).get("key", [""])[0]
            if key_value and is_authorized_delete(key_value):
                if delete_publication(publication_id):
                    self.send_json({"ok": True, "id": publication_id})
                else:
                    self.send_error(404, "Publicación no encontrada")
                return

            reaction = dict(parse_qs(parsed.query)).get("reaction", [""])[0]
            user_id = dict(parse_qs(parsed.query)).get("userId", [""])[0]
            try:
                updated = vote_publication(publication_id, reaction, user_id)
            except RuntimeError as e:
                print("Error al persistir el voto:", e)
                self.send_error(503, "No se pudo guardar la reacción")
                return
            if updated is None:
                self.send_error(400, "Reacción inválida")
                return
            self.send_json(updated)
            return

        self.send_error(404, "Ruta no encontrada")

    def send_json(self, payload, status=200):
        try:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    server = ThreadingHTTPServer(("0.0.0.0", port), PublicationHandler)
    print(f"Servidor activo en el puerto {port}")
    server.serve_forever()