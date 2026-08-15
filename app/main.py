from datetime import date, datetime, timedelta
from pathlib import Path
import json
import os
import secrets
import tempfile
from typing import Dict, List, Optional

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Depends, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.multi_planner import plan_multiple
from core.equipment import CONTAINER_40FT, CONTAINER_53FT, WAGON_50FT
from core.models import EquipmentProfile, RollItem
from core.optimizer import plan_load
from core.output_format import format_loading_sheet
from core.inventory_text_loader import load_inventory_records_from_text
from core.agents import LoadingPlannerOrchestrator, required_products_for_plan
from core import barcodes, database, labels, qr_codes, qr_inventory
from core.qr_inventory import QRError

app = FastAPI(title="LoadingPlanner AI", version="2.0")
database.init_db()
qr_inventory.init_qr_schema()

# On a serverless host every cold instance starts with an empty /tmp database, so
# the demo would have nothing to scan. Opt in with LP_DEMO_SEED=1.
if os.environ.get("LP_DEMO_SEED", "").strip() in ("1", "true", "yes"):
    try:
        qr_inventory.seed_demo_inventory()
    except Exception:
        pass  # a demo convenience must never stop the app from booting

STATIC_DIR = Path(__file__).parent / "static"

# ─── Built-in equipment map ───────────────────────────────────────────────────
BUILTIN_EQUIPMENT: Dict[str, EquipmentProfile] = {
    "40FT_CONTAINER": CONTAINER_40FT,
    "53FT_TRAILER": CONTAINER_53FT,
    "50FT_WAGON": WAGON_50FT,
}


def _get_equipment(name: str) -> EquipmentProfile:
    eq = BUILTIN_EQUIPMENT.get(name)
    if eq:
        return eq
    profiles = database.list_equipment_profiles()
    for p in profiles:
        if p["name"] == name and p["active"]:
            return EquipmentProfile(
                name=p["name"],
                internal_length_ft=float(p["internal_length_ft"]),
                internal_width_ft=float(p["internal_width_ft"]),
                internal_height_ft=float(p["internal_height_ft"]),
                max_payload_kg=int(p["max_payload_kg"]),
                door_width_ft=float(p["door_width_ft"]) if p.get("door_width_ft") else None,
                door_height_ft=float(p["door_height_ft"]) if p.get("door_height_ft") else None,
            )
    raise HTTPException(status_code=400, detail=f"Unknown equipment type: {name}")


# ─── Session management ───────────────────────────────────────────────────────
_sessions: Dict[str, Dict] = {}


def _create_session(user: Dict) -> str:
    token = secrets.token_hex(32)
    _sessions[token] = {
        "user_id": user["id"],
        "username": user["username"],
        "full_name": user.get("full_name", ""),
        "role": user["role"],
        "expires": datetime.utcnow() + timedelta(hours=24),
    }
    return token


def _get_session(token: str) -> Optional[Dict]:
    if not token:
        return None
    session = _sessions.get(token)
    if not session:
        return None
    if datetime.utcnow() > session["expires"]:
        del _sessions[token]
        return None
    return session


def _require_auth(request: Request) -> Dict:
    token = request.headers.get("X-Auth-Token") or request.cookies.get("auth_token", "")
    session = _get_session(token)
    if not session:
        raise HTTPException(status_code=401, detail="Authentication required")
    return session


def _require_admin(request: Request) -> Dict:
    session = _require_auth(request)
    if session["role"] not in ("admin", "dispatcher"):
        raise HTTPException(status_code=403, detail="Insufficient permissions")
    return session


# ─── Pydantic models ──────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


class RollIn(BaseModel):
    roll_id: str
    diameter_cm: float
    width_cm: float
    weight_kg: int
    received_date: date
    qty: int = 1
    stackable: bool = False
    max_stack: int = 1
    handling_notes: Optional[str] = None


class PlanRequest(BaseModel):
    equipment_type: str = "40FT_CONTAINER"
    inventory: List[RollIn]


class MultiPlanRequest(BaseModel):
    equipment_type: str = "40FT_CONTAINER"
    count: int = 10
    inventory: List[RollIn]


class OperatorPinRequest(BaseModel):
    pin: str


class InventoryTextRequest(BaseModel):
    source_name: str = ""
    inventory_text: str = ""


