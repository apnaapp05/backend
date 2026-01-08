# FILE: backend/agents/inventory_agent.py

from typing import Dict, Any, List, Optional, Union
from datetime import datetime
import uuid

# Pydantic & SQLAlchemy
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import cast, String

# --- PROJECT IMPORTS ---
from database import SessionLocal
from agents.base_agent import BaseAgent

# CORRECT MODELS IMPORT (Matches backend/models.py)
from models import Inventory, Hospital, Doctor

# ==========================================================
# 1. INPUT/OUTPUT SCHEMAS
# ==========================================================
class InventoryInput(BaseModel):
    user_query: Optional[str] = None
    role: str = "doctor"                # admin | organization | doctor | staff
    user_id: Optional[str] = None       # ID of the user making the request
    organization_id: Optional[str] = None # Fallback/Admin override
    intent: Optional[str] = None        # "view" | "consume" | "restock" | "alerts"
    item_name: Optional[str] = None
    quantity: Optional[int] = None

class InventoryResponse(BaseModel):
    response_text: str
    action_taken: str
    organization_id: Optional[str] = None
    data: Optional[Union[Dict[str, Any], List[Dict[str, Any]]]] = None
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())

# ==========================================================
# 2. INTELLIGENCE ENGINE (Business Logic)
# ==========================================================
class InventoryIntelligence:
    """
    Business Logic for Stock Management.
    Compensates for missing 'threshold' column in DB.
    """
    DEFAULT_THRESHOLD = 10

    @staticmethod
    def calculate_status(quantity: int, threshold: int = DEFAULT_THRESHOLD) -> str:
        if quantity <= 0: return "Critical"
        if quantity <= threshold: return "Low"
        return "Good"

    @staticmethod
    def generate_alerts(items: List[Inventory]) -> List[str]:
        alerts = []
        for item in items:
            # Logic: Check quantity against default threshold or critical status
            if item.quantity <= InventoryIntelligence.DEFAULT_THRESHOLD:
                alerts.append(
                    f"⚠️ **Low Stock:** {item.item_name} (Qty: {item.quantity}). Please restock."
                )
        return alerts

