"""Utilitários compartilhados de E/S atômica, idioma e métricas de texto."""

import json
import os
import re
import unicodedata
from pathlib import Path

from ses_proc.config import EN_STOPWORDS, PT_STOPWORDS

WORD_ALPHA_RE = re.compile(r"[A-Za-zÀ-ÿ]+")
GLUED_COL_RE = re.compile(r"[a-zà-ÿ]{4,}[A-ZÀ-Ý][a-zà-ÿ]{3,}")
ALPHA_ONLY_RE = re.compile(r"[A-Za-zÀ-ÿ]")
DIGIT_ONLY_RE = re.compile(r"\d")


def write_json_atomic(path: Path, data: object) -> None:
    """Grava arquivo JSON de forma atômica."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def normalize_nfc_lines(text: str) -> str:
    """Normaliza Unicode NFC e remove hifens suaves mantendo quebras de linha limpas."""
    text = unicodedata.normalize("NFC", text or "").replace("\xad", "")
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    return "\n".join(lines).strip()


def language_scores(text: str) -> tuple[int, int, int]:
    """Retorna (total_palavras_alfa, stopwords_pt, stopwords_en) em amostra até 4000 chars."""
    words = [w.lower() for w in WORD_ALPHA_RE.findall((text or "")[:4000])]
    pt = sum(1 for w in words if w in PT_STOPWORDS)
    en = sum(1 for w in words if w in EN_STOPWORDS)
    return len(words), pt, en


def is_non_portuguese(text: str) -> bool:
    """Detecta texto predominantemente em língua estrangeira (ex.: manuais OMS em inglês)."""
    total_w, pt, en = language_scores(text)
    if total_w < 25:
        return False
    return en >= 6 and en > pt * 1.5 and pt < 4


def char_ratios(text: str) -> tuple[int, int, float, float]:
    """Retorna (n_chars, n_alpha, alpha_ratio, digit_ratio)."""
    n = len(text)
    if n == 0:
        return 0, 0, 0.0, 0.0
    n_alpha = len(ALPHA_ONLY_RE.findall(text))
    n_digit = len(DIGIT_ONLY_RE.findall(text))
    return n, n_alpha, n_alpha / n, n_digit / n


def count_glued_columns(text: str) -> int:
    """Conta palavras coladas típicas de intercalação horizontal de duas colunas."""
    return len(GLUED_COL_RE.findall((text or "")[:6000]))

