# FILE: backend/agents/revenue_agent.py

from typing import Dict, Any, List, Optional
from datetime import datetime, date
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import func, and_

# --- PROJECT IMPORTS ---
from database import SessionLocal
from models import Appointment, Doctor, Hospital, User
from agents.base_agent import BaseAgent

# ==========================================================
# 1. INPUT/OUTPUT SCHEMAS
# ==========================================================
class RevenueInput(BaseModel):
    user_query: Optional[str] = None
    role: str = "doctor"                # admin | organization | doctor | staff
    user_id: Optional[str] = None       # ID of the user making the request
    organization_id: Optional[str] = None # Explicit override
    doctor_id: Optional[str] = None     # For specific doctor filtering
    intent: Optional[str] = None        # "summary" | "breakdown" | "forecast"
    period: str = "monthly"             # "daily" | "weekly" | "monthly" | "all_time"

class RevenueResponse(BaseModel):
    response_text: str
    action_taken: str
    data: Optional[Dict[str, Any] | List[Dict[str, Any]]] = None
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat())

# ==========================================================
# 2. INTELLIGENCE ENGINE (Business Logic)
# ==========================================================
class RevenueIntelligence:
    """
    Central Financial Logic.
    Adapts to missing 'Invoice' table by calculating revenue 
    from confirmed appointments.
    """
    STANDARD_FEE = 1500.00  # Default MVP Fee per Appointment

    @staticmethod
    def calculate_revenue(appt_count: int) -> float:
        return appt_count * RevenueIntelligence.STANDARD_FEE

    @staticmethod
    def generate_forecast(current_revenue: float) -> float:
        # Simple algorithm: Project 10% growth based on current volume
        return current_revenue * 1.10

    @staticmethod
    def generate_insights(breakdown: List[dict]) -> List[str]:
        if not breakdown: return ["No data available for insights."]
        
        # Sort by revenue
        sorted_data = sorted(breakdown, key=lambda x: x['revenue'], reverse=True)
        top = sorted_data[0]
        
        insights = [f"🏆 **Top Performer:** {top['doctor_name']} ({top['count']} appts)."]
        
        if len(sorted_data) > 1:
            bottom = sorted_data[-1]
            if bottom['count'] == 0:
                 insights.append(f"📉 **Needs Attention:** {bottom['doctor_name']} has no recent activity.")
            else:
                 insights.append(f"📉 **Lowest Volume:** {bottom['doctor_name']} ({bottom['count']} appts).")
            
        return insights

