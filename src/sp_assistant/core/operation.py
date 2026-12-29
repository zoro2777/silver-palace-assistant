"""Declarative state-machine Operation engine (modeled on zzz_o's Operation)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sp_assistant.core.context import SPContext


class OpStatus(StrEnum):
    SUCCESS = "success"
    FAIL = "fail"
    WAIT = "wait"
    STOPPED = "stopped"
    SKIPPED = "skipped"


@dataclass
class NodeResult:
    status: OpStatus
    label: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    wait_sec: float = 0.0

    @classmethod
    def ok(cls, label: str = "", **data: Any) -> NodeResult:
        return cls(status=OpStatus.SUCCESS, label=label, data=data)

    @classmethod
    def fail(cls, label: str = "", **data: Any) -> NodeResult:
        return cls(status=OpStatus.FAIL, label=label, data=data)

    @classmethod
    def wait(cls, seconds: float = 0.3, label: str = "") -> NodeResult:
        return cls(status=OpStatus.WAIT, label=label, wait_sec=seconds)

    @classmethod
    def skipped(cls, label: str = "", **data: Any) -> NodeResult:
        return cls(status=OpStatus.SKIPPED, label=label, data=data)


@dataclass
class OperationResult:
    op_name: str
    status: OpStatus
    message: str = ""
    elapsed_sec: float = 0.0
    steps_executed: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class _EdgeRule:
    from_node: str
    status: str | None = None
    on_success: bool = True


def operation_node(name: str, is_start: bool = False):
    """Mark a method on an Operation subclass as a state-machine node."""

    def decorator(fn: Callable):
        fn._op_node_name = name
        fn._op_is_start = is_start
        if not hasattr(fn, "_op_edges"):
            fn._op_edges = []
        return fn

    return decorator


def node_from(from_name: str, status: str | None = None, success: bool = True):
    """Declare a transition edge from `from_name` into the decorated node."""

    def decorator(fn: Callable):
        if not hasattr(fn, "_op_edges"):
            fn._op_edges = []
        fn._op_edges.append(_EdgeRule(from_node=from_name, status=status, on_success=success))
        return fn

    return decorator


class Operation:
    """Base class for visual automation operations with declarative node routing."""

    def __init__(self, ctx: SPContext, op_name: str, max_steps: int = 120) -> None:
        self.ctx = ctx
        self.op_name = op_name
        self.max_steps = max_steps

    def _collect_graph(self) -> tuple[str, dict[str, Callable], dict[str, list[tuple[_EdgeRule, str]]]]:
        nodes: dict[str, Callable] = {}
        edges: dict[str, list[tuple[_EdgeRule, str]]] = {}
        start_node: str | None = None

        for attr_name in dir(self):
            attr = getattr(self, attr_name)
            node_name = getattr(attr, "_op_node_name", None)
            if node_name is None:
                continue
            nodes[node_name] = attr
            if getattr(attr, "_op_is_start", False):
                start_node = node_name
            for rule in getattr(attr, "_op_edges", []):
                edges.setdefault(rule.from_node, []).append((rule, node_name))

        if start_node is None:
            raise RuntimeError(f"Operation '{self.op_name}' has no start node (@operation_node(..., is_start=True))")
        return start_node, nodes, edges

    def _resolve_next(
        self,
        current: str,
        result: NodeResult,
        edges: dict[str, list[tuple[_EdgeRule, str]]],
    ) -> str | None:
        candidates = edges.get(current, [])
        is_ok = result.status == OpStatus.SUCCESS
        # 1. Exact label match first
        for rule, target in candidates:
            if rule.on_success == is_ok and rule.status is not None and rule.status == result.label:
                return target
        # 2. Wildcard edge match
        for rule, target in candidates:
            if rule.on_success == is_ok and rule.status is None:
                return target
        return None

    def execute(self) -> OperationResult:
        t0 = time.perf_counter()
        start_node, nodes, edges = self._collect_graph()
        current: str | None = start_node
        trace: list[str] = []
        last_result = NodeResult.ok()
        merged_data: dict[str, Any] = {}

        self.ctx.log(f"[{self.op_name}] 启动任务")
        steps = 0

        while current is not None:
            if self.ctx.should_stop():
                return OperationResult(
                    op_name=self.op_name,
                    status=OpStatus.STOPPED,
                    message="收到停止信号，已安全中止",
                    elapsed_sec=round(time.perf_counter() - t0, 3),
                    steps_executed=trace,
                    data=merged_data,
                )
            self.ctx.wait_if_paused()

            steps += 1
            if steps > self.max_steps:
                return OperationResult(
                    op_name=self.op_name,
                    status=OpStatus.FAIL,
                    message=f"超过最大步数限制 ({self.max_steps})",
                    elapsed_sec=round(time.perf_counter() - t0, 3),
                    steps_executed=trace,
                    data=merged_data,
                )

            trace.append(current)
            self.ctx.log(f"[{self.op_name}] 节点 -> {current}")
            node_fn = nodes[current]
            last_result = node_fn()
            if last_result.data:
                merged_data.update(last_result.data)

            if last_result.status == OpStatus.WAIT:
                if not self.ctx.dry_run and last_result.wait_sec > 0:
                    self.ctx.sleep(last_result.wait_sec)
                continue

            if last_result.status == OpStatus.SKIPPED:
                return OperationResult(
                    op_name=self.op_name,
                    status=OpStatus.SKIPPED,
                    message=last_result.label or "已跳过",
                    elapsed_sec=round(time.perf_counter() - t0, 3),
                    steps_executed=trace,
                    data=merged_data,
                )

            next_node = self._resolve_next(current, last_result, edges)
            if next_node is None:
                final_status = OpStatus.SUCCESS if last_result.status == OpStatus.SUCCESS else OpStatus.FAIL
                return OperationResult(
                    op_name=self.op_name,
                    status=final_status,
                    message=last_result.label or ("完成" if final_status == OpStatus.SUCCESS else "失败"),
                    elapsed_sec=round(time.perf_counter() - t0, 3),
                    steps_executed=trace,
                    data=merged_data,
                )
            current = next_node

        return OperationResult(
            op_name=self.op_name,
            status=OpStatus.SUCCESS,
            message="完成",
            elapsed_sec=round(time.perf_counter() - t0, 3),
            steps_executed=trace,
            data=merged_data,
        )
