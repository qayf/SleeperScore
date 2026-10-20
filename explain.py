"""Claude-written explanations for a proposed trade.

The arithmetic is done before we get here — KeepTradeCut values, the depth
discount and the percentage delta all come from proposal.py. Claude's job is
only to say *why* the numbers landed where they did, in football terms:
positional scarcity, the superflex quarterback premium, age curves,
consolidating depth into a star, how far out a pick is.

The model is told the numbers are authoritative so it explains them rather
than quietly recomputing and contradicting them.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

MODEL = "claude-opus-5-5"
MAX_TOKENS = 1200

# Stable, so it caches; the per-trade detail goes in the user message.
SYSTEM_PROMPT = """You are a sharp dynasty fantasy football analyst explaining \
a proposed trade to the manager considering it.

You will be given the trade, the league's settings, and a valuation already \
computed from KeepTradeCut dynasty values. Treat those numbers as correct and \
final. Explain what drives them; never recompute, re-rank, or contradict them, \
and never invent a value, a stat line, or a player not listed.

Write for someone who knows football. Cover, in whatever order fits:
- Which side the value favours and the real reason (positional scarcity, the \
superflex QB premium if the league is superflex, TE premium if scoring has it, \
age and contention window, consolidation vs depth).
- How the picks involved should be read — how far out they are, and that \
future picks are valued at a neutral mid-slot because final standings are \
unknown.
- The strongest argument the *other* manager would make for their side.
- Whether roster fit could justify a deal the raw value doesn't, given the \
positional makeup you're shown.

Be direct and specific. No preamble, no restating the trade back, no bullet \
list of the assets. Under 180 words. Plain prose or at most three short \
bullets. If one side is lopsided, say so plainly."""


class ExplainerUnavailable(RuntimeError):
    """No API key configured, or the SDK isn't installed."""


@dataclass
class TradeContext:
    """Everything Claude needs to describe one proposed trade."""
    league_name: str
    team_count: int
    superflex: bool
    te_premium: bool
    your_team: str
    their_team: str
    you_send: list[tuple[str, int]]      # (label, ktc value)
    you_receive: list[tuple[str, int]]
    your_total: float                    # depth-adjusted
    their_total: float
    pct_diff: float                      # + favours you
    your_positions: dict[str, int]       # e.g. {"QB": 3, "RB": 6, ...}
    their_positions: dict[str, int]

    def as_prompt(self) -> str:
        def assets(items: list[tuple[str, int]]) -> str:
            if not items:
                return "  (nothing)"
            return "\n".join(f"  - {label} (KTC {value})" for label, value in items)

        def positions(counts: dict[str, int]) -> str:
            return ", ".join(f"{pos} {n}" for pos, n in sorted(counts.items())) or "unknown"

        fmt = "superflex" if self.superflex else "single-QB"
        tep = ", tight end premium scoring" if self.te_premium else ""
        verdict = (
            f"{abs(self.pct_diff):.1f}% in favour of "
            f"{self.your_team if self.pct_diff > 0 else self.their_team}"
            if abs(self.pct_diff) >= 0.05 else "dead even"
        )

        return f"""League: {self.league_name} — {self.team_count} teams, {fmt} dynasty{tep}

{self.your_team} (the manager asking) sends:
{assets(self.you_send)}

{self.their_team} sends:
{assets(self.you_receive)}

Valuation (KeepTradeCut, depth-discounted — authoritative):
  {self.your_team} gives up: {self.your_total:,.0f}
  {self.your_team} gets back: {self.their_total:,.0f}
  Net to {self.your_team}: {self.their_total - self.your_total:+,.0f} ({verdict})

Roster makeup (players at each position):
  {self.your_team}: {positions(self.your_positions)}
  {self.their_team}: {positions(self.their_positions)}

Explain this trade for {self.your_team}."""


def get_api_key() -> str | None:
    """Env var first, then Streamlit secrets (which is how it's set in a
    deployment). Reading st.secrets raises when no secrets file exists, which
    is normal for a local run."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    try:
        import streamlit as st

        return str(st.secrets["ANTHROPIC_API_KEY"]).strip() or None
    except Exception:
        return None


def is_configured() -> bool:
    return bool(get_api_key())


def explain_trade(context: TradeContext) -> str:
    """Returns Claude's explanation, or raises with something worth showing."""
    api_key = get_api_key()
    if not api_key:
        raise ExplainerUnavailable(
            "No ANTHROPIC_API_KEY configured, so the written explanation is off. "
            "The valuation above is unaffected."
        )

    try:
        import anthropic
    except ImportError as e:  # pragma: no cover - dependency is in requirements
        raise ExplainerUnavailable(f"The anthropic package isn't installed: {e}") from e

    client = anthropic.Anthropic(api_key=api_key)

    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=MAX_TOKENS,
            # A short judgement call over numbers that are already computed —
            # low effort keeps it quick and cheap. Thinking is always on for
            # this model and can't be disabled, so effort is the only dial.
            output_config={"effort": "low"},
            system=[{
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }],
            messages=[{"role": "user", "content": context.as_prompt()}],
        )
    except anthropic.AuthenticationError as e:
        raise ExplainerUnavailable("That ANTHROPIC_API_KEY was rejected.") from e
    except anthropic.PermissionDeniedError as e:
        raise ExplainerUnavailable("That API key lacks access to this model.") from e
    except anthropic.RateLimitError as e:
        retry = e.response.headers.get("retry-after", "60")
        raise ExplainerUnavailable(f"Rate limited by the API — try again in {retry}s.") from e
    except anthropic.APIStatusError as e:
        if e.status_code >= 500:
            raise ExplainerUnavailable("The API is having trouble; try again shortly.") from e
        raise ExplainerUnavailable(f"API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise ExplainerUnavailable("Couldn't reach the API — check the network.") from e

    if response.stop_reason == "refusal":
        raise ExplainerUnavailable("The model declined to answer this one.")

    text = "\n".join(b.text for b in response.content if b.type == "text").strip()
    return text or "The model returned nothing to show."