class CompleteLoadingRequest(BaseModel):
    container_number: str
    operator_name: str
    operator_pin: str
    started_at: str
    finished_at: str
    required_products: List[Dict] = []
    loading_sheet: str = ""
    equipment: str = ""
    ready_plan_id: Optional[int] = None
    placed_rolls: List[Dict] = []
    equipment_dimensions: Dict = {}


class UserCreateRequest(BaseModel):
    username: str
    password: str
    full_name: str = ""
    role: str = "dispatcher"


class UserUpdateRequest(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    active: Optional[int] = None
    password: Optional[str] = None


class OperatorRequest(BaseModel):
    operator_name: str
    pin: str
    active: int = 1


class ReadyPlanUpdateRequest(BaseModel):
    admin_notes: str = ""


class EquipmentRequest(BaseModel):
    name: str
    internal_length_ft: float
    internal_width_ft: float
    internal_height_ft: float
    max_payload_kg: int
    door_width_ft: Optional[float] = None
    door_height_ft: Optional[float] = None


class InventoryRecordRequest(BaseModel):
    roll_id: str
    product_text: str = ""
    lot: str = ""
    order_no: str = ""
    received_date: str
    diameter_cm: float
    width_cm: float
    qty_rolls: int
    weight_kg_per_roll: float
    weight_unit: str = "kg"


class QRSyncRequest(BaseModel):
    operator_pin: str = ""


class QRTagRequest(BaseModel):
    roll_id: str
    lot: str = ""
    order_no: str = ""
    label: str = ""
    category: str = ""
    diameter_cm: float = 0.0
    width_cm: float = 0.0
    weight_kg_per_roll: float = 0.0
    weight_unit: str = "kg"
    received_date: str = ""
    code: str = ""
    barcode: str = ""


class QRBarcodeLinkRequest(BaseModel):
    barcode: str
    operator_pin: str = ""


class QRStockRequest(BaseModel):
    code: str
    type: str
    quantity: int
    operator_pin: str
    note: str = ""


class QRExportRequest(BaseModel):
    operator_pin: str = ""
    scale: int = 10
    include_barcodes: bool = True


# ─── Helper ──────────────────────────────────────────────────────────────────

def _placed_rolls_json(plan) -> List[Dict]:
    return [
        {
            "roll_id": p.roll_id,
            "row": p.row,
            "lane": p.lane,
            "level": p.level,
            "diameter_cm": p.diameter_cm,
            "width_cm": p.width_cm,
            "weight_kg": p.weight_kg,
            "x_m": round(p.x_m, 4),
            "y_m": round(p.y_m, 4),
            "footprint_length_m": round(p.footprint_length_m, 4),
            "footprint_width_m": round(p.footprint_width_m, 4),
            "height_m": round(p.height_m, 4),
        }
        for p in plan.placed
    ]


def _equipment_dims(eq: EquipmentProfile) -> Dict:
    return {
        "internal_length_m": round(eq.internal_length_m, 4),
        "internal_width_m": round(eq.internal_width_m, 4),
        "internal_height_m": round(eq.internal_height_m, 4),
        "max_payload_kg": eq.max_payload_kg,
    }


def _format_ready_plan(plan: dict) -> dict:
    return {
        "id": plan["id"],
        "equipment": plan["equipment"],
        "planned_container_number": plan["planned_container_number"],
        "status": plan["status"],
        "created_at": plan["created_at"],
        "loading_sheet": plan.get("loading_sheet") or "",
        "required_products": json.loads(plan.get("required_products_json") or "[]"),
        "placed_rolls": json.loads(plan.get("placed_rolls_json") or "[]"),
        "equipment_dimensions": json.loads(plan.get("equipment_dimensions_json") or "{}"),
        "admin_notes": plan.get("admin_notes") or "",
    }


# ─── AUTH ────────────────────────────────────────────────────────────────────

@app.post("/auth/login")
async def login(req: LoginRequest):
    user = database.get_user_by_username(req.username)
    if not user or not database.verify_password(req.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = _create_session(user)
    return {
        "token": token,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "full_name": user["full_name"],
            "role": user["role"],
        },
    }


@app.post("/auth/logout")
async def logout(request: Request):
    token = request.headers.get("X-Auth-Token", "")
    if token and token in _sessions:
        del _sessions[token]
    return {"status": "ok"}


@app.get("/auth/me")
async def me(session: Dict = Depends(_require_auth)):
    return {"user": {k: session[k] for k in ("user_id", "username", "full_name", "role")}}


# ─── USERS ───────────────────────────────────────────────────────────────────

@app.get("/users")
async def get_users(session: Dict = Depends(_require_admin)):
    return {"users": database.list_users()}


@app.post("/users")
async def create_user(req: UserCreateRequest, session: Dict = Depends(_require_admin)):
    if database.get_user_by_username(req.username):
        raise HTTPException(status_code=409, detail="Username already exists")
    user = database.add_user(req.username, req.password, req.full_name, req.role)
    return {"user": user}


@app.put("/users/{user_id}")
async def update_user(user_id: int, req: UserUpdateRequest, session: Dict = Depends(_require_admin)):
    user = database.update_user(user_id, req.full_name, req.role, req.active, req.password)
    return {"user": user}


@app.delete("/users/{user_id}")
async def delete_user(user_id: int, session: Dict = Depends(_require_admin)):
    database.delete_user(user_id)
    return {"status": "deleted"}


# ─── OPERATORS ───────────────────────────────────────────────────────────────

@app.get("/operators")
async def get_operators(session: Dict = Depends(_require_admin)):
    return {"operators": database.list_operators()}


@app.post("/operators")
async def create_operator(req: OperatorRequest, session: Dict = Depends(_require_admin)):
    op = database.add_or_update_operator(req.operator_name, req.pin, req.active)
    return {"operator": op}


@app.delete("/operators/{operator_id}")
async def delete_operator(operator_id: int, session: Dict = Depends(_require_admin)):
    database.delete_operator(operator_id)
    return {"status": "deleted"}


# ─── EQUIPMENT ───────────────────────────────────────────────────────────────

@app.get("/equipment_profiles")
async def get_equipment_profiles():
    return {"profiles": database.list_equipment_profiles()}


@app.post("/equipment_profiles")
async def create_equipment_profile(req: EquipmentRequest, session: Dict = Depends(_require_admin)):
    profile = database.add_equipment_profile(
        req.name, req.internal_length_ft, req.internal_width_ft, req.internal_height_ft,
        req.max_payload_kg, req.door_width_ft, req.door_height_ft
    )
    return {"profile": profile}


@app.put("/equipment_profiles/{eq_id}")
async def update_equipment_profile(eq_id: int, req: EquipmentRequest, session: Dict = Depends(_require_admin)):
    profile = database.update_equipment_profile(
        eq_id, name=req.name, internal_length_ft=req.internal_length_ft,
        internal_width_ft=req.internal_width_ft, internal_height_ft=req.internal_height_ft,
        max_payload_kg=req.max_payload_kg, door_width_ft=req.door_width_ft, door_height_ft=req.door_height_ft
    )
    return {"profile": profile}


@app.delete("/equipment_profiles/{eq_id}")
async def delete_equipment_profile(eq_id: int, session: Dict = Depends(_require_admin)):
    database.delete_equipment_profile(eq_id)
    return {"status": "deleted"}


# ─── INVENTORY CRUD ──────────────────────────────────────────────────────────

@app.get("/inventory_records")
async def get_inventory_records(limit: int = 2000):
    rows = database.get_inventory_records_full(limit)
    summary = database.get_inventory_summary()
    return {"rows": rows, "summary": summary}


@app.post("/inventory_records")
async def create_inventory_record(req: InventoryRecordRequest, session: Dict = Depends(_require_admin)):
    record = req.dict()
    result = database.add_inventory_record(record)
    return {"record": result}


@app.put("/inventory_records/{record_id}")
async def update_inventory_record(record_id: int, req: InventoryRecordRequest, session: Dict = Depends(_require_admin)):
    record = req.dict()
    result = database.update_inventory_record(record_id, record)
    return {"record": result}


@app.delete("/inventory_records/{record_id}")
async def delete_inventory_record(record_id: int, session: Dict = Depends(_require_admin)):
    database.delete_inventory_record(record_id)
    return {"status": "deleted"}


# ─── REPORTS ─────────────────────────────────────────────────────────────────

@app.get("/reports/summary")
async def reports_summary():
    return database.get_reports_summary()


@app.get("/reports/daily")
async def reports_daily(days: int = 30):
    return {"data": database.get_daily_loads(days)}


# ─── PLANS ───────────────────────────────────────────────────────────────────

@app.post("/plan")
def create_plan(req: PlanRequest):
    equipment = _get_equipment(req.equipment_type)
    inventory = [
        RollItem(roll_id=r.roll_id, diameter_cm=r.diameter_cm, width_cm=r.width_cm,
                 weight_kg=r.weight_kg, received_date=r.received_date, qty=r.qty,
                 stackable=r.stackable, max_stack=r.max_stack, handling_notes=r.handling_notes)
        for r in req.inventory
    ]
    agent_result = LoadingPlannerOrchestrator().generate(equipment, inventory, count=1)
    if not agent_result.plans:
        raise HTTPException(status_code=422, detail={
            "message": "No loading plan could be generated.",
            "agent_pipeline": {"passed": agent_result.passed, "log": agent_result.agent_log,
                               "warnings": agent_result.warnings, "hard_failures": agent_result.hard_failures},
        })
    plan = agent_result.plans[0]
    sheet = format_loading_sheet(plan)
    return {
        "equipment": equipment.name,
        "equipment_dimensions": _equipment_dims(equipment),
        "max_payload_kg": equipment.max_payload_kg,
        "total_weight_kg": plan.total_weight_kg,
        "payload_utilization_pct": plan.payload_utilization_pct,
        "space_utilization_pct": plan.space_utilization_pct,
        "floor_utilization_pct": plan.floor_utilization_pct,
        "weight_balance": plan.weight_balance,
        "safety_checks": plan.safety_checks,
        "placed_count": len(plan.placed),
        "placed_rolls": _placed_rolls_json(plan),
        "loading_sheet": sheet,
        "required_products": required_products_for_plan(plan),
        "agent_pipeline": {"passed": agent_result.passed, "log": agent_result.agent_log,
                           "warnings": agent_result.warnings, "hard_failures": agent_result.hard_failures},
    }


@app.post("/generate_plans_from_db")
async def generate_plans_from_db(
    equipment_type: str = Form("40FT_CONTAINER"),
    count: int = Form(10),
    agent_notes: str = Form(""),
    priority_constraints: str = Form("[]"),
    container_number_base: str = Form(""),
    container_ids: str = Form("[]"),
):
    equipment = _get_equipment(equipment_type)
    inventory = database.load_inventory_rollitems()
    if not inventory:
        raise HTTPException(status_code=400, detail="No inventory found in database.")

    try:
        parsed_constraints: List[Dict] = json.loads(priority_constraints) if priority_constraints.strip() else []
        if not isinstance(parsed_constraints, list):
            parsed_constraints = []
    except Exception:
        parsed_constraints = []

    agent_result = LoadingPlannerOrchestrator().generate(
        equipment, inventory,
        count=min(int(count), 50),
        agent_notes=agent_notes.strip(),
        priority_constraints=parsed_constraints,
    )

    try:
        parsed_ids: List[str] = json.loads(container_ids) if container_ids.strip() else []
        if not isinstance(parsed_ids, list):
            parsed_ids = []
    except Exception:
        parsed_ids = []

    base = container_number_base.strip()
    total_plans = len(agent_result.plans)

    def _make_container_id(idx: int) -> str:
        # idx is 1-based
        explicit = (parsed_ids[idx - 1] if len(parsed_ids) >= idx else "").strip()
        if explicit:
            return explicit
        if not base:
            return str(idx)
        return base if total_plans == 1 else f"{base}-{idx}"

    plans_out = []
    for idx, plan in enumerate(agent_result.plans, start=1):
        required_products = required_products_for_plan(plan)
        my_constraints = [c for c in parsed_constraints if int(c.get("container", 0)) == idx]
        sheet = format_loading_sheet(plan)
        if agent_notes.strip() or my_constraints:
            header_lines = ["=== AGENT INSTRUCTIONS ==="]
            if agent_notes.strip():
                for line in agent_notes.strip().splitlines():
                    header_lines.append(f"  {line}")
            if my_constraints:
                header_lines.append("  Priority products for this container:")
                for c in my_constraints:
                    header_lines.append(f"    - {c.get('product','?')} x{c.get('qty',1)}")
            header_lines.append("")
            sheet = "\n".join(header_lines) + "\n" + sheet
        plans_out.append({
            "container_number": _make_container_id(idx),
            "equipment": equipment.name,
            "equipment_dimensions": _equipment_dims(equipment),
            "total_weight_kg": plan.total_weight_kg,
            "payload_utilization_pct": round(plan.payload_utilization_pct, 2),
            "space_utilization_pct": round(plan.space_utilization_pct, 2),
            "floor_utilization_pct": round(plan.floor_utilization_pct, 2),
            "weight_balance": plan.weight_balance,
            "safety_checks": plan.safety_checks,
            "placed_count": len(plan.placed),
            "placed_rolls": _placed_rolls_json(plan),
            "loading_sheet": sheet,
            "required_products": required_products,
            "agent_notes": agent_notes.strip(),
            "priority_constraints": my_constraints,
        })

    try:
        saved = database.save_ready_to_ship_plans(equipment.name, plans_out)
        for i, s in enumerate(saved):
            if i < len(plans_out):
                plans_out[i]["ready_plan_id"] = s.get("ready_plan_id")
                rid = s.get("ready_plan_id")
                if rid:
                    database.create_plan_reservations(rid, plans_out[i].get("required_products", []))
    except Exception:
        pass

    return {
        "status": "success",
        "equipment": equipment.name,
        "max_payload_kg": equipment.max_payload_kg,
        "requested_count": count,
        "generated_count": len(plans_out),
        "plans": plans_out,
        "agent_pipeline": {"passed": agent_result.passed, "log": agent_result.agent_log,
                           "warnings": agent_result.warnings, "hard_failures": agent_result.hard_failures},
        "db_summary": database.get_inventory_summary(),
    }


# ─── INVENTORY IMPORT ─────────────────────────────────────────────────────────

@app.post("/import_inventory_xls")
async def import_inventory_xls(file: UploadFile = File(...), sheet_name: str = Form("Feuil1")):
    if not file.filename.lower().endswith(".xls"):
        raise HTTPException(status_code=400, detail="Only .xls files are supported.")

    # pandas/xlrd weigh ~60 MB and are needed by this route alone — importing them
    # lazily keeps the serverless bundle small and the app bootable without them.
    try:
        from core.inventory_loader import load_inventory_from_xls
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Spreadsheet import unavailable on this host ({exc}). "
                   f"Install pandas and xlrd, or paste the inventory as text instead.",
        )

    with tempfile.NamedTemporaryFile(suffix=".xls", delete=False) as tmp:
        contents = await file.read()
        tmp.write(contents)
        tmp_path = tmp.name
    try:
        items = load_inventory_from_xls(tmp_path)
        records = [
            {
                "product_code": "", "product_text": item.roll_id, "roll_id": item.roll_id,
                "lot": "", "order": "", "received_date": item.received_date.isoformat(),
                "diameter_cm": item.diameter_cm, "width_cm": item.width_cm,
                "qty_rolls": item.qty, "weight_kg_per_roll": item.weight_kg,
                "weight_total": item.weight_kg * item.qty, "weight_unit": "kg",
            }
            for item in items
        ]
        count = database.replace_inventory_records(records, file.filename)
        return {"status": "success", "imported_records": count, "db_summary": database.get_inventory_summary()}
    finally:
        Path(tmp_path).unlink(missing_ok=True)


