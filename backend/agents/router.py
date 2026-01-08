# FILE: backend/agents/router.py

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session
from typing import Dict, Any, Optional, List
from pydantic import BaseModel
import logging

# --- PROJECT IMPORTS ---
from database import SessionLocal
# Import Specialist Agents
from agents.appointment_agent import AppointmentAgent
from agents.inventory_agent import InventoryAgent
from agents.revenue_agent import RevenueAgent
from agents.case_agent import CaseAgent
from agents.medical_agent import MedicalAgent

# --- LOGGING SETUP ---
logger = logging.getLogger("AgentRouter")
logging.basicConfig(level=logging.INFO)

# --- FASTAPI ROUTER SETUP ---
agent_router = APIRouter(prefix="/api/agent", tags=["AI Agents"])

# ==========================================================
# 1. DATA MODELS
# ==========================================================
class ChatRequest(BaseModel):
    message: str
    user_id: str
    user_role: str = "patient" # patient | doctor | admin | organization
    agent_type: Optional[str] = None 
    context: Dict[str, Any] = {}

class AgentResponse(BaseModel):
    status: str
    agent_used: str
    response_text: str
    action_taken: str
    data: Optional[Dict[str, Any]] = None
    ui_component: Optional[str] = None

# ==========================================================
# 2. THE AGENT ROUTER (THE BRAIN)
# ==========================================================
class AgentRouter:
    """
    ELITE INTELLIGENCE ROUTER
    -------------------------
    The central nervous system. 
    Orchestrates Intent Detection, Safety Checks, and Agent Dispatch.
    """

    def __init__(self, db: Session):
        """
        Initializes all specialist agents with the current DB session.
        This enables Dependency Injection (Version B architecture).
        """
        self.db = db
        self.agents = {
            "appointment": AppointmentAgent(db),
            "inventory": InventoryAgent(db),
            "revenue": RevenueAgent(db),
            "case_tracking": CaseAgent(db),
            "medical": MedicalAgent(db), # General Triage & LLM
        }

    async def route(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Main routing logic.
        1. Safety Check (Pre-emptive)
        2. Intent Detection (NLP)
        3. Dispatch to Specialist
        """
        user_query = payload.get("user_query", "").lower()
        agent_type = payload.get("agent_type")
        user_role = payload.get("role", "patient")

        # --- PHASE 1: SAFETY GUARDRAILS (From Ver A & B) ---
        # Immediate triage before any complex logic
        emergency_keywords = [
            "bleeding heavily", "severe pain", "swelling", "difficulty breathing", 
            "trauma", "heart attack", "unconscious", "stroke"
        ]
        if any(k in user_query for k in emergency_keywords):
            return {
                "response_text": "🚨 **EMERGENCY ALERT:** This sounds like a medical emergency. Please call Emergency Services (911) or go to the nearest ER immediately. I have flagged this for the doctor.",
                "action_taken": "escalate_emergency",
                "ui_component": "emergency_banner",
                "status": "escalated",
                "agent_used": "system_safety"
            }

        # --- PHASE 2: TARGET RESOLUTION ---
        target_agent_key = agent_type

        # If no explicit agent is requested, use Intent Detection
        if not target_agent_key:
            target_agent_key = self._detect_intent(user_query, user_role)

        # --- PHASE 3: DISPATCH ---
        agent = self.agents.get(target_agent_key)
        
        # Fallback to Medical Agent if specific agent is missing or detection failed
        if not agent:
            logger.info(f"Target '{target_agent_key}' not found. Falling back to Medical Agent.")
            agent = self.agents["medical"]
            target_agent_key = "medical"

        try:
            logger.info(f"Dispatching to Agent: {target_agent_key.upper()}")
            
            # Execute the agent (Standardized 'execute' from BaseAgent)
            response = await agent.execute(payload)
            
            # Format and Return
            return self._format_response(
                status="success", 
                data=response, 
                agent=target_agent_key
            )

        except Exception as e:
            logger.error(f"Router Dispatch Error: {e}", exc_info=True)
            return self._format_response(
                status="error",
                message="Internal System Error",
                data={
                    "response_text": "I encountered an internal error while processing your request. Please try again.",
                    "action_taken": "error",
                    "debug_info": str(e)
                },
                agent="system"
            )

    def _detect_intent(self, query: str, role: str) -> str:
        """
        NLP Logic to classify user intent.
        Merges Admin/Org logic (Ver A) with Patient logic (Ver B).
        """
        query = query.lower()

        # 1. Appointment Intents (Universal)
        booking_keywords = ["book", "appointment", "schedule", "slot", "visit", "reschedule", "cancel", "availability"]
        if any(w in query for w in booking_keywords):
            return "appointment"

        # 2. Restricted Intents (Doctor/Admin/Org)
        if role in ["doctor", "admin", "organization", "staff"]:
            # Inventory
            if any(w in query for w in ["stock", "inventory", "supply", "order", "quantity", "glove", "mask", "material"]):
                return "inventory"
            
            # Revenue/Finance
            if any(w in query for w in ["revenue", "sales", "income", "profit", "finance", "report", "money", "earn"]):
                return "revenue"
            
            # Case Tracking
            if any(w in query for w in ["lab", "status", "case", "delivery", "technician", "crown", "bridge"]):
                return "case_tracking"

        # 3. Medical/General Intents (Default Fallback)
        # Includes: "pain", "symptom", "advice", "care", "eat", "brushing"
        return "medical"

    def _format_response(self, status: str, data: Dict = None, agent: str = "system", message: str = "") -> Dict:
        """
        Standardizes the output for the Frontend.
        """
        if not data: data = {}
        return {
            "status": status,
            "agent_used": agent,
            "response_text": data.get("response_text", message),
            "action_taken": data.get("action_taken", "none"),
            "ui_component": data.get("ui_component", None),
            "data": data # Pass full raw data for specific UI handling (charts, tables)
        }

# ==========================================================
# 3. FASTAPI DEPENDENCY & ENDPOINT
# ==========================================================

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@agent_router.post("/chat", response_model=AgentResponse)
async def chat_with_agent(
    request: ChatRequest, 
    db: Session = Depends(get_db)
):
    """
    API Endpoint for the Chat Interface.
    Instantiates the Router with the DB session and processes the message.
    """
    # 1. Initialize Router with injected DB
    router = AgentRouter(db)

    # 2. Construct Payload (Standardized Format)
    payload = {
        "user_query": request.message,
        "user_id": request.user_id,
        "role": request.user_role,
        "agent_type": request.agent_type,
        "context": request.context,
        # Helper fields for specific agents
        "organization_id": request.context.get("organization_id"),
        "doctor_id": request.context.get("doctor_id")
    }

    # 3. Route & Execute
    response = await router.route(payload)

    return response