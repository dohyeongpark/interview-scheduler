"""메인 Agent 조립 (CLI·API 공용).

build_agent() → 실제 노드 6개로 만든 그래프 + EventBus + (선택) 로깅 Agent 구독.
메인 그래프는 로깅 Agent 를 모른다. 여기서 버스에 붙이기만 한다 (FR-12·FR-13).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agents.logging_agent import LoggingAgent
from app.agents.main_graph import Nodes, TurnResult, build_graph, run_turn
from app.agents.nodes.analyze import analyze
from app.agents.nodes.analyze_post import analyze_post
from app.agents.nodes.execute import execute
from app.agents.nodes.judge import judge
from app.agents.nodes.plan import plan
from app.agents.nodes.respond import respond
from app.config import Settings, get_settings
from app.events import EventBus


def real_nodes() -> Nodes:
    return Nodes(analyze=analyze, plan=plan, execute=execute, judge=judge, respond=respond, analyze_post=analyze_post)


@dataclass
class Agent:
    graph: Any
    bus: EventBus
    settings: Settings
    registry: Any
    logger: LoggingAgent | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def turn(self, session_id: str, text: str, notice_text: str | None = None,
             notice_meta: dict[str, Any] | None = None) -> TurnResult:
        return run_turn(self.graph, session_id, text, notice_text, notice_meta=notice_meta, bus=self.bus,
                        registry=self.registry, settings=self.settings, extra=self.extra)


def build_agent(settings: Settings | None = None, *, with_logging: bool = True, registry: Any = None,
                extra: dict[str, Any] | None = None, checkpointer: Any = None) -> Agent:
    settings = settings or get_settings()
    if registry is None:
        from app.tools.registry import default_registry as registry
    bus = EventBus()
    logger = None
    if with_logging:
        logger = LoggingAgent(settings.db_path)
        logger.attach(bus)
    return Agent(graph=build_graph(real_nodes(), checkpointer), bus=bus, settings=settings, registry=registry,
                 logger=logger, extra=dict(extra or {}))
