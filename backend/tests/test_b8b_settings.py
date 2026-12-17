"""M2 B8b: ``CARVIS_FEEDBACK_COMMENTS`` at boot (B8 design, section 6, test 19).

``on`` or ``off`` (the default); any other value refuses boot outside local and means ``off`` in local. Nothing here
contacts a database or provider.
"""
from __future__ import annotations

import pytest

from api_v1.auth import build_v1_runtime
from settings import FEEDBACK_COMMENTS_ENV, FeedbackConfigurationError, load_settings
from tests.test_b1_settings import env  # noqa: F401  (a complete production configuration)

BAD = ["yes", "true", "1", "ON", "Off", "o n", " ", "on,off"]


@pytest.mark.parametrize("environment", ["production", "staging"])
@pytest.mark.parametrize("value", BAD)
def test_any_other_value_refuses_boot_outside_local(env, environment, value):  # noqa: F811
    env.setenv("CARVIS_ENV", environment)
    env.setenv(FEEDBACK_COMMENTS_ENV, value)
    with pytest.raises(FeedbackConfigurationError) as raised:
        load_settings()
    assert str(raised.value) == f"{FEEDBACK_COMMENTS_ENV} must be on or off."  # names the setting, never the value


@pytest.mark.parametrize("value", BAD)
def test_local_reads_any_other_value_as_off(env, value):  # noqa: F811
    env.setenv("CARVIS_ENV", "local")
    env.setenv(FEEDBACK_COMMENTS_ENV, value)
    assert load_settings().feedback_comments is False


@pytest.mark.parametrize("environment", ["production", "local"])
@pytest.mark.parametrize("value,expected", [(None, False), ("", False), ("off", False), ("on", True),
                                            (" on ", True)])
def test_on_and_off_reach_the_runtime(env, environment, value, expected):  # noqa: F811
    env.setenv("CARVIS_ENV", environment)
    if value is None:
        env.delenv(FEEDBACK_COMMENTS_ENV, raising=False)
    else:
        env.setenv(FEEDBACK_COMMENTS_ENV, value)
    settings = load_settings()
    assert settings.feedback_comments is expected
    assert build_v1_runtime(settings).feedback_comments is expected
