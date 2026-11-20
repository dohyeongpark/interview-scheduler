"""execute 노드 (SPEC §5.1). LLM 을 쓰지 않는다.

- task_list 중 이번 라운드의 새 작업(new_task_ids)만 의존 순서대로 실행 (앞 라운드 결과는 그대로 재사용)
- 참조 풀기: {{<task_id>.<경로>}} → 앞 작업 결과 data, {{item.<경로>}} → for_each 원소
- for_each: 목록 원소마다 한 번씩 호출 (task_id[0], task_id[1] ...)
- 같은 턴에서 같은 Tool·인자는 한 번만 호출 (그 밖의 재사용은 HTTP 캐시가 맡음, meta.cached)
- 실패해도 사유를 남기고 다음 작업을 계속한다. 앞 작업이 실패해 인자를 채울 수 없으면 건너뜀(skipped)
- MISSING_API_KEY·AUTH_FAILED·RATE_LIMITED·AMBIGUOUS 는 blocking_error 로 올려 재계획 없이 안내 (SPEC §5.4)
- 이벤트: 호출마다 tool_call / tool_result (duration_ms, cached, error_code)

tool_results[task_id] = {task_id, tool, role, for_each, status(ok|partial|failed|skipped), reason,
                         items[] {index, item_label, args, result(ToolResult dict)}}
for_each 가 없는 작업은 items 가 하나(index=None)다.
"""
from __future__ import annotations

import json
import time
from typing import Any

from langgraph.runtime import Runtime

from app.agents.main_graph import AgentContext, AgentState
from app.schemas.tasks import Task, parse_ref, OPTIONAL_ROLES
from app.schemas.tool import ErrorCode, ToolResult

NODE = "execute"
BLOCKING = {ErrorCode.MISSING_API_KEY, ErrorCode.AUTH_FAILED, ErrorCode.RATE_LIMITED, ErrorCode.AMBIGUOUS}
MAX_ITEMS = 8   # for_each 한 작업당 최대 호출 수 (T1 후보는 수단별 2개 × 3 = 6)


class Unresolved(Exception):
    """참조를 풀 수 없음 (앞 결과에 그 경로가 없음)."""


# ---- 참조 풀기 ----

def _walk(value: Any, path: list[str], ref: str) -> Any:
    for p in path:
        if isinstance(value, list) and p.isdigit() and int(p) < len(value):
            value = value[int(p)]
        elif isinstance(value, dict) and p in value:
            value = value[p]
        else:
            raise Unresolved(f"{ref} 를 찾지 못함")
    return value


def task_data(entry: dict[str, Any]) -> Any:
    """작업 결과의 data. for_each 작업이면 원소별 data 목록 (실패 원소는 None)."""
    items = entry.get("items") or []
    datas = [(i.get("result") or {}).get("data") if (i.get("result") or {}).get("ok") else None for i in items]
    if entry.get("for_each"):
        return datas
    return datas[0] if datas else None


def resolve(value: Any, results: dict[str, Any], item: Any = None) -> Any:
    """인자 값의 참조를 푼다. 중첩 dict·list 안의 참조도 푼다."""
    if isinstance(value, dict):
        return {k: resolve(v, results, item) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, results, item) for v in value]
    r = parse_ref(value)
    if r is None:
        return value
    root, path = r
    if root == "item":
        if item is None:
            raise Unresolved("for_each 없이 item 참조")
        return _walk(item, path, value)
    entry = results.get(root)
    if entry is None:
        raise Unresolved(f"{root} 결과가 없음")
    data = task_data(entry)
    if data is None:
        raise Unresolved(f"{root} 가 실패해 값이 없음")
    return _walk(data, path, value)


def _label(item: Any) -> str | None:
    """for_each 원소를 사람이 읽을 이름으로 (T1 후보면 '수단 출발→도착')."""
    if isinstance(item, dict) and isinstance(item.get("from_terminal"), dict):
        return f"{item.get('mode')} {item['from_terminal'].get('name')}→{(item.get('to_terminal') or {}).get('name')}"
    return None


# ---- 실행 ----