# ==========================================================
# 3. ELITE INVENTORY AGENT
# ==========================================================
class InventoryAgent(BaseAgent):
    """
    Inventory Agent (Final Production Version)
    ------------------------------------------
    ✔ Implements 'process()' to respect BaseAgent architecture.
    ✔ Aligned with 'Inventory' model (item_name, status).
    ✔ Robust UUID handling for PostgreSQL.
    """

    def __init__(self, db: Session = None):
        super().__init__("inventory")
        self.db = db if db else SessionLocal()

    def _get_hospital(self, user_id: Optional[str], role: str, provided_org_id: Optional[str]) -> Optional[Hospital]:
        hospital = None
        
        # 1. Resolve via Doctor User ID
        if user_id and role == "doctor":
            try:
                # UUID Handling: Cast column to String for comparison to avoid type errors
                doctor = self.db.query(Doctor).filter(cast(Doctor.user_id, String) == str(user_id)).first()
                if doctor:
                    hospital = self.db.query(Hospital).filter(Hospital.id == doctor.hospital_id).first()
            except Exception as e:
                # Log internally or print for debug
                print(f"[InventoryAgent] Context Resolution Error: {e}")

        # 2. Explicit Org ID (Admin Override)
        if not hospital and provided_org_id:
            try:
                hospital = self.db.query(Hospital).filter(cast(Hospital.id, String) == str(provided_org_id)).first()
            except:
                pass

        # 3. Fallback (MVP Logic - Default to first hospital if no context)
        if not hospital:
            hospital = self.db.query(Hospital).first()

        return hospital

    # --- MAIN EXECUTION METHOD (Renamed to 'process' from 'execute') ---
    async def process(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Main logic handler called by BaseAgent.execute().
        """
        # 1. Validate Input
        try:
            if isinstance(payload, dict):
                valid_keys = InventoryInput.model_fields.keys()
                filtered = {k: v for k, v in payload.items() if k in valid_keys}
                data = InventoryInput(**filtered)
            else:
                data = payload
        except Exception as e:
            return self._error_response(f"Input validation error: {str(e)}")

        # 2. Context Resolution
        hospital = self._get_hospital(data.user_id, data.role, data.organization_id)
        if not hospital:
            return self._error_response("Could not determine which hospital/organization you are referring to.")
        
        hospital_id = str(hospital.id)

        # 3. Intent Detection
        if not data.intent:
            query = (data.user_query or "").lower()
            if any(w in query for w in ["add", "buy", "restock", "supply", "purchase"]):
                data.intent = "restock"
            elif any(w in query for w in ["use", "consume", "take", "remove", "minus"]):
                data.intent = "consume"
            elif any(w in query for w in ["alert", "warning", "low", "critical"]):
                data.intent = "alerts"
            else:
                data.intent = "view"

        # 4. Routing
        try:
            if data.intent == "view":
                return self._view_inventory(hospital_id, data.item_name)
            elif data.intent == "consume":
                return self._update_stock(hospital_id, data, "consume")
            elif data.intent == "restock":
                return self._update_stock(hospital_id, data, "restock")
            elif data.intent == "alerts":
                return self._check_alerts(hospital_id)
            else:
                return self._error_response("Unknown inventory command.")
        except SQLAlchemyError as e:
            self.db.rollback()
            return self._error_response(f"Database error: {str(e)}")

    # ------------------------------------------------------
    # 🔍 HANDLER: VIEW
    # ------------------------------------------------------
    def _view_inventory(self, hospital_id: str, item_name: Optional[str]) -> Dict[str, Any]:
        # Cast UUID to string for robust filtering
        query = self.db.query(Inventory).filter(cast(Inventory.hospital_id, String) == hospital_id)
        
        if item_name:
            query = query.filter(Inventory.item_name.ilike(f"%{item_name}%"))
        
        items = query.all()
        
        if not items:
            msg = f"No items found matching '{item_name}'." if item_name else "The inventory is currently empty."
            return InventoryResponse(
                response_text=msg,
                action_taken="view_empty",
                organization_id=hospital_id,
                data=[]
            ).dict()

        report_lines = []
        structured_data = []
        
        for item in items:
            # Dynamic status calculation
            status = InventoryIntelligence.calculate_status(item.quantity)
            icon = "🟢" if status == "Good" else "🔴"
            
            report_lines.append(f"{icon} **{item.item_name}**: {item.quantity} {item.unit} ({status})")
            structured_data.append({
                "id": str(item.id),
                "name": item.item_name,
                "quantity": item.quantity,
                "status": status,
                "unit": item.unit
            })

        header = f"📦 **Search: '{item_name}'**\n" if item_name else "📦 **Current Inventory:**\n"
        full_text = header + "\n".join(report_lines)

        return InventoryResponse(
            response_text=full_text,
            action_taken="view_inventory",
            organization_id=hospital_id,
            data=structured_data
        ).dict()

    # ------------------------------------------------------
    # 📉📈 HANDLER: CONSUME / RESTOCK
    # ------------------------------------------------------
    def _update_stock(self, hospital_id: str, data: InventoryInput, operation: str) -> Dict[str, Any]:
        if not data.item_name or not data.quantity:
            return self._error_response("I need the item name and quantity.")

        item = self.db.query(Inventory).filter(
            cast(Inventory.hospital_id, String) == hospital_id,
            Inventory.item_name.ilike(data.item_name)
        ).first()

        # Handle Missing Item
        if not item:
            if operation == "consume":
                return self._error_response(f"Item '{data.item_name}' not found.")
            else:
                # Restock logic: Create new item if not exists
                # IMPORTANT: Convert string UUID back to UUID object for insertion if using standard UUID type
                try:
                    h_uuid = uuid.UUID(hospital_id)
                except:
                    # Fallback if it's already a UUID obj or weird format (should be handled by cast above generally)
                    h_uuid = hospital_id 

                item = Inventory(
                    hospital_id=h_uuid,
                    item_name=data.item_name,
                    quantity=0,
                    unit="pcs",
                    status="Good"
                )
                self.db.add(item)
                self.db.flush() # Generate ID

        # Update Logic
        if operation == "consume":
            if item.quantity < data.quantity:
                return self._error_response(f"Insufficient stock! Only {item.quantity} available.")
            item.quantity -= data.quantity
        else: # restock
            item.quantity += data.quantity

        # Update Status Column
        item.status = InventoryIntelligence.calculate_status(item.quantity)
        self.db.commit()

        action_verb = "consumed" if operation == "consume" else "added"
        response_msg = f"✅ Successfully {action_verb} {data.quantity} units.\n**{item.item_name}**: {item.quantity} (Status: {item.status})"

        return InventoryResponse(
            response_text=response_msg,
            action_taken=f"{operation}_success",
            organization_id=hospital_id,
            data={
                "item_id": str(item.id), 
                "name": item.item_name, 
                "new_qty": item.quantity, 
                "status": item.status
            }
        ).dict()

    # ------------------------------------------------------
    # ⚠️ HANDLER: ALERTS
    # ------------------------------------------------------
    def _check_alerts(self, hospital_id: str) -> Dict[str, Any]:
        items = self.db.query(Inventory).filter(cast(Inventory.hospital_id, String) == hospital_id).all()
        alerts = InventoryIntelligence.generate_alerts(items)

        if not alerts:
            return InventoryResponse(
                response_text="✅ All stock levels look good! No alerts.",
                action_taken="no_alerts",
                organization_id=hospital_id,
                data=[]
            ).dict()

        return InventoryResponse(
            response_text="⚠️ **Inventory Alerts:**\n" + "\n".join(alerts),
            action_taken="show_alerts",
            organization_id=hospital_id,
            data=alerts
        ).dict()

    def _error_response(self, message: str) -> Dict[str, Any]:
        return InventoryResponse(
            response_text=message,
            action_taken="error",
            data={}
        ).dict()