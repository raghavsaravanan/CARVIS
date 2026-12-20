"""The conversational orchestration plane (ADR-0013; VC-2).

Server-side policy only: the strict intent schema and its validator (M1, :mod:`voice.intents`), the deterministic fixture
intent model (:mod:`voice.fixture_model`), the router that defaults to the Brain (:mod:`voice.router`), the reviewed phrase
library and the output guard (M5, :mod:`voice.phrases`, :mod:`voice.guard`) and the routing audit event (M8,
:mod:`voice.audit`). Nothing here produces technical content: a technical turn goes to the typed-question transaction
(``api_v1.questions``) unchanged, and its text is the Brain's. No module here calls a model or a provider.
"""
