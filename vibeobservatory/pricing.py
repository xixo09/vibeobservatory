"""Estimated cost at API list prices, from the model rates T3 already downloaded (LiteLLM format).

`<t3 userdata>/usage-model-rates.json` = {"fetchedAtMs": ..., "document": {"<model key>": {...per-token costs}}}.
It is ~4 MB, so it is parsed once per mtime. Without the file there is no cost at all (never a made-up one).

Rules:
- the rate of a model is its exact key, then the first-party `<provider>/<model>` key, then the same without a
  reasoning-effort suffix (`-high`, `-low`…); resellers (Azure, Bedrock, OpenRouter…) are never used;
- a model without a rate is "unpriced" (None), never 0;
- cache reads and cache writes use their own rates; a cache write without its own rate falls back to the input
  rate; cache writes use the base (5-minute) rate, since the cache duration is not recorded;
- "above N k tokens" tiers apply to responses whose prompt (context_tokens) is above the threshold;
- output tokens already include reasoning tokens (how the ingesters store them), so reasoning is not added.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import paths

RATES_FILE = "usage-model-rates.json"
FIRST_PARTY = {"claude": ("anthropic",), "codex": ("openai",), "gemini": ("gemini", "vertex_ai")}
_EFFORT = re.compile(r"-(minimal|low|medium|high|xhigh|max)$")
_TIER = re.compile(r"^input_cost_per_token_above_(\d+)k_tokens$")
PARTS = (("input_tokens", "input_cost_per_token"), ("cache_read_tokens", "cache_read_input_token_cost"),
         ("cache_write_tokens", "cache_creation_input_token_cost"), ("output_tokens", "output_cost_per_token"))

_memo: dict[str, tuple[float, int, dict | None]] = {}


def rates_path(cfg) -> Path:
    return paths.io_path(str(Path(cfg.t3_dir) / RATES_FILE))


def load(cfg) -> dict | None:
    """{"fetched_at_ms": int|None, "models": {...}} or None when the file is missing or unreadable."""
    from .orchestrators import enabled
    if not enabled(cfg, "t3"):
        return None
    f = rates_path(cfg)
    try:
        st = f.stat()
    except OSError:
        return None
    hit = _memo.get(str(f))
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2]
    value = None
    try:
        raw = json.loads(f.read_text(encoding="utf-8"))
        doc = raw.get("document") if isinstance(raw, dict) and "document" in raw else raw
        if isinstance(doc, str):
            doc = json.loads(doc)
        if isinstance(doc, dict):
            fetched = raw.get("fetchedAtMs") if isinstance(raw, dict) else None
            value = {"fetched_at_ms": fetched if isinstance(fetched, (int, float)) else None,
                     "models": {k: v for k, v in doc.items() if isinstance(v, dict)}}
    except (OSError, ValueError, TypeError):
        value = None
    _memo[str(f)] = (st.st_mtime, st.st_size, value)
    return value


def _cost(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def rate_for(models: dict, model: str | None, provider: str | None) -> tuple[str, dict] | None:
    if not model:
        return None
    base = model.split("[", 1)[0].strip()
    names = [base]
    trimmed = _EFFORT.sub("", base)
    if trimmed != base:
        names.append(trimmed)
    for name in names:
        keys = [name, *(f"{p}/{name}" for p in FIRST_PARTY.get(provider or "", ()))]
        for k in keys:
            r = models.get(k)
            if r and _cost(r.get("input_cost_per_token")) is not None and _cost(r.get("output_cost_per_token")) is not None:
                return k, r
    return None


def threshold(rate: dict) -> int | None:
    """Prompt size (tokens) above which the higher tier applies, if the model has one."""
    found = [int(m.group(1)) * 1000 for k in rate if (m := _TIER.match(k))]
    return min(found) if found else None


def price(rate: dict, sums: dict, above: dict | None = None) -> dict:
    """Cost per part (USD) for summed tokens; `above` are the sums of responses past the tier threshold."""
    tier = threshold(rate)
    out = {}
    for tok, key in PARTS:
        base = _cost(rate.get(key))
        if base is None and key == "cache_creation_input_token_cost":
            base = _cost(rate.get("input_cost_per_token"))
        if base is None:
            base = 0.0 if not sums.get(tok) else None
        hi = _cost(rate.get(f"{key}_above_{tier // 1000}k_tokens")) if tier else None
        n_all = sums.get(tok) or 0
        n_hi = ((above or {}).get(tok) or 0) if hi is not None else 0
        out[tok] = None if base is None else (n_all - n_hi) * base + n_hi * (hi or 0.0)
    known = [v for v in out.values() if v is not None]
    out["total"] = sum(known) if len(known) == len(PARTS) else None
    return out


def tier_bounds(rates: dict | None) -> list[int]:
    """Every tier threshold (tokens) in the rate file, ascending: the context bands a single scan groups by."""
    if not rates:
        return []
    bounds = rates.get("_bounds")
    if bounds is None:
        found = {t for r in rates["models"].values() if (t := threshold(r))}
        bounds = rates["_bounds"] = sorted(found)
    return bounds


def band_sql(column: str, bounds: list[int]) -> str:
    """Band of a prompt size: 0 up to the first threshold, i when it is above bounds[i-1]. Ints from the rate file."""
    if not bounds:
        return "0"
    whens = " ".join(f"WHEN {column} > {int(b)} THEN {i + 1}" for i, b in reversed(list(enumerate(bounds))))
    return f"CASE {whens} ELSE 0 END"


SUMS = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens", "responses")


def summarize(rows, rates: dict | None) -> dict:
    """{"by_model", "pricing"} from rows already summed per (model, provider, band) — `band` as from band_sql()
    with tier_bounds(rates). Rows may repeat a key; they are added up."""
    bounds = tier_bounds(rates)
    per: dict[tuple, dict] = {}
    for r in rows:
        key = (r["model"] or "", r["provider"])
        m = per.setdefault(key, {"model": key[0], "provider": key[1], **{k: 0 for k in SUMS}, "_bands": {}})
        band = m["_bands"].setdefault(r.get("band") or 0, {k: 0 for k in SUMS})
        for k in SUMS:
            m[k] += r[k] or 0
            band[k] += r[k] or 0
    tok = ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")
    out = sorted((m for m in per.values() if any(m[k] for k in tok)),  # empty responses (aborted turns) carry no model
                 key=lambda m: -m["output_tokens"])
    models = rates["models"] if rates else None
    for r in out:
        bands = r.pop("_bands")
        if not r["model"]:
            r["model"] = None
        if models is None:
            continue
        hit = rate_for(models, r["model"], r["provider"])
        if not hit:
            r["cost"] = None
            r["rate_key"] = None
            continue
        key, rate = hit
        above = None
        tier = threshold(rate)
        if tier and tier in bounds:
            first = bounds.index(tier) + 1  # bands above the model's own threshold
            above = {p[0]: sum(b[p[0]] for i, b in bands.items() if i >= first) for p in PARTS}
        r["cost"] = price(rate, r, above)
        r["rate_key"] = key
    pricing = {"available": models is not None,
               "fetched_at_ms": rates.get("fetched_at_ms") if rates else None}
    if models is not None:
        priced = [r["cost"]["total"] for r in out if r.get("cost") and r["cost"]["total"] is not None]
        pricing["total"] = sum(priced)
        pricing["unpriced_models"] = sum(1 for r in out if not r.get("cost") or r["cost"]["total"] is None)
    return {"by_model": out, "pricing": pricing}


def by_model(con, cfg, since_iso: str | None, origin_clause: str = "", origin_args: list | None = None) -> dict:
    """Tokens per model (and provider) since `since_iso` (None: whole history), with the estimated cost when rates
    are available. One scan of `usage`, grouped by context band for the tiered rates."""
    rates = load(cfg)
    since = "u.ts >= ?" if since_iso else "1 = 1"
    args = [*([since_iso] if since_iso else []), *(origin_args or [])]
    rows = con.execute(
        f"""SELECT COALESCE(u.model, '') AS model, s.provider, {band_sql("u.context_tokens", tier_bounds(rates))} AS band,
                   COUNT(*) AS responses,
                   COALESCE(SUM(u.input_tokens), 0) AS input_tokens,
                   COALESCE(SUM(u.cache_read_tokens), 0) AS cache_read_tokens,
                   COALESCE(SUM(u.cache_write_tokens), 0) AS cache_write_tokens,
                   COALESCE(SUM(u.output_tokens), 0) AS output_tokens,
                   COALESCE(SUM(u.reasoning_tokens), 0) AS reasoning_tokens
            FROM usage u JOIN sessions s ON s.session_key = u.session_key
            WHERE {since} {origin_clause}
            GROUP BY 1, 2, 3""", args)
    return summarize([dict(r) for r in rows], rates)
