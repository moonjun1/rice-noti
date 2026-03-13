"""
Gemini Vision API integration for cafeteria menu nutrition analysis.

Sends the menu photo + caption to Gemini and returns per-dish nutrition estimates.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

import httpx
from google import genai
from google.genai import types

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-2.5-flash"
IMAGE_DOWNLOAD_TIMEOUT = 15  # seconds

NUTRITION_PROMPT = """You are a Korean cafeteria nutrition expert.

Analyze the cafeteria menu photo and the menu text below.

Menu text (caption):
{caption}

For EACH distinct dish in the photo or menu text, estimate:
- calories (kcal, integer)
- protein_g (grams, one decimal)
- carbs_g (grams, one decimal)
- fat_g (grams, one decimal)

Rules:
- Use Korean dish names (한국어)
- Base portions on typical Korean cafeteria serving sizes
- Include side dishes (반찬) if clearly visible
- Respond ONLY with valid JSON, no explanation

JSON format:
[
  {{"dish": "메뉴 이름", "calories": 500, "protein_g": 20.0, "carbs_g": 60.0, "fat_g": 15.0}},
  ...
]"""


@dataclass
class DishNutrition:
    dish: str
    calories: int
    protein_g: float
    carbs_g: float
    fat_g: float


def analyze_menu_nutrition(
    image_url: str,
    caption: str,
    api_key: str,
) -> list[DishNutrition]:
    """
    Analyze a cafeteria menu photo + caption with Gemini Vision.

    Returns a list of DishNutrition items, one per identified dish.
    Returns an empty list if analysis fails (caller should handle gracefully).
    """
    client = genai.Client(api_key=api_key)

    # Download the image so Gemini can receive raw bytes
    try:
        image_bytes = _download_image(image_url)
    except Exception as exc:
        logger.error("Failed to download menu image for Gemini: %s", exc)
        return []

    prompt = NUTRITION_PROMPT.format(caption=caption or "(캡션 없음)")

    try:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                prompt,
            ],
        )
    except Exception as exc:
        logger.error("Gemini API call failed: %s", exc)
        return []

    return _parse_nutrition_response(response.text)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _download_image(url: str) -> bytes:
    resp = httpx.get(url, timeout=IMAGE_DOWNLOAD_TIMEOUT, follow_redirects=True)
    resp.raise_for_status()
    return resp.content


def _parse_nutrition_response(text: str) -> list[DishNutrition]:
    """Extract and parse the JSON array from Gemini's response text."""
    # Strip markdown code fences if present
    clean = re.sub(r"```(?:json)?", "", text).strip().strip("`").strip()

    # Find the first '[' to the last ']' — tolerate surrounding prose
    start = clean.find("[")
    end = clean.rfind("]")
    if start == -1 or end == -1:
        logger.warning("No JSON array found in Gemini response: %r", text[:300])
        return []

    json_str = clean[start : end + 1]

    try:
        data = json.loads(json_str)
    except json.JSONDecodeError as exc:
        logger.warning("Could not parse Gemini JSON: %s — raw: %r", exc, json_str[:300])
        return []

    dishes: list[DishNutrition] = []
    for item in data:
        try:
            dishes.append(
                DishNutrition(
                    dish=str(item["dish"]),
                    calories=int(item["calories"]),
                    protein_g=float(item["protein_g"]),
                    carbs_g=float(item["carbs_g"]),
                    fat_g=float(item["fat_g"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.debug("Skipping malformed dish entry %r: %s", item, exc)

    return dishes