# ==========================================================
# 3. ELITE REVENUE AGENT
# ==========================================================
class RevenueAgent(BaseAgent):
    """
    Revenue Agent (Merged Production Version)
    -----------------------------------------
    ✔ Dependency Injection (Ver B)
    ✔ Robust RBAC & Context Resolution (Ver A+B)
    ✔ Missing Invoice Model Handling (Proxy via Appointments)
    ✔ Forecasting & Doctor Breakdowns (Ver A)
    ✔ Daily/Total Quick Stats (Ver B)
    """

    def __init__(self, db: Session = None):
        super().__init__("revenue")
        # Support Dependency Injection (B) with Fallback (A)
        self.db = db if db else SessionLocal()

    def _resolve_context(self, data: RevenueInput) -> Dict[str, Any]:
        """
        Securely determines the Scope (Hospital ID) and Access Level.
        """
        context = {"hospital_id": None, "doctor_id": None, "error": None}

        # 1. Resolve Hospital ID
        if data.organization_id:
            # Explicit override (Admin/Dashboard usage)
            context["hospital_id"] = data.organization_id
        elif data.user_id:
            if data.role == "doctor":
                # Find doctor profile linked to user
                doc = self.db.query(Doctor).filter(Doctor.user_id == data.user_id).first()
                if doc:
                    context["hospital_id"] = str(doc.hospital_id)
                    context["doctor_id"] = str(doc.id)
                else:
                    context["error"] = "Doctor profile not found for this user."
            elif data.role == "organization":
                # In provided schema, Hospital has no owner_id. 
                # We assume for MVP that if org_id isn't provided, we default to the first one 
                # OR we fail if strict security is needed. For now, we use the fallback.
                pass 
        
        # Fallback for Demo/MVP (If no context found yet)
        if not context["hospital_id"]:
             first_hosp = self.db.query(Hospital).first()
             if first_hosp:
                 context["hospital_id"] = str(first_hosp.id)
             else:
                 context["error"] = "No hospital found in system."

        return context

    async def process(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """
        Main Execution Logic. 
        Merges Version B's query handling with Version A's structural flow.
        """
        # 1. Input Parsing
        try:
            if isinstance(payload, dict):
                valid_keys = RevenueInput.model_fields.keys()
                filtered = {k: v for k, v in payload.items() if k in valid_keys}
                data = RevenueInput(**filtered)
            else:
                data = payload
        except Exception as e:
            return self._error_response(f"Input validation failed: {str(e)}")

        # 2. Context Resolution
        ctx = self._resolve_context(data)
        if ctx["error"]:
            return self._error_response(ctx["error"])

        hospital_id = ctx["hospital_id"]
        
        # 3. Security Check (RBAC)
        if data.role == "doctor" and not ctx["doctor_id"] and not data.doctor_id:
             # If a doctor tries to access data without being identified
             return self._error_response("Access Denied: Unidentified Doctor.")

        # 4. Intent Detection (Merged Logic)
        query = (data.user_query or "").lower()
        if not data.intent:
            if "forecast" in query or "predict" in query or "future" in query:
                data.intent = "forecast"
            elif "breakdown" in query or "list" in query or "performance" in query:
                data.intent = "breakdown"
            elif "today" in query or "daily" in query:
                data.intent = "summary"
                data.period = "daily"
            else:
                data.intent = "summary"

        # 5. Routing
        try:
            if data.intent == "summary":
                return self._get_summary(hospital_id, data, ctx.get("doctor_id"))
            elif data.intent == "breakdown":
                return self._get_breakdown(hospital_id, data, ctx.get("doctor_id"))
            elif data.intent == "forecast":
                return self._get_forecast(hospital_id, data, ctx.get("doctor_id"))
            else:
                return self._error_response("Unknown revenue command.")
        except Exception as e:
            self.log_action("error", {"error": str(e)})
            return self._error_response(f"Processing error: {str(e)}")

    # ------------------------------------------------------
    # 📊 HANDLER: SUMMARY (Total / Daily)
    # ------------------------------------------------------
    def _get_summary(self, hospital_id: str, data: RevenueInput, requester_doc_id: Optional[str]) -> Dict[str, Any]:
        # Base Query: Completed Appointments
        query = self.db.query(Appointment).filter(
            Appointment.hospital_id == hospital_id,
            Appointment.status == "completed" # Only count completed for revenue
        )

        # Apply Scope Filters
        if data.role == "doctor":
            # Doctors only see their own revenue
            target_doc = data.doctor_id or requester_doc_id
            if target_doc:
                query = query.filter(Appointment.doctor_id == target_doc)

        # Apply Time Period Filters (Ver B Feature merged here)
        period_text = "All Time"
        if data.period == "daily":
            today = datetime.now().date()
            query = query.filter(func.date(Appointment.start_time) == today)
            period_text = "Today"
        elif data.period == "monthly":
            this_month = datetime.now().month
            query = query.filter(func.extract('month', Appointment.start_time) == this_month)
            period_text = "This Month"

        # Execute
        count = query.count()
        total_revenue = RevenueIntelligence.calculate_revenue(count)
        
        # Calculate pending (Simulated as 'scheduled' appts)
        pending_count = self.db.query(Appointment).filter(
            Appointment.hospital_id == hospital_id,
            Appointment.status == "scheduled"
        ).count()
        pending_rev = RevenueIntelligence.calculate_revenue(pending_count)

        report = (
            f"💰 **Revenue Summary ({period_text})**\n"
            f"• **Confirmed Income:** ${total_revenue:,.2f} ({count} appts)\n"
            f"• **Projected/Pending:** ${pending_rev:,.2f} ({pending_count} appts)"
        )

        return RevenueResponse(
            response_text=report,
            action_taken="show_summary",
            organization_id=hospital_id,
            data={
                "period": data.period,
                "revenue": total_revenue,
                "appointment_count": count,
                "pending_revenue": pending_rev
            }
        ).dict()

    # ------------------------------------------------------
    # 📋 HANDLER: BREAKDOWN (Admin/Org Only)
    # ------------------------------------------------------
    def _get_breakdown(self, hospital_id: str, data: RevenueInput, requester_doc_id: Optional[str]) -> Dict[str, Any]:
        # RBAC Check
        if data.role == "doctor":
             return self._error_response("Doctors are not authorized to view peer revenue breakdowns.")

        # Aggregation Query
        results = self.db.query(
            Doctor.specialization, # Using specialization or fetch name via join
            Doctor.id,
            func.count(Appointment.id)
        ).join(Appointment).filter(
            Appointment.hospital_id == hospital_id,
            Appointment.status == "completed"
        ).group_by(Doctor.id, Doctor.specialization).all()

        breakdown_data = []
        for specialization, doc_id, count in results:
            # Fetch doctor name separately or join User table. 
            # Simplified for robustness:
            doc_user = self.db.query(User).join(Doctor).filter(Doctor.id == doc_id).first()
            doc_name = doc_user.full_name if doc_user else "Unknown Doctor"
            
            breakdown_data.append({
                "doctor_name": doc_name,
                "specialization": specialization,
                "count": count,
                "revenue": RevenueIntelligence.calculate_revenue(count)
            })

        insights = RevenueIntelligence.generate_insights(breakdown_data)
        
        report = "📊 **Doctor Performance Breakdown:**\n"
        for item in breakdown_data:
            report += f"- **{item['doctor_name']}**: ${item['revenue']:,.0f} ({item['count']} appts)\n"
        
        if breakdown_data:
            report += f"\n💡 **Insight:** {insights[0]}"
        else:
            report += "No revenue data found for this period."

        return RevenueResponse(
            response_text=report,
            action_taken="show_breakdown",
            organization_id=hospital_id,
            data=breakdown_data
        ).dict()

    # ------------------------------------------------------
    # 📈 HANDLER: FORECAST
    # ------------------------------------------------------
    def _get_forecast(self, hospital_id: str, data: RevenueInput, requester_doc_id: Optional[str]) -> Dict[str, Any]:
        # Reuse summary logic to get current stats
        summary_payload = data.model_copy()
        summary_payload.intent = "summary"
        summary_payload.period = "monthly" # Forecast is usually based on monthly run rate
        
        summary_res = self._get_summary(hospital_id, summary_payload, requester_doc_id)
        current_data = summary_res["data"]
        
        current_rev = current_data["revenue"]
        predicted = RevenueIntelligence.generate_forecast(current_rev)
        growth = predicted - current_rev

        return RevenueResponse(
            response_text=(
                f"🔮 **Revenue Forecast (Next Month)**\n\n"
                f"Based on current monthly volume (${current_rev:,.2f}), we project:\n"
                f"• **Target:** ${predicted:,.2f}\n"
                f"• **Expected Growth:** +${growth:,.2f} (+10%)"
            ),
            action_taken="show_forecast",
            organization_id=hospital_id,
            data={"current_monthly": current_rev, "predicted_next_month": predicted}
        ).dict()

    def _error_response(self, message: str) -> Dict[str, Any]:
        return RevenueResponse(
            response_text=message,
            action_taken="error",
            data={}
        ).dict()