@app.post("/import_inventory_text")
async def import_inventory_text(req: InventoryTextRequest):
    if not req.inventory_text.strip():
        raise HTTPException(status_code=400, detail="Inventory text is required.")
    records = load_inventory_records_from_text(req.inventory_text)
    if not records:
        raise HTTPException(status_code=400, detail="No valid inventory records found in text.")
    count = database.replace_inventory_records(records, req.source_name or "pasted_text")
    return {"status": "success", "inserted_records": count, "db_summary": database.get_inventory_summary()}


@app.get("/inventory_db_xls_view")
async def inventory_db_xls_view(limit: int = 500):
    rows = database.get_inventory_rows_xls_view(limit)
    return {"status": "success", "rows": rows, "summary": database.get_inventory_summary()}


@app.get("/inventory_db_search")
async def inventory_db_search(q: str = "", limit: int = 500):
    if not q.strip():
        raise HTTPException(status_code=400, detail="Search query is required.")
    rows = database.search_inventory_rows_xls_view(q, limit=limit)
    return {"status": "success", "query": q, "rows": rows, "summary": database.get_inventory_summary()}


# ─── OPERATOR WORKFLOW ────────────────────────────────────────────────────────

@app.post("/operator_by_pin")
async def operator_by_pin(req: OperatorPinRequest):
    pin = (req.pin or "").strip()
    if not pin:
        raise HTTPException(status_code=400, detail="PIN is required.")
    operator = database.get_operator_by_pin(pin)
    if not operator:
        raise HTTPException(status_code=401, detail="Invalid operator PIN.")
    return {"status": "success", "operator": operator}


