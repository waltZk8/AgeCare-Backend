"""Generate grounded editorial suggestions without sending application or user data."""
import json
import logging
from typing import get_args

import httpx

from app.core.config import Settings
from app.features.news import Category, canonical_source_url

logger = logging.getLogger(__name__)
FIELDS = ("title", "summary", "source_name", "source_url", "published_at", "category")
_PROPERTIES = {field: {"type": "string"} for field in FIELDS}
_PROPERTIES["category"]["enum"] = list(get_args(Category))
_PROPERTIES["published_at"]["format"] = "date-time"
_SCHEMA = {"type": "array", "items": {
    "type": "object", "properties": _PROPERTIES, "required": list(FIELDS),
    "additionalProperties": False,
}}


async def suggestions(settings: Settings, count: int, transport=None) -> tuple[list, set[str]]:
    prompt = (
        f"Busca con Google Search hasta {count} noticias recientes y verificables del mundo. "
        "Elige solo buenas noticias que puedan alegrar a una persona mayor o emocionarla "
        "de forma positiva. Busca historias esperanzadoras sobre ciencia, naturaleza y animales, "
        "cultura y arte, comunidad y solidaridad, innovación útil, salud y bienestar cotidiano, "
        "logros y celebraciones. Escribe en español con un tono cálido y sencillo para personas "
        "mayores, con título de hasta 160 caracteres y resumen de hasta 300. "
        "Excluye guerras y conflictos, violencia, crímenes, muertes y fallecimientos, accidentes "
        "y tragedias, desastres, terrorismo, política y elecciones, polémicas, economía alarmista, "
        "enfermedades y epidemias. Descarta también publicidad, alarmismo, curas milagrosas y "
        "consejos médicos. Omite toda noticia que mezcle una buena nueva con un hecho trágico, "
        "como un rescate tras un accidente, aunque el desenlace sea feliz. Ante la duda, omite "
        "la noticia y devuelve menos resultados, incluso una lista vacía si es necesario. "
        "Copia en source_url la URI exacta de la fuente de búsqueda. Indica la fecha de "
        "publicación con zona horaria. Omite artículos sin fecha o fuente comprobable."
    )
    try:
        async with httpx.AsyncClient(
            base_url="https://generativelanguage.googleapis.com", timeout=httpx.Timeout(20, connect=4),
            trust_env=False, follow_redirects=False, transport=transport,
        ) as client:
            response = await client.post(
                f"/v1beta/models/{settings.gemini_model}:generateContent",
                headers={"x-goog-api-key": settings.gemini_api_key.get_secret_value()},
                json={"contents": [{"parts": [{"text": prompt}]}], "tools": [{"google_search": {}}],
                      "generationConfig": {"responseMimeType": "application/json",
                                           "responseJsonSchema": _SCHEMA}},
            )
            response.raise_for_status()
        candidate = response.json()["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise ValueError
        parts = candidate["content"]["parts"]
        items = json.loads("".join(part["text"] for part in parts if not part.get("thought")))
        if not isinstance(items, list):
            raise ValueError
        sources = set()
        for chunk in candidate.get("groundingMetadata", {}).get("groundingChunks", []):
            try:
                uri = chunk["web"]["uri"]
                if isinstance(uri, str):
                    sources.add(canonical_source_url(uri))
            except (KeyError, TypeError, ValueError):
                continue
        return items[:count], sources
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError, AttributeError, RecursionError):
        logger.warning("Respuesta de Gemini no disponible para la ingesta de noticias")
        return [], set()
