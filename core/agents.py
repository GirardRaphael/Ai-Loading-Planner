from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

from .models import EquipmentProfile, LoadingPlan, RollItem
from .multi_planner import MultiPlanResult, plan_multiple


@dataclass
class PlanningContext:
    equipment: EquipmentProfile
    inventory: List[RollItem]
    requested_count: int
    plans: List[LoadingPlan] = field(default_factory=list)
    remaining_inventory: List[RollItem] = field(default_factory=list)
    agent_log: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    hard_failures: List[str] = field(default_factory=list)
    agent_notes: str = ""
    priority_constraints: List[Dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.hard_failures


@dataclass(frozen=True)
class AgentRunResult:
    plans: List[LoadingPlan]
    remaining_inventory: List[RollItem]
    agent_log: List[str]
    warnings: List[str]
    hard_failures: List[str]
    passed: bool


class PlanningAgent:
    name = "PlanningAgent"

    def run(self, ctx: PlanningContext) -> None:
        raise NotImplementedError

    def log(self, ctx: PlanningContext, message: str) -> None:
        ctx.agent_log.append(f"{self.name}: {message}")


class InventoryAgent(PlanningAgent):
    name = "InventoryAgent"

    def run(self, ctx: PlanningContext) -> None:
        cleaned: List[RollItem] = []
        for item in ctx.inventory:
            if item.qty <= 0:
                ctx.warnings.append(f"{item.roll_id}: ignored because qty <= 0.")
                continue
            if item.diameter_cm <= 0 or item.width_cm <= 0 or item.weight_kg <= 0:
                ctx.hard_failures.append(f"{item.roll_id}: invalid dimensions or weight.")
                continue
            cleaned.append(item)

        cleaned.sort(key=lambda x: (x.received_date, x.roll_id))
        ctx.inventory = cleaned
        self.log(ctx, f"validated {len(cleaned)} inventory line(s), {sum(i.qty for i in cleaned)} roll(s).")


class EquipmentAgent(PlanningAgent):
    name = "EquipmentAgent"

    def run(self, ctx: PlanningContext) -> None:
        eq = ctx.equipment
        if eq.internal_length_m <= 0 or eq.internal_width_m <= 0 or eq.internal_height_m <= 0:
            ctx.hard_failures.append(f"{eq.name}: invalid equipment dimensions.")
        if eq.max_payload_kg <= 0:
            ctx.hard_failures.append(f"{eq.name}: invalid max payload.")
        self.log(
            ctx,
            f"checked {eq.name} envelope {eq.internal_length_ft:g}x{eq.internal_width_ft:g}x{eq.internal_height_ft:g} ft, payload {eq.max_payload_kg} kg.",
        )


class OptimizationAgent(PlanningAgent):
    name = "OptimizationAgent"

    def run(self, ctx: PlanningContext) -> None:
        if ctx.hard_failures:
            self.log(ctx, "skipped because prior hard failures exist.")
            return
        if not ctx.inventory:
            ctx.hard_failures.append("No valid inventory available for planning.")
            self.log(ctx, "no valid inventory.")
            return

        if ctx.priority_constraints:
            self.log(ctx, f"applying {len(ctx.priority_constraints)} priority constraint(s).")

        result: MultiPlanResult = plan_multiple(
            ctx.equipment, ctx.inventory, max(1, int(ctx.requested_count)),
            priority_constraints=ctx.priority_constraints,
        )
        ctx.plans = result.plans
        ctx.remaining_inventory = result.remaining_inventory
        if not ctx.plans:
            ctx.hard_failures.append("Optimizer produced no loading plans.")
        self.log(ctx, f"generated {len(ctx.plans)} plan(s).")


class ValidationAgent(PlanningAgent):
    name = "ValidationAgent"

    def run(self, ctx: PlanningContext) -> None:
        if not ctx.plans:
            self.log(ctx, "no plans to validate.")
            return

        for index, plan in enumerate(ctx.plans, start=1):
            if plan.total_weight_kg > plan.equipment.max_payload_kg:
                ctx.hard_failures.append(
                    f"Plan {index}: payload {plan.total_weight_kg} kg exceeds {plan.equipment.max_payload_kg} kg."
                )
            for check in plan.safety_checks:
                if check.startswith("FAIL"):
                    ctx.hard_failures.append(f"Plan {index}: {check}")
                elif check.startswith("WARN"):
                    ctx.warnings.append(f"Plan {index}: {check}")
        self.log(ctx, f"validated {len(ctx.plans)} plan(s), warnings={len(ctx.warnings)}, failures={len(ctx.hard_failures)}.")


class OutputAgent(PlanningAgent):
    name = "OutputAgent"

    def run(self, ctx: PlanningContext) -> None:
        self.log(ctx, "prepared plans for API/operator output.")


class LoadingPlannerOrchestrator:
    def __init__(self) -> None:
        self.agents: List[PlanningAgent] = [
            InventoryAgent(),
            EquipmentAgent(),
            OptimizationAgent(),
            ValidationAgent(),
            OutputAgent(),
        ]

    def generate(
        self,
        equipment: EquipmentProfile,
        inventory: List[RollItem],
        count: int,
        agent_notes: str = "",
        priority_constraints: List[Dict] | None = None,
    ) -> AgentRunResult:
        ctx = PlanningContext(
            equipment=equipment,
            inventory=list(inventory),
            requested_count=max(1, int(count)),
            agent_notes=agent_notes,
            priority_constraints=priority_constraints or [],
        )
        for agent in self.agents:
            agent.run(ctx)
        return AgentRunResult(
            plans=ctx.plans,
            remaining_inventory=ctx.remaining_inventory,
            agent_log=ctx.agent_log,
            warnings=ctx.warnings,
            hard_failures=ctx.hard_failures,
            passed=ctx.passed,
        )


def required_products_for_plan(plan: LoadingPlan) -> List[Dict[str, int | str]]:
    used: Dict[str, int] = {}
    for placed in plan.placed:
        parts = str(placed.roll_id).rsplit("#", 1)
        base_id = parts[0] if len(parts) == 2 and parts[1].isdigit() else str(placed.roll_id)
        used[base_id] = used.get(base_id, 0) + 1
    return [{"product": product, "qty_required": qty} for product, qty in sorted(used.items())]