@app.post("/complete_loading")
async def complete_loading(req: CompleteLoadingRequest):
    if not req.container_number.strip():
        raise HTTPException(status_code=400, detail="Container number is required.")
    operator = database.get_operator_by_pin(req.operator_pin)
    if not operator:
        raise HTTPException(status_code=401, detail="Invalid operator PIN.")
    result = database.consume_inventory_for_completed_loading(
        container_number=req.container_number, operator_name=req.operator_name,
        operator_pin=req.operator_pin, started_at=req.started_at, finished_at=req.finished_at,
        required_products=req.required_products, loading_sheet=req.loading_sheet,
        equipment=req.equipment, ready_plan_id=req.ready_plan_id,
        placed_rolls=req.placed_rolls, equipment_dimensions=req.equipment_dimensions,
    )
    return {"status": "success", "container_number": req.container_number,
            "consumed_inventory": result.get("consumed", 0), "db_summary": database.get_inventory_summary()}


@app.get("/loaded_containers")
async def get_loaded_containers(limit: int = 500):
    return {"status": "success", "containers": database.list_loaded_containers(limit)}


@app.get("/ready_to_ship")
async def get_ready_to_ship(limit: int = 500):
    return {"status": "success", "containers": database.list_ready_to_ship_containers(limit)}


