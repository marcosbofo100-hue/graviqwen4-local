"""Tests unitarios del gestor de modelos (model_manager.py).

Cubren la lógica pura de descubrimiento: extracción de cuantizaciones GGUF,
regex de shards multi-parte, detección de packs Basalt y la forma del
catálogo curado de Hugging Face.
"""

from __future__ import annotations

from app.model_manager import (
    BASALT_QUANT_RE,
    CURATED_HF_CATALOG,
    QUANT_RE,
    SHARD_RE,
    _extract_quant,
)


# ---------------------------------------------------------------------------
# _extract_quant / QUANT_RE
# ---------------------------------------------------------------------------

def test_extract_quant_common_formats():
    assert _extract_quant("Qwen3-14B-Q4_K_M.gguf") == "Q4_K_M"
    assert _extract_quant("modelo-UD-Q4_K_XL.gguf") == "UD-Q4_K_XL"
    assert _extract_quant("pesado-F16.gguf") == "F16"


def test_extract_quant_fallback_gguf():
    assert _extract_quant("sin-cuantizacion.gguf") == "GGUF"


def test_quant_re_matches_iq_formats():
    assert QUANT_RE.search("IQ3_XXS") is not None
    assert QUANT_RE.search("BF16") is not None


# ---------------------------------------------------------------------------
# SHARD_RE
# ---------------------------------------------------------------------------

def test_shard_re_parses_multi_part():
    m = SHARD_RE.match("modelo-00001-of-00004.gguf")
    assert m is not None
    assert m.group("stem") == "modelo"
    assert m.group("idx") == "00001"
    assert m.group("total") == "00004"


def test_shard_re_rejects_single_file():
    assert SHARD_RE.match("modelo-Q4_K_M.gguf") is None


# ---------------------------------------------------------------------------
# BASALT_QUANT_RE
# ---------------------------------------------------------------------------

def test_basalt_quant_re_detects_packs():
    assert BASALT_QUANT_RE.search("NVFP4") is not None
    assert BASALT_QUANT_RE.search("MXFP8") is not None
    assert BASALT_QUANT_RE.search("STQ-3.5bpw") is not None
    assert BASALT_QUANT_RE.search("EXL3") is not None
    assert BASALT_QUANT_RE.search("FP8") is not None


def test_basalt_quant_re_ignores_generic():
    assert BASALT_QUANT_RE.search("Q4_K_M") is None


# ---------------------------------------------------------------------------
# Catálogo curado
# ---------------------------------------------------------------------------

def test_curated_catalog_shape():
    assert len(CURATED_HF_CATALOG) >= 3
    for entry in CURATED_HF_CATALOG:
        assert set(entry.keys()) >= {"repo", "name", "description"}
        assert "/" in entry["repo"]  # formato owner/repo de HF

