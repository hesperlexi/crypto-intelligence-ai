"""v3.7 AI safety pass: every Gemini text shown to members is refused when it gives advice or forecasts a price move."""
from app.services.ai_advisor import clean_text
from app.services import briefing


def test_advice_and_forecasts_are_refused_everywhere():
    for bad in ("Momentum is rising. You should buy here before it runs.",
                "I would recommend holding this one through the release.",
                "BTC will reach a new high this week as buyers return.",
                "It is time to sell while the trend is weak.",
                "The price target is far above the current level."):
        assert clean_text(bad, 400) is None, bad
        assert briefing.acceptable(bad + " The market is mixed.", {}) is None, bad


def test_plain_descriptions_still_pass():
    ok = "Momentum is rising with the 4h trend. The main risk is the resistance just above take-profit 2."
    assert clean_text(ok, 400) == ok
    assert clean_text("The call is a short with the stop above the last swing high.", 400)