@app.get("/ready_plans/pending")
async def get_pending_plans(_user=Depends(_require_admin)):
    plans = database.list_pending_review_plans()
    return {"plans": [_format_ready_plan(p) for p in plans]}


@app.get("/ready_plans/{plan_id}")
async def get_ready_plan(plan_id: int):
    plan = database.get_ready_plan_full(plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found or already loaded.")
    return _format_ready_plan(plan)


@app.post("/ready_plans/{plan_id}/confirm")
async def confirm_ready_plan(plan_id: int, _user=Depends(_require_admin)):
    ok = database.confirm_ready_plan(plan_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Plan not found or not in pending review.")
    return {"status": "confirmed", "plan_id": plan_id}


@app.put("/ready_plans/{plan_id}")
async def update_ready_plan(plan_id: int, req: ReadyPlanUpdateRequest, _user=Depends(_require_admin)):
    database.update_ready_plan_notes(plan_id, req.admin_notes)
    return {"status": "updated"}


@app.delete("/ready_plans/{plan_id}")
async def delete_ready_plan(plan_id: int, _user=Depends(_require_admin)):
    ok = database.delete_ready_plan(plan_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Plan not found or already loaded.")
    return {"status": "success", "deleted_plan_id": plan_id}


# ─── SMART INVENTORY QR ───────────────────────────────────────────────────────
#
# Chain: QR code → camera → SQLite lookup → stock IN/OUT → transaction history
#        → dashboard metrics. Reads are open (same posture as /inventory_records);
#        anything that mutates stock demands a valid operator PIN.

def _authorize_floor_action(request: Request, operator_pin: str) -> str:
    """Accept either an admin session token or a live operator PIN.

    Returns the display name to journal against the movement.
    """
    # 403 rather than 401 on purpose: the shared fetch client treats 401 as an
    # expired dashboard session and bounces to /login, which would throw a floor
    # operator out of a half-finished load.
    pin = (operator_pin or "").strip()
    if pin:
        operator = database.get_operator_by_pin(pin)
        if operator:
            return str(operator.get("operator_name") or "")
        raise HTTPException(status_code=403, detail="Invalid operator PIN.")

    token = request.headers.get("X-Auth-Token") or request.cookies.get("auth_token", "")
    session = _get_session(token)
    if session and session["role"] in ("admin", "dispatcher"):
        return str(session.get("full_name") or session.get("username") or "admin")

    raise HTTPException(status_code=403, detail="Operator PIN or admin session required.")


@app.get("/qr/tags")
async def qr_tags(limit: int = 500):
    tags = qr_inventory.list_tags(limit)
    generation_ok, generation_msg = qr_codes.generation_available()
    barcode_ok, barcode_msg = barcodes.generation_available()
    return {
        "status": "success",
        "tags": tags,
        "count": len(tags),
        "generation_available": generation_ok,
        "generation_message": generation_msg,
        "barcode_available": barcode_ok,
        "barcode_message": barcode_msg,
    }


@app.get("/qr/capabilities")
async def qr_capabilities():
    """What the server can render and decode — the scanner UI adapts to this."""
    qr_ok, qr_msg = qr_codes.generation_available()
    bc_ok, bc_msg = barcodes.generation_available()
    decode_ok, decode_msg = qr_codes.decoding_available()
    engine = qr_codes.decoder_engine()
    return {
        "status": "success",
        "qr_generation": {"available": qr_ok, "message": qr_msg},
        "barcode_generation": {"available": bc_ok, "message": bc_msg, "symbologies": list(barcodes.SYMBOLOGIES)},
        "decoding": {
            "available": decode_ok,
            "message": decode_msg,
            "engine": engine,
            "one_d": engine == "zxing-cpp",
        },
    }


@app.post("/qr/tags/sync")
async def qr_tags_sync(req: QRSyncRequest, request: Request):
    _authorize_floor_action(request, req.operator_pin)
    return {"status": "success", **qr_inventory.sync_tags_from_inventory()}


@app.post("/qr/tags")
async def qr_tag_create(req: QRTagRequest, _user=Depends(_require_admin)):
    try:
        tag = qr_inventory.create_tag(**req.dict())
    except QRError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "success", "tag": tag}


@app.delete("/qr/tags/{code}")
async def qr_tag_delete(code: str, _user=Depends(_require_admin)):
    if not qr_inventory.delete_tag(code):
        raise HTTPException(status_code=404, detail="QR tag not found.")
    return {"status": "deleted", "code": qr_inventory.normalize_code(code)}


@app.post("/qr/tags/{code}/barcode")
async def qr_tag_link_barcode(code: str, req: QRBarcodeLinkRequest, request: Request):
    """Attach a supplier's 1D barcode to a tag so scanning it resolves the product."""
    _authorize_floor_action(request, req.operator_pin)
    try:
        tag = qr_inventory.link_barcode(code, req.barcode)
    except QRError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "success", "tag": tag}


@app.delete("/qr/tags/{code}/barcode")
async def qr_tag_unlink_barcode(code: str, request: Request, operator_pin: str = ""):
    _authorize_floor_action(request, operator_pin)
    try:
        tag = qr_inventory.unlink_barcode(code)
    except QRError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "success", "tag": tag}


