# FILE: backend/main.py

from fastapi import FastAPI, Depends, HTTPException, status, APIRouter, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy.orm import Session
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from jose import jwt, JWTError
import logging
import os
import bcrypt

# --- INTERNAL MODULES ---
import models
import database
import schemas

# --- CORE IMPORTS ---
from core.config import settings
from core.security import verify_password, get_password_hash, create_access_token

# --- ROUTER IMPORTS ---
# CRITICAL: Importing the actual logic routers
from routers import admin, organization, doctor, patient
# CRITICAL: Importing the corrected Agent Router
from agents.router import agent_router 

# --- LOGGING SETUP ---
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("AlShifa_Core")

# --- CONFIGURATION ---
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 # 24 Hours
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# ==============================================================================
# 1. LIFESPAN & STARTUP (Database Init & Admin Bootstrap)
# ==============================================================================
def create_default_admin(db: Session):
    """Ensures a default admin account exists on startup."""
    admin_email = "admin@system"
    try:
        admin = db.query(models.User).filter(models.User.email == admin_email).first()
        if not admin:
            logger.info("⚡ Creating default SYSTEM ADMIN account...")
            pwd_hash = get_password_hash("admin123")
            new_admin = models.User(
                email=admin_email,
                full_name="System Super Admin",
                role="admin",
                is_active=True,
                is_verified=True,
                password_hash=pwd_hash
            )
            db.add(new_admin)
            db.commit()
            logger.info("✅ Admin created. Login: admin@system / admin123")
    except Exception as e:
        logger.warning(f"Admin check skipped: {e}")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- STARTUP ---
    logger.info("🚀 Al-Shifa Dental System Starting...")
    models.Base.metadata.create_all(bind=database.engine)
    
    # Bootstrap Admin
    db = database.SessionLocal()
    try:
        create_default_admin(db)
    finally:
        db.close()
    
    yield
    # --- SHUTDOWN ---
    logger.info("🛑 System Shutting Down...")

# ==============================================================================
# 2. APP INITIALIZATION
# ==============================================================================
app = FastAPI(
    title=settings.PROJECT_NAME, 
    version="2.5.1-ELITE",
    lifespan=lifespan
)

# CORS SETUP (Permissive for Dev, Restrict for Prod)
origins = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "*" # Allowed for mobile/testing access - restrict in true prod
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount Static Files (for uploads/media)
os.makedirs("media", exist_ok=True)
app.mount("/media", StaticFiles(directory="media"), name="media")

# ==============================================================================
# 3. DEPENDENCIES
# ==============================================================================
def get_db():
    db = database.SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)):
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    
    # Robust UUID handling is managed by SQLAlchemy + Postgres driver usually
    user = db.query(models.User).filter(models.User.id == user_id).first()
    if user is None:
        raise credentials_exception
    return user

# ==============================================================================
# 4. CENTRAL AUTH ROUTER (Unified Logic)
# ==============================================================================
auth_router = APIRouter(prefix="/auth", tags=["Authentication"])

@auth_router.post("/register", response_model=schemas.UserOut)
def register(user: schemas.UserCreate, db: Session = Depends(get_db)):
    # 1. Check Email
    if db.query(models.User).filter(models.User.email == user.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    try:
        # 2. Create Base User
        hashed_pw = get_password_hash(user.password)
        new_user = models.User(
            email=user.email,
            password_hash=hashed_pw,
            full_name=user.full_name,
            role=user.role,
            is_active=True,
            is_verified=False # Requires approval unless logic overrides
        )
        db.add(new_user)
        db.flush() # Generate ID for linkages

        # 3. Create Role-Specific Profile
        if user.role == "doctor":
            # MVP Bootstrap: Auto-assign to first hospital if no specific one exists
            hospital = db.query(models.Hospital).first()
            if not hospital:
                hospital = models.Hospital(
                    name="Al-Shifa Main Center", 
                    location="System Default",
                    contact_email="admin@alshifa.com"
                )
                db.add(hospital)
                db.flush()
            
            new_profile = models.Doctor(
                user_id=new_user.id,
                hospital_id=hospital.id,
                specialization=user.specialization or "General Dentist",
                license_number=user.license_number,
                slot_duration=30,
                work_start_time="09:00",
                work_end_time="17:00"
            )
            db.add(new_profile)

        elif user.role == "patient":
            new_profile = models.Patient(
                user_id=new_user.id,
                age=user.age if hasattr(user, 'age') else 0,
                gender=user.gender if hasattr(user, 'gender') else "Unknown"
            )
            db.add(new_profile)

        elif user.role == "organization":
            # Create the Hospital Entity linked to this user (Implicit Owner)
            new_hospital = models.Hospital(
                name=user.full_name, # Organization Name
                location="Address Pending",
                contact_email=user.email
            )
            db.add(new_hospital)
            # Note: models.Hospital doesn't have owner_id in provided schema, 
            # so we rely on the User role to identify org admins.

        db.commit()
        db.refresh(new_user)
        return new_user

    except Exception as e:
        db.rollback()
        logger.error(f"Registration Failed: {e}")
        raise HTTPException(status_code=500, detail=f"Registration failed: {str(e)}")

@auth_router.post("/login")
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == form_data.username).first()
    if not user or not verify_password(form_data.password, user.password_hash):
        raise HTTPException(status_code=403, detail="Invalid Credentials")

    token = create_access_token(subject=str(user.id), role=user.role)
    return {"access_token": token, "token_type": "bearer", "role": user.role}

@auth_router.get("/me")
def read_current_user(current_user: models.User = Depends(get_current_user), db: Session = Depends(get_db)):
    profile_data = {}
    
    # Fetch extra details based on role
    if current_user.role == "doctor":
        profile = db.query(models.Doctor).filter(models.Doctor.user_id == current_user.id).first()
        if profile: 
            profile_data = {
                "specialization": profile.specialization, 
                "hospital_id": str(profile.hospital_id),
                "is_verified": profile.is_verified
            }
    elif current_user.role == "patient":
        profile = db.query(models.Patient).filter(models.Patient.user_id == current_user.id).first()
        if profile: 
            profile_data = {"age": profile.age, "gender": profile.gender}
            
    return {
        "id": str(current_user.id),
        "email": current_user.email,
        "full_name": current_user.full_name,
        "role": current_user.role,
        "is_verified": current_user.is_verified,
        "details": profile_data
    }

# --- NEW ENDPOINT: PUBLIC HOSPITAL LIST ---
@auth_router.get("/hospitals")
def get_public_hospitals(db: Session = Depends(get_db)):
    """
    Public endpoint to list verified hospitals for registration dropdowns.
    """
    hospitals = db.query(models.Hospital).all()
    # Filter only necessary fields for public view
    return [
        {"id": str(h.id), "name": h.name, "location": h.location} 
        for h in hospitals
    ]

# ==============================================================================
# 5. REGISTER ALL ROUTERS
# ==============================================================================

# Core System Routers
app.include_router(auth_router)
app.include_router(agent_router) # The AI Brain (Version B Fix)

# Feature Routers (Modular Architecture)
app.include_router(admin.router)
app.include_router(organization.router)
app.include_router(doctor.router)
app.include_router(patient.router)

@app.get("/")
def health_check():
    return {
        "status": "operational", 
        "system": "Al-Shifa Neural Core", 
        "version": "2.5.1-ELITE",
        "timestamp": datetime.now().isoformat()
    }