def _key(tool: str, args: dict[str, Any]) -> str:
    return tool + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)


def run_task(task: Task, results: dict[str, Any], registry: Any, settings: Any, emitter: Any,
             memo: dict[str, ToolResult]) -> tuple[dict[str, Any], ToolResult | None]:
    """작업 하나 실행 → (결과 entry, 처음 만난 blocking 실패)."""
    entry: dict[str, Any] = {"task_id": task.task_id, "tool": task.tool, "role": task.role, "for_each": task.for_each,
                             "status": "ok", "reason": None, "items": []}
    failed_deps = [d for d in task.depends_on if (results.get(d) or {}).get("status") in ("failed", "skipped")]
    if failed_deps:
        entry.update(status="skipped", reason=f"앞 작업 실패: {', '.join(failed_deps)}")
        return entry, None

    if task.for_each:
        try:
            elements = resolve(task.for_each, results)
        except Unresolved as e:
            entry.update(status="skipped", reason=str(e))
            return entry, None
        if not isinstance(elements, list):
            entry.update(status="skipped", reason="for_each 참조가 목록이 아님")
            return entry, None
        targets = [(i, el) for i, el in enumerate(elements[:MAX_ITEMS]) if el is not None]
        if not targets:
            entry.update(status="skipped", reason="반복할 원소가 없음")
            return entry, None
    else:
        targets = [(None, None)]

    blocking: ToolResult | None = None
    oks = 0
    for index, item in targets:
        call_id = task.task_id if index is None else f"{task.task_id}[{index}]"
        rec: dict[str, Any] = {"index": index, "item_label": _label(item)}
        try:
            args = resolve(task.args, results, item)
        except Unresolved as e:
            rec.update(args=None, result=ToolResult.failure(ErrorCode.INVALID_INPUT, f"인자를 채우지 못함: {e}")
                       .model_dump(mode="json"))
            entry["items"].append(rec)
            continue
        rec["args"] = args
        emitter.tool_call(NODE, task.tool, args, task_id=call_id)
        key = _key(task.tool, args)
        t0 = time.perf_counter()
        reused = key in memo
        res = memo[key] if reused else registry.invoke(task.tool, args, settings)
        memo[key] = res
        ms = int((time.perf_counter() - t0) * 1000)
        code = res.error.code if res.error else None
        emitter.tool_result(NODE, task.tool, ok=res.ok, duration_ms=ms, cached=reused or res.meta.cached,
                            error_code=code.value if code else None, task_id=call_id)
        rec["result"] = res.model_dump(mode="json")
        entry["items"].append(rec)
        if res.ok:
            oks += 1
        elif code in BLOCKING and blocking is None and task.role not in OPTIONAL_ROLES:
            blocking = res

    n = len(entry["items"])
    if oks == n:
        entry["status"] = "ok"
    elif oks == 0:
        entry["status"] = "failed"
        first = next((i["result"]["error"] for i in entry["items"] if i.get("result", {}).get("error")), None)
        entry["reason"] = f"{first['code']}: {first['message']}" if first else "실패"
    else:
        entry["status"] = "partial"
        entry["reason"] = f"{n - oks}/{n} 건 실패"
    return entry, blocking


def execute(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    registry = ctx.registry
    if registry is None:
        from app.tools.registry import default_registry as registry
    tasks = [Task.model_validate(t) for t in state.get("task_list") or []]
    new_ids = set(state.get("new_task_ids") or [])
    results: dict[str, Any] = dict(state.get("tool_results") or {})
    memo: dict[str, ToolResult] = {}
    blocking_error = state.get("blocking_error")

    for task in tasks:
        if task.task_id not in new_ids or task.task_id in results:
            continue   # 앞 라운드 작업은 결과 재사용
        entry, blocking = run_task(task, results, registry, ctx.settings, ctx.emitter, memo)
        results[task.task_id] = entry
        if blocking is not None and blocking_error is None:
            err = blocking.error
            blocking_error = {"code": err.code.value, "message": err.message, "details": err.details,
                              "task_id": task.task_id, "tool": task.tool, "role": task.role}
    return {"tool_results": results, "blocking_error": blocking_error}