@app.get("/qr/barcode/{code}")
async def qr_barcode_image(code: str, symbology: str = "code128", scale: float = 1.0):
    """Code 128 label carrying the same identifier as the tag's QR code."""
    clean = code[:-4] if code.lower().endswith(".png") else code
    resolved = qr_inventory.resolve_scan(clean) or qr_inventory.normalize_code(clean)
    if not resolved:
        raise HTTPException(status_code=400, detail="Invalid barcode payload.")
    try:
        png = barcodes.make_barcode_png(resolved, symbology=symbology, scale=scale)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/qr/label/{code}")
async def qr_label_image(code: str, scale: float = 1.0, title: str = "PAPER ROLL"):
    """A full print-ready roll label: specs, a real QR code and a real Code 128.

    Both symbols are produced by the same libraries the scanner decodes, so a
    label served here is guaranteed readable — unlike a hand-drawn mock-up.
    """
    clean = code[:-4] if code.lower().endswith(".png") else code
    resolved = qr_inventory.resolve_scan(clean) or qr_inventory.normalize_code(clean)
    tag = qr_inventory.get_tag(resolved) if resolved else None
    if not tag:
        raise HTTPException(status_code=404, detail=f"Unknown QR code: {clean}")
    try:
        png = labels.render_roll_label(tag, scale=scale, title=title)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/qr/lookup")
