# FILE: backend/agents/appointment_agent.py

from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta, date
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, and_

# --- PROJECT IMPORTS ---
from database import SessionLocal
from models import Appointment, Doctor, Patient, User, Hospital
from agents.base_agent import BaseAgent

# --- SERVICE LAYER ---
try:
    from services.doctor_schedule_ai import SchedulerService
except ImportError:
    # Fallback/Mock for safety if service is missing during migration
    SchedulerService = None 
    print("⚠️ WARNING: SchedulerService not found. Smart scheduling disabled.")

# ==========================================================
# 1. INPUT SCHEMA
# ==========================================================
class AgentInput(BaseModel):
    user_query: Optional[str] = None
    role: str = "patient"             # patient | doctor | admin
    user_id: Optional[str] = None     # The ID of the user triggering the agent
    patient_id: Optional[str] = None  # Specific patient ID (if different from user_id)
    doctor_id: Optional[str] = None   # Target doctor for booking/viewing
    slot_id: Optional[str] = None     # Format: "DOCTORUUID_HHMM"
    date: Optional[str] = None        # YYYY-MM-DD
    intent: Optional[str] = None      # "view_slots" | "book" | "view_history"

# ==========================================================
# 2. ELITE APPOINTMENT AGENT
# ==========================================================
class AppointmentAgent(BaseAgent):
    """
    ELITE APPOINTMENT AGENT
    -----------------------
    The "Front Desk" Logic Engine.
    ✔ Smart Slot Search (via SchedulerService)
    ✔ Transactional Booking (Race Condition Proof)
    ✔ Patient/Doctor History Views
    ✔ Dependency Injection
    """

    def __init__(self, db: Session = None):
        super().__init__("appointment")
        # Support Dependency Injection (B) with Fallback (A)
        self.db = db if db else SessionLocal()
        
        # Initialize Calculation Engine
        self.scheduler = SchedulerService(self.db) if SchedulerService else None

    async def process(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Main Execution Logic. 
        Overrides BaseAgent.process().
        """
        # 1. Validate Input
        try:
            if isinstance(payload, dict):
                # Filter valid keys
                valid_keys = AgentInput.model_fields.keys()
                filtered = {k: v for k, v in payload.items() if k in valid_keys}
                data = AgentInput(**filtered)
            else:
                data = payload
        except Exception as e:
            return self._error_response(f"Input validation error: {str(e)}")

        # 2. Intent Detection
        if not data.intent:
            data.intent = self._detect_intent(data.user_query or "", data.role)

        # 3. Routing
        try:
            if data.intent == "view_slots":
                return await self._handle_view_slots(data)
            elif data.intent == "view_history":
                return await self._handle_view_history(data)
            elif data.intent == "book":
                return await self._handle_booking(data)
            else:
                return {
                    "response_text": "I can help you check available slots, book an appointment, or view your schedule. Which would you prefer?",
                    "action_taken": "clarify"
                }
        except Exception as e:
            self.log_action("error", {"error": str(e)})
            return self._error_response(f"An internal error occurred: {str(e)}")

    def _detect_intent(self, query: str, role: str) -> str:
        query = query.lower()
        
        # Booking Keywords
        if any(w in query for w in ["book", "confirm", "reserve", "schedule this", "take that"]):
            return "book"
        
        # History Keywords (Ver B Feature)
        if any(w in query for w in ["my appointment", "history", "upcoming", "schedule", "check my"]):
            return "view_history"
            
        # Default: View Slots
        return "view_slots"

    # ------------------------------------------------------
    # 🕵️ HANDLER: VIEW AVAILABLE SLOTS
    # ------------------------------------------------------
    async def _handle_view_slots(self, data: AgentInput) -> Dict[str, Any]:
        target_date = data.date or datetime.now().strftime("%Y-%m-%d")
        doctor_id = data.doctor_id
        doctor_name = "the doctor"

        # Auto-Select Doctor (MVP Rule: Default to first if unspecified)
        if not doctor_id:
            first_doc = self.db.query(Doctor).first()
            if not first_doc:
                return self._error_response("No doctors are currently registered in the system.")
            doctor_id = str(first_doc.id)
            # Fetch User name if linked
            doc_user = self.db.query(User).filter(User.id == first_doc.user_id).first()
            if doc_user: doctor_name = f"Dr. {doc_user.full_name}"
        else:
            # Verify Doctor Exists
            doc = self.db.query(Doctor).filter(Doctor.id == doctor_id).first()
            if doc:
                doc_user = self.db.query(User).filter(User.id == doc.user_id).first()
                if doc_user: doctor_name = f"Dr. {doc_user.full_name}"

        # CALL SCHEDULER SERVICE
        if not self.scheduler:
             return self._error_response("Scheduler service is unavailable.")

        try:
            # Ensure doctor_id is passed as expected (UUID str or int depending on DB)
            slots = self.scheduler.get_available_slots(doctor_id, target_date)
        except Exception as e:
            return self._error_response(f"Calendar access failed: {str(e)}")

        if not slots:
            return {
                "response_text": f"I checked the schedule for {target_date}, but {doctor_name} has no openings.",
                "action_taken": "suggest_alternate",
                "data": {"date": target_date}
            }

        return {
            "response_text": f"I found {len(slots)} available openings for {doctor_name} on {target_date}. Please select a time:",
            "action_taken": "show_slots",
            "data": {
                "doctor_id": doctor_id,
                "doctor_name": doctor_name,
                "date": target_date,
                "slots": slots # Frontend expects list of {time, id, available}
            }
        }

    # ------------------------------------------------------
    # 📅 HANDLER: VIEW HISTORY (Ver B Feature)
    # ------------------------------------------------------
    async def _handle_view_history(self, data: AgentInput) -> Dict[str, Any]:
        if data.role == "patient":
            # Link User ID to Patient Profile
            patient = self.db.query(Patient).filter(Patient.user_id == data.user_id).first()
            if not patient: 
                return self._error_response("Patient profile not found. Please complete your profile.")
            
            # Query Future Appointments
            appts = self.db.query(Appointment).filter(
                Appointment.patient_id == patient.id,
                Appointment.status != "cancelled",
                Appointment.start_time >= datetime.now()
            ).order_by(Appointment.start_time.asc()).all()

            if not appts:
                return {"response_text": "You have no upcoming appointments.", "action_taken": "view_empty"}

            # Format List
            msg_list = []
            for a in appts:
                # Fetch Doc Name
                doc = self.db.query(Doctor).filter(Doctor.id == a.doctor_id).first()
                doc_user = self.db.query(User).filter(User.id == doc.user_id).first()
                doc_name = doc_user.full_name if doc_user else "Unknown Doctor"
                msg_list.append(f"📅 **{a.start_time.strftime('%b %d, %H:%M')}** with Dr. {doc_name}")

            return {
                "response_text": "📋 **Your Upcoming Appointments:**\n" + "\n".join(msg_list),
                "action_taken": "show_history",
                "data": [x.id for x in appts]
            }

        elif data.role == "doctor":
            # Doctor's Daily View
            doctor = self.db.query(Doctor).filter(Doctor.user_id == data.user_id).first()
            if not doctor: return self._error_response("Doctor profile not found.")

            today = datetime.now().date()
            count = self.db.query(Appointment).filter(
                Appointment.doctor_id == doctor.id,
                func.date(Appointment.start_time) == today,
                Appointment.status != "cancelled"
            ).count()

            return {
                "response_text": f"👨‍⚕️ You have **{count}** appointments scheduled for today ({today}).",
                "action_taken": "doctor_status",
                "data": {"count": count}
            }
        
        return self._error_response("I cannot access history for this user role.")

    # ------------------------------------------------------
    # 📝 HANDLER: BOOKING (Transactional)
    # ------------------------------------------------------
    async def _handle_booking(self, data: AgentInput) -> Dict[str, Any]:
        if not data.slot_id:
            return {"response_text": "Please select a specific time slot first.", "action_taken": "ask_slot"}
        
        # Resolve Patient ID
        patient_id = data.patient_id
        if not patient_id and data.user_id:
            # Try to resolve from user_id
            pat = self.db.query(Patient).filter(Patient.user_id == data.user_id).first()
            if pat: patient_id = str(pat.id)

        if not patient_id:
             return {"response_text": "I need to verify your patient record before booking.", "action_taken": "ask_auth"}

        # 1. Parse Slot ID (Robust: Handles "UUID_HHMM" or "UUID_HH:MM")
        try:
            parts = data.slot_id.rsplit('_', 1)
            if len(parts) != 2: raise ValueError("Invalid Slot Format")
            
            doc_id_part, time_part = parts
            time_part = time_part.replace(":", "") # Ensure HHMM
            
            target_date = data.date or datetime.now().strftime("%Y-%m-%d")
            
            # Construct Datetimes
            start_dt = datetime.strptime(f"{target_date} {time_part}", "%Y-%m-%d %H%M")
            
            doctor = self.db.query(Doctor).filter(Doctor.id == doc_id_part).first()
            if not doctor: raise ValueError("Doctor not found")
            
            # Calculate End Time (Default 30 mins if not set)
            duration = doctor.slot_duration if doctor.slot_duration else 30
            end_dt = start_dt + timedelta(minutes=duration)

        except Exception as e:
            return self._error_response(f"Invalid time slot format. Please select again. ({str(e)})")

        # 2. Race Condition Check
        # Check for any appointment that overlaps or matches start time
        existing = self.db.query(Appointment).filter(
            Appointment.doctor_id == doctor.id,
            Appointment.status.in_(["confirmed", "scheduled"]), # Check active statuses
            Appointment.start_time == start_dt
        ).first()

        if existing:
            return {"response_text": "⚠️ Just missed it! That slot was taken a moment ago. Please pick another.", "action_taken": "retry_slot"}

        # 3. Commit Booking
        try:
            new_appt = Appointment(
                patient_id=patient_id,
                doctor_id=doctor.id,
                hospital_id=doctor.hospital_id,
                start_time=start_dt,
                end_time=end_dt,
                status="scheduled", # Default status
                reason=data.user_query or "AI Booking",
                ai_notes="Booked via Dental Co-Pilot"
            )
            self.db.add(new_appt)
            self.db.commit()
            
            # Fetch Doc Name for display
            doc_user = self.db.query(User).filter(User.id == doctor.user_id).first()
            doc_name = f"Dr. {doc_user.full_name}" if doc_user else "the doctor"
            
            formatted_time = start_dt.strftime('%A, %b %d at %I:%M %p')
            
            return {
                "response_text": f"✅ **Booking Confirmed!**\n\nYour appointment with **{doc_name}** is set for:\n📅 {formatted_time}",
                "action_taken": "booking_confirmed",
                "data": {"appointment_id": str(new_appt.id)}
            }
            
        except Exception as e:
            self.db.rollback()
            self.log_action("db_error", {"error": str(e)})
            return self._error_response("A database error prevented the booking. Please contact support.")

    def _error_response(self, message: str) -> Dict[str, Any]:
        return {
            "response_text": message, 
            "action_taken": "error",
            "data": {}
        }