async def qr_lookup(code: str = ""):
    """Resolve a scanned payload — QR code, Code 128 twin or linked supplier barcode.

    Unknown payloads return found=false, never a 500.
    """
    return {"status": "success", **qr_inventory.lookup(code)}


@app.post("/qr/stock")
async def qr_stock(req: QRStockRequest, request: Request):
    operator_name = _authorize_floor_action(request, req.operator_pin)
    try:
        result = qr_inventory.apply_movement(
            code=req.code, movement_type=req.type, quantity=req.quantity,
            operator_name=operator_name, note=req.note,
        )
    except QRError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"status": "success", **result}


@app.get("/qr/transactions")
async def qr_transactions(limit: int = 100, code: str = ""):
    rows = qr_inventory.list_transactions(limit=limit, code=code)
    return {"status": "success", "transactions": rows, "count": len(rows)}


@app.get("/qr/metrics")
async def qr_metrics():
    return {"status": "success", "metrics": qr_inventory.metrics()}


@app.get("/qr/image/{code}")
async def qr_image(code: str, scale: int = 8, border: int = 2):
    """PNG label for a tag. ``code`` may be given with or without a .png suffix."""
    clean = qr_inventory.normalize_code(code[:-4] if code.lower().endswith(".png") else code)
    if not qr_inventory.is_valid_code(clean):
        raise HTTPException(status_code=400, detail="Invalid QR code.")
    try:
        png = qr_codes.make_qr_png(clean, scale=scale, border=border)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/qr/decode")
async def qr_decode(frame: UploadFile = File(...), one_d: bool = True):
    """Server-side decoding for browsers without a native BarcodeDetector.

    Reads QR codes and, when zxing-cpp is installed, every 1D symbology too.
    Payloads are returned verbatim — resolution to a tag happens in /qr/lookup.

    Set ``LP_QR_DEBUG_DIR`` to have every received frame written to disk next to
    its decode result — the fastest way to see what the camera actually sends
    when a label refuses to scan.
    """
    payload = await frame.read()
    try:
        symbols = qr_codes.decode_symbols_from_bytes(payload, one_d=one_d)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    debug_dir = os.environ.get("LP_QR_DEBUG_DIR", "").strip()
    if debug_dir:
        qr_codes.dump_debug_frame(Path(debug_dir), payload, symbols)

    # When nothing decoded, tell the operator *why* — a soft frame and a frame
    # with no label in it need opposite corrections, and guessing wastes minutes.
    sharpness = 0.0 if symbols else qr_codes.frame_sharpness(payload)

    return {
        "status": "success",
        "engine": qr_codes.decoder_engine(),
        "symbols": symbols,
        "codes": [s["value"] for s in symbols],
        "code": symbols[0]["value"] if symbols else None,
        "format": symbols[0]["format"] if symbols else None,
        "sharpness": sharpness,
    }


@app.post("/qr/export")
async def qr_export(req: QRExportRequest, request: Request):
    """Write one QR PNG per tag into ``qr_codes/`` (plus barcodes) for printing."""
    _authorize_floor_action(request, req.operator_pin)
    tags = qr_inventory.list_tags(5000)
    if not tags:
        raise HTTPException(status_code=400, detail="No QR tags yet — sync tags from inventory first.")

    codes = [t["code"] for t in tags]
    try:
        written = qr_codes.write_qr_files(codes, scale=req.scale)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    barcodes_written: List = []
    barcode_error = ""
    if req.include_barcodes:
        try:
            barcodes_written = barcodes.write_barcode_files(codes)
        except (RuntimeError, ValueError) as exc:
            barcode_error = str(exc)

    return {
        "status": "success",
        "written": len(written),
        "directory": str(qr_codes.QR_DIR),
        "files": [p.name for p in written],
        "barcodes_written": len(barcodes_written),
        "barcode_directory": str(barcodes.BARCODE_DIR),
        "barcode_error": barcode_error,
    }


# ─── STATIC FILE ROUTES ───────────────────────────────────────────────────────

def _html(name: str):
    return FileResponse(STATIC_DIR / name, media_type="text/html")


@app.get("/")
async def root():
    return _html("dashboard.html")


@app.get("/login")
async def serve_login():
    return _html("login.html")


@app.get("/dashboard")
async def serve_dashboard():
    return _html("dashboard.html")


@app.get("/inventory-page")
async def serve_inventory():
    return _html("inventory.html")


@app.get("/plan-page")
async def serve_plan():
    return _html("plan.html")


@app.get("/operator")
async def serve_operator():
    return _html("operator.html")


@app.get("/history")
async def serve_history():
    return _html("history.html")


@app.get("/reports")
async def serve_reports():
    return _html("reports.html")


@app.get("/settings")
async def serve_settings():
    return _html("settings.html")


@app.get("/qr-labels")
async def serve_qr_labels():
    return _html("qr_labels.html")


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
